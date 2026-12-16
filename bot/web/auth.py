import base64
import binascii
import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl

from fastapi import HTTPException, Request


def telegram_user(init_data: str, token: str, now: float | None = None) -> int:
    """Validate the unmodified Telegram initData; reject ambiguous/expired input."""
    now = time.time() if now is None else now
    pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    data = dict(pairs)
    if len(data) != len(pairs) or 'hash' not in data or not token:
        raise ValueError('Некорректные данные входа')
    signature = data.pop('hash')
    secret = hmac.new(b'WebAppData', token.encode(), hashlib.sha256).digest()
    check = '\n'.join(f'{k}={v}' for k, v in sorted(data.items()))
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise ValueError('Подпись Telegram не прошла проверку')
    age = now - int(data['auth_date'])
    if age < -30 or age > 600:
        raise ValueError('Вход устарел. Откройте приложение заново из Telegram')
    uid = json.loads(data['user'])['id']
    if not isinstance(uid, int) or isinstance(uid, bool) or uid <= 0:
        raise ValueError('Некорректный пользователь')
    return uid


def telegram_language(init_data: str) -> str | None:
    """The language_code of the Telegram user in initData (checked by telegram_user before)."""
    try:
        return json.loads(dict(parse_qsl(init_data, keep_blank_values=True)).get('user', '{}')).get('language_code')
    except (ValueError, AttributeError):
        return None


def request_language(request: Request) -> str:
    """The language for a request: the account's (set by current_user), else the browser's."""
    from bot import i18n
    return i18n.LANG.get() or i18n.detect(request.headers.get('accept-language'))


async def _set_language(settings, uid: int, request: Request) -> None:
    """The account's language for this request (bot.i18n); the first time — the browser's."""
    from bot import i18n
    from bot.db import Database
    db = Database(settings.db_path)
    await db.connect(migrate=False)
    try:
        i18n.LANG.set(await i18n.remember(db, uid, i18n.detect(request.headers.get('accept-language'))))
    except Exception:  # a database without the table (old tests): Russian
        i18n.LANG.set(i18n.RU)
    finally:
        await db.close()


def is_loopback(request: Request) -> bool:
    return (
        request.client is not None
        and request.client.host in {'127.0.0.1', '::1', 'testclient'}
        and request.url.hostname in {'localhost', '127.0.0.1', '::1', 'testserver'}
        and not any(h in request.headers for h in ('forwarded', 'x-forwarded-for', 'x-forwarded-host', 'x-forwarded-proto'))
    )


DOWNLOAD_TTL = 300


def _download_key(settings) -> bytes:
    # A separate key: a download link can never pass as a session cookie, and vice versa.
    return hmac.new(settings.secret.encode(), b'powerguide-download', hashlib.sha256).digest()


def issue_download(uid: int, sid: int, kind: str, settings, now: float | None = None) -> str:
    """Short-lived link for Telegram.WebApp.downloadFile: Telegram fetches it without our cookie."""
    data = {'uid': uid, 'sid': sid, 'kind': kind, 'exp': int(now if now is not None else time.time()) + DOWNLOAD_TTL}
    payload = base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip('=')
    return payload + '.' + hmac.new(_download_key(settings), payload.encode(), hashlib.sha256).hexdigest()


def download_claims(token: str, settings, now: float | None = None) -> dict:
    try:
        payload, signature = token.split('.')
        expected = hmac.new(_download_key(settings), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise ValueError()
        data = json.loads(base64.urlsafe_b64decode(payload + '='*(-len(payload) % 4)))
        if data['exp'] < (time.time() if now is None else now):
            raise ValueError()
        return {'uid': int(data['uid']), 'sid': int(data['sid']), 'kind': str(data['kind'])}
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise HTTPException(404, 'Ссылка на файл устарела. Нажмите «Скачать» ещё раз') from None


CODE_SESSION = 30*86400  # a site login by an invite code: the code is not asked again for a month


def issue_session(uid, settings, *, dev=False, invitation=None, code=None):
    data = {'uid': uid, 'exp': int(time.time())+43200, 'dev': dev}
    if invitation:
        data.update(invite=invitation['id'], exp=min(data['exp'], invitation['expires_at']))
    if code:  # the account is looked up by the code on each request: it may move to Telegram
        data.update(code=code, exp=int(time.time())+CODE_SESSION)
    payload = base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip('=')
    sig = hmac.new(settings.secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return payload + '.' + sig


async def current_user(request: Request):
    settings = request.app.state.settings
    token = request.cookies.get('powerguide_session', '')
    try:
        payload, signature = token.split('.')
        expected = hmac.new(settings.secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise ValueError()
        data = json.loads(base64.urlsafe_b64decode(payload + '='*(-len(payload) % 4)))
        if data['exp'] < time.time():
            raise ValueError()
        uid = int(data['uid'])
        if data.get('code'):
            if data.get('dev') or data.get('invite'):
                raise ValueError()
            from bot.db import Database
            from bot.web.access import code_account
            db = Database(settings.db_path)
            await db.connect(migrate=False)
            try:
                account = await code_account(db, data['code'])
            finally:
                await db.close()
            if account is None:
                raise HTTPException(401, 'Этот код больше не действует. Попросите новый у того, кто его прислал.')
            data['uid'] = account
        elif data.get('invite'):
            if not settings.invites_enabled or uid >= 0 or data.get('dev'):
                raise ValueError()
            from bot.db import Database
            from bot.web.invitations import active_invitation
            db = Database(settings.db_path)
            await db.connect(migrate=False)
            try:
                invitation = await active_invitation(db, identifier=data['invite'], uid=uid)
            finally:
                await db.close()
            if not invitation:
                raise HTTPException(401, 'Приглашение истекло или отключено. Попросите новую ссылку у владельца.')
            data['name'] = invitation['name']
        elif data.get('dev'):
            if not settings.dev_auth or not is_loopback(request) or uid != settings.dev_user_id:
                raise ValueError()
        elif uid not in settings.allowed_ids:
            from bot.db import Database
            from bot.web.access import is_allowed
            db = Database(settings.db_path)
            await db.connect(migrate=False)
            try:
                allowed = await is_allowed(db, settings, uid)  # let in by an invite code, not revoked
            finally:
                await db.close()
            if not allowed:
                raise HTTPException(403, 'Для доступа к ПрезентацИИ нужен инвайт-код.')
        await _set_language(settings, data['uid'], request)
        return data
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise HTTPException(401, 'Войдите по инвайт-коду') from None
