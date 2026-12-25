"""Versioned, additive migrations and short SQLite transactions for the pilot.

Database connections belong to one HTTP request or one running job. Never hold a
transaction while awaiting Google, Telegram, file conversion or another process.
"""
import json
import logging
import time


log = logging.getLogger(__name__)
CLEANUP_PAUSE = 600  # seconds before the next try to delete a folder that could not be deleted
_cleanup_later: dict[int, float] = {}


async def migrate(conn):
    await conn.execute('CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY)')
    async with conn.execute('SELECT version FROM schema_migrations') as cur:
        versions = {r[0] for r in await cur.fetchall()}
    if 1 not in versions:
        async with conn.execute('PRAGMA table_info(sessions)') as cur:
            columns = {r[1] for r in await cur.fetchall()}
        for name, definition in {
            'origin': "TEXT NOT NULL DEFAULT 'chat'",
            'stage': "TEXT NOT NULL DEFAULT 'description'",
            'revision': 'INTEGER NOT NULL DEFAULT 0',
            'title': "TEXT NOT NULL DEFAULT ''",
        }.items():
            if name not in columns:
                await conn.execute(f'ALTER TABLE sessions ADD COLUMN {name} {definition}')
        await conn.executescript('''
            CREATE TABLE IF NOT EXISTS presentation_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                action TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                progress TEXT NOT NULL DEFAULT 'В очереди',
                error TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE UNIQUE INDEX IF NOT EXISTS one_live_job ON presentation_jobs(session_id)
                WHERE status IN ('queued','running');
            CREATE TABLE IF NOT EXISTS generation_usage (
                session_id INTEGER PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL,
                started_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE IF NOT EXISTS pilot_usage (
                user_id INTEGER NOT NULL, day TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(user_id,day)
            );
        ''')
        await conn.execute('INSERT OR IGNORE INTO schema_migrations VALUES (1)')
    if 2 not in versions:
        await conn.execute('''CREATE TABLE IF NOT EXISTS test_invitations (
            id TEXT PRIMARY KEY,
            token_hash TEXT NOT NULL UNIQUE,
            user_id INTEGER NOT NULL UNIQUE CHECK(user_id < 0),
            name TEXT NOT NULL,
            expires_at INTEGER NOT NULL,
            revoked INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        )''')
        await conn.execute('INSERT OR IGNORE INTO schema_migrations VALUES (2)')
    if 3 not in versions:  # invite codes (bot.web.access)
        from bot.web.access import SCHEMA
        await conn.executescript(SCHEMA)
        await conn.execute('INSERT OR IGNORE INTO schema_migrations VALUES (3)')
    if 4 not in versions:  # cost records, codes as account keys with limits (08.12.2026)
        from bot.costs import SCHEMA as COSTS
        from bot.web.access import GENERATIONS
        await conn.executescript(COSTS)
        async with conn.execute('PRAGMA table_info(invite_codes)') as cur:
            columns = {r[1] for r in await cur.fetchall()}
        if 'account_id' not in columns:
            await conn.execute('ALTER TABLE invite_codes ADD COLUMN account_id INTEGER')
        if 'generations' not in columns:
            await conn.execute(f'ALTER TABLE invite_codes ADD COLUMN generations INTEGER NOT NULL DEFAULT {GENERATIONS}')
        await conn.execute('UPDATE invite_codes SET account_id=used_by WHERE account_id IS NULL AND used_by IS NOT NULL')
        await conn.executescript('''
            CREATE INDEX IF NOT EXISTS invite_code_account ON invite_codes(account_id);
            -- Finished presentations of code accounts: kept when a presentation is deleted.
            CREATE TABLE IF NOT EXISTS generations_done (
                session_id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL,
                code_hash TEXT,
                finished_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE INDEX IF NOT EXISTS generations_done_code ON generations_done(code_hash);
        ''')
        await conn.execute('INSERT OR IGNORE INTO schema_migrations VALUES (4)')
    if 5 not in versions:  # the presentation's own number in its account: «Презентация 1, 2, 3…» (08.12.2026)
        async with conn.execute('PRAGMA table_info(sessions)') as cur:
            columns = {r[1] for r in await cur.fetchall()}
        if 'number' not in columns:
            await conn.execute('ALTER TABLE sessions ADD COLUMN number INTEGER')
        await conn.executescript('''
            CREATE TABLE IF NOT EXISTS account_numbers (user_id INTEGER PRIMARY KEY, last INTEGER NOT NULL);
            UPDATE sessions SET number=(SELECT count(*) FROM sessions o WHERE o.user_id=sessions.user_id AND o.id<=sessions.id)
                WHERE number IS NULL;
            INSERT OR REPLACE INTO account_numbers(user_id,last) SELECT user_id, max(number) FROM sessions GROUP BY user_id;
        ''')
        await conn.execute('INSERT OR IGNORE INTO schema_migrations VALUES (5)')
    if 6 not in versions:  # when a job left the queue and when it ended: the queue informer and the estimates
        async with conn.execute('PRAGMA table_info(presentation_jobs)') as cur:
            columns = {r[1] for r in await cur.fetchall()}
        for name in ('started_at', 'finished_at'):
            if name not in columns:
                await conn.execute(f'ALTER TABLE presentation_jobs ADD COLUMN {name} TEXT')
        await conn.execute('CREATE INDEX IF NOT EXISTS jobs_by_status ON presentation_jobs(status, id)')
        await conn.execute('INSERT OR IGNORE INTO schema_migrations VALUES (6)')
    if 7 not in versions:  # the slide limit of a code: 6, or 10 for codes marked -10 (10.12.2026)
        async with conn.execute('PRAGMA table_info(invite_codes)') as cur:
            columns = {r[1] for r in await cur.fetchall()}
        if 'max_slides' not in columns:
            await conn.execute('ALTER TABLE invite_codes ADD COLUMN max_slides INTEGER NOT NULL DEFAULT 6')
        await conn.execute('INSERT OR IGNORE INTO schema_migrations VALUES (7)')
    if 8 not in versions:  # the interface language (15.12.2026): the accounts made before keep Russian
        from bot.i18n import SCHEMA as LANGUAGES
        await conn.execute(LANGUAGES)
        async with conn.execute('PRAGMA table_info(sessions)') as cur:
            columns = {r[1] for r in await cur.fetchall()}
        if 'lang' not in columns:
            await conn.execute("ALTER TABLE sessions ADD COLUMN lang TEXT NOT NULL DEFAULT 'ru'")
        await conn.execute("INSERT OR IGNORE INTO user_languages(user_id, lang) "
                           "SELECT user_id, 'ru' FROM sessions UNION SELECT user_id, 'ru' FROM allowed_users")
        await conn.execute("INSERT OR IGNORE INTO user_languages(user_id, lang) "
                           "SELECT account_id, 'ru' FROM invite_codes WHERE account_id IS NOT NULL")
        await conn.execute('INSERT OR IGNORE INTO schema_migrations VALUES (8)')
    if 9 not in versions:  # what people do with the service (22.12.2026): downloads now, other events later
        await conn.execute('''CREATE TABLE IF NOT EXISTS events (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    INTEGER NOT NULL,
            session_id INTEGER,
            kind       TEXT    NOT NULL,  -- download | stage | login | open | language | delete | error | click
            detail     TEXT,              -- download: file kind; stage: the step; login: ok or the refusal; open: device and system;
                                          -- language: ru/en; error: the message shown; click: the button
            channel    TEXT,              -- 'site' | 'telegram' (the mini app in Telegram)
            created_at TEXT    NOT NULL DEFAULT (datetime('now')))''')
        await conn.execute('CREATE INDEX IF NOT EXISTS events_by_time ON events(created_at)')
        await conn.execute('INSERT OR IGNORE INTO schema_migrations VALUES (9)')
    if 10 not in versions:  # who gets the messages of the site's form (24.12.2026, bot.web.feedback)
        await conn.execute('CREATE TABLE IF NOT EXISTS feedback_recipient (id INTEGER PRIMARY KEY CHECK(id=1), user_id INTEGER NOT NULL)')
        await conn.execute('INSERT OR IGNORE INTO schema_migrations VALUES (10)')
    if 11 not in versions:  # a job cut off by a restart goes on by itself, once (25.12.2026)
        async with conn.execute('PRAGMA table_info(presentation_jobs)') as cur:
            columns = {r[1] for r in await cur.fetchall()}
        if 'resumed' not in columns:
            await conn.execute('ALTER TABLE presentation_jobs ADD COLUMN resumed INTEGER NOT NULL DEFAULT 0')
        await conn.execute('INSERT OR IGNORE INTO schema_migrations VALUES (11)')


