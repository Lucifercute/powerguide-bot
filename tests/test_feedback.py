"""The feedback form (24.12.2026): the message goes to Telegram. Nothing is sent: Telegram is faked."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage

from bot.db import Database
from bot.web import feedback
from bot.web.api import create_app
from bot.web.chat import PilotMiddleware
from bot.web.settings import WebSettings

FORM = {'contact': 'anna@example.com', 'text': 'Нужен код <b>', 'lang': 'ru'}


class FeedbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self.tmp.name)
        self.settings = WebSettings(db_path=root / 'bot.db', files_dir=root / 'sessions', presets_dir=root / 'presets',
                                    questions_path=Path('questions.yaml'), secret='x' * 40, bot_token='123:test',
                                    frontend=root / 'absent')
        self.app = create_app(self.settings)
        self.life = self.app.router.lifespan_context(self.app)
        await self.life.__aenter__()
        self.client = self.browser('10.0.0.1')
        self.db = Database(self.settings.db_path)
        await self.db.connect(migrate=False)
        env = patch.dict(os.environ, {'PILOT_CODE_ADMIN_IDS': '7'})
        env.start()
        self.addCleanup(env.stop)
        send = patch('aiogram.Bot.send_message', new=AsyncMock())
        self.send = send.start()
        self.addCleanup(send.stop)

    def browser(self, address):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app, client=(address, 123)), base_url='http://site')

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.db.close()
        await self.life.__aexit__(None, None, None)
        self.tmp.cleanup()

    async def post(self, client=None, **changes):
        return await (client or self.client).post('/api/v1/feedback', json={**FORM, **changes})

    def user(self, uid=99, name='PowerGuide_RU'):
        return SimpleNamespace(id=uid, username=name, full_name='x')

    async def test_goes_to_admin_until_the_account_starts_the_bot(self):
        self.assertEqual((await self.post()).status_code, 200)
        self.assertEqual(self.send.call_args.args[0], 7)
        self.assertTrue(await feedback.remember_recipient(self.db, self.user()))
        self.assertFalse(await feedback.remember_recipient(self.db, self.user()))  # said once
        await self.post()
        self.assertEqual(self.send.call_args.args[0], 99)
        self.assertEqual(self.send.call_count, 2)

    async def test_text_goes_as_it_is(self):
        await self.post()
        self.assertIn('anna@example.com', self.send.call_args.args[1])
        self.assertIn('Нужен код <b>', self.send.call_args.args[1])
        self.assertIsNone(self.send.call_args.kwargs['parse_mode'])

    async def test_contact_is_optional(self):
        self.assertEqual((await self.post(contact=' ')).status_code, 200)
        self.assertIn('Контакт: не указан', self.send.call_args.args[1])

    async def test_other_people_do_not_become_the_recipient(self):
        for name in (None, 'PowerGuide_ru2', 'someone'):
            self.assertFalse(await feedback.remember_recipient(self.db, self.user(5, name)))
        await self.post()
        self.assertEqual(self.send.call_args.args[0], 7)

    async def test_blocked_bot_falls_back_and_total_failure_is_reported(self):
        await feedback.remember_recipient(self.db, self.user())
        blocked = TelegramForbiddenError(method=SendMessage(chat_id=99, text='x'), message='blocked')
        self.send.side_effect = [blocked, None]
        self.assertEqual((await self.post()).status_code, 200)
        self.assertEqual([c.args[0] for c in self.send.call_args_list], [99, 7])
        self.send.side_effect = [blocked, blocked]
        self.assertEqual((await self.post()).status_code, 503)

    async def test_limits_robots_and_empty_fields(self):
        self.assertEqual((await self.post(website='http://spam')).status_code, 200)
        self.assertEqual((await self.post(text='   \n  ')).status_code, 422)
        self.assertEqual((await self.post(text='x' * 3001)).status_code, 422)
        self.send.assert_not_called()
        answers = [(await self.post()).status_code for _ in range(feedback.PER_ADDRESS + 1)]
        self.assertEqual(answers, [200] * feedback.PER_ADDRESS + [429])
        async with self.browser('10.0.0.2') as other:
            self.assertEqual((await self.post(other)).status_code, 200)

    async def test_start_from_the_account_without_a_code(self):
        message = SimpleNamespace(from_user=self.user(), chat=SimpleNamespace(type='private'), text='/start', answer=AsyncMock())
        await PilotMiddleware(self.settings)(AsyncMock(), message, {})
        message.answer.assert_awaited_once_with(feedback.RECIPIENT_SET)


if __name__ == '__main__':
    unittest.main()
