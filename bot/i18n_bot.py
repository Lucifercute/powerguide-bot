"""The language in the bot (bot.i18n): who writes in which language, the outgoing messages in it, /language."""
import logging
from pathlib import Path

from aiogram import BaseMiddleware, F, Router
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot import i18n
from bot.telegram_safe import ack

CALLBACK = 'language:'
COMMAND = 'language'
# The menu of commands: in Russian for those with Russian in Telegram, in English for the rest.
COMMANDS = {i18n.RU: ((COMMAND, 'Язык / Language'),), i18n.EN: ((COMMAND, 'Language / Язык'),)}
ASK = 'Выберите язык / Choose the language'
DONE = {i18n.RU: 'Готово: интерфейс на русском. Язык презентации определяем по вашему описанию — его можно поменять в брифе.',
        i18n.EN: 'Done: the interface is in English. The presentation language follows your description — you can change it in the brief.'}
_TEXT_FIELDS = ('text', 'caption', 'title', 'description', 'question', 'explanation')

router = Router(name='language')


def keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text='Русский', callback_data=CALLBACK + i18n.RU),
        InlineKeyboardButton(text='English', callback_data=CALLBACK + i18n.EN)]])


def is_language_event(text: str | None, data: str | None) -> bool:
    """/language and its buttons: whatever the presentation is doing, also before the invite code."""
    return bool((data or '').startswith(CALLBACK)
                or (text or '').split('@')[0].split()[0:1] == ['/' + COMMAND])


@router.message(Command(COMMAND))
async def ask(message: Message) -> None:
    await message.answer(ASK, reply_markup=keyboard())


@router.callback_query(F.data.startswith(CALLBACK))
async def chosen(callback: CallbackQuery, db) -> None:
    lang = i18n.normal(callback.data[len(CALLBACK):])
    if lang is None:
        return
    await i18n.choose(db, callback.from_user.id, lang)
    i18n.LANG.set(lang)
    await ack(callback)
    if callback.message:
        await callback.message.answer(DONE[lang])


class LanguageMiddleware(BaseMiddleware):
    """Each update: the sender's language (stored; the first time — Telegram's) for everything it causes."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)

    async def __call__(self, handler, event, data):
        user = data.get('event_from_user')
        if user is not None:
            from bot.db import Database
            db = Database(self.db_path)
            await db.connect(migrate=False)
            try:
                lang = await i18n.remember(db, user.id, i18n.detect(user.language_code))
            finally:
                await db.close()
            i18n.LANG.set(lang)
        return await handler(event, data)


class TranslateMiddleware(BaseRequestMiddleware):
    """Outgoing: the texts and the buttons in the recipient's language (Russian ones are sent as they are)."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)

    def language(self, method) -> str:
        chat = getattr(method, 'chat_id', None)
        if isinstance(chat, int) and chat > 0:
            found = i18n.lookup(self.db_path, chat)
            if found:
                return found
        return i18n.current()

    async def __call__(self, make_request, bot, method):
        if self.language(method) == i18n.EN:
            update = {}
            for field in _TEXT_FIELDS:
                value = getattr(method, field, None)
                if isinstance(value, str):
                    update[field] = i18n.tr(value, i18n.EN)
            markup = getattr(method, 'reply_markup', None)
            if markup is not None and hasattr(markup, 'model_copy'):
                update['reply_markup'] = i18n.tr_markup(markup, i18n.EN)
            media = getattr(method, 'media', None)
            if isinstance(media, list):
                update['media'] = [m.model_copy(update={'caption': i18n.tr(m.caption, i18n.EN)})
                                   if isinstance(getattr(m, 'caption', None), str) else m for m in media]
            document = getattr(method, 'document', None)
            if getattr(document, 'filename', None) and document.filename.startswith('Презентация'):
                document.filename = 'Presentation' + document.filename[len('Презентация'):]
            if update:
                method = method.model_copy(update=update)
        return await make_request(bot, method)


async def set_descriptions(bot, description: str, short: str) -> None:
    """«Что умеет этот бот?» and the profile line: Russian for ru, uk, be, kk; English for the rest."""
    for code in (None, *sorted(i18n.RUSSIAN_SPEAKING)):
        lang = i18n.RU if code else i18n.EN
        await bot.set_my_description(i18n.tr(description, lang), language_code=code)
        await bot.set_my_short_description(i18n.tr(short, lang), language_code=code)


NAMES = {i18n.RU: 'ПрезентацИИя — PowerGuide', i18n.EN: 'PresentAItion — PowerGuide'}


async def set_names(bot) -> None:
    """The bot's name in the chat list and header (21.12.2026): Russian for ru, uk, be, kk; English for the rest.
    Telegram limits setMyName hard, so only a name that differs is sent."""
    for code in (*sorted(i18n.RUSSIAN_SPEAKING), None):  # the Russian ones first: until then they fall back to the default
        name = NAMES[i18n.RU if code else i18n.EN]
        if (await bot.get_my_name(language_code=code)).name != name:
            await bot.set_my_name(name, language_code=code)


async def set_menus(bot, admin_commands=(), admins=()) -> None:
    """The command menu: /language for everyone, in the two languages; the admins' chats — with their commands."""
    from aiogram.types import BotCommand, BotCommandScopeChat, BotCommandScopeDefault
    for code in (None, *sorted(i18n.RUSSIAN_SPEAKING)):
        commands = COMMANDS[i18n.RU if code else i18n.EN]
        await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in commands],
                                  scope=BotCommandScopeDefault(), language_code=code)
    for admin in admins:
        try:
            await bot.set_my_commands([BotCommand(command=c, description=d)
                                       for c, d in (*admin_commands, *COMMANDS[i18n.RU])],
                                      scope=BotCommandScopeChat(chat_id=admin))
        except Exception as error:  # a chat the bot has not met yet: no menu, the commands still work
            logging.getLogger(__name__).warning('Commands menu for %s: %s', admin, error)
