"""Пересчёт стоимости строк учёта, записанных без цен (prices IS NULL) — 11.12.2026.

Причина: prices.yaml не попадал в образ, и на сервере все обращения писались как $0.
По умолчанию только показывает; --apply записывает. Строки с ценами не трогает.
    python scripts/recost.py [--db data/bot.db] [--apply]
"""
import argparse
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot import costs  # noqa: E402


def new_cost(kind: str, model: str | None, usage: dict, images: int) -> float:
    if kind == 'search':
        return costs.search_cost(usage['input'])
    if kind == 'call' and model:
        return costs.call_cost(model, usage, image=images > 0) or 0.0
    return 0.0


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--db', default='data/bot.db')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    table = costs.prices()
    if not table.get('text'):
        sys.exit('prices.yaml не прочитан — пересчитывать нечем')
    conn = sqlite3.connect(args.db, timeout=10)
    rows = conn.execute("SELECT id, kind, model, input, output, thinking, images, session_id, code_hash "
                        "FROM cost_events WHERE prices IS NULL AND kind IN ('call','search')").fetchall()
    updates, by_session = [], {}
    for id_, kind, model, inp, out, think, images, session, code in rows:
        cost = round(new_cost(kind, model, {'input': inp, 'output': out, 'thinking': think}, images), 6)
        updates.append((cost, str(table.get('date', '')), id_))
        key = (session, (code or '')[:8])
        by_session[key] = by_session.get(key, 0) + cost
    for (session, code), total in sorted(by_session.items(), key=lambda x: x[0][0] or 0):
        print(f'презентация {session}  код {code or "—"}  ${total:.2f}')
    print(f'строк: {len(updates)}, всего ${sum(u[0] for u in updates):.2f}')
    if args.apply and updates:
        conn.executemany('UPDATE cost_events SET cost=?, prices=? WHERE id=?', updates)
        conn.commit()
        print('записано')
    conn.close()


if __name__ == '__main__':
    main()
