"""A tidy chat (bot.chat_feed): what stays, what goes, buttons, reminders, the wait (01.12.2026).

A fake Telegram session keeps the chat in memory, so the real aiogram request middleware runs."""
import asyncio
import json
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import (
    CopyMessage, CopyMessages, DeleteMessage, DeleteMessages, EditMessageReplyMarkup, EditMessageText, SendMediaGroup,
    SendMessage, SendPhoto,
)
from aiogram.types import Chat, InlineKeyboardButton, InlineKeyboardMarkup, Message, MessageId

from bot import chat_feed
from bot.db import Database

CHAT = 42


class FakeSession(BaseSession):
    """The chat as {message id: [text, has buttons]}; ids grow like Telegram's."""

    def __init__(self):
        super().__init__()
        self.chat, self.next_id, self.calls = {}, 1, []

    def _message(self, text):
        n = self.next_id
        self.next_id += 1
        return n, Message(message_id=n, date=datetime.now(timezone.utc), chat=Chat(id=CHAT, type='private'), text=text)

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(type(method).__name__)
        buttons = isinstance(getattr(method, 'reply_markup', None), InlineKeyboardMarkup)
        if isinstance(method, (SendMessage, SendPhoto)):
            n, m = self._message(getattr(method, 'text', None) or 'photo')
            self.chat[n] = [m.text, buttons]
            return m
        if isinstance(method, SendMediaGroup):
            out = []
            for _ in method.media:
                n, m = self._message('album')
                self.chat[n] = ['album', False]
                out.append(m)
            return out
        if isinstance(method, CopyMessage):
            n, _ = self._message('')
            self.chat[n] = [self.chat[method.message_id][0], buttons]
            return MessageId(message_id=n)
        if isinstance(method, CopyMessages):
            out = []
            for old in method.message_ids:
                n, _ = self._message('')
                self.chat[n] = [self.chat[old][0], False]
                out.append(MessageId(message_id=n))
            return out
        if isinstance(method, EditMessageReplyMarkup):
            self.chat[method.message_id][1] = buttons
            return True
        if isinstance(method, EditMessageText):
            self.chat[method.message_id] = [method.text, buttons]
            return True
        if isinstance(method, DeleteMessage):
            self.chat.pop(method.message_id, None)
            return True
        if isinstance(method, DeleteMessages):
            for n in method.message_ids:
                self.chat.pop(n, None)
            return True
        raise AssertionError(f'unexpected {type(method).__name__}')

    async def close(self):
        pass

    async def stream_content(self, *args, **kwargs):
        raise NotImplementedError


def buttons(text='Кнопка'):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=text, callback_data='x')]])


class FeedTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(Path(self.folder.name) / 'bot.db')
        await self.db.connect()
        self.session = FakeSession()
        self.bot = Bot('42:TEST', session=self.session)
        chat_feed.install(self.bot, self.db.path)
        self.target = SimpleNamespace(bot=self.bot, chat=SimpleNamespace(id=CHAT), answer=self.answer)

    async def asyncTearDown(self):
        chat_feed._path = None
        await self.db.close()
        self.folder.cleanup()

    async def answer(self, text, reply_markup=None):
        return await self.bot.send_message(CHAT, text, reply_markup=reply_markup)

    def texts(self):
        return [text for _, (text, _) in sorted(self.session.chat.items())]

    def with_buttons(self):
        return [text for _, (text, has) in sorted(self.session.chat.items()) if has]

    async def test_sweep_keeps_results_and_drops_the_rest(self):
        await self.answer('Вопрос 1', buttons())
        with chat_feed.group('brief'):
            await self.answer('Бриф', buttons('Всё верно'))
        await chat_feed.keep(self.target, 'brief')
        await chat_feed.sweep(self.target)
        self.assertEqual(self.texts(), ['Бриф'])
        self.assertEqual(self.with_buttons(), [])  # a kept result has no buttons left

    async def test_only_the_latest_message_has_buttons_except_one_group_and_the_plan(self):
        await self.answer('Вопрос 1', buttons())
        await self.answer('Вопрос 2', buttons())
        self.assertEqual(self.with_buttons(), ['Вопрос 2'])
        with chat_feed.group('plan'):
            await self.answer('Слайд 1', buttons())
            await self.answer('Слайд 2', buttons())
        with chat_feed.group('styles'):
            await self.answer('Стиль 1', buttons())
            await self.answer('Стиль 2', buttons())
        self.assertEqual(self.with_buttons(), ['Слайд 1', 'Слайд 2', 'Стиль 1', 'Стиль 2'])

    async def test_a_new_version_of_a_group_replaces_the_old_one(self):
        async with chat_feed.fresh(self.target, 'plan'):
            await self.answer('План v1')
        await self.answer('Слайд удалён')
        async with chat_feed.fresh(self.target, 'plan'):
            await self.answer('План v2')
        self.assertEqual(self.texts(), ['Слайд удалён', 'План v2'])

    async def test_a_reminder_moves_the_choice_down(self):
        with chat_feed.group('background'):
            await self.bot.send_media_group(CHAT, media=[{'type': 'photo', 'media': 'a'}, {'type': 'photo', 'media': 'b'}])
            await self.answer('Какой фон берём?', buttons())
        await self.answer('текст не по делу')
        await chat_feed.remind(self.target, 'background', 'Выберите фон выше:', buttons())
        self.assertEqual(self.texts(), ['текст не по делу', 'album', 'album', 'Какой фон берём?'])
        self.assertEqual(self.with_buttons(), ['Какой фон берём?'])
        self.assertIn('CopyMessages', self.session.calls)  # the album stays an album
        self.assertEqual(len(await chat_feed.batch_ids(self.target, 'background')), 3)

    async def test_nothing_to_move_sends_the_reminder(self):
        await chat_feed.remind(self.target, 'plan_prompt', 'Нажмите «Принять план»', buttons())
        self.assertEqual(self.texts(), ['Нажмите «Принять план»'])

    async def test_short_answers_go_with_the_sweep(self):
        user = SimpleNamespace(chat=SimpleNamespace(id=CHAT), message_id=500)
        self.session.chat[500] = ['5–6', False]
        await chat_feed.note_user(user)
        await chat_feed.sweep(self.target)
        self.assertNotIn(500, self.session.chat)

    async def test_wait_shows_the_interval_changes_in_place_and_goes(self):
        await chat_feed.start_wait(self.bot, CHAT, self.db, 1, 'plan')
        self.assertEqual(self.texts()[0], '⏳')
        self.assertIn('Составляю план. Это займёт 2–5 мин.', self.texts()[1])
        await chat_feed.wait_progress(self.bot, CHAT, 'Готовлю: структуру…')
        self.assertIn('Готовлю: структуру. Это займёт 2–5 мин.', self.texts()[1])
        await chat_feed.finish_wait(self.bot, CHAT)
        self.assertEqual(self.texts(), [])

    async def test_without_questions_only_when_it_will_be_ready(self):
        sid = await self.db.start_session(CHAT)
        await self.db.save_artifact(sid, 'autopilot', '', 'user')
        await chat_feed.start_wait(self.bot, CHAT, self.db, sid, 'plan')
        line = 'Презентация будет готова примерно через 6–16 мин.\nМожно закрыть Telegram — пришлю её сюда.'
        self.assertEqual(self.texts(), ['⏳', line])
        await chat_feed.wait_progress(self.bot, CHAT, 'Готовлю: структуру…')  # no steps' names
        await chat_feed.start_wait(self.bot, CHAT, self.db, sid, 'generate')  # the same wait goes on
        self.assertEqual(self.texts(), ['⏳', line])

    async def test_past_the_estimate_one_more_message_then_it_changes(self):
        await chat_feed.start_wait(self.bot, CHAT, self.db, 1, 'analyze')
        rows = await chat_feed._wait_rows(CHAT)
        message_id, note = rows['line']
        note['started'] = time.time() - 2 * 60 - 1  # «до 2 мин» is over
        await chat_feed._exec('UPDATE chat_messages SET note=? WHERE chat_id=? AND message_id=?',
                              (json.dumps({'part': 'line', **note}), CHAT, message_id))
        watcher = asyncio.create_task(chat_feed.watch(self.bot, CHAT, tick=0.01))
        await asyncio.sleep(0.2)
        self.assertEqual(self.texts()[-1], 'Занимает больше обычного — ещё примерно 1 мин.')
        note['started'] -= 60
        await chat_feed._exec('UPDATE chat_messages SET note=? WHERE chat_id=? AND message_id=?',
                              (json.dumps({'part': 'line', **note}), CHAT, message_id))
        await asyncio.sleep(0.2)
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
        self.assertEqual(len(self.texts()), 3)  # no fourth message: the delay one was changed
        self.assertTrue(self.texts()[-1].startswith('Всё ещё работаю'))
        await chat_feed.finish_wait(self.bot, CHAT)
        self.assertEqual(self.texts(), [])

    async def test_a_waiting_user_gets_the_wait_moved_down(self):
        await chat_feed.start_wait(self.bot, CHAT, self.db, 1, 'background')
        await self.answer('Работа уже идёт?')
        self.assertTrue(await chat_feed.bump(self.bot, CHAT, chat_feed.WAIT))
        self.assertEqual(self.texts()[1], '⏳')
        await chat_feed.wait_progress(self.bot, CHAT, 'Подбираю цвета')  # the copied line is still the line
        self.assertTrue(self.texts()[2].startswith('Подбираю цвета. Это займёт 1–3 мин.'))


