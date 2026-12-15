"""«Поддержать проект» (15.12.2026): PayPal by link, Telegram Stars by invoice, /paysupport."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from bot import support
from bot.db import Database
from bot.generation import result_keyboard
from bot.web.api import create_app
from bot.web.chat import quota_markup
from bot.web.settings import WebSettings
from bot.web.storage import Conflict, QuotaExceeded


def buttons(markup):
    return [b for row in markup.inline_keyboard for b in row]


class SupportTests(unittest.IsolatedAsyncioTestCase):
    def test_choices_offer_stars_and_paypal(self):
        found = buttons(support.choices())
        self.assertEqual([b.callback_data for b in found if b.callback_data],
                         [f'support_stars:{n}' for n in support.STARS])
        self.assertEqual([b.url for b in found if b.url], ['https://paypal.me/KBeloff'])

    def test_stars_only_offered_amounts(self):
        self.assertEqual(support.stars_of('support_stars:10'), 10)
        for data in ('support_stars:7', 'support_stars:x', 'support', None, 'new_presentation'):
            self.assertIsNone(support.stars_of(data), data)

    def test_invoice_in_stars(self):
        found = support.invoice(25)
        self.assertEqual(found['currency'], 'XTR')
        self.assertEqual(found['payload'], 'support:25')
        self.assertEqual([p.amount for p in found['prices']], [25])
        self.assertNotIn('provider_token', found)

    def test_support_events_pass_the_pilot(self):
        self.assertTrue(support.is_support_event(text='/paysupport'))
        self.assertTrue(support.is_support_event(text='/paysupport@powerguide_ai_bot'))
        self.assertTrue(support.is_support_event(data='support'))
        self.assertTrue(support.is_support_event(data='support_stars:50'))
        self.assertTrue(support.is_support_event(paid=True))
        for text, data in (('/start', None), ('Поддержать', None), (None, 'new_presentation'), (None, None)):
            self.assertFalse(support.is_support_event(text=text, data=data), (text, data))

    def test_button_under_result_and_out_of_generations(self):
        self.assertIn('support', [b.callback_data for b in buttons(result_keyboard())])
        self.assertIn('new_presentation', [b.callback_data for b in buttons(result_keyboard())])
        self.assertEqual([b.callback_data for b in buttons(quota_markup(QuotaExceeded('нет')))], ['support'])
        self.assertIsNone(quota_markup(Conflict('занято')))

    async def test_pre_checkout(self):
        for currency, payload, ok in (('XTR', 'support:50', True), ('XTR', 'other', False), ('USD', 'support:50', False)):
            query = SimpleNamespace(currency=currency, invoice_payload=payload, answer=AsyncMock())
            await support.pre_checkout(query)
            self.assertEqual(query.answer.call_args.kwargs['ok'], ok)

    async def test_payment_recorded_once_and_thanked(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            db = Database(Path(folder) / 'bot.db')
            await db.connect()
            try:
                payment = SimpleNamespace(total_amount=100, telegram_payment_charge_id='ch-1')
                message = SimpleNamespace(successful_payment=payment, from_user=SimpleNamespace(id=42), answer=AsyncMock())
                await support.paid(message, db)
                await support.paid(message, db)  # Telegram may repeat an update
                async with db.conn.execute('SELECT charge_id, user_id, stars FROM support_payments') as cur:
                    self.assertEqual([tuple(r) for r in await cur.fetchall()], [('ch-1', 42, 100)])
                message.answer.assert_awaited_with(support.THANKS)
            finally:
                await db.close()

    async def test_paysupport_gives_the_email(self):
        message = SimpleNamespace(answer=AsyncMock())
        await support.paysupport(message)
        self.assertIn('k@beloff.pro', message.answer.call_args.args[0])


class SupportApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self.tmp.name)
        self.settings = WebSettings(db_path=root / 'bot.db', files_dir=root / 'sessions', presets_dir=root / 'presets',
                                    questions_path=Path('questions.yaml'), secret='x' * 40, bot_token='123:test',
                                    allowed_ids=frozenset({42}), dev_auth=True, frontend=root / 'absent')
        self.app = create_app(self.settings)
        self.life = self.app.router.lifespan_context(self.app)
        await self.life.__aenter__()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app, client=('127.0.0.1', 123)),
                                        base_url='http://127.0.0.1')
        self.assertEqual((await self.client.post('/api/v1/auth/dev')).status_code, 200)

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.life.__aexit__(None, None, None)
        self.tmp.cleanup()

    async def test_config_has_support(self):
        found = (await self.client.get('/api/v1/config')).json()['support']
        self.assertEqual(found, {'paypal': 'https://paypal.me/KBeloff', 'stars': [1, 5, 10, 25]})

    async def test_invoice_link(self):
        with patch('aiogram.Bot.create_invoice_link', new=AsyncMock(return_value='https://t.me/$abc')) as create:
            response = await self.client.post('/api/v1/support/invoice', json={'stars': 10})
        self.assertEqual(response.json(), {'url': 'https://t.me/$abc'})
        self.assertEqual(create.call_args.kwargs['payload'], 'support:10')
        self.assertEqual((await self.client.post('/api/v1/support/invoice', json={'stars': 7})).status_code, 422)
