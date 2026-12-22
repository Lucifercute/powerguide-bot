"""Telegram's refusals do not turn into silence (22.12.2026). A fake Telegram: nothing is sent."""
import asyncio
import datetime
import logging
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter
from aiogram.methods import AnswerCallbackQuery, EditMessageReplyMarkup, SendMessage
from aiogram.types import CallbackQuery, Chat, InaccessibleMessage, Message, Update, User

from bot import telegram_safe
from bot.db import Database
from bot.telegram_safe import CallbackMessageMiddleware, FAILED, RetryAfterMiddleware, on_error
from bot.web import worker as worker_module
from bot.web.api import create_app
from bot.web.chat import PilotMiddleware
from bot.web.settings import WebSettings
from bot.web.storage import latest_job
from bot.web.worker import Worker
from tests.test_miniapp import signed_data

USER, CHAT = User(id=5, is_bot=False, first_name='x'), Chat(id=5, type='private')
LATE = 'Bad Request: query is too old and response timeout expired or query ID is invalid'


class FakeTelegram(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls, self.fail = [], lambda method: None

    async def close(self):
        pass

    async def stream_content(self, *args, **kwargs):
        yield b''

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        error = self.fail(method)
        if error:
            raise error
        if isinstance(method, SendMessage):
            return Message(message_id=100 + len(self.calls), date=datetime.datetime.now(), chat=CHAT).as_(bot)
        return True

    def texts(self):
        return [m.text for m in self.calls if isinstance(m, SendMessage)]


class SafeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        logging.disable(logging.CRITICAL)
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self.tmp.name)
        self.db = Database(root / 'bot.db')
        await self.db.connect()
        self.settings = SimpleNamespace(db_path=root / 'bot.db', allowed_ids={5}, miniapp_url='', concurrency=2, files_dir=root)
        self.telegram = FakeTelegram()
        self.bot = Bot('1:abc', session=self.telegram, default=DefaultBotProperties(parse_mode='HTML'))
        self.telegram.middleware(RetryAfterMiddleware())
        allowed = patch('bot.web.chat.is_allowed', AsyncMock(return_value=True))
        allowed.start()
        self.addCleanup(allowed.stop)

    async def asyncTearDown(self):
        logging.disable(logging.NOTSET)
        await self.db.close()
        self.tmp.cleanup()

    def dispatcher(self, router=None):
        dp = Dispatcher(db=self.db, bank=SimpleNamespace(load=lambda: SimpleNamespace(questions=[])), pipeline=None,
                        files_dir=self.settings.files_dir, soffice=None, presets=None)
        dp.errors.register(on_error)
        dp.callback_query.outer_middleware(CallbackMessageMiddleware())
        dp.callback_query.outer_middleware(PilotMiddleware(self.settings))
        if router is None:
            from bot.handlers import router
            if router.parent_router is not None:  # one router, a new dispatcher in each test
                router._parent_router = None
        dp.include_router(router)
        return dp

    async def press(self, data, message=None, router=None):
        message = message or Message(message_id=1, date=datetime.datetime.now(), chat=CHAT)
        await self.dispatcher(router).feed_update(self.bot, Update(update_id=1, callback_query=CallbackQuery(
            id='1', from_user=USER, chat_instance='1', data=data, message=message)))

    async def test_a_late_press_is_handled(self):
        self.telegram.fail = lambda m: TelegramBadRequest(method=m, message=LATE) if isinstance(m, AnswerCallbackQuery) else None
        await self.press('new_presentation')
        self.assertIsNotNone(await self.db.get_active_session(5))
        self.assertEqual(len(self.telegram.texts()), 1)
        self.assertNotIn(FAILED, self.telegram.texts())

    async def test_a_button_under_an_inaccessible_message_works(self):
        sid = await self.db.start_session(5)
        await self.db.save_artifact(sid, 'description', 'd')
        await self.db.set_waiting_for(sid, 'source_files')
        self.telegram.fail = lambda m: TelegramBadRequest(method=m, message="Bad Request: message can't be edited") \
            if isinstance(m, EditMessageReplyMarkup) else None
        with patch('bot.handlers.run_analysis', AsyncMock()) as analysis, \
                patch('bot.handlers.offer_pictures', AsyncMock(return_value=False)):
            await self.press('sources_done', InaccessibleMessage(chat=CHAT, message_id=1, date=0))
        analysis.assert_awaited_once()
        self.assertNotIn(FAILED, self.telegram.texts())

    async def test_an_unexpected_error_is_told(self):
        from aiogram import Router
        router = Router()

        @router.callback_query()
        async def broken(callback):
            raise RuntimeError('boom')
        await self.press('x', router=router)
        self.assertEqual(self.telegram.texts(), [FAILED])

    async def test_flood_limit_waits_and_sends_once_more(self):
        errors = [TelegramRetryAfter(method=SendMessage(chat_id=5, text='a'), message='flood', retry_after=7)]
        self.telegram.fail = lambda m: errors.pop() if errors else None
        with patch.object(telegram_safe.asyncio, 'sleep', AsyncMock()) as sleep:
            await self.bot.send_message(5, 'a')
            sleep.assert_awaited_once_with(7)
        self.assertEqual(len(self.telegram.calls), 2)
        self.telegram.fail = lambda m: TelegramRetryAfter(method=m, message='flood', retry_after=3600)
        with self.assertRaises(TelegramRetryAfter):  # an hour: an error at once
            await self.bot.send_message(5, 'a')

    async def finished(self, origin='chat', status='running'):
        sid = await self.db.start_session(5)
        await self.db.conn.execute("UPDATE sessions SET status='completed',origin=? WHERE id=?", (origin, sid))
        await self.db.conn.execute("INSERT INTO presentation_jobs(session_id,action,status) VALUES(?,'deliver',?)", (sid, status))
        await self.db.commit()
        return sid

    async def test_delivery_is_tried_again_then_told_with_a_button(self):
        for origin in ('chat', 'miniapp'):
            sid = await self.finished(origin)
            network = lambda m: TelegramNetworkError(method=m, message='down') if 'готова!' in getattr(m, 'text', '') else None
            self.telegram.calls.clear()
            self.telegram.fail = network
            with patch.object(worker_module, 'DELIVERY_PAUSES', (0, 0)):
                await Worker(self.settings, None, None, self.bot).run_job(await latest_job(self.db, sid))
            self.assertEqual((await latest_job(self.db, sid))['status'], 'failed')
            texts = self.telegram.texts()
            self.assertEqual(sum('готова!' in t for t in texts), 3)
            self.assertIn('отправить её сюда не получилось', texts[-1])
            data = self.telegram.calls[-1].reply_markup.inline_keyboard[0][0].callback_data
            self.assertEqual(data, f'redeliver:{sid}')
            self.telegram.fail = lambda m: None
            await self.press(data)
            job = await latest_job(self.db, sid)
            self.assertEqual((job['action'], job['status']), ('deliver', 'queued'))

    async def test_a_temporary_failure_is_not_noticed(self):
        sid = await self.finished()
        errors = [1]
        self.telegram.fail = lambda m: TelegramNetworkError(method=m, message='down') if errors and errors.pop() else None
        with patch.object(worker_module, 'DELIVERY_PAUSES', (0, 0)):
            await Worker(self.settings, None, None, self.bot).run_job(await latest_job(self.db, sid))
        self.assertEqual((await latest_job(self.db, sid))['status'], 'succeeded')

    async def test_nothing_is_sent_to_those_who_blocked_the_bot(self):
        sid = await self.finished()
        self.telegram.fail = lambda m: TelegramForbiddenError(method=m, message='bot was blocked by the user')
        await Worker(self.settings, None, None, self.bot).run_job(await latest_job(self.db, sid))
        self.assertEqual(len(self.telegram.calls), 1)

    async def test_someone_elses_presentation_is_not_sent(self):
        sid = await self.finished(status='failed')
        await self.db.conn.execute('UPDATE sessions SET user_id=6 WHERE id=?', (sid,))
        await self.db.commit()
        await self.press(f'redeliver:{sid}')
        self.assertEqual((await latest_job(self.db, sid))['status'], 'failed')

    async def test_a_restart_during_delivery_puts_it_back_in_the_queue(self):
        sid = await self.finished()
        worker = Worker(self.settings, None, None, self.bot)

        async def hanging(db, sid):
            await asyncio.sleep(30)
        worker.deliver = hanging
        task = asyncio.create_task(worker.run_job(await latest_job(self.db, sid)))
        await asyncio.sleep(.2)
        worker.stopping.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.assertEqual((await latest_job(self.db, sid))['status'], 'queued')

    async def test_stats_go_as_plain_text(self):
        from bot.handlers import cmd_codes
        message = SimpleNamespace(from_user=USER, text='/stats', answer=AsyncMock())
        with patch('bot.web.code_commands.code_admin_ids', return_value={5}), \
                patch('bot.web.stats.stats_text', AsyncMock(return_value='Unexpected token <!doctype')):
            await cmd_codes(message, self.db)
        self.assertEqual(message.answer.call_args.args[0], 'Unexpected token <!doctype')
        self.assertIsNone(message.answer.call_args.kwargs['parse_mode'])


