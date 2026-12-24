"""The feedback form of the site (24.12.2026): the message goes to Telegram, to the account of
code_commands.REQUEST_CODE_URL. A bot cannot write first and cannot find a person by @name, so that account
presses «Start» in the bot once and its ID is remembered; before that, and if it is unreachable, the message
goes to the code admins. Nothing is stored here: a message that did not go is an error for the sender."""
import logging
import time
from collections import defaultdict, deque

from aiogram.exceptions import TelegramAPIError

from bot.web.code_commands import REQUEST_CODE_URL, code_admin_ids
from bot.web.storage import row

log = logging.getLogger(__name__)
ACCOUNT = REQUEST_CODE_URL.rsplit('/', 1)[1]
PER_ADDRESS, PER_ALL = 5, 60  # messages per hour: from one address, from everybody
RECIPIENT_SET = 'Готово: сюда будут приходить сообщения из формы обратной связи на сайте.'


class Limits:
    def __init__(self):
        self.sent = defaultdict(deque)

    def allow(self, address: str) -> bool:
        now = time.monotonic()
        for key in [k for k, times in self.sent.items() if not times or times[-1] < now - 3600]:
            del self.sent[key]
        mine, everybody = self.sent[('from', address)], self.sent['all']
        for times in (mine, everybody):
            while times and times[0] < now - 3600:
                times.popleft()
        if len(mine) >= PER_ADDRESS or len(everybody) >= PER_ALL:
            return False
        mine.append(now)
        everybody.append(now)
        return True


async def remember_recipient(db, user) -> bool:
    """True when the feedback account has just written to the bot for the first time."""
    if (user.username or '').casefold() != ACCOUNT.casefold():
        return False
    known = await row(db, 'SELECT user_id FROM feedback_recipient WHERE id=1')
    if known and known['user_id'] == user.id:
        return False
    async with db.transaction():
        await db.conn.execute('INSERT INTO feedback_recipient(id,user_id) VALUES (1,?) '
                              'ON CONFLICT(id) DO UPDATE SET user_id=excluded.user_id', (user.id,))
    return True


def message_text(contact: str, text: str, lang: str) -> str:
    return f'Сообщение с сайта ({lang})\nКонтакт: {contact or "не указан"}\n\n{text}'


async def send(db, bot, contact: str, text: str, lang: str) -> bool:
    known = await row(db, 'SELECT user_id FROM feedback_recipient WHERE id=1')
    recipients = ([known['user_id']] if known else []) + sorted(code_admin_ids())
    for chat in dict.fromkeys(recipients):
        try:
            # parse_mode=None: a stranger's text is shown as it is, without markup
            await bot.send_message(chat, message_text(contact, text, lang), parse_mode=None, disable_web_page_preview=True)
            return True
        except TelegramAPIError as error:
            log.warning('Feedback not delivered to one of the recipients: %s', type(error).__name__)
    return False
