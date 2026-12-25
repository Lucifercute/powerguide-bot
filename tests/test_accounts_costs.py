"""Code = the key of an account, its limits (5 presentations, hidden $ budget) and the cost records (08.12.2026)."""
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx

from bot import costs
from bot.db import Database
from bot.llm import _Target, _generate_with_fallback
from bot.web import access
from bot.web.api import create_app
from bot.web.settings import WebSettings
from bot.web.storage import row, rows

ROOT = Path(__file__).resolve().parents[1]


class AccountTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.settings = WebSettings(db_path=self.root / 'bot.db', files_dir=self.root / 'sessions',
                                    presets_dir=self.root / 'presets', questions_path=Path('questions.yaml'),
                                    secret='x' * 40, bot_token='123:test', allowed_ids=frozenset({1}),
                                    editable_enabled=True, frontend=self.root / 'absent')
        self.app = create_app(self.settings)
        self.life = self.app.router.lifespan_context(self.app)
        await self.life.__aenter__()
        self.db = Database(self.settings.db_path)
        await self.db.connect(migrate=False)
        access._attempts.clear()

    async def asyncTearDown(self):
        await self.db.close()
        await self.life.__aexit__(None, None, None)
        self.tmp.cleanup()

    def browser(self, address='10.0.0.1'):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app, client=(address, 123)),
                                 base_url='https://pilot.example')

    async def test_the_code_opens_the_same_account_anywhere_and_moves_to_telegram(self):
        code = (await access.create_codes(self.db, 1))[0]
        async with self.browser() as first, self.browser('10.0.0.2') as second:
            r = await first.post('/api/v1/auth/code', json={'code': code.lower()})
            self.assertEqual(r.status_code, 200, r.text)
            account = r.json()['user_id']
            self.assertLess(account, access.WEB_ACCOUNTS)
            self.assertEqual((await second.post('/api/v1/auth/code', json={'code': code})).json()['user_id'], account)
            made = (await first.post('/api/v1/projects', json={})).json()
            self.assertEqual([p['id'] for p in (await second.get('/api/v1/projects')).json()], [made['id']])
            self.assertIsNotNone(await self.db.get_artifact(made['id'], 'notification_disabled'))  # no chat to send to
            # The bot: the first Telegram account takes the code, its presentations come along.
            self.assertEqual(await access.redeem(self.db, 77, 'Анна', code), 'ok')
            self.assertEqual((await row(self.db, 'SELECT user_id FROM sessions WHERE id=?', (made['id'],)))['user_id'], 77)
            me = (await first.get('/api/v1/me')).json()
            self.assertEqual((me['user_id'], me['telegram'], me['generations_left']), (77, True, 5))
            self.assertEqual(len((await first.get('/api/v1/projects')).json()), 1)
            second_made = (await first.post('/api/v1/projects', json={'replace_active': True})).json()
            self.assertEqual((made['number'], second_made['number']), (1, 2))  # numbers go on after the move
            self.assertEqual((await first.delete(f'/api/v1/projects/{second_made["id"]}')).status_code, 204)
            third = (await first.post('/api/v1/projects', json={'replace_active': True})).json()
            self.assertEqual(third['number'], 3)  # a deleted presentation does not free its number
            self.assertEqual(await access.redeem(self.db, 78, 'Борис', code), 'used')
            # Revoked: the site account is closed too.
            await access.revoke(self.db, code=code)
            self.assertEqual((await first.get('/api/v1/me')).status_code, 401)

    async def test_wrong_codes_on_the_site_are_limited_per_address(self):
        code = (await access.create_codes(self.db, 1))[0]
        async with self.browser() as guess:
            for _ in range(access.ATTEMPTS_SITE):
                self.assertEqual((await guess.post('/api/v1/auth/code', json={'code': 'PG-AAAA-BBBB'})).status_code, 401)
            r = await guess.post('/api/v1/auth/code', json={'code': 'PG-AAAA-BBBB'})
            self.assertEqual(r.status_code, 429)
            # An office or a mobile network has one address: a right code passes after other people's mistakes.
            self.assertEqual((await guess.post('/api/v1/auth/code', json={'code': code})).status_code, 200)
        async with self.browser('10.0.0.9') as other:
            self.assertEqual((await other.post('/api/v1/auth/code', json={'code': code})).status_code, 200)

    async def test_admins_have_no_limits_and_codes_carry_their_number(self):
        self.assertIsNone((await access.limits(self.db, self.settings, 1))['limit'])
        code = (await access.create_codes(self.db, 1, generations=2))[0]
        await access.redeem(self.db, 5, 'x', code)
        found = await access.limits(self.db, self.settings, 5)
        self.assertEqual((found['limit'], found['left'], found['budget']), (2, 2, costs.BUDGET_USD))

    async def test_a_code_marked_10_gives_ten_slides_with_or_without_its_mark(self):
        self.assertEqual(await access.slide_limit(self.db, self.settings, 1), 10)  # admins
        six = (await access.create_codes(self.db, 1))[0]
        ten = (await access.create_codes(self.db, 1, generations=3, slides=10))[0]
        self.assertTrue(six.endswith('-6') and ten.endswith('-10'))
        self.assertEqual(await access.redeem(self.db, 5, 'x', six), 'ok')
        self.assertEqual(await access.redeem(self.db, 6, 'y', ten[:-3]), 'ok')  # typed without the mark
        self.assertEqual(await access.slide_limit(self.db, self.settings, 5), 6)
        self.assertEqual(await access.slide_limit(self.db, self.settings, 6), 10)
        self.assertEqual((await access.limits(self.db, self.settings, 6))['limit'], 3)
        async with self.browser() as site:
            r = await site.post('/api/v1/auth/code', json={'code': ten.lower().replace('-', ' ')})
            self.assertEqual(r.status_code, 200, r.text)
            me = (await site.get('/api/v1/me')).json()
            self.assertEqual((me['slide_limit'], me['volume_pro']), (10, '10+ слайдов в Pro-версии'))
            self.assertEqual(me['volume_choices'][-1], '7–10 слайдов')
        with self.assertRaises(ValueError):
            await access.create_codes(self.db, 1, slides=8)

    async def test_an_unlimited_code_has_no_count_and_no_budget_but_keeps_its_costs(self):
        code = (await access.create_codes(self.db, 1, 'Личный', generations=access.UNLIMITED, slides=10))[0]
        async with self.browser() as site:
            self.assertEqual((await site.post('/api/v1/auth/code', json={'code': code})).status_code, 200)
            me = (await site.get('/api/v1/me')).json()
            self.assertEqual((me['generations_limit'], me['generations_left'], me['slide_limit']), (None, None, 10))
            account = me['user_id']
        found = await access.limits(self.db, self.settings, account)
        self.assertIsNotNone(found['code'])  # costs still go to the code
        self.assertIsNone(found['budget'])
        await self.db.conn.execute("INSERT INTO cost_events(at,code_hash,kind,cost) VALUES (0,?,'call',50)", (found['code'],))
        await self.db.commit()
        self.assertTrue(await access.can_start(self.db, self.settings, account))
        listed = await access.list_codes(self.db, 'Личный')
        self.assertEqual((listed[0]['generations'], listed[0]['spent']), (0, 50))

    async def test_the_hidden_budget_stops_new_starts(self):
        code = (await access.create_codes(self.db, 1))[0]
        await access.redeem(self.db, 5, 'x', code)
        self.assertTrue(await access.can_start(self.db, self.settings, 5))
        found = await access.limits(self.db, self.settings, 5)
        await self.db.conn.execute("INSERT INTO cost_events(at,code_hash,kind,cost) VALUES (0,?,'call',10.5)", (found['code'],))
        await self.db.commit()
        self.assertFalse(await access.can_start(self.db, self.settings, 5))


class CostTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.path = Path(self.tmp.name) / 'bot.db'
        self.db = Database(self.path)
        await self.db.connect()

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    def test_prices(self):
        self.assertAlmostEqual(costs.call_cost('vertex/gemini-3.1-pro-preview', {'input': 1_000_000, 'output': 0, 'thinking': 0}), 2.0)
        self.assertAlmostEqual(costs.call_cost('vertex/gemini-3.6-flash', {'input': 0, 'output': 500_000, 'thinking': 500_000}), 7.5)
        self.assertEqual(costs.call_cost('gemini-3.6-flash', {'input': 10}), 0.0)  # the free AI Studio key
        self.assertIsNone(costs.call_cost('vertex/unknown-model', {'input': 10}))
        self.assertAlmostEqual(costs.call_cost('gemini-nano-banana-2.1', {'input': 0}, image=True), 0.07)

    async def test_calls_are_recorded_with_their_stage_and_failures(self):
        from google.genai import errors
        usage = SimpleNamespace(prompt_token_count=1000, candidates_token_count=100, thoughts_token_count=900)
        ok = SimpleNamespace(text='ответ', usage_metadata=usage, candidates=[])
        busy = errors.APIError(429, {'error': {'message': 'Resource exhausted', 'status': 'RESOURCE_EXHAUSTED'}})
        client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=AsyncMock(side_effect=[busy, ok]))))
        target = _Target(client, 'gemini-3.6-flash', 'vertex/gemini-3.6-flash')
        with costs.bind(costs.Context(self.path, 38, 5, 140, 'hash', None)):
            async with costs.stage('plan'):
                text, _ = await _generate_with_fallback([target], 'x', None, lambda r: r.text, retry_delays=(0,))
        self.assertEqual(text, 'ответ')
        calls = await rows(self.db, "SELECT * FROM cost_events WHERE kind='call' ORDER BY id")
        self.assertEqual([(c['ok'], c['stage'], c['session_id'], c['job_id']) for c in calls], [(0, 'plan', 38, 140), (1, 'plan', 38, 140)])
        self.assertAlmostEqual(calls[1]['cost'], (1000 * 1.5 + 1000 * 7.5) / 1e6)
        self.assertEqual(calls[0]['cost'], 0)
        marks = await rows(self.db, "SELECT stage FROM cost_events WHERE kind='mark' ORDER BY id")
        self.assertEqual([m['stage'] for m in marks], ['plan', None])

    async def test_no_records_outside_a_job(self):
        await costs.record(kind='call', model='vertex/gemini-3.6-flash', cost=1.0)
        self.assertEqual((await row(self.db, 'SELECT count(*) AS n FROM cost_events'))['n'], 0)

    async def test_the_budget_is_checked_on_entering_a_stage_and_a_started_one_goes_on(self):
        context = costs.Context(self.path, 1, 5, 1, 'hash', 1.0)
        with costs.bind(context):
            async with costs.stage('layout'):
                await costs.record(kind='call', model='vertex/gemini-3.6-flash', cost=1.5)
                async with costs.stage('layout'):  # the same stage: no check, it goes on
                    await costs.record(kind='call', model='vertex/gemini-3.6-flash', cost=0.1)
            with self.assertRaises(costs.BudgetExceeded):
                async with costs.stage('review'):
                    self.fail('a new paid stage must not start')

    async def test_a_record_failure_does_not_break_the_work(self):
        with costs.bind(costs.Context(Path(self.tmp.name) / 'missing' / 'x.db', 1)):
            await costs.record(kind='call', cost=1.0)  # no exception

    async def test_the_report(self):
        await self.db.conn.execute("INSERT INTO sessions(id,user_id,status,title) VALUES (38,5,'completed','Глэмпинг на реке Песь')")
        await self.db.conn.execute("INSERT INTO presentation_jobs(id,session_id,action,status) VALUES (1,38,'plan','succeeded'),(2,38,'generate','failed'),(3,38,'generate','succeeded')")
        await self.db.commit()
        now = time.time()
        events = [(now, 1, None, 'mark', None, 1, 0, 0), (now + 1, 1, 'search', 'mark', None, 1, 0, 0),
                  (now + 2, 1, 'search', 'call', 'vertex/gemini-3.5-flash', 1, 60, 0.43),
                  (now + 61, 1, 'plan', 'mark', None, 1, 0, 0), (now + 62, 1, 'plan', 'call', 'vertex/gemini-3.5-flash', 1, 50, 0.22),
                  (now + 121, 1, None, 'end', None, 1, 0, 0),
                  (now + 200, 2, 'layout', 'mark', None, 1, 0, 0), (now + 201, 2, 'layout', 'call', 'vertex/gemini-3.6-flash', 1, 30, 0.2),
                  (now + 260, 2, None, 'end', None, 1, 0, 0),
                  (now + 300, 3, 'layout', 'mark', None, 1, 0, 0), (now + 301, 3, 'layout', 'call', 'vertex/gemini-3.6-flash', 0, 30, 0),
                  (now + 360, 3, None, 'end', None, 1, 0, 0)]
        await self.db.conn.executemany(
            'INSERT INTO cost_events(at,session_id,job_id,stage,kind,model,ok,seconds,cost) VALUES (?,38,?,?,?,?,?,?,?)', events)
        await self.db.commit()
        out = subprocess.run([sys.executable, str(ROOT / 'scripts' / 'costs_report.py'), '--session', '38', '--db', str(self.path)],
                             capture_output=True, text=True, encoding='utf-8', check=True).stdout
        self.assertIn('«Глэмпинг на реке Песь»', out)
        self.assertIn('**Итого: $0,85 · 4,0 мин работы системы**', out)
        self.assertIn('| Поиск и сбор фактов | $0,43 | 1,0 |', out)
        self.assertIn('| Вёрстка | $0,20 | 2,0 |', out)
        self.assertIn('Потери на сбоях и повторах: $0,20 · 1,5 мин.', out)  # the failed job and the failed attempt
        self.assertIn('**Всего: $0,85** — 1 презентация.', out)


class PricesInImageTests(unittest.TestCase):
    """11.12.2026: prices.yaml не попадал в образ — на сервере все расходы писались как $0, бюджет кода не работал."""

    def test_image_copies_prices(self):
        copies = [line.split()[1:-1] for line in (ROOT / 'Dockerfile').read_text(encoding='utf-8').splitlines()
                  if line.startswith('COPY ') and '--from' not in line]
        self.assertIn('prices.yaml', [name for names in copies for name in names])

    def test_prices_price_the_models(self):
        self.assertGreater(costs.call_cost('vertex/gemini-3.6-flash', {'input': 1000, 'output': 1000}), 0)
        self.assertGreater(costs.call_cost('vertex/gemini-nano-banana-2.1', {}, image=True), 0)


if __name__ == '__main__':
    unittest.main()
