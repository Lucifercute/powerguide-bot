"""Invite codes from the bot chat (10.12.2026): /codes6, /codes10 and /codes_list, only for the Telegram
IDs in PILOT_CODE_ADMIN_IDS (.env). The sender's ID comes from Telegram itself and cannot be forged.

  /codes6 2 [пометка]      — 2 codes: 5 presentations of up to 6 slides each
  /codes10 3 [пометка]     — 3 codes: 3 presentations of up to 10 slides each
  /codes_list [пометка]    — the latest codes: who used them, presentations, $"""
import os
import re

from bot.web import access

LIST_LIMIT = 40  # codes shown by /codes_list: one Telegram message
MAX_COUNT = 10  # codes per command (10.12.2026)
USAGE = ('Формат: /codes6 <сколько> [пометка] или /codes10 <сколько> [пометка], сколько — от 1 до 10.\n'
         'Например: /codes6 2 — 2 кода, по 5 презентаций до 6 слайдов;\n'
         '/codes10 3 Пилот — 3 кода, по 3 презентации до 10 слайдов, с пометкой «Пилот».\n'
         'Список: /codes_list [пометка]')
COMMANDS = (('codes6', 'Коды: презентации до 6 слайдов'), ('codes10', 'Коды: презентации до 10 слайдов'),
            ('codes_list', 'Список кодов'), ('stats', 'Как пользуются сервисом: /stats [дней]'))


def code_admin_ids() -> frozenset[int]:
    return frozenset(int(x) for x in re.split(r'[,\s]+', os.getenv('PILOT_CODE_ADMIN_IDS', '')) if x.strip().isdigit())


def is_code_command(text: str | None) -> bool:
    return bool(re.match(r'/(codes(6|10|_list)?|stats)(@\w+)?(\s|$)', text or ''))  # /stats: 22.12.2026


def parse(command: str, args: str) -> tuple[int, int, str]:
    """('/codes10', '3 Пилот') → (3, 10, 'Пилот'). ValueError with the usage on anything else."""
    slides = command.split('@')[0].removeprefix('/codes')
    words = args.split()
    if slides not in {str(s) for s in access.SLIDES} or not words or not words[0].isdigit() \
            or not 1 <= int(words[0]) <= MAX_COUNT:
        raise ValueError(USAGE)
    return int(words[0]), int(slides), ' '.join(words[1:])


def presentations(n: int) -> str:
    word = 'презентация' if n % 10 == 1 and n % 100 != 11 else 'презентации' if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else 'презентаций'
    return f'{n} {word}'


def generations_for(slides: int) -> int:
    return access.GENERATIONS_LARGE if slides == access.SLIDES[-1] else access.GENERATIONS


# What the service is (the user's text, 15.12.2026): with every code, in the bot's description, in the reply to
# someone without a code and at the site's entrance. ABOUT_SHORT — Telegram's short description (≤ 120 characters).
ABOUT_SHORT = 'Присылаете материалы, в общих чертах ставите задачу, и сервис делает презентацию с инфографикой в PowerPoint.'
ABOUT = ABOUT_SHORT + '\n\nМожно и без материалов: достаточно назвать тему, а нужные сведения он сам найдёт в интернете.'
REQUEST_CODE_URL = 'https://t.me/PowerGuide_ru'  # where to ask for a code
NO_CODE = f'Сервис работает по приглашениям. Нет кода — напишите нам: {REQUEST_CODE_URL}'


def invitation(code: str, generations: int, slides: int, bot_username: str, site: str) -> str:
    """One code, ready to forward to its person: what the service is, the limits, how to enter."""
    # The user's layout (15.12.2026): the code on its own line to copy, then the limits, the ways in, what it is.
    return (f'Ваш личный код:\n{code}\n\n'
            f'{presentations(generations)} до {slides} слайдов в каждой.\n\n'
            f'Войти: откройте ссылку в Telegram https://t.me/{bot_username}?start={code}'
            + (f'\n\nили введите код на сайте {site}' if site else '') + f'\n\n{ABOUT}')


async def create_messages(db, command: str, args: str, bot_username: str, site: str) -> list[str]:
    """The first message is for the admin; then one invitation per code, each to forward as it is."""
    count, slides, note = parse(command, args)
    generations = generations_for(slides)
    codes = await access.create_codes(db, count, note, generations, slides)
    head = (f'Коды{" — " + note if note else ""}: {count} шт., по {presentations(generations)} до {slides} слайдов.\n'
            'Ниже — приглашения, по одному на человека: перешлите каждое целиком.')
    return [head] + [invitation(code, generations, slides, bot_username, site) for code in codes]


async def create_text(db, command: str, args: str, bot_username: str, site: str) -> str:
    return '\n\n'.join(await create_messages(db, command, args, bot_username, site))


async def list_text(db, note: str) -> str:
    found = await access.list_codes(db, note or None)
    shown = found[-LIST_LIMIT:]
    lines = []
    for c in shown:
        state = ('отозван' if c['revoked'] else f'{c["used_name"] or "Telegram"} {str(c["used_at"] or "")[:10]}' if c['used_by']
                 else 'вход на сайте' if c['account_id'] is not None else 'свободен')
        lines.append(f'…{c["hint"]}-{c["max_slides"]} · {c["note"] or "—"} · {state} · {c["done"]}/{c["generations"] or "∞"} · ${c["spent"]:.2f}')
    free = sum(1 for c in found if c['account_id'] is None and not c['used_by'] and not c['revoked'])
    head = f'Кодов {len(found)}, свободно {free}' + (f' (показаны последние {LIST_LIMIT})' if len(found) > LIST_LIMIT else '')
    return head + ('\n' + '\n'.join(lines) if lines else '')
