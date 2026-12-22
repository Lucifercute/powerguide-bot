"""Telegram's refusals must not turn into silence (22.12.2026): late button presses, buttons under messages
Telegram no longer gives, flood limits, unexpected errors."""
import asyncio
import logging
from datetime import datetime, timezone

from aiogram import BaseMiddleware
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.methods import AnswerCallbackQuery, GetUpdates
from aiogram.types import CallbackQuery, ErrorEvent, InaccessibleMessage, Message

log = logging.getLogger(__name__)
FAILED = 'Что-то пошло не так, действие не выполнено. Попробуйте ещё раз.'
MAX_WAIT = 60  # seconds: a longer flood limit is an error at once


async def ack(callback: CallbackQuery) -> None:
    """Confirm a button press (stops the spinner on the button). Telegram accepts it only
    within a short time; a press delivered late (the bot was asleep, offline or restarting)
    must still be handled, so a refused confirmation is ignored."""
    try:
        await callback.answer()
    except TelegramAPIError as error:
        log.info('Button press not confirmed: %s', error)


async def set_buttons(message, markup=None) -> bool:
    """Change (None — remove) the buttons under a message; False — Telegram did not let: the message is deleted
    or too old. The step itself goes on."""
    try:
        await message.edit_reply_markup(reply_markup=markup)
    except TelegramBadRequest as error:
        if 'not modified' in str(error):
            return True
        log.info('Buttons not changed: %s', error)
        return False
    return True


class CallbackMessageMiddleware(BaseMiddleware):
    """A press under a message Telegram no longer gives (InaccessibleMessage) has only the chat and the id: the
    handlers get an ordinary Message with them. No message at all — nothing to answer to."""

    async def __call__(self, handler, event, data):
        message = event.message
        if message is None:
            await ack(event)
            return None
        if isinstance(message, InaccessibleMessage):
            message = Message(message_id=message.message_id, date=datetime.now(timezone.utc), chat=message.chat)
            event = event.model_copy(update={'message': message.as_(event.bot)})
        return await handler(event, data)


class RetryAfterMiddleware(BaseRequestMiddleware):
    """«Too Many Requests»: Telegram did not take the message and says how long to wait — wait and send again.
    Registered last, next to the network: the other middlewares see one request."""

    async def __call__(self, make_request, bot, method):
        for attempt in range(3):
            try:
                return await make_request(bot, method)
            except TelegramRetryAfter as error:
                if attempt == 2 or error.retry_after > MAX_WAIT or isinstance(method, (GetUpdates, AnswerCallbackQuery)):
                    raise
                log.warning('Flood limit on %s: waiting %s s', type(method).__name__, error.retry_after)
                await asyncio.sleep(error.retry_after)


async def on_error(event: ErrorEvent) -> bool:
    """An error no handler caught: to the log, and a word to the person instead of silence."""
    error, update = event.exception, event.update
    log.error('Update %s failed', update.update_id, exc_info=error)
    message = update.message or (update.callback_query.message if update.callback_query else None)
    if (message is None or message.chat.type != 'private' or isinstance(error, TelegramForbiddenError)
            or 'message is not modified' in str(error)):
        return True
    try:
        await update.bot.send_message(message.chat.id, FAILED)
    except Exception as failed:
        log.warning('Could not tell about the error: %s', failed)
    return True
