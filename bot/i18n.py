"""The interface language (15.12.2026): Russian or English.

The Russian texts stay where they are in the code; for English they are translated on the way out — the bot's
messages (TranslateMiddleware), the API's answers (bot.web.api) — by the catalogue bot/i18n_en.py, line by line.
The presentation's prompts and style guides come from prompts/en and presets/en (localize) when the
presentation is English; missing files fall back to the Russian ones.

Language of an account: chosen (/language in the bot, the RU/EN switch in the app) or, until then, detected
once — from Telegram's language_code or the browser's; Russian for ru, uk, be, kk, English for all others.
The accounts that existed before 15.12.2026 keep Russian (migration 8). A presentation keeps the language it
was started in (sessions.lang)."""
import contextvars
import logging
import re
import sqlite3
from contextlib import closing
import time
from contextlib import contextmanager
from pathlib import Path

RU, EN = 'ru', 'en'
LANGUAGES = (RU, EN)
RUSSIAN_SPEAKING = {'ru', 'uk', 'be', 'kk'}
LANG: contextvars.ContextVar[str | None] = contextvars.ContextVar('lang', default=None)
log = logging.getLogger(__name__)

SCHEMA = '''CREATE TABLE IF NOT EXISTS user_languages (
    user_id INTEGER PRIMARY KEY,
    lang TEXT NOT NULL,
    chosen INTEGER NOT NULL DEFAULT 0,  -- 1: chosen by the person; 0: detected, may be changed by them
    at TEXT NOT NULL DEFAULT (datetime('now'))
)'''


def detect(code: str | None) -> str:
    """Telegram's language_code or the browser's language → ru / en."""
    base = re.split(r'[-_]', (code or '').strip().lower())[0]
    return RU if base in RUSSIAN_SPEAKING else EN


def normal(lang) -> str | None:
    return lang if lang in LANGUAGES else None


def current() -> str:
    return LANG.get() or RU


@contextmanager
def use(lang: str | None):
    token = LANG.set(normal(lang) or RU)
    try:
        yield
    finally:
        LANG.reset(token)


# --- the account's language ---------------------------------------------------------------------

async def stored(db, user_id: int) -> str | None:
    async with db.conn.execute('SELECT lang FROM user_languages WHERE user_id=?', (user_id,)) as cur:
        found = await cur.fetchone()
    return found[0] if found else None


async def remember(db, user_id: int, detected: str) -> str:
    """The account's language; the first time — the detected one, kept from then on."""
    lang = await stored(db, user_id)
    if lang:
        return lang
    await db.conn.execute('INSERT OR IGNORE INTO user_languages(user_id, lang) VALUES (?, ?)', (user_id, detected))
    await db.commit()
    forget(user_id)
    return await stored(db, user_id) or detected


async def choose(db, user_id: int, lang: str) -> None:
    await db.conn.execute("INSERT INTO user_languages(user_id, lang, chosen) VALUES (?, ?, 1) "
                          "ON CONFLICT(user_id) DO UPDATE SET lang=excluded.lang, chosen=1, at=datetime('now')",
                          (user_id, lang))
    try:  # the presentation being made goes on in the new language too
        await db.conn.execute("UPDATE sessions SET lang=? WHERE user_id=? AND status='in_progress'", (lang, user_id))
    except Exception:  # a database without the column (old tests)
        pass
    await db.commit()
    forget(user_id)


_cache: dict[tuple[str, int], tuple[float, str | None]] = {}


def forget(user_id: int) -> None:
    for key in [key for key in _cache if key[1] == user_id]:
        _cache.pop(key, None)


def lookup(db_path: Path, user_id: int) -> str | None:
    """Synchronous, for the outgoing messages: the chat's language, kept for half a minute."""
    key = (str(db_path), user_id)
    hit = _cache.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    lang = None
    try:
        with closing(sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=2)) as conn:
            found = conn.execute('SELECT lang FROM user_languages WHERE user_id=?', (user_id,)).fetchone()
            lang = found[0] if found else None
    except sqlite3.Error:
        pass
    _cache[key] = (time.monotonic() + 30, lang)
    return lang


# --- translation ----------------------------------------------------------------------------------

_CYRILLIC = re.compile('[А-Яа-яЁё]')
_PLACEHOLDER = re.compile(r'\{(\w*)\}')