class FramedCookieTests(unittest.IsolatedAsyncioTestCase):
    async def test_mini_app_cookie_works_in_telegrams_web_version_the_site_one_is_unchanged(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            root = Path(folder)
            app = create_app(WebSettings(db_path=root / 'bot.db', files_dir=root / 's', presets_dir=root / 'p',
                                         questions_path=Path('questions.yaml'), secret='x' * 40, bot_token='123:test',
                                         allowed_ids=frozenset({42}), frontend=root / 'absent'))
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app, client=('10.0.0.1', 1)), base_url='https://prez.example') as client:
                body = {'init_data': signed_data('123:test')}
                answer = await client.post('/api/v1/auth/telegram', json=body, headers={'Origin': 'https://prez.example'})
                self.assertEqual(answer.status_code, 200)
                cookie = answer.headers['set-cookie'].lower()
                for part in ('samesite=none', 'secure', 'httponly', 'partitioned'):
                    self.assertIn(part, cookie)
                self.assertEqual((await client.get('/api/v1/me')).status_code, 200)
                self.assertIn('frame-ancestors', answer.headers['content-security-policy'])
                for origin in ('https://evil.example', 'null'):  # with SameSite=None the browser no longer refuses it itself
                    answer = await client.post('/api/v1/projects', json={}, headers={'Origin': origin})
                    self.assertEqual(answer.status_code, 403)
                from bot.web import access
                db = Database(root / 'bot.db')
                await db.connect(migrate=False)
                try:
                    code = (await access.create_codes(db, 1, '', 5, 6))[0]
                finally:
                    await db.close()
                client.cookies.clear()
                cookie = (await client.post('/api/v1/auth/code', json={'code': code})).headers['set-cookie'].lower()
                self.assertIn('samesite=lax', cookie)
                self.assertNotIn('partitioned', cookie)


if __name__ == '__main__':
    unittest.main()
