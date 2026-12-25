"""Invite codes (bot.web.access): a pool of one-off codes, one tap on the link lets a person in (01.12.2026)."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.types import Chat, Message, User

from bot.db import Database
from bot.web import access
from bot.web.chat import INVITE_REPLIES, INVITE_REQUEST, PilotMiddleware


class InviteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(Path(self.folder.name) / 'bot.db')
        await self.db.connect()
        self.settings = SimpleNamespace(allowed_ids=frozenset({1}))
        access._attempts.clear()

    async def asyncTearDown(self):
        await self.db.close()
        self.folder.cleanup()

    async def test_codes_are_easy_to_read_and_type(self):
        codes = await access.create_codes(self.db, 20, 'Конференция 05.12')
        self.assertEqual(len(set(codes)), 20)
        for code in codes:
            self.assertRegex(code, r'^PG-[A-Z2-9]{4}-[A-Z2-9]{4}-(6|10)$')
            self.assertFalse(set(code[3:12]) & set('01OIL'))  # the mark -10 is not part of the code
        plain = codes[0][3:7] + codes[0][8:12]
        for typed in (codes[0], codes[0].lower(), 'PG' + plain, plain[:4] + ' ' + plain[4:], codes[0][:-2],
                      plain + '6', 'PG-' + plain[:4] + '-' + plain[4:] + '-10'):
            self.assertEqual(access.normalize(typed), plain)

    async def test_one_code_lets_one_person_in_for_good(self):
        code = (await access.create_codes(self.db, 1))[0]
        self.assertFalse(await access.is_allowed(self.db, self.settings, 7))
        self.assertEqual(await access.redeem(self.db, 7, 'Анна @anna', code), 'ok')
        self.assertTrue(await access.is_allowed(self.db, self.settings, 7))
        self.assertEqual(await access.redeem(self.db, 7, 'Анна', code), 'ok')  # the same person again: fine
        self.assertEqual(await access.redeem(self.db, 8, 'Борис', code), 'used')
        listed = await access.list_codes(self.db)
        self.assertEqual((listed[0]['used_by'], listed[0]['used_name']), (7, 'Анна @anna'))
        self.assertTrue(await access.is_allowed(self.db, self.settings, 1))  # .env list stays

    async def test_guessing_is_limited(self):
        for _ in range(access.ATTEMPTS):
            self.assertEqual(await access.redeem(self.db, 9, 'x', 'PG-AAAA-BBBB'), 'invalid')
        self.assertEqual(await access.redeem(self.db, 9, 'x', 'PG-AAAA-BBBB'), 'limited')
        code = (await access.create_codes(self.db, 1))[0]
        self.assertEqual(await access.redeem(self.db, 9, 'x', code), 'ok')  # a right code always passes

    async def test_revoke_a_batch(self):
        used, spare = await access.create_codes(self.db, 2, 'Пачка')
        await access.redeem(self.db, 7, 'Анна', used)
        self.assertEqual(await access.revoke(self.db, note='Пачка'), 2)
        self.assertFalse(await access.is_allowed(self.db, self.settings, 7))
        self.assertEqual(await access.redeem(self.db, 8, 'Борис', spare), 'revoked')

    async def test_the_link_lets_in_and_greets(self):
        code = (await access.create_codes(self.db, 1))[0]
        middleware = PilotMiddleware(self.settings)
        user = User(id=7, is_bot=False, first_name='Анна', username='anna')

        def message(text):
            return Message(message_id=1, date=datetime.now(timezone.utc), chat=Chat(id=7, type='private'),
                           from_user=user, text=text)

        replies = []
        answer = AsyncMock(side_effect=lambda text, **_: replies.append(text))
        target = SimpleNamespace(text='/start', answer=answer)
        self.assertIsNone(await middleware.let_in(message('/start'), target, self.db, user, False))
        self.assertEqual(replies[-1], INVITE_REQUEST)
        target.text = 'привет'
        self.assertIsNone(await middleware.let_in(message('привет'), target, self.db, user, False))
        target.text = '/start PG-AAAA-BBBB'
        self.assertIsNone(await middleware.let_in(message(target.text), target, self.db, user, False))
        self.assertEqual(replies[-1], INVITE_REPLIES['invalid'])
        target.text = f'/start {code}'
        event = await middleware.let_in(message(target.text), target, self.db, user, False)
        self.assertEqual(event.text, '/start')  # the usual greeting follows
        self.assertTrue(await access.is_allowed(self.db, self.settings, 7))


if __name__ == '__main__':
    unittest.main()
