"""Same-origin Mini App API. No model calls are made in HTTP handlers."""
import asyncio
import hashlib
import json
import logging
import mimetypes
import secrets
import shutil
import re
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from bot import i18n, support
from bot.db import Database
from bot.results import editable_slide_kind
from bot.pipeline import (
    AUTOPILOT, DESCRIPTION, MAX_SLIDES, SOURCES_NOTE, SURVEY_CONFIRMED, PLAN, STYLE, STYLE_REF, STYLE_PRESET,
    BACKGROUND, BACKGROUND_ALT, BACKGROUND_ACCEPTED, BACKGROUND_CHOICE,
    BACKGROUND_ATTEMPT, BACKGROUND_COMMENT, RATIO_ANSWER_KEY, SKIPPED_ANSWER,
    user_image_kind, slide_kind, VOLUME_CHOICES, VOLUME_KEY, VOLUME_PRO, volume_choice, volume_choices, volume_pro,
    slide_ceiling,
    USAGE_CHOICES, USAGE_KEY, usage_choice,
    SOURCE_PICTURES, SOURCE_PICTURES_HIDDEN, SOURCE_PICTURES_OFF, OWN_PICTURES, MAX_OWN_PICTURES,
    STYLE_SAMPLE, STYLE_SAMPLE_ALT, STANDARD_ONLY, NEW_TITLE,
)
from bot.source_images import for_slide
from bot.editable.reference import kind_of as reference_kind
from bot.presentation import (refresh_source_pictures, load_pictures, turned_off, hidden_pictures, pool, picture_set, use_picture, all_pictures,
                              move_slide, add_photo_slide, remove_photo_slide, delete_slide, PRO_STUB,
                              to_standard_styles)
import dataclasses
from bot.source_images import short_source
from bot.source_images import SourcePicture
from bot.plan import (plan_slides, parse_slide_edit, replace_slide, missing_data, slide_fields, compose_slide, SLIDE_TYPES,
                      MAX_PHOTO_SLIDES, PHOTO_MIN_WIDTH, PHOTO_MIN_HEIGHT, photo_numbers, photo_problem)
from bot.presets import PresetStore
from bot.questions import QuestionBank
from bot.user_images import UserImage
from bot.web.auth import (current_user, telegram_user, issue_session, is_loopback, issue_download, download_claims,
                           telegram_language, request_language)
from bot.web.settings import WebSettings
from bot.web.retention import drop_replaced
from bot.web.storage import (Conflict, QuotaExceeded, log_event, row, rows, project, latest_job,
                             update_project, enqueue, cancel, result_files)
from bot.web.uploads import source_file, inspect_image, reference_document


class Login(BaseModel):
    init_data: str = Field(max_length=16000)


def english_view(view: dict) -> dict:
    """A project for the app in English: the service's own words (the job's progress and errors, the
    questions, the files, the notes made by the code); the person's texts and the plan stay as they are."""
    if i18n.current() != i18n.EN:
        return view
    tr = i18n.tr
    if not view['title'] or view['title'] == NEW_TITLE:
        view['title'] = tr(NEW_TITLE)
    if view.get('job'):
        view['job'] = {k: tr(v) if isinstance(v, str) else v for k, v in view['job'].items()}
    view['questions'] = [{**q, 'text': tr(q['text']), 'brief': tr(q['brief'])} for q in view['questions']]
    view['files'] = [{**f, 'label': tr(f['label'])} for f in view['files']]
    view['pictures'] = [{**pic, 'source': tr(pic['source'])} for pic in view['pictures']]
    view['slides'] = [{**s, 'reason': tr(s['reason']), 'source': tr(s['source'])} for s in view['slides']]
    view['text_report'] = tr(view['text_report'])
    view['pictures_hidden'] = tr(view['pictures_hidden']) if isinstance(view['pictures_hidden'], str) else view['pictures_hidden']
    return view


class Language(BaseModel):
    lang: Literal['ru', 'en']


class CodeLogin(BaseModel):
    code: str = Field(min_length=1, max_length=40)
    init_data: str = Field(default='', max_length=16000)  # inside Telegram: the code is bound to this account


CODE_REPLIES = {  # the site: why a code did not open the account
    'invalid': (401, 'Код не подошёл. Проверьте его и введите ещё раз.'),
    'used': (403, 'Этот код уже используется другим аккаунтом.'),
    'revoked': (403, 'Этот код больше не действует. Попросите новый у того, кто его прислал.'),
    'limited': (429, 'Слишком много неверных кодов. Попробуйте через час.'),
}
from bot.web.code_commands import ABOUT, REQUEST_CODE_URL


class InvitationLogin(BaseModel):
    token: str = Field(min_length=32, max_length=128)


class ClientEvent(BaseModel):
    kind: Literal['error', 'click']
    detail: str = Field(min_length=1, max_length=200)


class Feedback(BaseModel):
    contact: str = Field(default='', max_length=200)  # optional: without it there is nobody to answer
    text: str = Field(min_length=3, max_length=3000)
    lang: Literal['ru', 'en'] = 'ru'
    website: str = Field(default='', max_length=200)  # hidden in the form: only a robot fills it in


class SupportInvoice(BaseModel):
    stars: int


class CreateProject(BaseModel):
    replace_active: bool = False


SOURCES_CONFIRMED = "sources_confirmed"
log = logging.getLogger(__name__)


class Command(BaseModel):
    revision: int
    action: Literal['save_sources', 'analyze', 'confirm_survey', 'edit_slide', 'accept_plan',
                    'select_style', 'change_background', 'accept_background', 'standard_background', 'generate',
                    'retry', 'cancel', 'deliver', 'delete_image', 'delete_source',
                    'toggle_picture', 'delete_picture', 'set_fit', 'use_picture',
                    'move_slide', 'add_photo_slide', 'remove_photo_slide', 'delete_slide']
    description: str = Field(default='', max_length=20000)
    note: str | None = Field(default=None, max_length=20000)
    source_position: int | None = Field(default=None, ge=1)
    sources_confirmed: bool | None = None
    source_comments: dict[int, Annotated[str, Field(max_length=2000)]] = Field(default_factory=dict, max_length=10)
    ratio: Literal['16:9', '4:3'] = '16:9'
    answers: dict[str, str] = Field(default_factory=dict, max_length=50)
    autopilot: bool = False  # confirm_survey: «Сделать презентацию без вопросов»
    deck: str | None = Field(default=None, max_length=10)  # confirm_survey: «Язык презентации» (i18n.NAMES or auto)
    number: int = Field(default=1, ge=1, le=10)
    text: str = Field(default='', max_length=20000)
    # Slide form (edit_slide): field names are not editable, only their values.
    title: str | None = Field(default=None, max_length=1000)
    slide_type: str | None = Field(default=None, max_length=50)
    content: str | None = Field(default=None, max_length=20000)
    preset: int | None = None
    change: Literal['edit', 'redraw'] = 'edit'  # 'redraw' — the Pro version, refused
    choice: Literal['1', '2'] = '1'
    mode: Literal['standard', 'editable'] = 'standard'
    fit: Literal['cover', 'whole'] = 'cover'
    to: int = Field(default=1, ge=1, le=10)  # move_slide: the slide's new number
    remove: int | None = Field(default=None, ge=1, le=10)  # add_photo_slide in a full plan: the slide to delete
    # Step 1 pictures (toggle_picture, delete_picture): SourcePicture.key and whether to use it.
    picture: str | None = Field(default=None, max_length=64)
    use: bool = True


