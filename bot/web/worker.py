"""One local worker, durable queue; the short steps and the slides have separate places (bot.chat_feed.LANES).

Run with: uv run python -m bot.web.worker
The OS lock prevents two workers from recovering each other's live tasks.
"""
import asyncio
from bot.filelock import lock as file_lock
import logging
import time
from pathlib import Path

from bot import costs
from bot.db import Database
from bot.web.engine import PresentationEngine
from bot.web.storage import row, rows, project, enqueue, update_project

log = logging.getLogger(__name__)
ERROR_PAUSE = 5  # seconds after a failure of the loop itself: the database is busy, the disk is full
DELIVERY_PAUSES = (5, 20, 60)  # seconds before each new try: Telegram is out of reach or refuses for a while


class Worker:
    def __init__(self, settings, pipeline, bank, bot=None):
        self.settings, self.pipeline, self.bank, self.bot = settings, pipeline, bank, bot
        self.tasks = {}
        self.task_sessions = {}
        self.task_lanes = {}
        self.next_tidy = 0.0
        self.stopping = asyncio.Event()

    async def deliver(self, db, sid):
        from aiogram.types import Message, Chat
        from datetime import datetime, timezone
        p = await project(db, sid)
        if (not p or not self.bot or p['user_id'] <= 0  # a site account: no Telegram chat
                or await db.get_artifact(sid, 'notification_disabled') is not None):
            return
        message = Message(message_id=1, date=datetime.now(timezone.utc), chat=Chat(id=p['user_id'], type='private')).as_(self.bot)
        a = await db.get_artifacts(sid)
        if p['status'] == 'completed':
            from bot import chat_feed
            await chat_feed.sweep(message)  # only the steps' results stay above the files
            with chat_feed.group('result', role=chat_feed.KEEP):
                await self._send_results(db, sid, message, a)
        elif p['origin'] == 'chat':
            from bot import handlers as h
            if p['stage'] == 'survey':
                await h.ask_next_question(message, db, self.bank, sid)
            elif p['stage'] == 'plan':
                await h.show_plan(message, db, sid)
            elif p['stage'] == 'background':
                from bot.pipeline import BACKGROUND_ALT, BACKGROUND_ATTEMPT
                if BACKGROUND_ALT in a:
                    await h.show_background_choice(message, *h.background_pair(a), a[BACKGROUND_ATTEMPT])
                else:
                    await h.show_background_offer(message, a)

    async def deliver_again(self, db, sid):
        """deliver with new tries on temporary failures: what was sent is marked and does not go twice."""
        from aiogram.exceptions import TelegramNetworkError, TelegramRetryAfter, TelegramServerError
        for pause in (*DELIVERY_PAUSES, None):
            try:
                return await self.deliver(db, sid)
            except (TelegramNetworkError, TelegramRetryAfter, TelegramServerError) as error:
                if pause is None:
                    raise
                log.warning('Delivery of session %s: %s; again in %s s', sid, error, pause)
                await asyncio.sleep(pause)

    async def not_delivered(self, db, sid, p, error):
        """The files are ready but did not reach the chat: say so, with a button to send again."""
        from aiogram.exceptions import TelegramForbiddenError
        if (not self.bot or p['user_id'] <= 0 or isinstance(error, TelegramForbiddenError)  # the bot is blocked
                or await db.get_artifact(sid, 'notification_disabled') is not None):
            return
        from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
        from bot.web.chat import REDELIVER
        try:
            await self.bot.send_message(p['user_id'], 'Презентация готова, но отправить её сюда не получилось.',
                                        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                                            InlineKeyboardButton(text='Отправить ещё раз', callback_data=f'{REDELIVER}{sid}')]]))
        except Exception:
            log.warning('Could not tell about the failed delivery of session %s', sid)

    async def autopilot_next(self, db, sid) -> bool:
        """«Без вопросов»: the plan is done and the style chosen, the slides are not queued yet."""
        from bot import presentation
        p = await project(db, sid)
        return bool(p and p['status'] == 'in_progress' and p['stage'] == 'generating'
                    and await presentation.is_autopilot(db, sid)
                    and not await row(db, "SELECT id FROM presentation_jobs WHERE session_id=? AND action='generate'", (sid,)))

    async def _send_results(self, db, sid, message, a):
        from aiogram.types import FSInputFile
        from bot.generation import send_album
        from bot.pipeline import slide_kind
        from bot.results import editable_slide_kind
        from bot.web.storage import result_files
        # Pictures of the slides to look through on the phone, then the PDF and the PPTX.
        kind_of = editable_slide_kind if a.get('generation_mode') == 'editable' else slide_kind
        pictures = [Path(a[kind_of(n)]) for n in range(1, 11) if a.get(kind_of(n))]
        if pictures and 'delivered_slides' not in a and all(p.is_file() for p in pictures):
            await send_album(message, pictures)
            await db.save_artifact(sid, 'delivered_slides', '1')
        for kind, output in (await result_files(db, sid)).items():
            marker = 'delivered_' + kind
            if marker in a:
                continue
            path = Path(output['path'])
            if path.stat().st_size > 49_000_000:
                await message.answer('Презентация готова. Файл больше лимита Telegram — скачайте его в приложении.')
                continue
            name = path.name if kind == 'editable_speech' else 'Презентация' + path.suffix  # «Текст доклада.docx» / «Speech.docx»
            await message.answer_document(FSInputFile(path, filename=name))
            await db.save_artifact(sid, marker, '1')
        from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
        buttons = [[InlineKeyboardButton(text='Новая презентация', callback_data='new_presentation')]]
        if self.settings.miniapp_url:
            buttons.append([InlineKeyboardButton(text='Открыть приложение', web_app=WebAppInfo(url=self.settings.miniapp_url))])
        from bot import support
        buttons.append([support.button()])
        await message.answer('Презентация готова!' + ('\n\n'+a['text_report'] if a.get('text_report') else ''),
                             reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))

    async def run_job(self, job):
        db = Database(self.settings.db_path)
        await db.connect(migrate=False)
        try:  # a job stopped at any moment closes its database: an open one keeps the process from ending
            await self._run_job(db, job)
        finally:
            await db.close()

    async def _run_job(self, db, job):
        sid, jid = job['session_id'], job['id']

        from bot import chat_feed
        start = await project(db, sid)
        from bot import i18n  # the presentation's language: its prompts, the job's messages (this task only)
        i18n.LANG.set(i18n.normal((start or {}).get('lang')) or i18n.RU)
        # The presentation's own language: that of the request; the messages stay in the interface's.
        description = await db.get_artifact(sid, 'description')
        chosen = await db.get_artifact(sid, i18n.DECK_CHOICE)  # «Язык презентации» in the brief
        i18n.DECK.set(i18n.presentation_language(description, chosen, i18n.current()))
        i18n.DECK_SAMPLE.set(description)  # a Latin-script language other than English: the model sees the text
        chat = start['user_id'] if start and start['origin'] == 'chat' and self.bot and job['action'] != 'deliver' else None
        quiet = await chat_feed.autopilot(db, sid)  # «без вопросов»: no steps' names, the wait goes on
        going_on = False

        async def progress(text):
            p = await project(db, sid)
            if not p or p['status'] != 'in_progress':
                raise asyncio.CancelledError()
            if quiet:
                text = 'Готовим презентацию…'
            await db.conn.execute("UPDATE presentation_jobs SET progress=?,updated_at=datetime('now') WHERE id=? AND status='running'", (text, jid))
            await db.commit()
            if chat is not None:
                await chat_feed.wait_progress(self.bot, chat, text)

        # The chat's wait (sent when the job was queued): the delay note past the estimate, gone at the end.
        if chat is not None:
            if job.get('resumed'):  # cut off by a restart: the wait went with it
                await chat_feed.start_wait(self.bot, chat, db, sid, job['action'])
            await chat_feed.job_started(self.bot, chat)  # out of the queue: the usual line, the delay from now
        watcher = asyncio.create_task(chat_feed.watch(self.bot, chat)) if chat is not None else None
        account = None
        try:
            if job['action'] == 'deliver':
                await self.deliver_again(db, sid)
            else:
                from bot.presets import PresetStore
                from bot.web.access import limits
                found = await limits(db, self.settings, start['user_id']) if start else {'code': None, 'budget': None}
                account = costs.Context(self.settings.db_path, sid, start['user_id'] if start else None, jid,
                                        found['code'], found['budget'])
                with costs.bind(account):
                    await costs.record(kind='mark', stage_name=None)  # the start of the job
                    await PresentationEngine(db, self.pipeline, self.bank, self.settings.files_dir,
                                             PresetStore(self.settings.presets_dir)).run(sid, job['action'], progress)
            async with db.transaction():
                await db.conn.execute("UPDATE presentation_jobs SET status='succeeded',progress='Готово',updated_at=datetime('now') WHERE id=? AND status='running'", (jid,))
                p = await project(db, sid)
                if await self.autopilot_next(db, sid):  # «без вопросов»: the slides go next, nothing is shown
                    await enqueue(db, sid, 'generate', self.settings)
                    going_on = True
                elif p and job['action'] != 'deliver' and (p['origin'] == 'chat' or p['status'] == 'completed'):
                    await enqueue(db, sid, 'deliver', self.settings)
        except asyncio.CancelledError:
            p = await project(db, sid)
            if self.stopping.is_set() and job['action'] == 'deliver':  # a restart: sent after it, by itself
                await db.conn.execute("UPDATE presentation_jobs SET status='queued',progress='В очереди',updated_at=datetime('now') WHERE id=? AND status='running'", (jid,))
                await db.commit()
                raise
            if self.stopping.is_set() and p and p['status'] == 'in_progress':
                raise  # stays «running»: the next start puts it back in the queue (recover)
            await db.conn.execute("UPDATE presentation_jobs SET status='interrupted',progress='Прервано. Нажмите «Продолжить»',updated_at=datetime('now') WHERE id=? AND status='running'", (jid,))
            await db.commit()
            raise
        except costs.BudgetExceeded as error:  # the code's hidden budget: no more paid steps, no «Повторить»
            log.warning('Presentation job %s stopped: %s', jid, error)
            from bot.web.access import OUT_OF_GENERATIONS
            await db.conn.execute("UPDATE presentation_jobs SET status='failed',error=?,progress=?,updated_at=datetime('now') WHERE id=? AND status='running'",
                                  (OUT_OF_GENERATIONS, OUT_OF_GENERATIONS, jid))
            await db.commit()
            if chat is not None:
                try:
                    from bot import support
                    await self.bot.send_message(chat, OUT_OF_GENERATIONS, reply_markup=support.keyboard())
                except Exception:
                    log.warning('Could not notify chat for job %s', jid)
        except Exception as error:
            log.exception('Presentation job %s failed', jid)
            await db.conn.execute("UPDATE presentation_jobs SET status='failed',error=?,progress='Не удалось завершить шаг',updated_at=datetime('now') WHERE id=? AND status='running'", ('Прогресс сохранён. Можно повторить незавершённый шаг.', jid))
            await db.commit()
            p = await project(db, sid)
            if p and job['action'] == 'deliver' and p['status'] == 'completed':
                await self.not_delivered(db, sid, p, error)
            elif self.bot and p and p['origin'] == 'chat' and p['status'] == 'in_progress':
                from bot.generation import retry_keyboard
                if job['action'] == 'generate' and await db.get_artifact(sid, 'generation_mode') == 'editable':
                    from bot.generation_modes import failed_keyboard
                    await db.set_waiting_for(sid, 'editable_failed')
                    retry_keyboard = failed_keyboard(sid)
                elif job['action'] == 'background_change':  # or keep the first one, or take a prepared style
                    from bot.handlers import background_retry_keyboard as retry_keyboard
                try:
                    await self.bot.send_message(p['user_id'], 'Не удалось завершить шаг. Прогресс сохранён — нажмите «Повторить».', reply_markup=retry_keyboard)
                except Exception:
                    log.warning('Could not notify chat for job %s', jid)
        finally:
            if account is not None:
                costs.record_end(account)  # the end of the job: the stages' time is counted up to here
            try:  # the work time of the job: the estimates are taken from it (chat_feed.history)
                await db.conn.execute("UPDATE presentation_jobs SET finished_at=datetime('now') WHERE id=? AND finished_at IS NULL", (jid,))
                await db.commit()
            except Exception:
                log.warning('Finish time of job %s not saved', jid)
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
                if not going_on:
                    await chat_feed.finish_wait(self.bot, chat)

    async def recover(self, db):
        """After a restart: the jobs that were running go on by themselves, once. One cut off again waits for
        the person (it may be the job that brings the worker down), and the chat is told, with a button."""
        await db.conn.execute("UPDATE presentation_jobs SET status='queued',progress='В очереди',resumed=resumed+1,started_at=NULL,finished_at=NULL,updated_at=datetime('now') "
                              "WHERE status='running' AND (action='deliver' OR resumed=0)")
        stopped = await rows(db, "SELECT j.id,j.session_id,s.user_id,s.origin,s.status FROM presentation_jobs j "
                                 "JOIN sessions s ON s.id=j.session_id WHERE j.status='running'")
        await db.conn.execute("UPDATE presentation_jobs SET status='interrupted',progress='Прервано. Нажмите «Продолжить»',updated_at=datetime('now') WHERE status='running'")
        await db.commit()
        for job in stopped:
            if not self.bot or job['origin'] != 'chat' or job['status'] != 'in_progress' or job['user_id'] <= 0:
                continue
            from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
            from bot import chat_feed
            try:
                await chat_feed.finish_wait(self.bot, job['user_id'])
                await self.bot.send_message(job['user_id'], 'Работа прервалась. Прогресс сохранён — нажмите «Продолжить».',
                                            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                                                InlineKeyboardButton(text='Продолжить', callback_data='retry_step')]]))
            except Exception:
                log.warning('Could not tell the chat about the interrupted job %s', job['id'])

    async def settle(self, db):
        """Stop the jobs cancelled by the person, forget the finished ones."""
        for jid, task in list(self.tasks.items()):
            state = await row(db, 'SELECT status FROM presentation_jobs WHERE id=?', (jid,))
            if not state or state['status'] == 'cancelled':
                task.cancel()
            if task.done():
                error = (await asyncio.gather(task, return_exceptions=True))[0]
                if state and state['status'] == 'running':  # it could not even write its own failure down
                    log.error('Job %s ended without a result', jid, exc_info=error if isinstance(error, Exception) else None)
                    await db.conn.execute("UPDATE presentation_jobs SET status='failed',error=?,progress='Не удалось завершить шаг',updated_at=datetime('now') WHERE id=? AND status='running'",
                                          ('Прогресс сохранён. Можно повторить незавершённый шаг.', jid))
                    await db.commit()
                if self.task_lanes.get(jid) in ('generate', 'deliver'):
                    self.next_tidy = 0.0  # the materials of a finished presentation go at once
                del self.tasks[jid]
                self.task_sessions.pop(jid, None)
                self.task_lanes.pop(jid, None)

    async def tidy(self, db):
        """Files past their time (bot.web.retention), once an hour and right after a presentation is made."""
        if not self.settings.storage_cleanup or time.monotonic() < self.next_tidy:
            return
        from bot.web import retention
        self.next_tidy = time.monotonic() + retention.EVERY
        try:
            await retention.run(db, self.settings.files_dir, active_sessions=set(self.task_sessions.values()))
        except Exception:
            log.exception('Cleaning of old files failed')

    async def step(self, db):
        """One turn of the loop: finished jobs, deleted presentations, new jobs."""
        from bot.chat_feed import LANES, places
        from bot.web.storage import cleanup_deleted
        await self.settle(db)
        try:
            await cleanup_deleted(db, self.settings.files_dir, active_sessions=set(self.task_sessions.values()))
        except Exception:  # the cleaning never stops the work
            log.exception('Cleaning of deleted presentations failed')
        await self.tidy(db)
        for name in (*LANES, 'generate'):
            while sum(self.task_lanes.get(jid) == name for jid in self.tasks) < places(name, self.settings.concurrency):
                job = await self.claim(db, name)
                if not job:
                    break
                self.tasks[job['id']] = asyncio.create_task(self.run_job(job))
                self.task_sessions[job['id']] = job['session_id']
                self.task_lanes[job['id']] = name

    async def claim(self, db, name=None):
        """The next job in turn; name — only of this lane (bot.chat_feed.LANES)."""
        from bot.chat_feed import LANES
        short = [a for actions, _ in LANES.values() for a in actions]
        actions = short if name is None or name == 'generate' else LANES[name][0]
        which = '' if name is None else f"j.action {'NOT ' if name == 'generate' else ''}IN ({','.join('?' * len(actions))}) AND "
        async with db.transaction():
            job = await row(db, "SELECT j.* FROM presentation_jobs j JOIN sessions s ON s.id=j.session_id WHERE " + which + "j.status='queued' AND (s.status='in_progress' OR (j.action='deliver' AND s.status='completed')) ORDER BY j.id LIMIT 1", actions if which else ())
            if job:
                await db.conn.execute("UPDATE presentation_jobs SET status='running',updated_at=datetime('now'),started_at=datetime('now') WHERE id=? AND status='queued'", (job['id'],))
            return job

    async def run(self):
        self.settings.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.settings.db_path.with_suffix('.worker.lock').open('w') as lock:
            try:
                file_lock(lock, blocking=False)
            except BlockingIOError:
                raise RuntimeError('Обработчик заданий уже запущен для этой базы') from None
            db = Database(self.settings.db_path)
            await db.connect()
            await self.recover(db)
            log.info('Worker started; concurrency=%d', self.settings.concurrency)
            try:
                while not self.stopping.is_set():
                    pause = .5
                    try:
                        await self.step(db)
                    except Exception:  # the database is busy or the disk is full: the running jobs go on
                        log.exception('The worker loop failed; again in %s s', ERROR_PAUSE)
                        pause = ERROR_PAUSE
                    try:
                        await asyncio.wait_for(self.stopping.wait(), pause)
                    except TimeoutError:
                        pass
            finally:
                for task in self.tasks.values():
                    task.cancel()
                await asyncio.gather(*self.tasks.values(), return_exceptions=True)
                await db.close()


async def main():
    from bot.config import load_config
    from bot.bootstrap import create_pipeline
    from bot.questions import QuestionBank
    from bot.web.settings import WebSettings
    from aiogram import Bot
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode
    import signal
    logging.basicConfig(level=logging.INFO)
    config, settings = load_config(), WebSettings.load()
    bot = Bot(config.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    from bot import chat_feed
    chat_feed.install(bot, settings.db_path)
    from bot.i18n_bot import TranslateMiddleware
    bot.session.middleware(TranslateMiddleware(settings.db_path))  # English: the texts on the way out
    from bot.telegram_safe import RetryAfterMiddleware
    bot.session.middleware(RetryAfterMiddleware())  # the last one: next to the network
    worker = Worker(settings, create_pipeline(config), QuestionBank(config.questions_path), bot)
    for signum in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(signum, worker.stopping.set)
    try:
        await worker.run()
    finally:
        await bot.session.close()


if __name__ == '__main__':
    asyncio.run(main())
