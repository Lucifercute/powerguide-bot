"""Учёт расходов (08.12.2026): каждое обращение к модели и к поиску — строка в cost_events.

Кто и что считает:
- worker (и бот без очереди) открывает bind(): презентация, задание, пользователь, код, бюджет;
- конвейер отмечает этапы: async with stage('plan'); вход в этап проверяет бюджет кода;
- llm._generate_with_fallback и search.WebSearch пишут по строке на обращение (токены, секунды, $).
Запись идёт своим соединением и никогда не ломает генерацию: сбой — только строка в журнале.
Отчёт — scripts/costs_report.py.
"""
import asyncio
import logging
import sqlite3
import time
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

log = logging.getLogger(__name__)

PRICES = Path(__file__).resolve().parents[1] / 'prices.yaml'
BUDGET_USD = 10.0  # скрытый ограничитель на один инвайт-код

# Этапы в отчёте — в этом порядке.
STAGES = {
    'materials': 'Разбор материалов',
    'search': 'Поиск и сбор фактов',
    'plan': 'План',
    'design': 'Фон и стиль',
    'layout': 'Вёрстка',
    'pictures': 'Картинки',
    'review': 'Доработка и проверка',
    'speech': 'Текст доклада',
    'files': 'Сборка файлов',
}

SCHEMA = '''
CREATE TABLE IF NOT EXISTS cost_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,                 -- unix-время начала
    session_id INTEGER,
    job_id INTEGER,
    user_id INTEGER,
    code_hash TEXT,                   -- инвайт-код аккаунта: на него считаются лимиты
    stage TEXT,
    kind TEXT NOT NULL,               -- call | search | mark | end
    model TEXT,
    ok INTEGER NOT NULL DEFAULT 1,    -- 0: попытка не удалась (её время — потери)
    input INTEGER NOT NULL DEFAULT 0,
    output INTEGER NOT NULL DEFAULT 0,
    thinking INTEGER NOT NULL DEFAULT 0,
    images INTEGER NOT NULL DEFAULT 0,
    seconds REAL NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0,     -- $ по prices.yaml на момент обращения
    prices TEXT                       -- дата цен
);
CREATE INDEX IF NOT EXISTS cost_events_session ON cost_events(session_id);
CREATE INDEX IF NOT EXISTS cost_events_code ON cost_events(code_hash);
'''


class BudgetExceeded(Exception):
    """Скрытый ограничитель кода исчерпан: новый платный этап не начинается."""


@dataclass(frozen=True)
class Context:
    db_path: Path
    session_id: int | None
    user_id: int | None = None
    job_id: int | None = None
    code_hash: str | None = None
    budget: float | None = None  # None — без ограничителя (админы, локальный вход)


_context: ContextVar[Context | None] = ContextVar('cost_context', default=None)
_stage: ContextVar[str | None] = ContextVar('cost_stage', default=None)


@lru_cache(maxsize=4)
def _prices(mtime: float) -> dict:
    return yaml.safe_load(PRICES.read_text(encoding='utf-8')) or {}


def prices() -> dict:
    try:
        return _prices(PRICES.stat().st_mtime)
    except (OSError, yaml.YAMLError) as error:
        log.warning('Prices not read: %s', error)
        return {}


def call_cost(model: str, usage: dict, image: bool = False) -> float | None:
    """$ за обращение; None — цены для модели нет (отчёт это покажет)."""
    table = prices()
    if image:
        price = (table.get('images') or {}).get(model.removeprefix('vertex/'))
        if not price:
            return None
        return price.get('image', 0) + usage.get('input', 0) * price.get('input', 0) / 1e6
    if not model.startswith('vertex/'):
        return 0.0  # бесплатный ключ AI Studio
    price = (table.get('text') or {}).get(model.removeprefix('vertex/'))
    if not price:
        return None
    return (usage.get('input', 0) * price['input']
            + (usage.get('output', 0) + usage.get('thinking', 0)) * price['output']) / 1e6


def search_cost(queries: int) -> float:
    return queries * float((prices().get('search') or {}).get('tavily', 0))


@contextmanager
def bind(context: Context):
    """На время задания: всё, что запишется внутри, относится к этой презентации."""
    token, stage_token = _context.set(context), _stage.set(None)
    try:
        yield
    finally:
        _stage.reset(stage_token)
        _context.reset(token)


def current() -> Context | None:
    return _context.get()


@asynccontextmanager
async def stage(name: str):
    """Этап для отчёта. Вход проверяет бюджет кода; начатый этап доводится до конца."""
    assert name in STAGES, name
    context = _context.get()
    if context is not None and context.budget is not None and _stage.get() != name:
        spent = await asyncio.to_thread(_spent, context)
        if spent is not None and spent >= context.budget:
            raise BudgetExceeded(f'code budget {context.budget} reached: {spent:.2f}')
    previous = _stage.get()
    token = _stage.set(name)
    if previous != name:
        await record(kind='mark')
    try:
        yield
    finally:
        _stage.reset(token)
        if previous != name and context is not None:
            await record(kind='mark', stage_name=previous)


async def record(*, kind: str, model: str | None = None, ok: bool = True, usage: dict | None = None,
                 images: int = 0, seconds: float = 0.0, cost: float | None = 0.0, started: float | None = None,
                 stage_name: str | None = '') -> None:
    """Одна строка учёта. Без bind() ничего не пишется (тесты, разовые вызовы вне заданий)."""
    context = _context.get()
    if context is None:
        return
    usage = usage or {}
    values = (started or time.time(), context.session_id, context.job_id, context.user_id, context.code_hash,
              _stage.get() if stage_name == '' else stage_name, kind, model, int(ok),
              usage.get('input', 0), usage.get('output', 0), usage.get('thinking', 0), images,
              round(seconds, 2), round(cost or 0.0, 6), str(prices().get('date', '')) or None)
    try:
        await asyncio.to_thread(_insert, context.db_path, values)
    except Exception as error:  # учёт не должен мешать генерации
        log.warning('Cost record failed: %r', error)


def record_end(context: Context) -> None:
    """Конец задания (синхронно: зовётся и при отмене): по меткам считается время этапов."""
    try:
        _insert(context.db_path, (time.time(), context.session_id, context.job_id, context.user_id,
                                  context.code_hash, None, 'end', None, 1, 0, 0, 0, 0, 0, 0, None))
    except Exception as error:
        log.warning('Cost record failed: %r', error)


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10)
    conn.execute('PRAGMA busy_timeout = 10000')
    return conn


def _insert(path: Path, values: tuple) -> None:
    conn = _connect(path)
    try:
        conn.execute('INSERT INTO cost_events(at,session_id,job_id,user_id,code_hash,stage,kind,model,ok,'
                     'input,output,thinking,images,seconds,cost,prices) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                     values)
        conn.commit()
    finally:
        conn.close()


def _spent(context: Context) -> float | None:
    if not context.code_hash:
        return None
    try:
        conn = _connect(context.db_path)
        try:
            return conn.execute('SELECT COALESCE(SUM(cost),0) FROM cost_events WHERE code_hash=?',
                                (context.code_hash,)).fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error as error:
        log.warning('Budget not checked: %r', error)
        return None


async def spent(db, code_hash: str) -> float:
    async with db.conn.execute('SELECT COALESCE(SUM(cost),0) FROM cost_events WHERE code_hash=?', (code_hash,)) as cur:
        return (await cur.fetchone())[0]
