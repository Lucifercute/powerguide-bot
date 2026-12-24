"""Pilot-only chat boundary; keeps the original dialogue and queues paid work."""
from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo

from bot.db import Database
from bot.jobs import session_locks
from bot.telegram_safe import ack, set_buttons
from bot.web.access import is_allowed, looks_like_code, redeem
from bot.web.code_commands import code_admin_ids, is_code_command
from bot.web.storage import project, latest_job, enqueue, Conflict, QuotaExceeded


INVITE_REPLIES = {
    'invalid': 'Код не подошёл. Проверьте его и пришлите ещё раз.',
    'used': 'Этот код уже используется другим аккаунтом.',
    'revoked': 'Этот код больше не действует. Попросите новый у того, кто его прислал.',
    'limited': 'Слишком много неверных кодов. Попробуйте через час.',
}
REDELIVER = 'redeliver:'  # + session id: the finished presentation did not reach the chat


def quota_markup(error):
    """Out of generations: «Поддержать проект» under the message."""
    from bot import support
    return support.keyboard() if isinstance(error, QuotaExceeded) else None


from bot.web.code_commands import ABOUT, NO_CODE
INVITE_REQUEST = f'{ABOUT}\n\n{NO_CODE}\nЕсли код уже есть — пришлите его сюда.'


class PilotMiddleware(BaseMiddleware):
    def __init__(self, settings):
        self.settings = settings
        self.locks = session_locks()

    async def let_in(self, event, message, db, user, callback):
        """Not let in yet: the code from the link (/start <code>) or sent as text. Let in — the event
        goes on as /start (the usual greeting); otherwise the reply, and None."""
        text = '' if callback else (getattr(message, 'text', None) or '').strip()
        code = text.split(maxsplit=1)[1] if text.startswith('/start') and len(text.split()) > 1 else text
        if not code or text == '/start' or not (looks_like_code(code) or text.startswith('/start')):
            await message.answer(INVITE_REQUEST)
            return None
        name = ' '.join(filter(None, [user.full_name, f'@{user.username}' if user.username else '']))
        result = await redeem(db, user.id, name, code)
        if result != 'ok':
            await message.answer(INVITE_REPLIES[result])
            return None
        await message.answer('Добро пожаловать! Доступ открыт.')
        return event.model_copy(update={'text': '/start'})

    async def redeliver(self, message, db, user, data) -> None:
        """«Отправить ещё раз» under a failed delivery: only what has not been sent yet goes."""
        sid = data.removeprefix(REDELIVER)
        p = await project(db, int(sid)) if sid.isdigit() else None
        if not p or p['user_id'] != user.id or p['status'] != 'completed':
            await message.answer('Эта кнопка уже неактуальна.')
            return
        try:
            async with db.transaction():
                await enqueue(db, p['id'], 'deliver', self.settings)
        except Conflict as error:
            await message.answer(str(error))
            return
        await set_buttons(message)

    async def __call__(self, handler, event, data):
        user = event.from_user
        if not user:
            return
        callback = isinstance(event, CallbackQuery)
        message = event.message if callback else event
        if callback:
            await ack(event)  # refused when the press came late: it is handled all the same
        if message.chat.type != 'private':
            await message.answer('Создание презентаций доступно в личном чате с ботом.')
            return
        async with self.locks[user.id]:
            db = Database(self.settings.db_path)
            await db.connect(migrate=False)
            db.queue_settings = self.settings
            data['db'] = db
            try:
                from bot.web import feedback
                if not callback and await feedback.remember_recipient(db, user):
                    await message.answer(feedback.RECIPIENT_SET)
                    if not await is_allowed(db, self.settings, user.id):
                        return
                from bot import support
                if support.is_support_event(None if callback else getattr(message, 'text', None),
                                            event.data if callback else None,
                                            not callback and bool(getattr(message, 'successful_payment', None))):
                    return await handler(event, data)  # support and payments: whatever the presentation is doing
                from bot.i18n_bot import is_language_event
                if is_language_event(None if callback else getattr(message, 'text', None), event.data if callback else None):
                    return await handler(event, data)  # /language: also before the invite code
                if not await is_allowed(db, self.settings, user.id):
                    event = await self.let_in(event, message, db, user, callback)
                    if event is None:
                        return
                    message = event
                if not callback and is_code_command(getattr(message, 'text', None)) and user.id in code_admin_ids():
                    return await handler(event, data)  # /codes: whatever the presentation is doing
                if callback and (event.data or '').startswith(REDELIVER):
                    return await self.redeliver(message, db, user, event.data)
                active = await db.get_active_session(user.id)
                p = await project(db, active) if active else None
                code = event.data if callback else ''
                if code and code.startswith('replace_chat:'):
                    try:
                        expected = int(code.split(':')[1])
                    except ValueError:
                        return
                    if not p or p['id'] != expected:
                        await message.answer('Активная презентация изменилась. Нажмите «Новая презентация» ещё раз.')
                        return
                    db.confirm_replace_sid = expected
                    event = event.model_copy(update={'data': 'new_presentation'})
                    code = 'new_presentation'
                elif code == 'new_presentation' and p:
                    await message.answer('Отменить текущую презентацию и начать новую в чате?', reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(text='Отменить и создать новую', callback_data=f'replace_chat:{active}')
                    ]]))
                    return
                if p and p['origin'] == 'miniapp' and code != 'new_presentation':
                    markup = None
                    if self.settings.miniapp_url:
                        markup = InlineKeyboardMarkup(inline_keyboard=[[
                            InlineKeyboardButton(text='Открыть презентацию', web_app=WebAppInfo(url=self.settings.miniapp_url))
                        ]])
                    await message.answer('Активная презентация создана в приложении. Продолжите её там или нажмите «Новая презентация», чтобы заменить её.', reply_markup=markup)
                    return
                job = await latest_job(db, active) if active else None
                if p and job and code == 'retry_step' and job['status'] in ('failed','interrupted'):
                    from bot import chat_feed
                    await chat_feed.start_wait(message.bot, message.chat.id, db, active, job['action'])
                    try:
                        async with db.transaction():
                            await enqueue(db, active, job['action'], self.settings)
                        if not chat_feed.installed():
                            await message.answer('Продолжаю с сохранённого этапа…')
                    except (Conflict, QuotaExceeded) as error:
                        await chat_feed.finish_wait(message.bot, message.chat.id)
                        await message.answer(str(error), reply_markup=quota_markup(error))
                    return
                if job and job['status'] in ('queued','running') and code != 'new_presentation' and getattr(message,'text',None) != '/cancel':
                    from bot import chat_feed
                    if not await chat_feed.bump(message.bot, message.chat.id, chat_feed.WAIT):  # the wait moves down
                        await message.answer(job['progress'] or 'Работа уже идёт. Можно подождать или отправить /cancel.')
                    return
                try:
                    return await handler(event, data)
                except (Conflict, QuotaExceeded) as error:
                    await message.answer(str(error), reply_markup=quota_markup(error))
            finally:
                await db.close()
