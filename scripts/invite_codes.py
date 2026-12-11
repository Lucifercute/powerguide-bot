"""Invite codes for the service (bot.web.access): run where the bot's database is.

  python scripts/invite_codes.py create --count 20 --note "Конференция 05.12" [--generations 5] --bot powerguide_bot --output codes.md
  python scripts/invite_codes.py create --count 5 --slides 10 --note "Пилот 10 слайдов"   (3 презентации до 10 слайдов)
  python scripts/invite_codes.py list [--note "Конференция 05.12"]
  python scripts/invite_codes.py revoke --note "Конференция 05.12"   (or --code PG-XXXX-XXXX)

A code is the personal key of an account: typed on the site or sent to the bot (t.me/<bot>?start=<code>),
it opens the same account; the first Telegram account it is used with is bound to it. It gives --generations
finished presentations (5 by default) of up to --slides slides: 6, or 10 (then 3 presentations by default);
the code is shown with its mark, PG-XXXX-XXXX-6 or -10. The codes are shown only once, at create: the database keeps a digest
and the last 4 characters.
"""
import argparse
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


async def main():
    os.chdir(ROOT)
    from dotenv import load_dotenv
    from bot.db import Database
    from bot.web import access
    load_dotenv(ROOT / '.env')
    parser = argparse.ArgumentParser(description='Инвайт-коды')
    commands = parser.add_subparsers(dest='command', required=True)
    create = commands.add_parser('create', help='выпустить пачку кодов')
    create.add_argument('--count', type=int, default=10)
    create.add_argument('--note', default='', help='пометка пачки: кому и когда раздаётся')
    create.add_argument('--generations', type=int, help=f'презентаций на код (по умолчанию {access.GENERATIONS}, '
                        f'для --slides 10 — {access.GENERATIONS_LARGE}; 0 — без ограничений: личный код админа)')
    create.add_argument('--slides', type=int, default=access.SLIDES[0], choices=access.SLIDES,
                        help='слайдов в презентации: 6 или 10')
    create.add_argument('--site', default=os.getenv('MINIAPP_URL', ''), help='адрес сайта — для памятки')
    create.add_argument('--bot', default=os.getenv('BOT_USERNAME', ''), help='имя бота без @ — для ссылок')
    create.add_argument('--output', type=Path, help='сохранить коды и ссылки в файл (Markdown)')
    listing = commands.add_parser('list', help='какие коды свободны и кто вошёл')
    listing.add_argument('--note')
    revoke = commands.add_parser('revoke', help='отозвать код или пачку')
    revoke.add_argument('--code')
    revoke.add_argument('--note')
    args = parser.parse_args()
    db = Database(Path(os.getenv('DB_PATH', 'data/bot.db')))
    await db.connect()
    try:
        if args.command == 'create':
            generations = args.generations if args.generations is not None else (access.GENERATIONS_LARGE if args.slides == access.SLIDES[-1] else access.GENERATIONS)
            codes = await access.create_codes(db, args.count, args.note, generations, args.slides)
            bot = args.bot.lstrip('@')
            lines = [f'# Инвайт-коды{" — " + args.note if args.note else ""}', '',
                     f'Один код — один человек, {generations or "без ограничения числа"} презентаций до {args.slides} слайдов. Код — личный ключ: '
                     + (f'введите его на сайте {args.site} или ' if args.site else '')
                     + 'откройте ссылку в Telegram и нажмите «Старт».', '']
            lines += [f'- {code}' + (f' — https://t.me/{bot}?start={code}' if bot else '') for code in codes]
            text = '\n'.join(lines) + '\n'
            if args.output:
                args.output.write_text(text, encoding='utf-8')
                print(f'{len(codes)} кодов: {args.output}')
            else:
                print(text)
        elif args.command == 'list':
            found = await access.list_codes(db, args.note)
            for c in found:
                state = ('отозван' if c['revoked'] else f'Telegram: {c["used_name"]} {c["used_at"]}' if c['used_by']
                         else 'вход на сайте' if c['account_id'] is not None else 'свободен')
                print(f'PG-…-{c["hint"]}-{c["max_slides"]}  {c["note"] or "—"}  {state}  презентаций {c["done"]} из {c["generations"] or "∞"}, '
                      f'${c["spent"]:.2f}')
            free = sum(1 for c in found if c['account_id'] is None and not c['used_by'] and not c['revoked'])
            print(f'Всего {len(found)}, свободно {free}')
        else:
            print(f'Отозвано кодов: {await access.revoke(db, code=args.code, note=args.note)}')
    finally:
        await db.close()


if __name__ == '__main__':
    asyncio.run(main())
