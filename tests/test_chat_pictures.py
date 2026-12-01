"""Chat (Telegram): the album of pictures from the sources, the choice, the picture in the slide card (27.11.2026)."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image

from bot import handlers
from bot.db import Database
from bot.pipeline import OWN_PICTURES, PLAN, SOURCE_PICTURES, SOURCE_PICTURES_OFF, user_image_kind
from bot.plan import photo_slide, plan_slides
from bot.presentation import hidden_pictures, picture_set, pool
from bot.source_images import MAX_PICTURES, SourcePicture
from bot.sources import SourceFile
from bot.user_images import UserImage
from tests.test_source_pictures import photo, plan


def fake_message():
    message = AsyncMock()
    message.chat = SimpleNamespace(id=1)
    message.answer.return_value = SimpleNamespace(message_id=100)
    return message


def texts(message):
    return [call.args[0] for call in message.answer.call_args_list]


class NumbersTests(unittest.TestCase):
    def test_numbers_and_ranges(self):
        self.assertEqual(handlers.parse_numbers('1 3, 5', 6), [1, 3, 5])
        self.assertEqual(handlers.parse_numbers('2-4;1', 6), [1, 2, 3, 4])
        self.assertEqual(handlers.parse_numbers('4–2', 6), [2, 3, 4])
        for wrong in ('0', '7', 'первое', '', '1 и 2'):
            with self.assertRaises(ValueError):
                handlers.parse_numbers(wrong, 6)

    def test_long_file_name_shortened_page_kept(self):
        from bot.source_images import short_source
        self.assertEqual(short_source('2026_11_27_тест_бота_KIA_1_Soul_2014_презентация_для_прессы.pptx, слайд 20'),
                         'тест бота KIA 1 Soul… для прессы.pptx, слайд 20')
        self.assertEqual(short_source('IMG_4821.jpg'), 'IMG_4821.jpg')  # short: as it is
        self.assertEqual(short_source('Каталог-2026.pdf, стр. 3'), 'Каталог-2026.pdf, стр. 3')
        self.assertTrue(short_source('ваше изображение «' + 'а' * 60 + '.jpg»').endswith('.jpg»'))
        self.assertLessEqual(len(short_source('Б' * 80 + '.png, стр. 2')), 41 + len('.png, стр. 2'))  # 40 + «…»

    def test_app_button_only_in_the_pilot_with_the_app(self):
        keyboard = handlers.pictures_keyboard(3)
        self.assertIs(handlers.with_miniapp(keyboard, SimpleNamespace()), keyboard)
        pilot = SimpleNamespace(queue_settings=SimpleNamespace(miniapp_url='https://app.test'))
        rows = handlers.with_miniapp(keyboard, pilot).inline_keyboard
        self.assertEqual(rows[-1][0].callback_data, handlers.TO_MINIAPP)
        self.assertEqual(len(rows), len(keyboard.inline_keyboard) + 1)

    def test_set_is_six_with_own_first(self):
        self.assertEqual(MAX_PICTURES, 6)
        own = [SourcePicture(f'u{i}', f'u{i}.jpg', 10, 10, 'ваше', f'u{i}') for i in range(2)]
        found = [SourcePicture(f'p{i}', f'p{i}.jpg', 10, 10, 'f.pdf', f'p{i}') for i in range(6)]
        artifacts = {OWN_PICTURES: json.dumps([p.to_dict() for p in own]),
                     SOURCE_PICTURES: json.dumps([p.to_dict() for p in found]),
                     'source_pictures_hidden': json.dumps({'dropped': 1, 'over': 3, 'unread': 0})}
        mine, theirs = picture_set(artifacts)
        self.assertEqual([p.id for p in mine + theirs], ['u0', 'u1', 'p0', 'p1', 'p2', 'p3'])
        self.assertEqual(len(pool(artifacts)), 6)
        self.assertEqual(hidden_pictures(artifacts)['over'], 5)  # 3 not kept + 2 pushed out by the user's own

    def test_number_on_a_copy_only(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'a.png'
            path.write_bytes(photo(2000, 1000, 1))
            before = path.read_bytes()
            preview = Image.open(io.BytesIO(handlers.numbered_preview(str(path), 3)))
            self.assertEqual((preview.format, preview.size), ('JPEG', (1280, 640)))
            self.assertEqual(path.read_bytes(), before)

    def test_card_shows_number_source_and_reason(self):
        image = UserImage('a.jpg', 10, 10, None, 'Каталог.pdf, стр. 3', 'cover', 'слайд о продуктах')
        card = handlers.slide_card(2, 'ЗАГОЛОВОК: Линейка', [], image, 1)
        self.assertIn('📎 Изображение 1 (Каталог.pdf, стр. 3)', card)
        self.assertIn('Почему здесь: слайд о продуктах', card)
        self.assertIn('📎 Ваше фото с подписью «Цех»', handlers.slide_card(1, 'x', [], UserImage('b.jpg', 1, 1, 'Цех')))
        keyboard = handlers.slide_keyboard(2, True)
        labels = [b.text for row in keyboard.inline_keyboard for b in row]
        self.assertEqual(labels, ['✏️ Заголовок', '✏️ Содержание', 'Тип ▾', '✖️ Удалить слайд', '🔄 Другое изображение', '🗑 Без изображения'])
        title = [b.text for row in handlers.slide_keyboard(1, False, deletable=False).inline_keyboard for b in row]
        self.assertNotIn('✖️ Удалить слайд', title)  # the title slide is not deleted
        photo_labels = [b.text for row in handlers.slide_keyboard(3, True, photo=True).inline_keyboard for b in row]
        self.assertEqual(photo_labels, ['🔄 Другое изображение', '🗑 Убрать фото-слайд'])


class ChatFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.directory.name)
        self.db = Database(self.root / 'test.db')
        await self.db.connect()
        self.addAsyncCleanup(self.db.close)
        self.sid = await self.db.start_session(42)
        sources = self.root / str(self.sid) / 'sources'
        sources.mkdir(parents=True)
        for i, (w, h) in enumerate([(900, 600), (640, 480), (480, 640)], start=1):
            (sources / f'0{i}.png').write_bytes(photo(w, h, i))
            await self.db.add_source_file(self.sid, SourceFile(f'Фото_{i}.png', sources / f'0{i}.png', 'image/png', None))

    async def asyncTearDown(self):
        self.directory.cleanup()

    def callback(self, data):
        return SimpleNamespace(from_user=SimpleNamespace(id=42), message=fake_message(), answer=AsyncMock(), data=data)

    async def test_album_then_numbers_then_survey(self):
        await self.db.set_waiting_for(self.sid, handlers.WAIT_SOURCES)
        done = self.callback(handlers.SOURCES_DONE)
        with patch.object(handlers, 'run_analysis', AsyncMock()) as analysis:
            await handlers.on_sources_done(done, self.db, None, None)
            analysis.assert_not_called()
            self.assertEqual(len(done.message.answer_media_group.call_args.args[0]), 3)
            self.assertIn('Нашёл в материалах 3 изображения', texts(done.message)[-1])
            self.assertEqual(await self.db.get_waiting_for(self.sid), handlers.WAIT_PICTURES)

            await handlers.on_pictures_pick(self.callback(handlers.PICTURES_PICK), self.db)
            message = fake_message()
            message.from_user = SimpleNamespace(id=42)
            message.text = '5'
            await handlers.on_answer(message, self.db, None, None, self.root, None)
            self.assertIn('от 1 до 3', texts(message)[-1])
            analysis.assert_not_called()
            message.text = '1, 3'
            await handlers.on_answer(message, self.db, None, None, self.root, None)
            analysis.assert_called_once()
        keys = json.loads(await self.db.get_artifact(self.sid, handlers.CHAT_PICTURES))
        self.assertEqual(json.loads(await self.db.get_artifact(self.sid, SOURCE_PICTURES_OFF)), [keys[1]])
        self.assertIsNone(await self.db.get_waiting_for(self.sid))

    async def test_none_turns_all_off(self):
        await self.db.set_waiting_for(self.sid, handlers.WAIT_SOURCES)
        with patch.object(handlers, 'run_analysis', AsyncMock()) as analysis:
            await handlers.on_sources_done(self.callback(handlers.SOURCES_DONE), self.db, None, None)
            await handlers.on_pictures_choice(self.callback(handlers.PICTURES_NONE), self.db, None, None)
            analysis.assert_called_once()
        self.assertEqual(len(json.loads(await self.db.get_artifact(self.sid, SOURCE_PICTURES_OFF))), 3)

    async def test_no_pictures_goes_straight_to_the_survey(self):
        empty = await self.db.start_session(43)
        await self.db.set_waiting_for(empty, handlers.WAIT_SOURCES)
        callback = SimpleNamespace(from_user=SimpleNamespace(id=43), message=fake_message(), answer=AsyncMock())
        with patch.object(handlers, 'run_analysis', AsyncMock()) as analysis:
            await handlers.on_sources_done(callback, self.db, None, None)
            analysis.assert_called_once()

    async def plan_with_pictures(self):
        await self.db.set_waiting_for(self.sid, handlers.WAIT_SOURCES)
        with patch.object(handlers, 'run_analysis', AsyncMock()):
            await handlers.on_sources_done(self.callback(handlers.SOURCES_DONE), self.db, None, None)
            await handlers.on_pictures_choice(self.callback(handlers.PICTURES_ALL), self.db, None, None)
        pictures = pool(await self.db.get_artifacts(self.sid))
        await self.db.save_artifact(self.sid, PLAN.kind, plan(3))
        first = UserImage(pictures[0].path, pictures[0].width, pictures[0].height, None, pictures[0].source, 'cover', 'вид')
        await self.db.save_artifact(self.sid, user_image_kind(1), first.to_json(), 'auto')
        return pictures

    async def test_number_from_the_album_moves_the_picture(self):
        pictures = await self.plan_with_pictures()
        message = fake_message()
        await handlers.show_plan(message, self.db, self.sid)
        self.assertTrue(any('📎 Изображение 1 (Фото_1.png)' in text for text in texts(message)))
        await handlers.on_slide_image(self.callback(f'{handlers.SLIDE_IMAGE_PREFIX}3'), self.db)
        self.assertEqual(await self.db.get_waiting_for(self.sid), f'{handlers.WAIT_SLIDE_PHOTO_PREFIX}3')
        answer = fake_message()
        answer.from_user = SimpleNamespace(id=42)
        answer.text = '1'
        await handlers.on_answer(answer, self.db, None, None, self.root, None)
        self.assertIn('На слайде 3 — изображение 1 (со слайда 1)', texts(answer)[-1])
        artifacts = await self.db.get_artifacts(self.sid)
        self.assertNotIn(user_image_kind(1), artifacts)
        self.assertEqual(UserImage.from_json(artifacts[user_image_kind(3)]).path, pictures[0].path)
        self.assertEqual(answer.bot.edit_message_text.await_count, 2)  # both slide cards redrawn

    async def test_photo_slide_keeps_its_photo_and_takes_only_horizontal(self):
        pictures = await self.plan_with_pictures()
        await self.db.save_artifact(self.sid, PLAN.kind, plan(1) + 'СЛАЙД 2\n' + photo_slide('Цех') + '\n\n')
        await self.db.save_artifact(self.sid, user_image_kind(2), UserImage(pictures[0].path, 900, 600).to_json())
        callback = self.callback(f'{handlers.SLIDE_IMAGE_DELETE_PREFIX}2')
        await handlers.on_slide_image_delete(callback, self.db)
        self.assertIn('фото-слайд', texts(callback.message)[-1])
        self.assertIn(user_image_kind(2), await self.db.get_artifacts(self.sid))
        await handlers.on_slide_image(self.callback(f'{handlers.SLIDE_IMAGE_PREFIX}2'), self.db)
        answer = fake_message()
        answer.from_user = SimpleNamespace(id=42)
        answer.text = str(next(i for i, p in enumerate(pictures, 1) if p.width < p.height))
        await handlers.on_answer(answer, self.db, None, None, self.root, None)
        self.assertIn('только горизонтальное', texts(answer)[-1])

        remove = self.callback(f'{handlers.PHOTO_SLIDE_REMOVE_PREFIX}2')
        await handlers.on_photo_slide_remove(remove, self.db)
        self.assertIn('Фото-слайд 2 убран', texts(remove.message)[0])
        self.assertNotIn('СЛАЙД 2', await self.db.get_artifact(self.sid, PLAN.kind))


    async def test_delete_slide_asks_then_renumbers(self):
        await self.plan_with_pictures()
        await self.db.save_artifact(self.sid, PLAN.kind, plan(3))
        ask = self.callback(f'{handlers.SLIDE_DELETE_PREFIX}2')
        await handlers.on_slide_delete(ask, self.db)
        self.assertIn('Удалить слайд 2', texts(ask.message)[-1])
        self.assertEqual(len(plan_slides(await self.db.get_artifact(self.sid, PLAN.kind))), 3)  # not yet
        yes = self.callback(f'{handlers.SLIDE_DELETE_YES_PREFIX}2')
        await handlers.on_slide_delete_yes(yes, self.db)
        self.assertIn('Слайд 2 удалён', texts(yes.message)[0])
        self.assertEqual(list(plan_slides(await self.db.get_artifact(self.sid, PLAN.kind))), [1, 2])


class ChooseByMeaningTests(unittest.IsolatedAsyncioTestCase):
    """Hybrid choice (27.11.2026): the code keeps varied candidates, the model chooses up to 6 by the topic."""

    def test_candidates_at_most_two_per_page(self):
        from bot.source_images import merge
        items = [{'key': f'k{i}', 'pages': ['стр. 1' if i < 3 else f'стр. {i}'], 'file': f'p{i}.jpg',
                  'width': 100, 'height': 100, 'area': 1000 - i} for i in range(5)]
        found = merge([('a.pdf', {'items': items, 'small': 0, 'unread': 0, 'folder': '.'})])
        self.assertEqual([p.source for p in found.pictures], ['a.pdf, стр. 1', 'a.pdf, стр. 1', 'a.pdf, стр. 3', 'a.pdf, стр. 4'])
        self.assertEqual(found.over, 1)

    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(Path(self.directory.name) / 'test.db')
        await self.db.connect()
        self.addAsyncCleanup(self.db.close)
        self.sid = await self.db.start_session(1)
        self.candidates = [SourcePicture(f'p{i}', f'p{i}.jpg', 10, 10, 'f.pdf', f'k{i}') for i in range(1, 11)]
        await self.db.save_artifact(self.sid, SOURCE_PICTURES, json.dumps([p.to_dict() for p in self.candidates]))
        self.calls = []

        async def choose_pictures(description, note, pictures, count):
            self.calls.append(count)
            return ['p9', 'p2', 'p99']  # an unknown id is dropped by the pipeline; here by the mapping
        self.pipeline = SimpleNamespace(choose_pictures=choose_pictures)

    async def asyncTearDown(self):
        self.directory.cleanup()

    async def chosen(self):
        from bot.presentation import choose_source_pictures
        await choose_source_pictures(self.db, self.pipeline, self.sid)
        return [p.key for p in pool(await self.db.get_artifacts(self.sid))]

    async def test_no_description_keeps_the_largest_without_a_call(self):
        self.assertEqual(await self.chosen(), [f'k{i}' for i in range(1, 7)])
        self.assertEqual(self.calls, [])

    async def test_model_chooses_once_and_again_after_a_change(self):
        from bot.pipeline import DESCRIPTION
        self.pipeline.choose_pictures = AsyncMock(return_value=['p9', 'p2'])
        await self.db.save_artifact(self.sid, DESCRIPTION, 'Новый автомобиль для прессы')
        self.assertEqual(await self.chosen(), ['k9', 'k2'])
        self.assertEqual(await self.chosen(), ['k9', 'k2'])
        self.assertEqual(self.pipeline.choose_pictures.await_count, 1)
        own = SourcePicture('u1', 'u1.jpg', 10, 10, 'ваше изображение «a.jpg»', 'u1')
        await self.db.save_artifact(self.sid, OWN_PICTURES, json.dumps([own.to_dict()]))
        await self.chosen()
        self.assertEqual(self.pipeline.choose_pictures.await_args.args[3], 5)  # room left by the user's own

    async def test_model_failure_keeps_the_largest(self):
        from bot.llm import LLMError
        from bot.pipeline import DESCRIPTION
        self.pipeline.choose_pictures = AsyncMock(side_effect=LLMError('down', quota_exceeded=False))
        await self.db.save_artifact(self.sid, DESCRIPTION, 'Тема')
        self.assertEqual(await self.chosen(), [f'k{i}' for i in range(1, 7)])

    async def test_pipeline_sends_small_copies_and_keeps_known_ids(self):
        from bot.pipeline import Pipeline
        root = Path(self.directory.name)
        (root / '03-4_choose_pictures.md').write_text('Выбери.', encoding='utf-8')
        pictures = []
        for i in (1, 2, 3):
            (root / f'c{i}.png').write_bytes(photo(1600, 900, i))
            pictures.append(SourcePicture(f'p{i}', str(root / f'c{i}.png'), 1600, 900, 'a.pdf', f'k{i}'))
        sent = []

        async def generate(parts, config=None):
            sent.append(parts)
            return '{"pictures": ["p3", "p9", "p3", "p1", "p2"]}', 'm'
        pipeline = object.__new__(Pipeline)
        pipeline.llm, pipeline.prompts_dir = SimpleNamespace(generate=generate), root
        self.assertEqual(await pipeline.choose_pictures('Тема', '', pictures, 2), ['p3', 'p1'])
        self.assertIn('ВЫБЕРИ НЕ БОЛЬШЕ: 2', sent[0][0])
        image = Image.open(io.BytesIO(sent[0][2].inline_data.data))
        self.assertLessEqual(max(image.size), 384)

    async def test_any_candidate_may_go_on_a_slide_by_hand(self):
        from bot.presentation import use_picture
        await self.db.save_artifact(self.sid, PLAN.kind, plan(2))
        await self.chosen()
        await use_picture(self.db, self.sid, 2, 'k10')  # not among the 6
        image = UserImage.from_json(await self.db.get_artifact(self.sid, user_image_kind(2)))
        self.assertEqual(image.path, 'p10.jpg')


if __name__ == '__main__':
    unittest.main()