class Catalogue:
    """Russian → English: whole lines, templates with {…} (the parts in braces are kept, translated on
    their own if they are in the catalogue), then known phrases inside a longer line."""

    def __init__(self, entries: dict[str, str]):
        self.exact, self.templates, self.inner = {}, [], []
        phrases = {}
        for ru, en in entries.items():
            if _PLACEHOLDER.search(ru):
                names = []

                def group(match):
                    names.append(match.group(1) or str(len(names)))
                    return f'(?P<g{len(names)}>.+?)'
                body = _PLACEHOLDER.sub(group, re.escape(ru).replace(r'\{', '{').replace(r'\}', '}'))
                self.templates.append((re.compile('^' + body + '$', re.S), names, en))
                if not (ru.startswith('{') or ru.endswith('}')):  # static at both ends: also inside a line
                    self.inner.append((re.compile(body), names, en))
            else:
                self.exact[ru] = en
                phrases[ru] = en
        self.phrases = phrases
        alternatives = '|'.join(re.escape(p) for p in sorted(phrases, key=len, reverse=True))
        self.phrase = re.compile(rf'(?<!\w)(?:{alternatives})(?!\w)') if phrases else None
        self.templates.sort(key=lambda t: -len(t[0].pattern))
        self.inner.sort(key=lambda t: -len(t[0].pattern))

    def _fill(self, found, names, en, depth):
        result = en
        for i, name in enumerate(names, 1):
            value = found.group(f'g{i}')
            result = result.replace('{' + name + '}', self.line(value, depth + 1) if depth < 3 else value, 1)
        return result

    def line(self, text: str, depth: int = 0) -> str:
        if not _CYRILLIC.search(text):
            return text
        stripped = text.strip()
        if stripped in self.exact:
            return text.replace(stripped, self.exact[stripped])
        for pattern, names, en in self.templates:
            found = pattern.match(stripped)
            if found:
                return text.replace(stripped, self._fill(found, names, en, depth))
        for pattern, names, en in self.inner:
            if _CYRILLIC.search(text):
                text = pattern.sub(lambda found: self._fill(found, names, en, depth), text)
        if self.phrase is not None and _CYRILLIC.search(text):
            text = self.phrase.sub(lambda found: self.phrases[found.group(0)], text)
        return text

    def text(self, text: str) -> str:
        if not text or not _CYRILLIC.search(text):
            return text
        if text.strip() in self.exact:
            return text.replace(text.strip(), self.exact[text.strip()])
        result = '\n'.join(self.line(part) for part in text.split('\n'))
        if _CYRILLIC.search(result):
            log.debug('Not translated: %r', result[:200])
        return result


_catalogue: Catalogue | None = None


def catalogue() -> Catalogue:
    global _catalogue
    if _catalogue is None:
        from bot.i18n_en import EN as entries
        _catalogue = Catalogue(entries)
    return _catalogue


def tr(text, lang: str | None = None):
    """The text in the language (by default the current one): English — by the catalogue."""
    if not isinstance(text, str) or (lang or current()) != EN:
        return text
    return catalogue().text(text)


def tr_markup(markup, lang: str | None = None):
    """A keyboard with the buttons' texts translated (a copy; the callback data stays)."""
    if markup is None or (lang or current()) != EN:
        return markup
    rows = getattr(markup, 'inline_keyboard', None) or getattr(markup, 'keyboard', None)
    if not rows:
        return markup
    field = 'inline_keyboard' if getattr(markup, 'inline_keyboard', None) else 'keyboard'
    new = [[button.model_copy(update={'text': tr(button.text, EN)}) for button in line] for line in rows]
    return markup.model_copy(update={field: new})


# --- prompts and style guides ---------------------------------------------------------------------

EN_DIR = 'en'
ROOTS: list[Path] = []  # the prompts' and the style guides' folders (bot.bootstrap)


def add_roots(*folders) -> None:
    for folder in folders:
        if folder is not None and Path(folder).resolve() not in ROOTS:
            ROOTS.append(Path(folder).resolve())


def localize(path: Path) -> Path:
    """An English presentation: <root>/en/<the same path> if that file exists, else the path itself."""
    if current() != EN:
        return Path(path)
    full = Path(path).resolve()
    for root in ROOTS:
        try:
            relative = full.relative_to(root)
        except ValueError:
            continue
        if relative.parts and relative.parts[0] == EN_DIR:
            return Path(path)
        english = root / EN_DIR / relative
        return english if english.is_file() else Path(path)
    return Path(path)


def read(path: Path) -> str:
    return localize(path).read_text(encoding='utf-8')
