"""The interface language (15.12.2026): detection, the catalogue, the prompts by language, the bot and the app."""
import re
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import httpx
from aiogram.methods import SendMessage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import i18n
from bot.db import Database
from bot.i18n_bot import TranslateMiddleware
from bot.plan import SlideFormatError, parse_slide_edit
from bot.web.api import create_app
from bot.web.settings import WebSettings

CYRILLIC = re.compile('[А-Яа-яЁё]')


class LanguageTests(unittest.TestCase):
    def tearDown(self):
        i18n.LANG.set(None)

    def test_detect(self):
        for code in ('ru', 'ru-RU', 'uk', 'be', 'kk', 'RU_ru'):
            self.assertEqual(i18n.detect(code), i18n.RU, code)
        for code in ('en', 'en-US', 'de', 'he', '', None):
            self.assertEqual(i18n.detect(code), i18n.EN, code)

    def test_catalogue_exact_template_and_phrase(self):
        self.assertEqual(i18n.tr('Новая презентация', 'en'), 'New presentation')
        self.assertEqual(i18n.tr('Новая презентация', 'ru'), 'Новая презентация')
        self.assertEqual(i18n.tr('Слайд 3 обновлён.', 'en'), 'Slide 3 is updated.')
        # a template's inserted part is translated too
        self.assertEqual(i18n.tr('Использование: Рассылка.', 'en'), 'Usage: A mailing.')
        card = '<b>СЛАЙД 2</b>\n<b>ЗАГОЛОВОК:</b> Revenue\n<b>ТИП:</b> диаграмма\n<b>СОДЕРЖАНИЕ:</b>\nGrowth'
        self.assertEqual(i18n.tr(card, 'en'), '<b>SLIDE 2</b>\n<b>TITLE:</b> Revenue\n<b>TYPE:</b> chart\n<b>CONTENT:</b>\nGrowth')
        # several messages joined in one: each line on its own
        joined = 'Слайд 2 удалён. План с новой нумерацией:\nНажмите кнопку под нужным слайдом или «Принять план».'
        self.assertFalse(CYRILLIC.search(i18n.tr(joined, 'en')), i18n.tr(joined, 'en'))

    def test_the_messages_of_the_code_are_in_the_catalogue(self):
        samples = [
            'Получен файл «report.pdf» (2 из 10). Пришлите ещё или нажмите «Готово».',
            'Нашёл в материалах 4 изображения, которые можно поставить на слайды. Отобрал по теме из 9.',
            'Не получилось сохранить слайд 3: тип «cloud» не подходит. Возможные типы: титульный, текст',
            'Рисую слайды. Готово: 2 из 6…',
            '<b>Вопрос 3/8</b>',
            'Сколько слайдов нужно? Для выступления — примерно 1–2 минуты на слайд.',
            '📎 Изображение 2 (стр. 4)',
            'Готовлю: техническое задание…', 'Готовлю: структура данных…', 'Готовлю: план презентации…',
        ]
        for text in samples:
            self.assertFalse(CYRILLIC.search(i18n.tr(text, 'en')), i18n.tr(text, 'en'))

    def test_markup_is_copied_with_english_buttons(self):
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Принять план', callback_data='plan:ok')]])
        english = i18n.tr_markup(markup, 'en')
        self.assertEqual(english.inline_keyboard[0][0].text, 'Accept the plan')
        self.assertEqual(english.inline_keyboard[0][0].callback_data, 'plan:ok')
        self.assertEqual(markup.inline_keyboard[0][0].text, 'Принять план')

    def test_localize_takes_the_english_file_when_there_is_one(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'en' / 'pro').mkdir(parents=True)
            (root / 'pro').mkdir()
            for name in ('01_tz.md', 'pro/plan.md', 'only_ru.md'):
                (root / name).write_text('ru', encoding='utf-8')
            for name in ('01_tz.md', 'pro/plan.md'):
                (root / 'en' / name).write_text('en', encoding='utf-8')
            i18n.add_roots(root)
            try:
                self.assertEqual(i18n.read(root / '01_tz.md'), 'ru')
                i18n.LANG.set(i18n.EN)
                self.assertEqual(i18n.read(root / '01_tz.md'), 'en')
                self.assertEqual(i18n.read(root / 'pro' / 'plan.md'), 'en')
                self.assertEqual(i18n.read(root / 'only_ru.md'), 'ru')
            finally:
                i18n.ROOTS.remove(root.resolve())

    def test_english_slide_edit_is_saved_in_the_plans_format(self):
        text = parse_slide_edit('SLIDE 2\nTITLE: Revenue\nTYPE: Chart\nCONTENT: Growth by year', 2)
        self.assertEqual(text, 'ЗАГОЛОВОК: Revenue\nТИП: диаграмма\nCONTENT: Growth by year'.replace('CONTENT', 'СОДЕРЖАНИЕ'))
        self.assertIn('ТИП: текст', parse_slide_edit('ЗАГОЛОВОК: A\nТИП: текст\nСОДЕРЖАНИЕ: B', 1))
        with self.assertRaises(SlideFormatError):
            parse_slide_edit('TITLE: A\nTYPE: cloud\nCONTENT: B', 1)


class StoredLanguageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'bot.db'

    async def asyncTearDown(self):
        i18n.LANG.set(None)
        self.tmp.cleanup()

    async def test_existing_users_stay_russian_new_ones_by_telegram(self):
        db = Database(self.path)
        await db.connect()
        try:
            await db.conn.execute("DELETE FROM schema_migrations WHERE version = 8")
            await db.conn.execute("DROP TABLE user_languages")
            await db.conn.commit()
            old = await db.start_session(7)
        finally:
            await db.close()
        with closing(sqlite3.connect(self.path)) as raw:  # the column is from version 8: back to version 7
            raw.execute('ALTER TABLE sessions DROP COLUMN lang')
            raw.commit()
        db = Database(self.path)
        await db.connect()
        try:
            self.assertEqual(await i18n.stored(db, 7), i18n.RU)
            self.assertEqual(await i18n.remember(db, 7, i18n.EN), i18n.RU)  # chose nothing, but was here before
            self.assertEqual(await i18n.remember(db, 8, i18n.EN), i18n.EN)
            cursor = await db.conn.execute('SELECT lang FROM sessions WHERE id = ?', (old,))
            self.assertEqual((await cursor.fetchone())[0], 'ru')
            await i18n.choose(db, 7, i18n.EN)  # the presentation in progress goes on in the new language
            self.assertEqual(await i18n.stored(db, 7), i18n.EN)
            self.assertEqual(i18n.lookup(self.path, 7), i18n.EN)
            i18n.LANG.set(i18n.EN)
            sid = await db.start_session(8)
            cursor = await db.conn.execute('SELECT lang FROM sessions WHERE id IN (?, ?) ORDER BY id', (old, sid))
            self.assertEqual([r[0] for r in await cursor.fetchall()], ['en', 'en'])
        finally:
            await db.close()

    async def test_bot_messages_go_out_in_the_recipients_language(self):
        db = Database(self.path)
        await db.connect()
        try:
            await i18n.choose(db, 5, i18n.EN)
            await i18n.choose(db, 6, i18n.RU)
        finally:
            await db.close()
        sent = []

        async def make_request(bot, method):
            sent.append(method)
        middleware = TranslateMiddleware(self.path)
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Готово', callback_data='done')]])
        for chat in (5, 6):
            await middleware(make_request, None, SendMessage(chat_id=chat, text='Презентация готова!', reply_markup=markup))
        self.assertEqual((sent[0].text, sent[0].reply_markup.inline_keyboard[0][0].text), ('Your presentation is ready!', 'Done'))
        self.assertEqual((sent[1].text, sent[1].reply_markup.inline_keyboard[0][0].text), ('Презентация готова!', 'Готово'))


class AppLanguageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.settings = WebSettings(db_path=root/'bot.db', files_dir=root/'sessions', presets_dir=root/'presets',
                                    questions_path=Path('questions.yaml'), secret='x'*40, bot_token='123:test',
                                    allowed_ids=frozenset({42}), dev_auth=True, editable_enabled=True, frontend=root/'absent')
        self.app = create_app(self.settings)
        self.life = self.app.router.lifespan_context(self.app)
        await self.life.__aenter__()

    async def asyncTearDown(self):
        await self.life.__aexit__(None, None, None)
        i18n.LANG.set(None)
        self.tmp.cleanup()

    def client(self, language):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app, client=('127.0.0.1', 123)),
                                 base_url='http://127.0.0.1', headers={'accept-language': language})

    async def test_browser_language_first_then_the_choice(self):
        async with self.client('en-US,en;q=0.9') as c:
            await c.post('/api/v1/auth/dev')
            self.assertEqual((await c.get('/api/v1/me')).json()['lang'], 'en')
            r = await c.get('/api/v1/projects/999')
            self.assertEqual(r.status_code, 404)
            self.assertEqual(r.json()['detail'], 'Presentation not found')
            self.assertEqual((await c.post('/api/v1/language', json={'lang': 'ru'})).status_code, 200)
            self.assertEqual((await c.get('/api/v1/me')).json()['lang'], 'ru')
            self.assertEqual((await c.get('/api/v1/projects/999')).json()['detail'], 'Презентация не найдена')
            self.assertEqual((await c.post('/api/v1/language', json={'lang': 'de'})).status_code, 422)

    async def test_config_before_sign_in_follows_the_browser(self):
        async with self.client('ru') as c:
            self.assertEqual((await c.get('/api/v1/config')).json()['lang'], 'ru')
        async with self.client('fr') as c:
            self.assertEqual((await c.get('/api/v1/config')).json()['lang'], 'en')


if __name__ == '__main__':
    unittest.main()
