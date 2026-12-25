"""Who may use the service: the IDs in .env (PILOT_ALLOWED_IDS, admins: no limits) and the people
let in by an invite code. Only a digest of the code and its last 4 characters are saved.

The code is the personal key of an account (08.12.2026): typed on the site (no Telegram needed) or sent
to the bot, it opens the same account. The first Telegram account it is used with is bound to it; another
Telegram account gets «used». A code used on the site first gets an account of its own (a negative ID);
binding Telegram later moves that account's presentations to the Telegram ID.

Limits are the code's: GENERATIONS finished presentations (abandoned and failed ones do not count) and a
hidden $ budget (bot.costs.BUDGET_USD), checked before each paid step. No daily limit.

Slides (10.12.2026): a code gives presentations of up to 6 slides, or up to 10 if made with slides=10.
The code is shown with its mark, PG-XXXX-XXXX-6 or -10; the mark is only a hint for people, the limit
is kept in the database, and the code works typed with or without it."""
import hashlib
import secrets
import time
from collections import defaultdict, deque

from bot.pipeline import MAX_SLIDES, MAX_SLIDES_LARGE
from bot.web.storage import row, rows

ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'  # no 0/O, 1/I/L: easy to read out and type
PREFIX = 'PG'
ATTEMPTS = 5  # wrong codes per hour per Telegram user
ATTEMPTS_SITE = 30  # and per address on the site: an office or a mobile network has one for many people
GENERATIONS = 5  # finished presentations per code
GENERATIONS_LARGE = 3  # presentations per code of up to 10 slides (10.12.2026)
SLIDES = (MAX_SLIDES, MAX_SLIDES_LARGE)  # the slide limits a code can give; its mark: -6, -10
WEB_ACCOUNTS = -1_000_000  # accounts of codes used on the site first: below the test invitations' IDs
OUT_OF_GENERATIONS = ('Бесплатные генерации закончились. Чтобы сделать ещё презентации, напишите нам: '
                      'https://t.me/PowerGuide_ru')
_attempts: dict[object, deque] = defaultdict(deque)

SCHEMA = '''
CREATE TABLE IF NOT EXISTS invite_codes (
    code_hash TEXT PRIMARY KEY,
    hint TEXT NOT NULL,              -- the last 4 characters, to tell codes apart in the list
    note TEXT NOT NULL DEFAULT '',   -- the batch: «Конференция 05.12»
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    used_by INTEGER,
    used_name TEXT,
    used_at TEXT,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS allowed_users (
    user_id INTEGER PRIMARY KEY,
    code_hash TEXT,
    name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    revoked INTEGER NOT NULL DEFAULT 0
);
'''


def candidates(text: str) -> list[str]:
    """The 8 characters a typed code may stand for: case, dashes, spaces, the PG prefix and the slide
    mark (-6, -10) do not matter. «pg-7k3m q9xd-10», «PG7K3MQ9XD», «7K3M-Q9XD» → «7K3MQ9XD». Usually
    one; two only when the text can be read both ways."""
    plain = ''.join(ch for ch in (text or '').upper() if ch.isalnum())
    found = []
    for body in (plain, plain[len(PREFIX):] if plain.startswith(PREFIX) else None):
        if body is None:
            continue
        for mark in ('', *(str(n) for n in SLIDES)):
            core = body[:-len(mark)] if mark and body.endswith(mark) else body if not mark else None
            if core and len(core) == 8 and all(ch in ALPHABET for ch in core) and core not in found:
                found.append(core)
    return found


def normalize(text: str) -> str:
    """The code's 8 characters (see candidates); for a text that is not a code — its letters and digits."""
    found = candidates(text)
    return found[0] if found else ''.join(ch for ch in (text or '').upper() if ch.isalnum())


def looks_like_code(text: str) -> bool:
    return bool(candidates(text))


UNLIMITED = 0  # generations of a code without limits (11.12.2026): no count, no hidden budget

def digest(plain: str) -> str:
    return hashlib.sha256(plain.encode()).hexdigest()


def shown(plain: str, slides: int | None = None) -> str:
    return f'{PREFIX}-{plain[:4]}-{plain[4:]}' + (f'-{slides}' if slides else '')


