"""Ownership and cancellation of in-process generation jobs."""
import asyncio
import inspect
import logging
from functools import wraps
from weakref import WeakValueDictionary

log = logging.getLogger(__name__)


def session_locks():
    # Strong references are held by running handlers, including waiters.
    return _SessionLocks()


class _SessionLocks:
    def __init__(self):
        self._locks = WeakValueDictionary()

    def __getitem__(self, session_id):
        lock = self._locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[session_id] = lock
        return lock


class SessionJobs:
    def __init__(self):
        self._tasks = {}

    def __contains__(self, session_id):
        return session_id in self._tasks

    def add(self, session_id):
        self._tasks[session_id] = asyncio.current_task()

    def discard(self, session_id):
        if self._tasks.get(session_id) is asyncio.current_task():
            self._tasks.pop(session_id, None)

    async def cancel(self, session_id):
        task = self._tasks.get(session_id)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def handle_cancellation(self, function):
        signature = inspect.signature(function)

        @wraps(function)
        async def wrapped(*args, **kwargs):
            arguments = signature.bind(*args, **kwargs).arguments
            db, session_id = arguments['db'], arguments['session_id']
            settings = getattr(db, 'queue_settings', None)
            queued_actions = {'run_analysis': 'analyze', 'run_pipeline': 'plan',
                              'run_design': 'background', 'run_background_change': 'background_change',
                              'run_slides': 'generate', 'run_editable': 'generate'}
            from bot import chat_feed
            message = arguments['message']
            action = queued_actions.get(function.__name__)
            if settings and action:
                from bot.web.storage import enqueue, Conflict, QuotaExceeded
                # The wait goes first: the worker may finish before a message sent after the queueing.
                await chat_feed.start_wait(message.bot, message.chat.id, db, session_id, action)
                try:
                    async with db.transaction():
                        await enqueue(db, session_id, action, settings)
                    if not chat_feed.installed():
                        await message.answer('Задание принято. Можно закрыть Telegram — результат придёт в этот чат.')
                except (Conflict, QuotaExceeded) as error:
                    from bot.generation import retry_keyboard
                    await chat_feed.finish_wait(message.bot, message.chat.id)
                    from bot import support
                    await message.answer(str(error), reply_markup=support.keyboard() if isinstance(error, QuotaExceeded)
                                         else retry_keyboard)
                return
            task = asyncio.current_task()
            existing = self._tasks.get(session_id)
            if existing is not None and existing is not task:
                if not await chat_feed.bump(message.bot, message.chat.id, chat_feed.WAIT):
                    await message.answer('Работа уже идёт, подождите немного.')
                return
            owner = existing is None
            if owner:
                self.add(session_id)
            watcher = None
            from bot import costs
            from contextlib import nullcontext
            # The bot without the queue: its own cost records, no budget; a nested stage keeps the outer one.
            chat = getattr(getattr(message, 'chat', None), 'id', None)
            path = getattr(db, 'path', None)
            account = (costs.Context(path, session_id, chat if isinstance(chat, int) else None)
                       if path is not None and costs.current() is None else None)
            try:
                if not await db.is_active(session_id):
                    return
                if action:
                    await chat_feed.start_wait(message.bot, message.chat.id, db, session_id, action)
                    watcher = asyncio.create_task(chat_feed.watch(message.bot, message.chat.id))
                with costs.bind(account) if account else nullcontext():
                    if account:
                        await costs.record(kind='mark', stage_name=None)  # the start of the job
                    return await function(*args, **kwargs)
            except asyncio.CancelledError:
                if await db.is_active(session_id):
                    raise  # preserve process shutdown cancellation
                log.info('Cancelled generation for session %d', session_id)
            except Exception:
                log.exception('Generation failed for session %d', session_id)
                from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
                await message.answer(
                    'Не удалось завершить шаг. Прогресс сохранён — попробуйте ещё раз.',
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(text='Повторить', callback_data='retry_step')
                    ]]),
                )
            finally:
                if account is not None:
                    costs.record_end(account)
                if watcher is not None:
                    watcher.cancel()
                    await asyncio.gather(watcher, return_exceptions=True)
                    await chat_feed.finish_wait(message.bot, message.chat.id)
                if owner:
                    self.discard(session_id)
        return wrapped