class EstimateTests(unittest.IsolatedAsyncioTestCase):
    async def test_estimates(self):
        db = SimpleNamespace(get_artifact=self.artifact)
        self.plan = '\n'.join(f'СЛАЙД {n}\nЗаголовок: т' for n in range(1, 7))
        self.assertEqual(await chat_feed.estimate(db, 1, 'generate'), (4, 11))
        self.plan = 'СЛАЙД 1\nЗаголовок: т'
        self.assertEqual(await chat_feed.estimate(db, 1, 'generate'), (3, 7))
        self.assertEqual(await chat_feed.estimate(db, 1, 'background'), (1, 3))
        self.assertEqual(chat_feed.interval(0, 2), 'до 2 мин')

    async def test_brand_book_takes_longer(self):
        with tempfile.TemporaryDirectory() as folder:
            pdf = Path(folder) / 'book.pdf'
            pdf.with_suffix('.pages.json').write_text(json.dumps({'brandbook': True}), encoding='utf-8')
            self.ref = str(pdf)
            db = SimpleNamespace(get_artifact=self.artifact)
            self.assertEqual(await chat_feed.estimate(db, 1, 'background'), (3, 7))

    async def artifact(self, sid, kind):
        from bot.pipeline import PLAN, STYLE_REF
        return {PLAN.kind: getattr(self, 'plan', ''), STYLE_REF: getattr(self, 'ref', '')}.get(kind)

    def test_mini_app_line(self):
        now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
        self.assertEqual(chat_feed.job_estimate('plan', now, (2, 5)), {'estimate': 'Это займёт 2–5 мин'})
        old = datetime.fromtimestamp(time.time() - 6 * 60, timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
        self.assertEqual(chat_feed.job_estimate('plan', old, (2, 5))['overdue'],
                         'Занимает больше обычного — ещё примерно 2 мин')
        self.assertEqual(chat_feed.job_estimate('deliver', now, (2, 5)), {})


if __name__ == '__main__':
    unittest.main()
