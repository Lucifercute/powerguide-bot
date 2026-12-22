"""«Поддержать проект» (15.12.2026): a voluntary payment — PayPal by link or Telegram Stars by invoice.

The button goes under «Презентация готова!» and the out-of-generations message; the Mini App shows the
same choice. Stars come in through sendInvoice (currency XTR, no provider token); Telegram requires the
/paysupport command from bots that take Stars. Each payment is a row in support_payments: its charge id
is what a refund needs (refundStarPayment)."""
import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, LabeledPrice, Message,
                           PreCheckoutQuery)

from bot.telegram_safe import ack

log = logging.getLogger(__name__)
router = Router(name='support')

PAYPAL_URL = 'https://paypal.me/KBeloff'
STARS = (1, 5, 10, 25)
SUPPORT_EMAIL = 'k@beloff.pro'
BUTTON_TEXT = 'Поддержать проект'
CALLBACK = 'support'
STARS_CALLBACK = 'support_stars:'
PAYLOAD = 'support:'
INVOICE_TITLE = 'Поддержка проекта'
INVOICE_DESCRIPTION = 'Добровольная поддержка сервиса презентаций. Спасибо!'
THANKS = 'Спасибо за поддержку! Это помогает сервису работать дальше.'
PAYSUPPORT = f'Вопросы по оплате и возврату — на почту {SUPPORT_EMAIL}. Укажите дату платежа и сумму.'

SCHEMA = '''
CREATE TABLE IF NOT EXISTS support_payments (
    charge_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    stars INTEGER NOT NULL,
    at TEXT NOT NULL DEFAULT (datetime('now'))
);
'''


def button() -> InlineKeyboardButton:
    return InlineKeyboardButton(text=BUTTON_TEXT, callback_data=CALLBACK)


def keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[button()]])


def choices() -> InlineKeyboardMarkup:
    stars = [InlineKeyboardButton(text=f'⭐ {n}', callback_data=f'{STARS_CALLBACK}{n}') for n in STARS]
    return InlineKeyboardMarkup(inline_keyboard=[stars, [InlineKeyboardButton(text='PayPal', url=PAYPAL_URL)]])


def is_support_event(text: str | None = None, data: str | None = None, paid: bool = False) -> bool:
    """Support messages pass the pilot's checks: they work while a presentation is being made."""
    return paid or (data or '').startswith(CALLBACK) or (text or '').split('@')[0].strip() == '/paysupport'


def stars_of(data: str | None) -> int | None:
    """'support_stars:100' → 100; anything not offered → None."""
    try:
        n = int((data or '').removeprefix(STARS_CALLBACK)) if (data or '').startswith(STARS_CALLBACK) else None
    except ValueError:
        return None
    return n if n in STARS else None


def invoice(stars: int) -> dict:
    """The arguments of sendInvoice / createInvoiceLink for this many Stars."""
    return dict(title=INVOICE_TITLE, description=INVOICE_DESCRIPTION, payload=f'{PAYLOAD}{stars}', currency='XTR',
                prices=[LabeledPrice(label=INVOICE_TITLE, amount=stars)])


async def record(conn, charge_id: str, user_id: int, stars: int) -> None:
    await conn.executescript(SCHEMA)
    await conn.execute('INSERT OR IGNORE INTO support_payments(charge_id, user_id, stars) VALUES (?,?,?)',
                       (charge_id, user_id, stars))
    await conn.commit()


@router.callback_query(F.data == CALLBACK)
async def offer(callback: CallbackQuery) -> None:
    await ack(callback)
    await callback.message.answer(BUTTON_TEXT, reply_markup=choices())  # the user's wording: nothing more (15.12.2026)


@router.callback_query(F.data.startswith(STARS_CALLBACK))
async def send_invoice(callback: CallbackQuery) -> None:
    await ack(callback)
    stars = stars_of(callback.data)
    if stars is not None:
        await callback.message.answer_invoice(**invoice(stars))


@router.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery) -> None:
    ok = query.currency == 'XTR' and query.invoice_payload.startswith(PAYLOAD)
    await query.answer(ok=ok, error_message=None if ok else 'Этот счёт больше не действует.')


@router.message(F.successful_payment)
async def paid(message: Message, db=None) -> None:
    payment = message.successful_payment
    log.info('Support payment: %s stars from %s, charge %s', payment.total_amount, message.from_user.id,
             payment.telegram_payment_charge_id)
    if db is not None:
        try:
            await record(db.conn, payment.telegram_payment_charge_id, message.from_user.id, payment.total_amount)
        except Exception as error:  # the thanks matter more than the record; the charge id is in the log
            log.warning('Support payment not recorded (%s): %r', payment.telegram_payment_charge_id, error)
    await message.answer(THANKS)


@router.message(Command('paysupport'))
async def paysupport(message: Message) -> None:
    await message.answer(PAYSUPPORT)
