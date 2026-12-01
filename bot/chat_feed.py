"""A tidy chat: the bot records every message it sends and removes what is no longer needed.

What stays: the result of each step (brief, plan, chosen background or style, files — role KEEP),
the current question or choice, and the user's own messages (except short survey answers: the
brief repeats them). Everything else is TEMP and goes when the step is done (sweep): progress,
reminders, old versions, rejected variants. Only the latest message keeps its buttons, except
the plan: each slide card keeps its buttons until the plan is accepted.

Long operations show a wait: «⏳» (Telegram animates a lone emoji) and a line «… Это займёт 2–5 мин»;
past the upper bound — one more message «Занимает больше обычного — ещё примерно N мин».

Recording is an aiogram request middleware (install), so the ~130 places that send stay as they
are; call sites only say which group a message belongs to (fresh/group) and when a step is done
(keep + sweep). Not installed (tests, scripts) — every call here does nothing.
"""
import asyncio
import json
import logging
import math
import time
from contextlib import asynccontextmanager, contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path

import aiosqlite
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.methods import (
    CopyMessage, CopyMessages, DeleteMessage, DeleteMessages, EditMessageCaption, EditMessageMedia,
    EditMessageReplyMarkup, EditMessageText, SendAnimation, SendDocument, SendMediaGroup, SendMessage,
    SendPhoto, SendSticker,
)
from aiogram.types import InlineKeyboardMarkup

log = logging.getLogger(__name__)

TEMP, KEEP = 'temp', 'keep'
WAIT = 'wait'
ANSWER = 'answer'  # the user's short answers to survey questions: go with the brief confirmed
PERSISTENT = {'plan', 'plan_prompt'}  # buttons on several messages at once until the plan is accepted
SENDS = (SendMessage, SendPhoto, SendDocument, SendMediaGroup, SendAnimation, SendSticker, CopyMessage, CopyMessages)
EDITS = (EditMessageText, EditMessageCaption, EditMessageMedia, EditMessageReplyMarkup)

# Minutes, from the test bot's jobs (≈30 runs each) and the brand book stand, 01.12.2026.
ESTIMATES = {
    'analyze': (0, 2), 'plan': (2, 5), 'background': (1, 3), 'brandbook': (3, 7),
    'background_change': (2, 4), 'generate': (4, 11), 'generate_short': (3, 7),
}
TITLES = {
    'analyze': 'Изучаю описание и материалы', 'plan': 'Составляю план', 'background': 'Рисую фон',
    'background_change': 'Готовлю новый вариант фона', 'generate': 'Делаю слайды',
}
SHORT_PLAN = 3  # slides: «generate_short»

_path: Path | None = None
_label = ContextVar('feed_label', default=None)
_batch = ContextVar('feed_batch', default=0)
_role = ContextVar('feed_role', default=TEMP)
_note = ContextVar('feed_note', default=None)


def install(bot, db_path: Path) -> None:
    """Record what this bot sends into the database at db_path (table chat_messages)."""
    global _path
    _path = Path(db_path)
    bot.session.middleware(FeedMiddleware())


def installed() -> bool:
    return _path is not None


@asynccontextmanager
async def _db():
    conn = await aiosqlite.connect(_path)
    conn.row_factory = aiosqlite.Row
    await conn.execute('PRAGMA busy_timeout = 10000')
    try:
        yield conn
        await conn.commit()
    finally:
        await conn.close()


async def _rows(sql: str, args=()) -> list:
    async with _db() as conn, conn.execute(sql, args) as cur:
        return list(await cur.fetchall())


async def _exec(sql: str, args=()) -> None:
    async with _db() as conn:
        await conn.execute(sql, args)


def _chat(target) -> int:
    """A Message (or a CallbackQuery's message) → its chat id."""
    return target.chat.id


# ---------- recording ----------

class FeedMiddleware(BaseRequestMiddleware):
    async def __call__(self, make_request, bot, method):
        if _path is not None and isinstance(method, SENDS) and isinstance(
                getattr(method, 'reply_markup', None), InlineKeyboardMarkup):
            await _strip_old(bot, method.chat_id)
        result = await make_request(bot, method)
        if _path is not None:
            try:
                await _record(method, result)
            except Exception:
                log.exception('Chat feed: could not record %s', type(method).__name__)
        return result


