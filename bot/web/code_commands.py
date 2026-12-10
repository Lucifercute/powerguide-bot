"""Invite codes from the bot chat (10.12.2026): /codes and /codes_list, only for the Telegram IDs in
PILOT_CODE_ADMIN_IDS (.env). The sender's ID comes from Telegram itself and cannot be forged in a message.

  /codes 5 Конференция          — 5 codes: 5 presentations of up to 6 slides each
  /codes 3 -10 Пилот Иванов     — 3 codes: 3 presentations of up to 10 slides each
  /codes_list [пометка]          — the latest codes: who used them, presentations, $"""
import os
import re

from bot.web import access

LIST_LIMIT = 40  # codes shown by /codes_list: one Telegram message
MAX_COUNT = 50  # codes per /codes: their links fit one message
USAGE = ('Формат: /codes <сколько> [-10] [пометка]\n'
         'Например: /codes 5 Конференция — 5 кодов, по 5 презентаций до 6 слайдов;\n'
         '/codes 3 -10 Пилот — 3 кода, по 3 презентации до 10 слайдов.\n'
         'Список: /codes_list [пометка]')


def code_admin_ids() -> frozenset[int]:
    return frozenset(int(x) for x in re.split(r'[,\s]+', os.getenv('PILOT_CODE_ADMIN_IDS', '')) if x.strip().isdigit())


def is_code_command(text: str | None) -> bool:
    return bool(re.match(r'/codes(_list)?(@\w+)?(\s|$)', text or ''))


def parse(args: str) -> tuple[int, int, str]:
    """'5 -10 Пилот' → (5, 10, 'Пилот'). ValueError on a wrong count."""
    words = args.split()
    if not words or not words[0].isdigit():
        raise ValueError(USAGE)
    count = int(words.pop(0))
    if not 1 <= count <= MAX_COUNT:
        raise ValueError(f'Кодов за раз: от 1 до {MAX_COUNT}.')
    slides = access.SLIDES[0]
    if words and words[0].lstrip('-') in {str(s) for s in access.SLIDES}:
        slides = int(words.pop(0).lstrip('-'))
    return count, slides, ' '.join(words)


def presentations(n: int) -> str:
    word = 'презентация' if n % 10 == 1 and n % 100 != 11 else 'презентации' if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else 'презентаций'
    return f'{n} {word}'


def generations_for(slides: int) -> int:
    return access.GENERATIONS_LARGE if slides == access.SLIDES[-1] else access.GENERATIONS


async def create_text(db, args: str, bot_username: str, site: str) -> str:
    count, slides, note = parse(args)
    generations = generations_for(slides)
    codes = await access.create_codes(db, count, note, generations, slides)
    head = (f'Коды{" — " + note if note else ""}: {count} шт., по {presentations(generations)} до {slides} слайдов.\n'
            'Код — личный ключ: ' + (f'ввести на сайте {site} или ' if site else '') + 'открыть ссылку в Telegram.\n')
    return head + '\n'.join(f'{code}\nhttps://t.me/{bot_username}?start={code}' for code in codes)


async def list_text(db, note: str) -> str:
    found = await access.list_codes(db, note or None)
    shown = found[-LIST_LIMIT:]
    lines = []
    for c in shown:
        state = ('отозван' if c['revoked'] else f'{c["used_name"] or "Telegram"} {str(c["used_at"] or "")[:10]}' if c['used_by']
                 else 'вход на сайте' if c['account_id'] is not None else 'свободен')
        lines.append(f'…{c["hint"]}-{c["max_slides"]} · {c["note"] or "—"} · {state} · {c["done"]}/{c["generations"]} · ${c["spent"]:.2f}')
    free = sum(1 for c in found if c['account_id'] is None and not c['used_by'] and not c['revoked'])
    head = f'Кодов {len(found)}, свободно {free}' + (f' (показаны последние {LIST_LIMIT})' if len(found) > LIST_LIMIT else '')
    return head + ('\n' + '\n'.join(lines) if lines else '')
