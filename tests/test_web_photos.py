"""Photos from the internet (17.12.2026): only slides without the user's picture, checked by the model,
put on the slide as a picture marked with its site; none when web search is declined; once per plan."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image

from bot import web_photos
from bot.pipeline import user_image_kind

PLAN = ("СЛАЙД 1\nЗАГОЛОВОК: Blue Bird cars set records\nТИП: титульный\nСОДЕРЖАНИЕ: 1924–1964\n\n"
        "СЛАЙД 2\nЗАГОЛОВОК: Campbell broke 150 mph\nТИП: текст + иллюстрация\nСОДЕРЖАНИЕ: * 1925: 150 mph\n\n"
        "СЛАЙД 3\nЗАГОЛОВОК: Donald reached 403 mph\nТИП: текст + иллюстрация\nСОДЕРЖАНИЕ: * 1964: 403 mph")


class Db:
    def __init__(self, artifacts, answers=None):
        self.a, self.answers = dict(artifacts), answers or {}

    async def get_artifacts(self, sid):
        return dict(self.a)

    async def get_answers(self, sid):
        return dict(self.answers)

    async def save_artifact(self, sid, kind, value, model=None):
        self.a[kind] = value


class PlaceWebPhotosTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name) / 'web'
        self.picture = Path(self.tmp.name) / 'candidate.jpg'
        Image.new('RGB', (1200, 800), 'navy').save(self.picture)

    def tearDown(self):
        self.tmp.cleanup()

    def pipeline(self, answers):
        prompts = []

        async def generate(contents, config=None):
            prompts.append(contents)
            return answers.pop(0), 'stub'
        return SimpleNamespace(llm=SimpleNamespace(generate=generate), prompts_dir=Path('prompts'), search=None), prompts

    async def run_place(self, db, pipeline):
        async def wikimedia(client, query, count=5):
            return [web_photos.Candidate(url=f'https://upload.example/{query}.jpg', page='https://commons.example/File')]

        async def download(client, candidate, path):
            return candidate.model_copy(update={'path': str(self.picture), 'width': 1200, 'height': 800})

        async def progress(text):
            pass
        with mock.patch.object(web_photos, 'wikimedia', wikimedia), mock.patch.object(web_photos, 'download', download):
            await web_photos.place_web_photos(db, pipeline, 1, progress, self.folder)

    async def test_photo_on_a_free_slide_and_none_where_the_model_found_none(self):
        own = json.dumps({'path': 'own.jpg', 'width': 10, 'height': 10})
        db = Db({'plan': PLAN, user_image_kind(1): own})
        needs = {'needs': [{'slide': 1, 'subject': 'x', 'query': 'q1'},  # has the user's picture: skipped
                           {'slide': 2, 'subject': 'Sunbeam 350HP', 'query': 'Sunbeam 350HP 1925'},
                           {'slide': 3, 'subject': 'Bluebird CN7', 'query': 'Bluebird CN7'}]}
        pipeline, prompts = self.pipeline([json.dumps(needs), json.dumps({'picture': 'c1'}), json.dumps({'picture': ''})])
        await self.run_place(db, pipeline)
        self.assertIn('СЛАЙДЫ, НА КОТОРЫЕ МОЖНО ПОСТАВИТЬ ФОТО: 2, 3', prompts[0])
        self.assertEqual(db.a[user_image_kind(1)], own)
        photo = json.loads(db.a[user_image_kind(2)])
        self.assertEqual((photo['source'], photo['reason']), ('commons.example', 'Sunbeam 350HP'))
        self.assertNotIn(user_image_kind(3), db.a)
        self.assertEqual(list(json.loads(db.a[web_photos.WEB_PHOTOS])), ['2'])
        # Once per plan.
        await self.run_place(db, pipeline)
        self.assertEqual(len(prompts), 3)

    async def test_no_photos_when_web_search_is_declined(self):
        db = Db({'plan': PLAN}, {'source.research': 'Нет'})
        pipeline, prompts = self.pipeline([])
        await self.run_place(db, pipeline)
        self.assertEqual((prompts, db.a[web_photos.WEB_PHOTOS]), ([], '{}'))

    async def test_a_failed_model_means_no_photos(self):
        db = Db({'plan': PLAN})
        pipeline, _ = self.pipeline(['not json'])
        await self.run_place(db, pipeline)
        self.assertEqual(db.a[web_photos.WEB_PHOTOS], '{}')


if __name__ == '__main__':
    unittest.main()


class WebPicturesAnswerTests(unittest.TestCase):
    """The brief's web search answer: Mini App buttons (18.12.2026) and free chat answers."""

    def test_answers(self):
        from bot.pipeline import search_declined, web_pictures_declined
        cases = {  # answer: (search declined, pictures declined)
            'Тексты и изображения': (False, False), 'Texts and images': (False, False),
            'да': (False, False), 'Не указано': (False, False), '': (False, False),
            'Только тексты': (False, True), 'Texts only': (False, True),
            'да, но без фото': (False, True), 'yes, without images': (False, True),
            'Не искать': (True, True), "Don't search": (True, True), 'нет': (True, True),
        }
        for answer, (search, pictures) in cases.items():
            with self.subTest(answer=answer):
                self.assertEqual(search_declined(answer), search)
                self.assertEqual(web_pictures_declined(answer), pictures)