async def create_codes(db, count: int, note: str = '', generations: int = GENERATIONS,
                       slides: int = MAX_SLIDES) -> list[str]:
    if not 1 <= count <= 500:
        raise ValueError('Кодов за раз: от 1 до 500')
    if not 0 <= generations <= 1000:
        raise ValueError('Генераций на код: от 1 до 1000 или 0 — без ограничений')
    if slides not in SLIDES:
        raise ValueError(f'Слайдов на презентацию: {" или ".join(map(str, SLIDES))}')
    codes = []
    async with db.transaction():
        while len(codes) < count:
            plain = ''.join(secrets.choice(ALPHABET) for _ in range(8))
            cur = await db.conn.execute('INSERT OR IGNORE INTO invite_codes(code_hash,hint,note,generations,max_slides) '
                                        'VALUES (?,?,?,?,?)', (digest(plain), plain[4:], note.strip()[:100], generations, slides))
            if cur.rowcount:
                codes.append(shown(plain, slides))
    return codes


async def is_allowed(db, settings, user_id: int) -> bool:
    if user_id in settings.allowed_ids:
        return True
    return bool(await row(db, 'SELECT 1 FROM allowed_users WHERE user_id=? AND revoked=0', (user_id,)))


async def _find(db, key, text: str) -> tuple[str, dict | None]:
    """The code typed, with the wrong-code limit per key: ('ok', code) or ('invalid'|'limited'|'revoked', None).
    A right code always passes: other people's mistakes at the same address do not lock it out."""
    code = None
    for plain in candidates(text):
        code = await row(db, 'SELECT rowid AS number, * FROM invite_codes WHERE code_hash=?', (digest(plain),))
        if code:
            break
    if not code:
        tries, now = _attempts[key], time.monotonic()
        while tries and tries[0] < now - 3600:
            tries.popleft()
        if len(tries) >= (ATTEMPTS_SITE if isinstance(key, tuple) else ATTEMPTS):
            return 'limited', None
        tries.append(now)
        return 'invalid', None
    if code['revoked']:
        return 'revoked', None
    return 'ok', code


async def redeem(db, user_id: int, name: str, text: str) -> str:
    """Telegram: 'ok' — let in (the code is bound to this Telegram account); 'invalid', 'used' (bound to
    another one), 'revoked'; 'limited' — too many wrong codes this hour."""
    result, code = await _find(db, user_id, text)
    if code is None:
        return result
    if code['used_by'] is not None and code['used_by'] != user_id:
        return 'used'
    async with db.transaction():
        account = code['account_id']
        if account is not None and account < 0:  # used on the site first: its presentations move here
            await _move_account(db, account, user_id)
        await db.conn.execute("UPDATE invite_codes SET used_by=?,used_name=?,used_at=datetime('now'),account_id=? "
                              'WHERE code_hash=? AND used_by IS NULL', (user_id, name[:100], user_id, code['code_hash']))
        await db.conn.execute('INSERT INTO allowed_users(user_id,code_hash,name) VALUES (?,?,?) '
                              'ON CONFLICT(user_id) DO UPDATE SET revoked=0, code_hash=excluded.code_hash, name=excluded.name',
                              (user_id, code['code_hash'], name[:100]))
    return 'ok'


async def _move_account(db, old: int, new: int) -> None:
    """Inside a transaction: the site account of a code becomes the Telegram one."""
    if await row(db, "SELECT 1 FROM sessions WHERE user_id=? AND status='in_progress'", (old,)):
        await db.conn.execute("UPDATE sessions SET status='cancelled',finished_at=datetime('now') "
                              "WHERE user_id=? AND status='in_progress'", (new,))
    for table in ('sessions', 'generation_usage', 'generations_done', 'cost_events'):
        await db.conn.execute(f'UPDATE {table} SET user_id=? WHERE user_id=?', (new, old))
    # New presentations go on after the highest number of both.
    await db.conn.execute('INSERT INTO account_numbers(user_id,last) SELECT ?, COALESCE(max(number),0) FROM sessions '
                          'WHERE user_id=? ON CONFLICT(user_id) DO UPDATE SET last=max(last, excluded.last)', (new, new))
    # The language chosen on the site goes with the account (unless chosen in Telegram already).
    await db.conn.execute('INSERT INTO user_languages(user_id,lang,chosen) SELECT ?, lang, 1 FROM user_languages '
                          'WHERE user_id=? AND chosen=1 ON CONFLICT(user_id) DO UPDATE SET lang=excluded.lang, '
                          'chosen=1 WHERE user_languages.chosen=0', (new, old))
    # The presentations made on the site are not sent to the chat afterwards.
    await db.conn.execute("INSERT OR IGNORE INTO artifacts(session_id,kind,content) "
                          "SELECT id,'notification_disabled','1' FROM sessions WHERE user_id=? AND status!='in_progress'",
                          (new,))