async def _record(method, result) -> None:
    if isinstance(method, SENDS):
        items = result if isinstance(result, list) else [result]
        ids = [item.message_id for item in items]
        markup = method.reply_markup.model_dump_json(exclude_none=True) if isinstance(
            getattr(method, 'reply_markup', None), InlineKeyboardMarkup) else None
        async with _db() as conn:
            for i, message_id in enumerate(ids):
                await conn.execute(
                    'INSERT OR REPLACE INTO chat_messages(chat_id,message_id,label,batch,role,markup,note) '
                    'VALUES (?,?,?,?,?,?,?)',
                    (int(method.chat_id), message_id, _label.get(), _batch.get(), _role.get(),
                     markup if i == len(ids) - 1 else None, _note.get()))
    elif isinstance(method, EDITS) and method.message_id and method.chat_id:
        markup = method.reply_markup.model_dump_json(exclude_none=True) if isinstance(
            method.reply_markup, InlineKeyboardMarkup) else None
        await _exec('UPDATE chat_messages SET markup=? WHERE chat_id=? AND message_id=?',
                    (markup, int(method.chat_id), method.message_id))
    elif isinstance(method, DeleteMessage):
        await _exec('DELETE FROM chat_messages WHERE chat_id=? AND message_id=?',
                    (int(method.chat_id), method.message_id))
    elif isinstance(method, DeleteMessages):
        async with _db() as conn:
            await conn.executemany('DELETE FROM chat_messages WHERE chat_id=? AND message_id=?',
                                   [(int(method.chat_id), m) for m in method.message_ids])


async def note_user(message, label: str = ANSWER) -> None:
    """Record the user's own message, so it goes with the next sweep (short survey answers only)."""
    if _path is None:
        return
    with suppress(Exception):
        await _exec('INSERT OR REPLACE INTO chat_messages(chat_id,message_id,label,role,from_user) '
                    'VALUES (?,?,?,?,1)', (_chat(message), message.message_id, label, TEMP))


async def _strip_old(bot, chat_id) -> None:
    """Before a new message with buttons: the buttons of earlier messages go (not of the same
    group, nor of the plan cards while the plan is being edited)."""
    try:
        rows = await _rows('SELECT message_id,label,batch FROM chat_messages WHERE chat_id=? AND markup IS NOT NULL',
                           (int(chat_id),))
    except Exception:
        log.exception('Chat feed: buttons not checked')
        return
    batch = _batch.get()
    for r in rows:
        if r['label'] in PERSISTENT or (batch and r['batch'] == batch):
            continue
        await _drop_buttons(bot, chat_id, r['message_id'])


async def _drop_buttons(bot, chat_id, message_id) -> None:
    try:
        await bot.edit_message_reply_markup(chat_id=chat_id, message_id=message_id, reply_markup=None)
    except Exception:  # deleted by the user, too old, already without buttons
        with suppress(Exception):
            await _exec('UPDATE chat_messages SET markup=NULL WHERE chat_id=? AND message_id=?', (int(chat_id), message_id))


# ---------- groups ----------

@contextmanager
def group(label: str | None, role: str = TEMP, note: str | None = None):
    """Messages sent inside belong to one new batch of this group."""
    tokens = (_label.set(label), _batch.set(time.time_ns()), _role.set(role), _note.set(note))
    try:
        yield
    finally:
        for var, token in zip((_note, _role, _batch, _label), reversed(tokens)):
            var.reset(token)


@asynccontextmanager
async def fresh(target, label: str, role: str = TEMP, note: str | None = None):
    """A new version of a group: the previous one (not kept) is deleted first."""
    await drop(target.bot, _chat(target), label)
    with group(label, role, note):
        yield


async def drop(bot, chat_id: int, label: str) -> None:
    """Delete the messages of a group that are not kept."""
    if _path is None:
        return
    with suppress(Exception):
        rows = await _rows('SELECT message_id FROM chat_messages WHERE chat_id=? AND label=? AND role=?',
                           (int(chat_id), label, TEMP))
        await _delete(bot, chat_id, [r['message_id'] for r in rows])


async def keep(target, label: str | None = None, message_ids=()) -> None:
    """These messages are the result of the step: the latest batch of the group, and/or given ids."""
    if _path is None:
        return
    chat_id = _chat(target)
    with suppress(Exception):
        async with _db() as conn:
            if label:
                await conn.execute(
                    'UPDATE chat_messages SET role=? WHERE chat_id=? AND label=? AND batch='
                    '(SELECT MAX(batch) FROM chat_messages WHERE chat_id=? AND label=?)',
                    (KEEP, chat_id, label, chat_id, label))
            for message_id in message_ids:
                await conn.execute('UPDATE chat_messages SET role=? WHERE chat_id=? AND message_id=?',
                                   (KEEP, chat_id, message_id))


async def batch_ids(target, label: str) -> list[int]:
    """Message ids of the latest batch of a group, in order."""
    if _path is None:
        return []
    with suppress(Exception):
        chat_id = _chat(target)
        rows = await _rows('SELECT message_id FROM chat_messages WHERE chat_id=? AND label=? AND batch='
                           '(SELECT MAX(batch) FROM chat_messages WHERE chat_id=? AND label=?) ORDER BY message_id',
                           (chat_id, label, chat_id, label))
        return [r['message_id'] for r in rows]
    return []


