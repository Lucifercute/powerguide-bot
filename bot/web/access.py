"""Who may use the service: the IDs in .env (PILOT_ALLOWED_IDS) and the people let in by an invite code
(01.12.2026). A code is one-off: the person opens t.me/<bot>?start=<code> (or sends the code) once and
is let in for good, until revoked. Only a digest of the code and its last 4 characters are saved."""
import hashlib
import secrets
import time
from collections import defaultdict, deque

from bot.web.storage import row, rows

ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'  # no 0/O, 1/I/L: easy to read out and type
PREFIX = 'PG'
ATTEMPTS = 5  # wrong codes per hour per Telegram user
_attempts: dict[int, deque] = defaultdict(deque)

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


def normalize(text: str) -> str:
    """«pg-7k3m q9xd», «PG7K3MQ9XD», «7K3M-Q9XD» → «7K3MQ9XD»: case, dashes and spaces do not matter."""
    plain = ''.join(ch for ch in (text or '').upper() if ch.isalnum())
    if len(plain) == 10 and plain.startswith(PREFIX):
        plain = plain[2:]
    return plain


def looks_like_code(text: str) -> bool:
    plain = normalize(text)
    return len(plain) == 8 and all(ch in ALPHABET for ch in plain)


def digest(plain: str) -> str:
    return hashlib.sha256(plain.encode()).hexdigest()


def shown(plain: str) -> str:
    return f'{PREFIX}-{plain[:4]}-{plain[4:]}'


async def create_codes(db, count: int, note: str = '') -> list[str]:
    if not 1 <= count <= 500:
        raise ValueError('Кодов за раз: от 1 до 500')
    codes = []
    async with db.transaction():
        while len(codes) < count:
            plain = ''.join(secrets.choice(ALPHABET) for _ in range(8))
            cur = await db.conn.execute('INSERT OR IGNORE INTO invite_codes(code_hash,hint,note) VALUES (?,?,?)',
                                        (digest(plain), plain[4:], note.strip()[:100]))
            if cur.rowcount:
                codes.append(shown(plain))
    return codes


async def is_allowed(db, settings, user_id: int) -> bool:
    if user_id in settings.allowed_ids:
        return True
    return bool(await row(db, 'SELECT 1 FROM allowed_users WHERE user_id=? AND revoked=0', (user_id,)))


async def redeem(db, user_id: int, name: str, text: str) -> str:
    """'ok' — let in; 'invalid', 'used', 'revoked'; 'limited' — too many wrong codes this hour."""
    tries, now = _attempts[user_id], time.monotonic()
    while tries and tries[0] < now - 3600:
        tries.popleft()
    if len(tries) >= ATTEMPTS:
        return 'limited'
    code = await row(db, 'SELECT * FROM invite_codes WHERE code_hash=?', (digest(normalize(text)),))
    if not code:
        tries.append(now)
        return 'invalid'
    if code['revoked']:
        return 'revoked'
    if code['used_by'] is not None and code['used_by'] != user_id:
        return 'used'
    async with db.transaction():
        await db.conn.execute("UPDATE invite_codes SET used_by=?,used_name=?,used_at=datetime('now') "
                              'WHERE code_hash=? AND used_by IS NULL', (user_id, name[:100], code['code_hash']))
        await db.conn.execute('INSERT INTO allowed_users(user_id,code_hash,name) VALUES (?,?,?) '
                              'ON CONFLICT(user_id) DO UPDATE SET revoked=0, code_hash=excluded.code_hash, name=excluded.name',
                              (user_id, code['code_hash'], name[:100]))
    return 'ok'


async def list_codes(db, note: str | None = None) -> list[dict]:
    sql = 'SELECT hint,note,created_at,used_by,used_name,used_at,revoked FROM invite_codes'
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