async def log_event(db, user_id, kind, session_id=None, detail=None, channel=None):
    """One line of the activity log; a failure here never breaks what the person is doing."""
    try:
        await db.conn.execute('INSERT INTO events(user_id, session_id, kind, detail, channel) VALUES (?,?,?,?,?)',
                              (user_id, session_id, kind, detail, channel))
        await db.commit()
    except Exception:
        log.warning('Event not logged: %s', kind, exc_info=True)


class Conflict(ValueError):
    pass


class QuotaExceeded(ValueError):
    pass


async def row(db, sql, parameters=()):
    async with db.conn.execute(sql, parameters) as cur:
        result = await cur.fetchone()
    return dict(result) if result else None


async def rows(db, sql, parameters=()):
    async with db.conn.execute(sql, parameters) as cur:
        return [dict(r) for r in await cur.fetchall()]


async def project(db, sid):
    return await row(db, 'SELECT * FROM sessions WHERE id=?', (sid,))


async def latest_job(db, sid):
    return await row(db, 'SELECT * FROM presentation_jobs WHERE session_id=? ORDER BY id DESC LIMIT 1', (sid,))


async def update_project(db, sid, **values):
    assert values.keys() <= {'stage', 'origin', 'title', 'waiting_for'}
    columns = ','.join(f'{name}=?' for name in values)
    if 'stage' in values:  # the activity log: each step a project reaches, once (22.12.2026)
        try:
            await db.conn.execute("INSERT INTO events(user_id, session_id, kind, detail) SELECT user_id, id, 'stage', ? "
                                  "FROM sessions WHERE id=? AND COALESCE(stage, '')<>?", (values['stage'], sid, values['stage']))
        except Exception:
            log.warning('Stage not logged', exc_info=True)
    await db.conn.execute(f'UPDATE sessions SET {columns},revision=revision+1 WHERE id=?', (*values.values(), sid))
    await db.commit()