async def sweep(target) -> None:
    """The step is done: everything not kept is deleted, kept messages lose their buttons."""
    if _path is None:
        return
    chat_id, bot = _chat(target), target.bot
    try:
        temp = await _rows('SELECT message_id FROM chat_messages WHERE chat_id=? AND role=?', (chat_id, TEMP))
        await _delete(bot, chat_id, [r['message_id'] for r in temp])
        for r in await _rows('SELECT message_id FROM chat_messages WHERE chat_id=? AND role=? AND markup IS NOT NULL',
                             (chat_id, KEEP)):
            await _drop_buttons(bot, chat_id, r['message_id'])
    except Exception:
        log.exception('Chat feed: sweep failed in chat %s', chat_id)


async def _delete(bot, chat_id, message_ids: list[int]) -> None:
    """Older than 48 hours Telegram won't delete: those are skipped and forgotten."""
    for start in range(0, len(message_ids), 100):
        part = message_ids[start:start + 100]
        try:
            await bot.delete_messages(chat_id=chat_id, message_ids=part)
        except Exception as e:
            log.info('Chat feed: messages not deleted in chat %s: %s', chat_id, e)
        async with _db() as conn:
            await conn.executemany('DELETE FROM chat_messages WHERE chat_id=? AND message_id=?',
                                   [(int(chat_id), m) for m in part])


async def remind(message, label: str, text: str, reply_markup=None) -> None:
    """Instead of a new reminder, the current choice moves down (copied, the old one deleted).
    Nothing to move — the reminder text is sent as before."""
    if not await bump(message.bot, _chat(message), label):
        await message.answer(text, reply_markup=reply_markup)


async def bump(bot, chat_id: int, label: str) -> bool:
    """Move the latest batch of a group to the bottom of the chat."""
    if _path is None:
        return False
    try:
        rows = await _rows(
            'SELECT message_id,markup,note,role FROM chat_messages WHERE chat_id=? AND label=? AND batch='
            '(SELECT MAX(batch) FROM chat_messages WHERE chat_id=? AND label=?) ORDER BY message_id',
            (int(chat_id), label, int(chat_id), label))
        if not rows or any(r['role'] == KEEP for r in rows):
            return False
        with group(label, note=rows[-1]['note']):
            plain = []
            for r in rows:
                if r['markup'] is None:
                    plain.append(r)
                    continue
                await _copy_plain(bot, chat_id, plain)
                plain = []
                with _note_of(r):
                    await bot.copy_message(chat_id=chat_id, from_chat_id=chat_id, message_id=r['message_id'],
                                           reply_markup=InlineKeyboardMarkup.model_validate_json(r['markup']))
            await _copy_plain(bot, chat_id, plain)
        await _delete(bot, chat_id, [r['message_id'] for r in rows])
        return True
    except Exception:
        log.exception('Chat feed: could not move «%s» down in chat %s', label, chat_id)
        return False


@contextmanager
def _note_of(row):
    token = _note.set(row['note'])
    try:
        yield
    finally:
        _note.reset(token)


async def _copy_plain(bot, chat_id, rows) -> None:
    """Messages without buttons in one call: an album stays an album."""
    if not rows:
        return
    if len(rows) > 1 and len({r['note'] for r in rows}) == 1:
        with _note_of(rows[0]):
            await bot.copy_messages(chat_id=chat_id, from_chat_id=chat_id, message_ids=[r['message_id'] for r in rows])
        return
    for r in rows:  # each keeps its own note (the wait line is told from the hourglass by it)
        with _note_of(r):
            await bot.copy_message(chat_id=chat_id, from_chat_id=chat_id, message_id=r['message_id'])


# ---------- waiting ----------

def interval(lo: int, hi: int) -> str:
    return f'до {hi} мин' if lo == 0 else f'{lo}–{hi} мин'


def delay_minutes(lo: int, hi: int) -> int:
    return max(1, math.ceil((hi - lo) / 2))


async def estimate(db, session_id: int, action: str) -> tuple[int, int]:
    """Minutes (from, to) for an action of this session."""
    from bot.pipeline import PLAN, STYLE_REF
    key = action
    if action == 'background':
        ref = await db.get_artifact(session_id, STYLE_REF)
        cache = Path(ref).with_suffix('.pages.json') if ref else None
        with suppress(Exception):
            if cache and cache.is_file() and json.loads(cache.read_text(encoding='utf-8')).get('brandbook'):
                key = 'brandbook'
    elif action == 'generate':
        from bot.plan import plan_slides
        with suppress(Exception):
            if len(plan_slides(await db.get_artifact(session_id, PLAN.kind) or '')) <= SHORT_PLAN:
                key = 'generate_short'
    elif action == 'plan' and await autopilot(db, session_id):  # «без вопросов»: the plan and the slides
        lo, hi = ESTIMATES['plan']
        return lo + ESTIMATES['generate'][0], hi + ESTIMATES['generate'][1]
    return ESTIMATES.get(key, ESTIMATES['generate'])


