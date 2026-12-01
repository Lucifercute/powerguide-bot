"""The whole chat dialogue with fakes, to see what stays in the chat (bot.chat_feed), 01.12.2026.

No Telegram, no models: the fake session of tests/test_chat_feed.py keeps the chat in memory.
Prints the chat after every step and writes it as JSON (argument: output path).
Run: .venv/Scripts/python.exe scripts/simulate_chat_feed.py out.json [--autopilot]
--autopilot: «Сделать презентацию без вопросов» under the brief (two prepared styles, the model stand-in picks 2).
"""
from pathlib import Path
import asyncio
import io
import json
import logging
import os
import sys
import tempfile
from datetime import datetime, timezone
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
os.chdir(ROOT)


async def main(out: Path, autopilot: bool = False) -> None:
    from aiogram import Bot, Dispatcher
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode
    from aiogram.methods import AnswerCallbackQuery, SendChatAction, SendDocument
    from aiogram.types import CallbackQuery, Chat, Message, Update, User
    from PIL import Image as PILImage

    from bot import chat_feed
    from bot.db import Database
    from bot.handlers import router
    from bot.llm import Image
    from bot.presets import PresetStore
    from bot.questions import QuestionBank
    from test_chat_feed import CHAT, FakeSession
    from test_miniapp import fake_pipeline

    class Session(FakeSession):
        async def make_request(self, bot, method, timeout=None):
            if isinstance(method, (SendChatAction, AnswerCallbackQuery)):
                return True
            if isinstance(method, SendDocument):
                n, m = self._message('📎 ' + (method.document.filename or 'файл'))
                self.chat[n] = [m.text, False]
                return m
            return await super().make_request(bot, method, timeout)

    logging.basicConfig(level=logging.WARNING)
    raw = io.BytesIO()
    PILImage.new('RGB', (320, 180), 'white').save(raw, format='PNG')
    pipeline = fake_pipeline(Image(raw.getvalue(), 'image/png'))
    bank = QuestionBank(Path('questions.yaml'))
    steps = []

    with tempfile.TemporaryDirectory(prefix='chat-feed-', ignore_cleanup_errors=True) as folder:
        root = Path(folder)

        async def generate(db, sid, files_dir, status):
            await status('Готовлю: слайд 1 из 2…')
            await status('Готовлю: слайд 2 из 2…')
            step('Идёт создание слайдов (ожидание)')
            html, pptx = root / 'p.html', root / 'p.pptx'
            html.write_text('x'), pptx.write_bytes(b'x')
            for n in (1, 2):  # pictures of the slides, as the real render takes them
                PILImage.new('RGB', (320, 180), 'white').save(root / f'preview-slide-{n}.png')
            await db.save_artifact(sid, 'editable_html', str(html))
            return html, pptx
        pipeline.editable_service.generate = AsyncMock(side_effect=generate)
        pipeline.editable_enabled = True

        if autopilot:
            for n, color in ((1, 'white'), (2, 'navy')):
                folder = root / 'presets' / str(n)
                folder.mkdir(parents=True)
                PILImage.new('RGB', (64, 36), color).save(folder / 'preview.jpg')
                PILImage.new('RGB', (64, 36), color).save(folder / 'background.png')
                (folder / 'style.md').write_text(f'стиль {n}', encoding='utf-8')
            pipeline.choose_style = AsyncMock(return_value=2)
        db = Database(root / 'bot.db')
        await db.connect()
        session = Session()
        bot = Bot('42:TEST', session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        chat_feed.install(bot, db.path)
        dp = Dispatcher(db=db, bank=bank, pipeline=pipeline, files_dir=root / 'sessions', soffice=None,
                        presets=PresetStore(root / 'presets'))
        dp.include_router(router)
        user = User(id=CHAT, is_bot=False, first_name='Тест')
        chat = Chat(id=CHAT, type='private')
        counter = iter(range(1, 10_000))

        def now():
            return datetime.now(timezone.utc)

        async def say(text):
            n = session.next_id
            session.next_id += 1
            session.chat[n] = ['👤 ' + text, False]
            message = Message(message_id=n, date=now(), chat=chat, from_user=user, text=text)
            await dp.feed_update(bot, Update(update_id=next(counter), message=message))

        async def press(data):
            """The button with this callback data on the message that has it now."""
            from aiogram.types import InlineKeyboardMarkup
            rows = await chat_feed._rows('SELECT message_id,markup FROM chat_messages WHERE chat_id=? AND markup IS NOT NULL', (CHAT,))
            target = None
            for r in rows:
                markup = InlineKeyboardMarkup.model_validate_json(r['markup'])
                if any(b.callback_data == data for row in markup.inline_keyboard for b in row):
                    target = r['message_id']
            assert target, f'no button {data}; chat: {snapshot()}'
            message = Message(message_id=target, date=now(), chat=chat, text=session.chat[target][0])
            query = CallbackQuery(id=str(next(counter)), from_user=user, chat_instance='1', message=message, data=data)
            await dp.feed_update(bot, Update(update_id=next(counter), callback_query=query))

        def snapshot():
            return [{'id': n, 'text': text, 'buttons': has} for n, (text, has) in sorted(session.chat.items())]

        def step(title):
            steps.append({'step': title, 'chat': snapshot(), 'sent': len([c for c in session.calls if c.startswith(('Send', 'Copy'))])})
            print(f'\n=== {title}  (в чате {len(session.chat)})')
            for item in snapshot():
                print(('  [кнопки] ' if item['buttons'] else '  ') + item['text'].replace('\n', ' ⏎ ')[:110])

        await say('/start')
        await press('new_presentation')
        await say('Презентация о компании для инвесторов')
        step('Описание отправлено')
        await press('sources_done')
        step('Материалы пропущены → вопросы')
        for _ in range(12):
            rows = await chat_feed._rows("SELECT markup FROM chat_messages WHERE chat_id=? AND label='question' ORDER BY message_id DESC LIMIT 1", (CHAT,))
            waiting = await db.get_waiting_for(await db.get_active_session(CHAT))
            if waiting == 'survey_confirm':
                break
            markup = rows[0]['markup'] if rows else ''
            if 'volume:' in (markup or ''):
                await say('сколько-нибудь')  # not a choice: the question moves down
                await press('volume:1')
            elif 'usage:' in (markup or ''):
                await press('usage:0')
            else:
                await say('Ответ на вопрос')
        step('Бриф показан')
        if autopilot:
            await press('survey_autopilot')
            step('«Сделать презентацию без вопросов» → файлы')
            out.write_text(json.dumps(steps, ensure_ascii=False, indent=1), encoding='utf-8')
            await db.close()
            await bot.session.close()
            return
        await press('survey_confirm')
        step('Бриф подтверждён → план')
        await say('а можно побыстрее?')
        step('Текст во время плана (напоминание)')
        await press('slide_title:2')
        step('«Заголовок» под слайдом 2')
        await say('Новый заголовок слайда 2')
        step('Заголовок прислан → слайд 2 исправлен на месте')
        await press('slide_type:2')
        step('«Тип ▾» → список типов')
        await press('slide_set_type:2:3')
        step('Выбран тип «диаграмма»')
        await press('slide_content:1')
        await press('slide_action_cancel')
        step('«Содержание», затем «Отмена»')
        await press('plan_accept')
        step('План принят → стиль')
        await press('style_ref_skip')
        step('Пропустить → фон')
        await press('background_edit')
        await say('Сделайте фон светлее')
        step('Доработка по комментарию → два варианта')
        await press('background_pick:2')
        step('Выбран вариант 2 → файлы')
        out.write_text(json.dumps(steps, ensure_ascii=False, indent=1), encoding='utf-8')
        await db.close()
        await bot.session.close()


if __name__ == '__main__':
    args = [a for a in sys.argv[1:] if a != '--autopilot']
    asyncio.run(main(Path(args[0]) if args else Path('chat_feed_simulation.json'), '--autopilot' in sys.argv))