async def enqueue(db, sid, action, settings=None):
    """Caller holds BEGIN IMMEDIATE, including all prerequisite state changes.
    The first paid job of a presentation checks the account's limits (bot.web.access); settings None — no check."""
    p = await project(db, sid)
    if not p or (p['status'] != 'in_progress' and action != 'deliver'):
        raise Conflict('Презентация уже завершена или отменена')
    job = await latest_job(db, sid)
    if job and job['status'] in ('queued', 'running'):
        raise Conflict('Работа уже идёт')
    if action != 'deliver' and not await row(db, 'SELECT session_id FROM generation_usage WHERE session_id=?', (sid,)):
        from bot.web.access import can_start, OUT_OF_GENERATIONS
        if settings is not None and not await can_start(db, settings, p['user_id']):
            raise QuotaExceeded(OUT_OF_GENERATIONS)
        await db.conn.execute('INSERT INTO generation_usage(session_id,user_id) VALUES (?,?)', (sid, p['user_id']))
    cur = await db.conn.execute('INSERT INTO presentation_jobs(session_id,action) VALUES (?,?)', (sid, action))
    return cur.lastrowid


async def cancel(db, sid):
    await db.finish_session(sid, 'cancelled')
    await db.conn.execute("UPDATE presentation_jobs SET status='cancelled',progress='Отменено',updated_at=datetime('now') WHERE session_id=? AND status IN ('queued','running')", (sid,))
    await db.commit()


async def result_files(db, sid):
    artifacts = await db.get_artifacts(sid)
    # The editable mode's HTML stays inside: the person gets the PDF and the PPTX.
    kinds = {'result_pdf': 'PDF', 'result_pptx': 'PowerPoint', 'editable_pdf': 'PDF', 'editable_pptx': 'PowerPoint',
             'editable_speech': 'Текст доклада'}
    mode = artifacts.get('generation_mode')
    if mode == 'standard':
        kinds = {k:v for k,v in kinds.items() if k.startswith('result_')}
    elif mode == 'editable':
        kinds = {k:v for k,v in kinds.items() if k.startswith('editable_')}
    return {kind: {'label': label, 'path': artifacts[kind]} for kind, label in kinds.items() if artifacts.get(kind)}


async def cleanup_deleted(db, files_dir, *, active_sessions=()):
    """Only the worker or a caller holding its OS lock may delete session files.
    A folder that cannot be deleted is left for later and does not hold up the others."""
    import asyncio
    import shutil
    pending = await rows(db, "SELECT session_id FROM artifacts WHERE kind='delete_requested'")
    for p in pending:
        sid = p['session_id']
        if sid in active_sessions:
            continue
        if _cleanup_later.get(sid, 0) > time.monotonic():
            continue
        folder = files_dir / str(sid)
        try:
            if folder.is_symlink():
                folder.unlink()
            elif folder.is_dir():
                await asyncio.to_thread(shutil.rmtree, folder)
        except OSError:
            _cleanup_later[sid] = time.monotonic() + CLEANUP_PAUSE
            log.exception('Files of session %s not deleted; again in %d min', sid, CLEANUP_PAUSE // 60)
            continue
        _cleanup_later.pop(sid, None)
        async with db.transaction():
            await db.conn.execute('DELETE FROM sessions WHERE id=?', (sid,))