async def web_login(db, address: str, text: str) -> tuple[str, dict | None]:
    """The site: ('ok', code) — the code's account (made on first use); else the reason, as redeem."""
    result, code = await _find(db, ('web', address), text)
    if code is None:
        return result, None
    if code['account_id'] is None:
        account = code['used_by'] if code['used_by'] is not None else WEB_ACCOUNTS - code['number']
        async with db.transaction():
            await db.conn.execute('UPDATE invite_codes SET account_id=? WHERE code_hash=? AND account_id IS NULL',
                                  (account, code['code_hash']))
        code = await row(db, 'SELECT * FROM invite_codes WHERE code_hash=?', (code['code_hash'],))
    return 'ok', code


async def code_account(db, code_hash: str) -> int | None:
    """The account a site login by this code opens now; None — the code was revoked."""
    code = await row(db, 'SELECT account_id, revoked FROM invite_codes WHERE code_hash=?', (code_hash,))
    return None if not code or code['revoked'] or code['account_id'] is None else code['account_id']


async def code_of(db, uid: int) -> dict | None:
    """The invite code an account works by: a Telegram one let in by it, or a site one."""
    if uid > 0:
        return await row(db, 'SELECT c.* FROM allowed_users a JOIN invite_codes c ON c.code_hash=a.code_hash '
                             'WHERE a.user_id=? AND a.revoked=0', (uid,))
    return await row(db, 'SELECT * FROM invite_codes WHERE account_id=? AND revoked=0', (uid,))


async def limits(db, settings, uid: int) -> dict:
    """{'code': hash or None, 'limit': generations or None (no limit), 'used', 'left', 'budget'}."""
    code = None if uid in settings.allowed_ids else await code_of(db, uid)
    if code is None:  # admins, the local preview, test invitations
        return {'code': None, 'limit': None, 'used': 0, 'left': None, 'budget': None}
    found = await row(db, 'SELECT count(*) AS n FROM generations_done WHERE code_hash=?', (code['code_hash'],))
    if code['generations'] == UNLIMITED:  # a personal code without limits: its costs are still recorded
        return {'code': code['code_hash'], 'limit': None, 'used': found['n'], 'left': None, 'budget': None}
    from bot.costs import BUDGET_USD
    return {'code': code['code_hash'], 'limit': code['generations'], 'used': found['n'],
            'left': max(0, code['generations'] - found['n']), 'budget': BUDGET_USD}


async def slide_limit(db, settings, uid: int) -> int:
    """The most slides a presentation of this account may have: the code's (6 or 10); admins, the
    local preview and test invitations — 10."""
    code = None if uid in settings.allowed_ids else await code_of(db, uid)
    return MAX_SLIDES_LARGE if code is None else code.get('max_slides') or MAX_SLIDES


async def can_start(db, settings, uid: int) -> bool:
    """A new presentation: generations left and the hidden budget not spent."""
    found = await limits(db, settings, uid)
    if found['limit'] is None:
        return True  # admins, unlimited codes
    from bot.costs import spent
    return found['left'] > 0 and await spent(db, found['code']) < found['budget']


async def list_codes(db, note: str | None = None) -> list[dict]:
    sql = ('SELECT hint,note,created_at,used_by,used_name,used_at,revoked,account_id,generations,max_slides,'
           '(SELECT count(*) FROM generations_done d WHERE d.code_hash=invite_codes.code_hash) AS done,'
           '(SELECT COALESCE(SUM(cost),0) FROM cost_events e WHERE e.code_hash=invite_codes.code_hash) AS spent '
           'FROM invite_codes')
    return await rows(db, sql + (' WHERE note=?' if note else '') + ' ORDER BY created_at, hint', (note,) if note else ())


async def revoke(db, *, code: str | None = None, note: str | None = None) -> int:
    """Codes not used yet stop working; people let in by them lose access. Returns how many codes."""
    if code:
        where, args = 'code_hash=?', (digest(normalize(code)),)
    elif note:
        where, args = 'note=?', (note,)
    else:
        raise ValueError('Укажите код или пометку пачки')
    async with db.transaction():
        found = await rows(db, f'SELECT code_hash FROM invite_codes WHERE {where}', args)
        await db.conn.execute(f'UPDATE invite_codes SET revoked=1 WHERE {where}', args)
        await db.conn.execute(f'UPDATE allowed_users SET revoked=1 WHERE code_hash IN (SELECT code_hash FROM invite_codes WHERE {where})', args)
    return len(found)
