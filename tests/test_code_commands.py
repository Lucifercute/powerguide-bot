"""/codes and /codes_list in the bot (10.12.2026): only PILOT_CODE_ADMIN_IDS may issue codes."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bot.db import Database
from bot.web import access, code_commands as cc


class CodeCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(Path(self.folder.name) / 'bot.db')
        await self.db.connect()

    async def asyncTearDown(self):
        await self.db.close()
        self.folder.cleanup()

    def test_admins_from_env(self):
        with patch.dict(os.environ, {'PILOT_CODE_ADMIN_IDS': '176774489, 42'}):
            self.assertEqual(cc.code_admin_ids(), {176774489, 42})
        with patch.dict(os.environ, {'PILOT_CODE_ADMIN_IDS': ''}):
            self.assertEqual(cc.code_admin_ids(), frozenset())

    def test_command_recognized(self):
        for text in ('/codes6 2', '/codes10 3 Пилот', '/codes', '/codes_list', '/codes10@powerguide_ai_bot 3', '/stats', '/stats 30'):
            self.assertTrue(cc.is_code_command(text), text)
        for text in ('/codesx', '/codes7 2', '/statsx', 'codes6 5', None, '/start'):
            self.assertFalse(cc.is_code_command(text), text)

    def test_parse(self):
        self.assertEqual(cc.parse('/codes6', '2'), (2, 6, ''))
        self.assertEqual(cc.parse('/codes10', '3 Пилот Иванов'), (3, 10, 'Пилот Иванов'))
        self.assertEqual(cc.parse('/codes10@powerguide_ai_bot', '10'), (10, 10, ''))
        for command, args in (('/codes6', ''), ('/codes6', 'пять'), ('/codes6', '0'), ('/codes10', '11'),
                              ('/codes', '5'), ('/codes7', '2')):
            with self.assertRaises(ValueError):
                cc.parse(command, args)

    async def test_create_and_list(self):
        text = await cc.create_text(self.db, '/codes10', '2 Пилот', 'powerguide_ai_bot', 'https://prez.beloff.pro')
        self.assertIn('по 3 презентации до 10 слайдов', text)
        self.assertEqual(text.count('https://t.me/powerguide_ai_bot?start=PG-'), 2)
        found = await access.list_codes(self.db, 'Пилот')
        self.assertEqual([(c['generations'], c['max_slides']) for c in found], [(3, 10), (3, 10)])
        listing = await cc.list_text(self.db, '')
        self.assertTrue(listing.startswith('Кодов 2, свободно 2'))

    def test_one_text_everywhere(self):
        from bot.web.api import create_app  # noqa: F401 — the API takes the same text
        from bot.web.chat import INVITE_REQUEST
        self.assertLessEqual(len(cc.ABOUT_SHORT), 120)
        self.assertLessEqual(len(cc.ABOUT + '\n\n' + cc.NO_CODE), 512)
        self.assertTrue(INVITE_REQUEST.startswith(cc.ABOUT))
        self.assertIn('https://t.me/PowerGuide_ru', INVITE_REQUEST)

    async def test_one_invitation_per_code(self):
        found = await cc.create_messages(self.db, '/codes6', '2 Пилот', 'powerguide_ai_bot', 'https://prez.beloff.pro')
        self.assertEqual(len(found), 3)  # the admin's line and two invitations
        for invitation in found[1:]:
            self.assertTrue(invitation.startswith('Ваш личный код:\nPG-'))
            self.assertTrue(invitation.endswith(cc.ABOUT))
            self.assertEqual(invitation.count('https://t.me/powerguide_ai_bot?start=PG-'), 1)
            self.assertIn('5 презентаций до 6 слайдов в каждой.', invitation)
            self.assertIn('на сайте https://prez.beloff.pro', invitation)
        self.assertNotEqual(found[1], found[2])


if __name__ == '__main__':
    unittest.main()