async def autopilot(db, session_id: int) -> bool:
    from bot.pipeline import AUTOPILOT
    with suppress(Exception):
        return await db.get_artifact(session_id, AUTOPILOT) is not None
    return False


def _line(title: str, lo: int, hi: int, quiet: bool = False) -> str:
    if quiet:  # «без вопросов»: only when it will be ready, no steps
        return (f'Презентация будет готова примерно через {interval(lo, hi)}.\n'
                'Можно закрыть Telegram — пришлю её сюда.')
    return f'{title}. Это займёт {interval(lo, hi)}.\nМожно закрыть Telegram — результат придёт в этот чат.'


async def start_wait(bot, chat_id: int, db, session_id: int, action: str) -> None:
    """«⏳» and the line with the estimate; the previous wait, if any, goes."""
    if _path is None or action not in TITLES:
        return
    quiet = await autopilot(db, session_id)
    if quiet and action == 'generate' and 'line' in await _wait_rows(chat_id):
        return  # «без вопросов»: the wait of the whole presentation goes on
    lo, hi = await estimate(db, session_id, action)
    await drop(bot, chat_id, WAIT)
    note = {'lo': lo, 'hi': hi, 'started': time.time(), 'title': TITLES[action], 'quiet': quiet}
    try:
        with group(WAIT, note=json.dumps({'part': 'icon'})):
            await bot.send_message(chat_id, '⏳')
            _note.set(json.dumps({'part': 'line', **note}, ensure_ascii=False))
            await bot.send_message(chat_id, _line(TITLES[action], lo, hi, quiet))
    except Exception:
        log.exception('Chat feed: wait not shown in chat %s', chat_id)


async def _wait_rows(chat_id) -> dict:
    rows = await _rows('SELECT message_id,note FROM chat_messages WHERE chat_id=? AND label=?', (int(chat_id), WAIT))
    parts = {}
    for r in rows:
        with suppress(Exception):
            note = json.loads(r['note'] or '{}')
            parts[note.get('part')] = (r['message_id'], note)
    return parts


async def wait_progress(bot, chat_id: int, text: str) -> None:
    """The wait line shows the current stage (the estimate stays)."""
    if _path is None:
        return
    with suppress(Exception):
        line = (await _wait_rows(chat_id)).get('line')
        if line and not line[1].get('quiet'):
            message_id, note = line
            await bot.edit_message_text(_line(text.rstrip('.…'), note['lo'], note['hi']),
                                        chat_id=chat_id, message_id=message_id)


def reporter(message):
    """Progress of a long operation: the wait line changes in place (not installed — a new message)."""
    if _path is None:
        return message.answer

    async def report(text: str) -> None:
        await wait_progress(message.bot, message.chat.id, text)
    return report


async def finish_wait(bot, chat_id: int) -> None:
    await drop(bot, chat_id, WAIT)


async def watch(bot, chat_id: int, tick: float = 10) -> None:
    """Past the upper bound — «Занимает больше обычного — ещё примерно N мин»; past that too — the
    same message, changed once. Runs until cancelled."""
    if _path is None:
        return
    told = 0
    while True:
        await asyncio.sleep(tick)
        try:
            parts = await _wait_rows(chat_id)
            if 'line' not in parts:
                continue
            note = parts['line'][1]
            extra = delay_minutes(note['lo'], note['hi'])
            due = note['started'] + 60 * (note['hi'] + told * extra)
            if time.time() < due or told >= 2:
                continue
            if told == 0:
                with group(WAIT, note=json.dumps({'part': 'delay'})):
                    await bot.send_message(chat_id, f'Занимает больше обычного — ещё примерно {extra} мин.')
            elif 'delay' in parts:
                await bot.edit_message_text(f'Всё ещё работаю, почти готово — ещё примерно {extra} мин.',
                                            chat_id=chat_id, message_id=parts['delay'][0])
            told += 1
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception('Chat feed: delay not shown in chat %s', chat_id)


def job_estimate(action: str, created_at: str, lo_hi: tuple[int, int] | None) -> dict:
    """For the Mini App: «Это займёт 2–5 мин» and, past the upper bound, the delay line."""
    if action not in TITLES or not lo_hi:
        return {}
    lo, hi = lo_hi
    out = {'estimate': f'Это займёт {interval(lo, hi)}'}
    from datetime import datetime, timezone
    with suppress(Exception):
        started = datetime.fromisoformat(created_at).replace(tzinfo=timezone.utc).timestamp()
        if time.time() > started + 60 * hi:
            out['overdue'] = f'Занимает больше обычного — ещё примерно {delay_minutes(lo, hi)} мин'
    return out