def create_app(settings: WebSettings | None = None):
    settings = settings or WebSettings.load()

    @asynccontextmanager
    async def lifespan(app):
        db = Database(settings.db_path)
        await db.connect()
        await db.close()
        yield

    app = FastAPI(title='PowerGuide API', version='1.0', lifespan=lifespan)
    from bot.web.body_limit import BodyLimitMiddleware
    app.add_middleware(BodyLimitMiddleware)
    app.state.settings = settings
    login_attempts = defaultdict(deque)
    event_counts = defaultdict(deque)
    from bot.web import feedback
    feedback_limits = feedback.Limits()

    def channel(user):
        """Where the person works: the site (signed in by code) or the mini app in Telegram."""
        return 'dev' if user.get('dev') else 'site' if user.get('code') or user['uid'] < 0 else 'telegram'

    def device(request):
        agent = request.headers.get('user-agent', '')
        system = next((name for name, mark in (('iOS', 'iPhone'), ('iOS', 'iPad'), ('Android', 'Android'), ('Windows', 'Windows'),
                                                ('Mac', 'Macintosh'), ('Linux', 'Linux')) if mark in agent), 'other')
        return ('mobile' if re.search(r'Mobi|Android|iPhone|iPad', agent) else 'desktop') + ' ' + system

    @app.middleware('http')
    async def boundary(request: Request, call_next):
        if request.url.path.startswith('/api/') and request.method not in ('GET', 'HEAD', 'OPTIONS'):
            origin = request.headers.get('origin')
            # A local HTTPS tunnel terminates TLS before forwarding HTTP. Do not
            # trust forwarded identities, but accept HTTPS for this exact Host.
            same_origins = {str(request.base_url).rstrip('/'), 'https://' + request.headers.get('host','')}
            if origin and origin.rstrip('/') not in same_origins:
                return JSONResponse({'detail': i18n.tr('Запрос с другого сайта запрещён', request_language(request))}, status_code=403)
            try:
                if int(request.headers.get('content-length', '0')) > 21_000_000:
                    return JSONResponse({'detail': i18n.tr('Файл больше 20 МБ', request_language(request))}, status_code=413)
            except ValueError:
                return JSONResponse({'detail': i18n.tr('Неверный размер запроса', request_language(request))}, status_code=400)
            if request.url.path.endswith('/uploads'):
                try:
                    await current_user(request)
                except HTTPException as error:
                    return JSONResponse({'detail': i18n.tr(error.detail, request_language(request))}, status_code=error.status_code)
        response = await call_next(request)
        if request.url.path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'same-origin'
        # Only Telegram's web version may show the app in a frame: no clicks stolen by other sites.
        response.headers['Content-Security-Policy'] = "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org"
        return response

    def failure(request, detail, status):
        """The error's text in the request's language (bot.i18n)."""
        return JSONResponse({'detail': i18n.tr(detail, request_language(request))}, status_code=status)

    @app.exception_handler(Conflict)
    async def conflict(request, error):
        return failure(request, str(error), 409)

    @app.exception_handler(QuotaExceeded)
    async def quota(request, error):
        return failure(request, str(error), 429)

    @app.exception_handler(ValueError)
    async def invalid(request, error):
        return failure(request, str(error), 422)

    from fastapi.exception_handlers import http_exception_handler

    @app.exception_handler(HTTPException)
    async def http_error(request, error):
        if isinstance(error.detail, str):
            error = HTTPException(error.status_code, i18n.tr(error.detail, request_language(request)), error.headers)
        return await http_exception_handler(request, error)

    async def database():
        db = Database(settings.db_path)
        await db.connect(migrate=False)
        try:
            yield db
        finally:
            await db.close()

    async def owned(db, sid, user):
        p = await project(db, sid)
        if not p or p['user_id'] != user['uid'] or await db.get_artifact(sid, 'delete_requested') is not None:
            raise HTTPException(404, 'Презентация не найдена')
        return p

    def loopback_auth_guard(request):
        if not settings.dev_auth or not is_loopback(request):
            raise HTTPException(403, 'Локальный вход здесь недоступен')

    def session_response(uid, *, dev=False, invitation=None, code=None, request=None, telegram=False):
        """telegram: the Mini App. In Telegram's web version it is a frame inside web.telegram.org, where a browser
        keeps only a SameSite=None cookie; Partitioned ties it to that one outer site, so no other site can use it
        (requests from other sites are also refused by Origin in boundary)."""
        from bot.web.auth import CODE_SESSION
        response = JSONResponse({'user_id': uid, 'is_dev': dev})
        framed = telegram and not (request is not None and is_loopback(request))
        response.set_cookie('powerguide_session', issue_session(uid, settings, dev=dev, invitation=invitation, code=code),
                            httponly=True, secure=not dev and not (request is not None and is_loopback(request)), samesite='none' if framed else 'lax', max_age=CODE_SESSION if code else 43200, path='/api')
        if framed:  # Starlette knows «partitioned» only on Python 3.14
            name, value = response.raw_headers[-1]
            response.raw_headers[-1] = (name, value + b'; Partitioned')
        return response

    @app.post('/api/v1/auth/code')
    async def code_login(body: CodeLogin, request: Request, db=Depends(database)):
        """The invite code is the account's key: on the site, in any browser, or inside Telegram."""
        from bot.web import access
        address = request.client.host if request.client else 'unknown'
        if body.init_data:  # the Mini App: the code goes to this Telegram account, as in the bot
            try:
                uid = telegram_user(body.init_data, settings.bot_token)
            except (ValueError, KeyError, TypeError):
                raise HTTPException(401, 'Не удалось проверить вход. Откройте приложение заново из Telegram') from None
            await i18n.remember(db, uid, i18n.detect(telegram_language(body.init_data)))
            result = await access.redeem(db, uid, '', body.code)
            await log_event(db, uid, 'login', detail=result, channel='telegram')
            if result != 'ok':
                raise HTTPException(*CODE_REPLIES[result])
            return session_response(uid, request=request, telegram=True)
        result, code = await access.web_login(db, address, body.code)
        await log_event(db, code['account_id'] if code else 0, 'login', detail='ok' if code else result, channel='site')
        if code is None:
            raise HTTPException(*CODE_REPLIES[result])
        return session_response(code['account_id'], code=code['code_hash'], request=request)

    @app.post('/api/v1/auth/invite')
    async def invitation_login(body: InvitationLogin, request: Request, db=Depends(database)):
        if not settings.invites_enabled:
            raise HTTPException(403, 'Вход по приглашениям отключён')
        # A guest session is only issued over HTTPS; loopback HTTP is for tests.
        if request.url.scheme != 'https' and not (is_loopback(request) or request.headers.get('x-forwarded-proto') == 'https'):
            raise HTTPException(403, 'Откройте приглашение по HTTPS-ссылке')
        key = ('invite', request.client.host if request.client else 'unknown')
        attempts, now = login_attempts[key], time.monotonic()
        while attempts and attempts[0] < now-60:
            attempts.popleft()
        if len(attempts) >= 20:
            raise HTTPException(429, 'Слишком много попыток входа. Попробуйте через минуту.')
        attempts.append(now)
        from bot.web.invitations import active_invitation
        invitation = await active_invitation(db, token=body.token)
        if not invitation:
            raise HTTPException(401, 'Приглашение истекло или отключено. Попросите новую ссылку у владельца.')
        return session_response(invitation['user_id'], invitation=invitation)

    @app.get('/api/v1/config')
    async def config(request: Request):
        return {'dev_login': settings.dev_auth and is_loopback(request),
                'modes': [m for m, enabled in [('standard', settings.standard_enabled), ('editable', settings.editable_enabled)] if enabled],
                'max_slides': MAX_SLIDES, 'max_photo_slides': MAX_PHOTO_SLIDES, 'photo_min': [PHOTO_MIN_WIDTH, PHOTO_MIN_HEIGHT], 'request_code_url': REQUEST_CODE_URL, 'slide_types': list(SLIDE_TYPES),
                'pro_message': i18n.tr(PRO_STUB, request_language(request)), 'volume_choices': list(volume_choices()), 'volume_pro': VOLUME_PRO, 'usage_choices': list(USAGE_CHOICES),
                'support': {'paypal': support.PAYPAL_URL, 'stars': list(support.STARS)},
                'about': i18n.tr(ABOUT, request_language(request)), 'lang': request_language(request)}

    @app.post('/api/v1/feedback')
    async def send_feedback(body: Feedback, request: Request, db=Depends(database)):
        """The form at /contact.html, open to everybody: the message goes to Telegram (bot.web.feedback)."""
        contact, text = ' '.join(body.contact.split()), body.text.strip()
        if len(text) < 3:
            raise HTTPException(422, 'Напишите ваш вопрос.')
        if body.website:
            return {'ok': True}
        if not feedback_limits.allow(request.client.host if request.client else 'unknown'):
            raise HTTPException(429, 'Слишком много сообщений. Попробуйте через час.')
        sent = False
        if settings.bot_token:
            from aiogram import Bot
            async with Bot(settings.bot_token).context() as bot:
                sent = await feedback.send(db, bot, contact, text, body.lang)
        if not sent:
            raise HTTPException(503, 'Не удалось отправить сообщение. Попробуйте ещё раз.')
        return {'ok': True}

    @app.post('/api/v1/support/invoice')
    async def support_invoice(body: SupportInvoice, user=Depends(current_user)):
        """«Поддержать проект» in the Mini App: a Stars invoice link for Telegram.WebApp.openInvoice."""
        if body.stars not in support.STARS or not settings.bot_token:
            raise HTTPException(422, 'Такой суммы нет')
        from aiogram import Bot
        bot = Bot(settings.bot_token)
        from bot.i18n_bot import TranslateMiddleware
        bot.session.middleware(TranslateMiddleware(settings.db_path))  # the invoice in the person's language
        try:
            return {'url': await bot.create_invoice_link(**support.invoice(body.stars))}
        finally:
            await bot.session.close()

    @app.post('/api/v1/auth/telegram')
    async def login(body: Login, request: Request, db=Depends(database)):
        key = request.client.host if request.client else 'unknown'
        attempts = login_attempts[key]
        now = time.monotonic()
        while attempts and attempts[0] < now-60:
            attempts.popleft()
        if len(attempts) >= 20:
            raise HTTPException(429, 'Слишком много попыток входа')
        attempts.append(now)
        try:
            uid = telegram_user(body.init_data, settings.bot_token)
        except (ValueError, KeyError, TypeError):
            raise HTTPException(401, 'Не удалось проверить вход. Откройте приложение заново из Telegram') from None
        await i18n.remember(db, uid, i18n.detect(telegram_language(body.init_data)))
        from bot.web.access import is_allowed
        if not await is_allowed(db, settings, uid):
            await log_event(db, uid, 'login', detail='no_code', channel='telegram')
            raise HTTPException(403, 'Для доступа к ПрезентацИИ нужен инвайт-код.')
        return session_response(uid, telegram=True)

    @app.post('/api/v1/auth/dev')
    async def dev_login(request: Request):
        loopback_auth_guard(request)
        return session_response(settings.dev_user_id, dev=True)

    @app.post('/api/v1/auth/logout')
    async def logout():
        response = JSONResponse({'ok': True})
        response.delete_cookie('powerguide_session', path='/api')
        return response

    @app.get('/api/v1/me')
    async def me(request: Request, user=Depends(current_user), db=Depends(database)):
        from bot.web.access import limits, slide_limit
        # The app asks /me when it opens: one 'open' per person per 30 minutes — visits and returns.
        if not await row(db, "SELECT 1 FROM events WHERE user_id=? AND kind='open' AND created_at>datetime('now','-30 minutes')", (user['uid'],)):
            await log_event(db, user['uid'], 'open', detail=device(request), channel=channel(user))
        found = await limits(db, settings, user['uid'])
        slides = await slide_limit(db, settings, user['uid'])
        return {'user_id': user['uid'], 'is_dev': user.get('dev', False), 'is_guest': bool(user.get('invite')),
                'name': user.get('name', ''), 'telegram': user['uid'] > 0 and not user.get('dev'),
                'generations_left': found['left'], 'generations_limit': found['limit'],
                'slide_limit': slides, 'volume_choices': list(volume_choices(slides)), 'volume_pro': volume_pro(slides),
                'lang': i18n.current()}

    @app.post('/api/v1/events', status_code=204)
    async def client_event(body: ClientEvent, user=Depends(current_user), db=Depends(database)):
        """What only the page knows: an error shown to the person, a button pressed. At most 30 a minute."""
        counts, now = event_counts[user['uid']], time.monotonic()
        while counts and counts[0] < now-60:
            counts.popleft()
        if len(counts) < 30:
            counts.append(now)
            await log_event(db, user['uid'], body.kind, detail=body.detail, channel=channel(user))

    @app.post('/api/v1/language')
    async def language(body: Language, user=Depends(current_user), db=Depends(database)):
        """The RU/EN switch: the interface and the new presentations (bot.i18n), the same in the bot."""
        await i18n.choose(db, user['uid'], body.lang)
        await log_event(db, user['uid'], 'language', detail=body.lang, channel=channel(user))
        return {'lang': body.lang}

    async def view(db, p):
        sid = p['id']
        a = await db.get_artifacts(sid)
        job = await latest_job(db, sid)
        busy = bool(job and job['status'] in ('queued', 'running'))
        slides = plan_slides(a.get(PLAN.kind, ''))
        missing, general = missing_data(a.get(PLAN.kind, ''))
        files = await result_files(db, sid)
        root = f'/api/v1/projects/{sid}'
        stage = p['stage'] if p['origin'] == 'miniapp' else 'chat'
        if p['status'] == 'completed':
            stage = 'complete'
        if p['status'] == 'cancelled':
            stage = 'cancelled'
        actions = []
        if p['status'] == 'in_progress' and p['origin'] == 'miniapp' and not busy:
            actions = {'sources': ['save_sources','analyze','delete_source','toggle_picture','delete_picture'], 'survey': ['confirm_survey'],
                       'plan': ['edit_slide','delete_image','set_fit','use_picture','move_slide','add_photo_slide','remove_photo_slide','delete_slide','accept_plan'], 'style': ['select_style'],
                       'background': ['change_background','accept_background','standard_background'], 'mode': ['generate']}.get(stage, [])
        if job and job['status'] in ('failed', 'interrupted'):
            if (p['origin'] == 'miniapp' and p['status'] == 'in_progress') or (p['status'] == 'completed' and job['action']=='deliver'):
                actions = ['deliver'] if job['action'] == 'deliver' else ['retry']
                if job['action'] == 'background_change':
                    actions += ['accept_background', 'standard_background']
                if job['action'] == 'generate' and a.get('generation_mode') == 'editable' and settings.standard_enabled:
                    actions.append('generate')
            from bot.web.access import OUT_OF_GENERATIONS
            if job['error'] == OUT_OF_GENERATIONS:  # the code's budget is spent: nothing to repeat
                actions = []
        previews = []
        for n in slides:  # pictures of the finished slides: the editable mode's or the standard one's
            kind = next((k for k in (editable_slide_kind(n), slide_kind(n)) if a.get(k)), None)
            if kind:
                previews.append({'number': n, 'url': root+f'/assets/{kind}'})
        sources = await db.get_source_files(sid)
        off = turned_off(a)
        # Every picture: the user's own and all the candidates; «use» marks the set the model gets
        # for the plan (chosen by meaning, not turned off); any of them may be put on a slide by hand.
        own_set, found_set = picture_set(a)
        in_set = {pic.key for pic in own_set + found_set} - off
        own_keys = {pic.key for pic in load_pictures(a.get(OWN_PICTURES))}
        pictures = [{'key': pic.key, 'url': root+f'/pictures/{pic.key}', 'source': short_source(pic.source), 'width': pic.width,
                     'height': pic.height, 'own': pic.key in own_keys, 'use': pic.key in in_set}
                    for pic in all_pictures(a) if pic.key]
        by_path = {pic.path: pic.key for pic in all_pictures(a)}
        job_view = {k: job[k] for k in ('id','action','status','progress','error')} if job else None
        if busy:  # «Это займёт 2–5 мин», past the upper bound — the delay line
            from bot import chat_feed
            queue = (await chat_feed.queue_wait(db, settings.concurrency, job['id'], job['action'])
                     if job['status'] == 'queued' and job['action'] != 'deliver' else None)
            job_view.update(chat_feed.job_estimate(job['action'], job.get('started_at') or job['created_at'],
                                                   await chat_feed.estimate(db, sid, job['action']), queue))

        autopilot_minutes = None
        if stage == 'survey':  # «Сделать презентацию без вопросов»: plan + slides, and the queue if it is full
            from bot import chat_feed
            lo, hi = map(sum, zip(await chat_feed._usual(db, 'plan'), await chat_feed._usual(db, 'generate')))
            with suppress(Exception):
                if queue := await chat_feed.queue_wait(db, settings.concurrency):
                    lo, hi = lo + queue[1], hi + queue[2]
            autopilot_minutes = [lo, hi]

        def slide_image(n):
            if user_image_kind(n) not in a:
                return {'image': None, 'caption': '', 'source': None, 'fit': None, 'reason': None, 'picture': None,
                        'width': None, 'height': None}
            image = UserImage.from_json(a[user_image_kind(n)])
            # The address names the slide, not the picture: the version makes the browser load the new one
            # after a slide is moved or its picture replaced.
            version = hashlib.sha1(image.path.encode()).hexdigest()[:10]
            return {'image': root+f'/assets/{user_image_kind(n)}?v={version}', 'caption': image.caption or '', 'source': short_source(image.source),
                    'fit': image.fit, 'reason': image.reason, 'picture': by_path.get(image.path),
                    'width': image.width, 'height': image.height}
        return english_view({
            'id': sid, 'number': p.get('number') or sid, 'title': p['title'] or NEW_TITLE,
            'origin': p['origin'], 'status': p['status'], 'stage': stage, 'revision': p['revision'],
            'created_at': p['created_at'], 'description': a.get(DESCRIPTION, ''), 'note': a.get(SOURCES_NOTE, ''),
            'deck': {'detected': i18n.request_language(a.get(DESCRIPTION), p.get('lang')), 'chosen': a.get(i18n.DECK_CHOICE)},
            'answers': (answers := await db.get_answers(sid)), 'max_slides': slide_ceiling(answers), 'questions': [{'key': q.key, 'text': q.text, 'brief': q.label} for q in QuestionBank(settings.questions_path).load().questions],
            'sources': [{'position': f.position, 'name': f.name, 'comment': f.comment} for f in sources],
            'sources_confirmed': a.get(SOURCES_CONFIRMED) == str(len(sources)),
            'pictures': pictures, 'pictures_hidden': hidden_pictures(a),
            'slides': [{'number': n, 'text': text, **vars(slide_fields(text)), 'missing': missing.get(n, []),
                        **slide_image(n)} for n, text in slides.items()],
            'notes': general, 'job': job_view, 'autopilot_minutes': autopilot_minutes,
            'busy': busy, 'actions': actions,
            # Only the background is agreed on: no sample slide, no fonts.
            'backgrounds': [{'choice': choice, 'url': root+f'/assets/{kind}'}
                            for choice, kind in [('1',BACKGROUND),('2',BACKGROUND_ALT)] if a.get(kind)],
            'can_change_background': BACKGROUND_ATTEMPT not in a,
            'standard_only': STANDARD_ONLY in a,  # after «Выбрать стандартный»: styles 1–6 only
            'reference': root+'/assets/'+STYLE_REF if a.get(STYLE_REF) else None,
            'reference_kind': reference_kind(a[STYLE_REF]) if a.get(STYLE_REF) else None,
            'reference_name': a.get('style_ref_name', ''),
            'mode': a.get('generation_mode'), 'files': [{'kind': k,'label': v['label'],'url': root+'/files/'+k} for k,v in files.items() if Path(v['path']).is_file()],
            'previews': previews,
            'text_report': a.get('text_report', ''),
        })

    @app.get('/api/v1/projects')
    async def projects(user=Depends(current_user), db=Depends(database)):
        ps = await rows(db, "SELECT * FROM sessions WHERE user_id=? AND NOT EXISTS (SELECT 1 FROM artifacts WHERE session_id=sessions.id AND kind='delete_requested') ORDER BY id DESC", (user['uid'],))
        return [{'id': p['id'], 'number': p.get('number') or p['id'], 'title': i18n.tr(p['title'] or NEW_TITLE) if not p['title'] else p['title'], 'status': p['status'], 'origin': p['origin'], 'created_at': p['created_at']} for p in ps]

    @app.post('/api/v1/projects', status_code=201)
    async def create(body: CreateProject, user=Depends(current_user), db=Depends(database)):
        async with db.transaction():
            previous = await db.get_active_session(user['uid'])
            if previous:
                if not body.replace_active:
                    raise Conflict('Есть активная презентация. Подтвердите её отмену перед созданием новой.')
                await cancel(db, previous)
            from bot.web.access import can_start, OUT_OF_GENERATIONS
            if not await can_start(db, settings, user['uid']):
                raise QuotaExceeded(OUT_OF_GENERATIONS)
            sid = await db.start_session(user['uid'])
            await update_project(db, sid, origin='miniapp', stage='sources', waiting_for='source_files')
            if user.get('dev') or user.get('invite') or user['uid'] < 0:  # no Telegram chat to send to
                await db.save_artifact(sid, 'notification_disabled', '1')
        return await view(db, await project(db, sid))

    @app.get('/api/v1/projects/{sid}')
    async def get_project(sid: int, user=Depends(current_user), db=Depends(database)):
        return await view(db, await owned(db, sid, user))

    async def editable(db, p, revision=None):
        if p['origin'] != 'miniapp':
            raise Conflict('Продолжите эту презентацию в чате бота')
        if p['status'] != 'in_progress':
            raise Conflict('Презентация уже завершена или отменена')
        if revision is not None and p['revision'] != revision:
            raise Conflict('Проект изменился. Обновите экран и повторите действие.')
        job = await latest_job(db, p['id'])
        if job and job['status'] in ('queued', 'running'):
            raise Conflict('Работа уже идёт. Дождитесь завершения шага.')

    @app.post('/api/v1/projects/{sid}/commands')
    async def command(sid: int, body: Command, user=Depends(current_user), db=Depends(database)):
        removed_path = None
        removed_image = None
        async with db.transaction():
            p = await owned(db, sid, user)
            if body.action == 'cancel':
                if p['origin'] != 'miniapp':
                    raise Conflict('Отмените эту презентацию в чате или при создании новой')
                await cancel(db, sid)
            elif body.action == 'deliver':
                if p['status'] != 'completed' or user.get('dev') or user.get('invite') or user['uid'] < 0:
                    raise Conflict('Отправка доступна для готовой презентации участника Telegram')
                await enqueue(db, sid, 'deliver', settings)
            else:
                await editable(db, p, body.revision)
                a = await db.get_artifacts(sid)
                job = await latest_job(db, sid)
                failed = job and job['status'] in ('failed', 'interrupted')
                action, stage = body.action, p['stage']
                if failed and action not in ('retry','generate','accept_background','standard_background'):
                    raise Conflict('Сначала продолжите прерванный шаг')
                async def queue(name):
                    await enqueue(db, sid, name, settings)

                async def background_accepted():
                    # With one enabled mode there is nothing to choose: generation starts now.
                    modes = [m for m, on in (('editable', settings.editable_enabled), ('standard', settings.standard_enabled)) if on]
                    if len(modes) == 1:
                        await db.save_artifact(sid, 'generation_mode', modes[0], 'user')
                        await queue('generate')
                        await update_project(db, sid, stage='generating', waiting_for=None)
                    else:
                        await update_project(db, sid, stage='mode', waiting_for='generation_mode')
                if action in ('save_sources','analyze') and stage == 'sources':
                    if not body.description.strip():
                        raise ValueError('Опишите, о чём будет презентация')
                    if body.source_comments or body.sources_confirmed is not None:
                        positions = {source.position for source in await db.get_source_files(sid)}
                        if body.source_comments.keys() - positions:
                            raise ValueError('Файл для комментария не найден')
                        if body.source_comments:
                            await db.save_source_comments(sid, body.source_comments)
                        if body.sources_confirmed:
                            await db.save_artifact(sid, SOURCES_CONFIRMED, str(len(positions)), 'user')
                        elif body.sources_confirmed is False:
                            await db.delete_artifact(sid, SOURCES_CONFIRMED)
                    await db.save_artifact(sid, DESCRIPTION, body.description.strip(), 'user')
                    if body.note is not None:
                        await db.save_artifact(sid, SOURCES_NOTE, body.note.strip(), 'user')
                    await db.save_answer(sid, RATIO_ANSWER_KEY, 'Формат слайдов', body.ratio)
                    if action == 'analyze':
                        await queue('analyze')
                elif action == 'delete_source' and stage == 'sources':
                    sources = await db.get_source_files(sid)
                    source = next((f for f in sources if f.position == body.source_position), None)
                    if source is None:
                        raise ValueError('Исходный файл не найден')
                    await db.delete_source_file(sid, source.position)
                    removed_path = source.path
                    if len(sources) > 1 and a.get(SOURCES_CONFIRMED) == str(len(sources)):
                        await db.save_artifact(sid, SOURCES_CONFIRMED, str(len(sources) - 1), 'user')
                    else:
                        await db.delete_artifact(sid, SOURCES_CONFIRMED)
                elif action == 'toggle_picture' and stage == 'sources':
                    if body.picture not in {pic.key for pic in load_pictures(a.get(SOURCE_PICTURES))}:
                        raise ValueError('Изображение не найдено')
                    off = turned_off(a) - {body.picture} if body.use else turned_off(a) | {body.picture}
                    await db.save_artifact(sid, SOURCE_PICTURES_OFF, json.dumps(sorted(off)), 'user')
                elif action == 'delete_picture' and stage == 'sources':
                    own = load_pictures(a.get(OWN_PICTURES))
                    picture = next((pic for pic in own if pic.key == body.picture), None)
                    if picture is None:
                        raise ValueError('Изображение не найдено')
                    await db.save_artifact(sid, OWN_PICTURES, json.dumps([pic.to_dict() for pic in own if pic is not picture], ensure_ascii=False), 'user')
                    removed_path = Path(picture.path)
                elif action == 'confirm_survey' and stage == 'survey':
                    questions = QuestionBank(settings.questions_path).load().questions
                    valid = {q.key for q in questions}
                    if set(body.answers)-valid or any(len(v)>10000 for v in body.answers.values()):
                        raise ValueError('Неверные ответы опросника')
                    from bot.web.access import slide_limit
                    volume = volume_choice(body.answers.get(VOLUME_KEY), await slide_limit(db, settings, user['uid']))
                    if volume is None:
                        raise ValueError('Выберите объём презентации')
                    usage = usage_choice(body.answers.get(USAGE_KEY)) or USAGE_CHOICES[0]  # no answer: for a talk
                    for q in questions:
                        answer = volume if q.key == VOLUME_KEY else usage if q.key == USAGE_KEY else body.answers.get(q.key,'').strip() or SKIPPED_ANSWER
                        await db.save_answer(sid, q.key, q.text, answer)
                    if body.deck is not None and body.deck not in i18n.NAMES and body.deck != i18n.AUTO:
                        raise ValueError('Неизвестный язык презентации')
                    if body.deck and body.deck != i18n.request_language(a.get(DESCRIPTION), p.get('lang')):
                        await db.save_artifact(sid, i18n.DECK_CHOICE, body.deck, 'user')
                    if body.autopilot:
                        await db.save_artifact(sid, AUTOPILOT, '', 'user')
                    await db.save_artifact(sid, SURVEY_CONFIRMED, '', 'user')
                    await queue('plan')
                elif action == 'edit_slide' and stage == 'plan':
                    if body.number not in plan_slides(a[PLAN.kind]):
                        raise ValueError('Слайд не найден')
                    photo = body.number in photo_numbers(a[PLAN.kind])  # a photo slide stays one
                    if body.title is not None or body.slide_type is not None or body.content is not None:
                        text = compose_slide(body.title or '', body.slide_type or '', body.content or '', body.number, photo)
                    else:
                        text = parse_slide_edit(body.text, body.number, photo)
                    await db.save_artifact(sid, PLAN.kind, replace_slide(a[PLAN.kind], body.number, text), 'user')
                elif action == 'delete_image' and stage == 'plan':
                    if body.number in photo_numbers(a[PLAN.kind]):
                        raise ValueError('Это фото-слайд: уберите его целиком')
                    await db.delete_artifact(sid, user_image_kind(body.number))
                    removed_image = a.get(user_image_kind(body.number))
                elif action == 'set_fit' and stage == 'plan':
                    if user_image_kind(body.number) not in a:
                        raise ValueError('У слайда нет изображения')
                    image = UserImage.from_json(a[user_image_kind(body.number)])
                    await db.save_artifact(sid, user_image_kind(body.number), dataclasses.replace(image, fit=body.fit).to_json(), 'user')
                elif action == 'use_picture' and stage == 'plan':
                    await use_picture(db, sid, body.number, body.picture, body.fit)
                elif action == 'move_slide' and stage == 'plan':
                    await move_slide(db, sid, body.number, body.to)
                elif action == 'add_photo_slide' and stage == 'plan':
                    await add_photo_slide(db, sid, body.number, body.remove)
                elif action == 'delete_slide' and stage == 'plan':
                    await delete_slide(db, sid, body.number)
                elif action == 'remove_photo_slide' and stage == 'plan':
                    await remove_photo_slide(db, sid, body.number)
                elif action == 'accept_plan' and stage == 'plan':
                    untyped = [n for n, text in plan_slides(a[PLAN.kind]).items() if not slide_fields(text).type]
                    if untyped:
                        raise ValueError('Выберите тип для слайдов: ' + ', '.join(map(str, untyped)))
                    await db.save_artifact(sid, 'slide_images_done', '', 'user')
                    await update_project(db, sid, stage='style', waiting_for='style_ref')
                elif action == 'select_style' and stage == 'style':
                    if body.preset is not None:
                        preset = PresetStore(settings.presets_dir).get(body.preset)
                        if not preset:
                            raise ValueError('Стиль больше недоступен')
                        await db.save_artifact(sid, STYLE_PRESET, str(preset.number), 'user')
                        await db.save_artifact(sid, STYLE, preset.style, 'preset')
                        await db.save_artifact(sid, BACKGROUND, str(preset.background), 'preset')
                        await db.save_artifact(sid, BACKGROUND_ACCEPTED, '', 'user')
                        await background_accepted()
                    else:
                        if STANDARD_ONLY in a:
                            raise ValueError('Выберите один из готовых стилей')
                        if STYLE_REF not in a:
                            await db.save_artifact(sid, STYLE_REF, '', 'user')
                        await queue('background')
                elif action == 'change_background' and stage == 'background' and BACKGROUND_ATTEMPT not in a:
                    if body.change == 'edit' and not body.text.strip():
                        raise ValueError('Опишите, что изменить в фоне')
                    if body.change == 'redraw':
                        raise ValueError(f'Новый фон с нуля — в Pro-версии. {PRO_STUB}.')
                    await db.save_artifact(sid, BACKGROUND_ATTEMPT, body.change, 'user')
                    await db.save_artifact(sid, BACKGROUND_COMMENT, body.text.strip(), 'user')
                    await queue('background_change')
                elif action == 'accept_background' and stage == 'background':
                    if body.choice == '2' and BACKGROUND_ALT not in a:
                        raise ValueError('Второго фона ещё нет')
                    await db.save_artifact(sid, BACKGROUND_CHOICE, body.choice, 'user')
                    await db.save_artifact(sid, BACKGROUND_ACCEPTED, '', 'user')
                    await db.conn.execute("UPDATE presentation_jobs SET status='superseded' WHERE session_id=? AND action='background_change' AND status IN ('failed','interrupted')", (sid,))
                    await background_accepted()
                elif action == 'standard_background' and stage == 'background':
                    # Back to the prepared styles only: a new reference or «Подобрать автоматически»
                    # would draw again, without end.
                    await to_standard_styles(db, sid)
                    await db.conn.execute("UPDATE presentation_jobs SET status='superseded' WHERE session_id=? AND action IN ('background','background_change') AND status IN ('failed','interrupted')", (sid,))
                    await update_project(db, sid, stage='style', waiting_for='style_preset')
                elif action == 'generate' and (stage == 'mode' or (failed and job['action']=='generate' and a.get('generation_mode')=='editable' and body.mode=='standard')):
                    if (body.mode == 'editable' and not settings.editable_enabled) or (body.mode == 'standard' and not settings.standard_enabled):
                        raise ValueError('Этот режим отключён')
                    await db.save_artifact(sid, 'generation_mode', body.mode, 'user')
                    await queue('generate')
                elif action == 'retry' and failed and job['action'] != 'deliver':
                    await queue(job['action'])
                else:
                    raise Conflict('Это действие сейчас недоступно')
                await update_project(db, sid, stage=(await project(db, sid))['stage'])
        if removed_path is not None:
            session_dir = settings.files_dir.resolve() / str(sid)
            if any(removed_path.resolve().is_relative_to(session_dir / name) for name in ('sources', 'own-pictures')):
                try:
                    removed_path.unlink(missing_ok=True)
                except OSError:
                    log.warning('Could not remove detached source file for project %s', sid, exc_info=True)
        if removed_image:
            await drop_replaced(db, sid, settings.files_dir, UserImage.from_json(removed_image).path)
        if body.action == 'delete_source':
            await refresh_source_pictures(db, sid, settings.files_dir / str(sid))
        return await view(db, await project(db, sid))

    @app.get('/api/v1/presets')
    async def presets(user=Depends(current_user)):
        return [{'number': p.number, 'preview': f'/api/v1/presets/{p.number}/preview'} for p in PresetStore(settings.presets_dir).load()]

    @app.get('/api/v1/presets/{number}/preview')
    async def preset_preview(number: int, user=Depends(current_user)):
        preset = PresetStore(settings.presets_dir).get(number)
        if not preset:
            raise HTTPException(404)
        return FileResponse(preset.preview, media_type='image/jpeg')

    @app.post('/api/v1/projects/{sid}/uploads')
    async def upload(sid: int, kind: Literal['source','reference','slide','picture'], revision: int,
                     number: int = 1, caption: str = '', file: UploadFile = File(...),
                     user=Depends(current_user), db=Depends(database)):
        p = await owned(db, sid, user)
        await editable(db, p, revision)
        target_stage = {'source':'sources','reference':'style','slide':'plan','picture':'sources'}[kind]
        if p['stage'] != target_stage:
            raise Conflict('Загрузка на этом шаге уже завершена')
        if kind == 'reference' and await db.get_artifact(sid, STANDARD_ONLY) is not None:
            raise ValueError('Выберите один из готовых стилей')
        if kind == 'slide' and (number not in plan_slides((await db.get_artifacts(sid)).get(PLAN.kind,'')) or len(caption)>100):
            raise ValueError('Неверный слайд или подпись длиннее 100 символов')
        chunks, size = [], 0
        document = kind == 'reference' and Path(file.filename or '').suffix.lower() in ('.pdf', '.pptx')
        limit = 20_000_000 if kind=='source' or document else 10_000_000
        try:
            while chunk := await file.read(1024*1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f'Файл больше {limit//1_000_000} МБ')
                chunks.append(chunk)
        finally:
            await file.close()
        data = b''.join(chunks)
        if not data:
            raise ValueError('Файл пустой')
        folder = settings.files_dir / str(sid)
        if kind == 'source':
            from bot.config import _find_libreoffice
            import os
            source = await source_file(folder/'sources', file.filename or 'file', data, os.getenv('LIBREOFFICE_PATH') or _find_libreoffice())
            path = source.path
            from bot.source_limits import over_limit
            existing = [(f.path, f.text) for f in await db.get_source_files(sid)]
            if (reason := await asyncio.to_thread(over_limit, existing + [(source.path, source.text)])):
                source.path.unlink(missing_ok=True)
                raise ValueError(f'Файл не принят: {reason}. Больший объём — в Pro-версии. {PRO_STUB}.')
        elif document:
            path = await reference_document(folder, file.filename or 'reference', data)
        else:
            dimensions, suffix = await asyncio.to_thread(inspect_image, data)
            if kind == 'picture':  # like the pictures taken from the sources: shorter side at most 1000 px
                data, suffix, *dimensions = await asyncio.to_thread(for_slide, data)
            target = folder / 'own-pictures' if kind == 'picture' else folder
            target.mkdir(parents=True, exist_ok=True)
            path = target / (secrets.token_hex(16)+suffix)
            path.write_bytes(data)
        replaced = None
        try:
            async with db.transaction():
                p = await owned(db, sid, user)
                await editable(db, p, revision)
                if p['stage'] != target_stage:
                    raise Conflict('Шаг уже изменился')
                if kind in ('reference', 'slide'):
                    replaced = await db.get_artifact(sid, STYLE_REF if kind == 'reference' else user_image_kind(number))
                if kind == 'source':
                    if len(await db.get_source_files(sid)) >= 10:
                        raise ValueError('Можно загрузить не более 10 файлов')
                    await db.add_source_file(sid, source)
                elif kind == 'reference':
                    await db.save_artifact(sid, STYLE_REF, str(path), 'user')
                    await db.save_artifact(sid, 'style_ref_name', Path(file.filename or '').name[:100], 'user')
                elif kind == 'picture':
                    own = load_pictures(await db.get_artifact(sid, OWN_PICTURES))
                    if len(own) >= MAX_OWN_PICTURES:
                        raise ValueError(f'Можно добавить не более {MAX_OWN_PICTURES} своих изображений')
                    n = max((int(pic.id[1:]) for pic in own), default=0) + 1
                    name = Path(file.filename or 'изображение').name[:100]
                    own.append(SourcePicture(f'u{n}', str(path), *dimensions, f'ваше изображение «{name}»', path.stem[:16]))
                    await db.save_artifact(sid, OWN_PICTURES, json.dumps([pic.to_dict() for pic in own], ensure_ascii=False), 'user')
                else:
                    if number in photo_numbers(await db.get_artifact(sid, PLAN.kind) or '') and (problem := photo_problem(*dimensions)):
                        raise ValueError(problem)
                    await db.save_artifact(sid, user_image_kind(number), UserImage(str(path), *dimensions, caption or None).to_json(), 'user')
                await update_project(db, sid, stage=p['stage'])
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        if replaced:
            await drop_replaced(db, sid, settings.files_dir, replaced if kind == 'reference' else UserImage.from_json(replaced).path)
        if kind == 'source':
            await refresh_source_pictures(db, sid, folder)
        return await view(db, await project(db, sid))

    def safe_path(path, sid, *, preset=False):
        p = Path(path).resolve()
        roots = [settings.files_dir.resolve()/str(sid)]
        if preset:
            roots.append(settings.presets_dir.resolve())
        if not any(p.is_relative_to(root) for root in roots) or not p.is_file():
            raise HTTPException(404, 'Файл не найден')
        return p

    @app.get('/api/v1/projects/{sid}/assets/{kind}')
    async def asset(sid: int, kind: str, user=Depends(current_user), db=Depends(database)):
        await owned(db, sid, user)
        allowed = {BACKGROUND, BACKGROUND_ALT, STYLE_REF, STYLE_SAMPLE, STYLE_SAMPLE_ALT} | {user_image_kind(n) for n in range(1,11)} | {slide_kind(n) for n in range(1,11)} | {editable_slide_kind(n) for n in range(1,11)}
        if kind not in allowed:
            raise HTTPException(404)
        value = await db.get_artifact(sid, kind)
        if not value:
            raise HTTPException(404)
        if kind.startswith('user_image_'):
            value = UserImage.from_json(value).path
        path = safe_path(value, sid, preset=kind in (BACKGROUND,BACKGROUND_ALT))
        return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0])

    @app.get('/api/v1/projects/{sid}/pictures/{key}')
    async def picture(sid: int, key: str, user=Depends(current_user), db=Depends(database)):
        await owned(db, sid, user)
        a = await db.get_artifacts(sid)
        found = next((pic for pic in all_pictures(a)
                      if pic.key and pic.key == key), None)
        if found is None:
            raise HTTPException(404)
        path = safe_path(found.path, sid)
        return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0])

    async def result_path(db, sid, kind, user):
        p = await owned(db, sid, user)
        outputs = await result_files(db, sid)
        if kind not in outputs or p['status'] != 'completed':
            raise HTTPException(404)
        return safe_path(outputs[kind]['path'], sid)

    @app.get('/api/v1/projects/{sid}/files/{kind}')
    async def download(sid: int, kind: str, user=Depends(current_user), db=Depends(database)):
        path = await result_path(db, sid, kind, user)
        await log_event(db, user['uid'], 'download', sid, kind, 'site' if channel(user) != 'telegram' else 'telegram')
        return FileResponse(path, filename='PowerGuide'+path.suffix, content_disposition_type='attachment')

    @app.post('/api/v1/projects/{sid}/files/{kind}/link')
    async def download_link(sid: int, kind: str, user=Depends(current_user), db=Depends(database)):
        """Telegram.WebApp.downloadFile: the Telegram app downloads the URL itself, without
        the session cookie, so it gets a signed link that works for a few minutes."""
        path = await result_path(db, sid, kind, user)
        token = issue_download(user['uid'], sid, kind, settings)
        return {'path': '/api/v1/downloads/'+token, 'file_name': 'PowerGuide'+path.suffix}

    @app.get('/api/v1/downloads/{token}')
    async def signed_download(token: str, db=Depends(database)):
        claims = download_claims(token, settings)
        path = await result_path(db, claims['sid'], claims['kind'], {'uid': claims['uid']})
        await log_event(db, claims['uid'], 'download', claims['sid'], claims['kind'], 'telegram')
        # Headers recommended by Telegram for downloadFile (web clients fetch it cross-origin).
        return FileResponse(path, filename='PowerGuide'+path.suffix, content_disposition_type='attachment',
                            headers={'Access-Control-Allow-Origin': 'https://web.telegram.org'})

    @app.delete('/api/v1/projects/{sid}', status_code=204)
    async def delete(sid: int, user=Depends(current_user), db=Depends(database)):
        async with db.transaction():
            await owned(db, sid, user)
            await cancel(db, sid)
            await db.save_artifact(sid, 'delete_requested', '1')
        await log_event(db, user['uid'], 'delete', sid, channel=channel(user))
        from bot.web.storage import cleanup_deleted
        from bot.filelock import lock as file_lock
        with settings.db_path.with_suffix('.worker.lock').open('a') as lock:
            try:
                file_lock(lock, blocking=False)
            except BlockingIOError:
                pass  # Live worker removes the files after its task has stopped.
            else:
                await cleanup_deleted(db, settings.files_dir)
        return Response(status_code=204)

    # The API serves the production build; development Vite proxies /api to this app.
    if settings.frontend.is_dir():
        app.mount('/', StaticFiles(directory=settings.frontend, html=True), name='frontend')
    return app
