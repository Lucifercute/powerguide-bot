"""Отчёт о расходах (bot.costs): по презентациям и за день. Только читает базу.

  python scripts/costs_report.py                       — за сегодня (UTC)
  python scripts/costs_report.py --day 2026-12-07
  python scripts/costs_report.py --session 38 [--session 39]
  ... [--db data/bot.db] [--output отчёт.md]

По каждой презентации: итог ($, минуты работы системы), этапы, условия прогона, потери на сбоях
и повторах одной строкой. Ожидание пользователя в минуты не входит: считается только время заданий.
"""
import argparse
import os
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bot import costs  # noqa: E402
from bot.pipeline import AUTOPILOT, DESCRIPTION, SOURCES, USAGE_KEY, VOLUME_KEY  # noqa: E402

LOST_JOBS = ('failed', 'interrupted', 'cancelled')
OTHER = 'Прочее'


def money(value: float) -> str:
    return f'${value:,.2f}'.replace(',', ' ').replace('.', ',')


def minutes(seconds: float) -> str:
    return f'{seconds / 60:.1f}'.replace('.', ',')


def plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    return few if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else many


def table(conn, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def conditions(conn, sid: int) -> str:
    """Материалы и интернет, объём, «Согласовывать»/«Без вопросов», выступление/рассылка."""
    if not conn.execute('SELECT 1 FROM sessions WHERE id=?', (sid,)).fetchone():
        return 'презентация удалена — условия неизвестны'
    artifacts = dict(conn.execute('SELECT kind, content FROM artifacts WHERE session_id=?', (sid,)).fetchall())
    answers = dict(conn.execute('SELECT question_key, answer FROM answers WHERE session_id=?', (sid,)).fetchall())
    files = conn.execute('SELECT count(*) FROM source_files WHERE session_id=?', (sid,)).fetchone()[0]
    parts = [f'материалы: {files} {plural(files, "файл", "файла", "файлов")}' if files else 'без материалов',
             'поиск в интернете' if artifacts.get(SOURCES) else
             'без поиска' if SOURCES in artifacts else 'поиск не дошёл']
    if answers.get(VOLUME_KEY):
        parts.append(f'объём: {answers[VOLUME_KEY]}')
    parts.append('«Без вопросов»' if AUTOPILOT in artifacts else '«Согласовывать»')
    if answers.get(USAGE_KEY):
        parts.append(answers[USAGE_KEY].lower())
    return '; '.join(parts)


def title(conn, sid: int) -> str:
    found = conn.execute('SELECT title FROM sessions WHERE id=?', (sid,)).fetchone()
    description = conn.execute('SELECT content FROM artifacts WHERE session_id=? AND kind=?', (sid, DESCRIPTION)).fetchone()
    text = (found and found[0]) or (description and description[0]) or ''
    text = ' '.join(text.split())
    return text if len(text) <= 70 else text[:70].rsplit(' ', 1)[0] + '…'


def job_statuses(conn) -> dict[int, str]:
    if not table(conn, 'presentation_jobs'):
        return {}
    return dict(conn.execute('SELECT id, status FROM presentation_jobs').fetchall())


def stage_times(events: list[sqlite3.Row]) -> tuple[dict[str, float], dict[int | None, float]]:
    """Время этапов по меткам: от метки до следующей метки или до конца задания."""
    by_job = defaultdict(list)
    for e in events:
        by_job[e['job_id']].append(e)
    stages, jobs = defaultdict(float), {}
    for job, items in by_job.items():
        items.sort(key=lambda e: e['at'])
        last = max(e['at'] + (e['seconds'] if e['kind'] in ('call', 'search') else 0) for e in items)
        end = next((e['at'] for e in items if e['kind'] == 'end'), last)
        marks = [e for e in items if e['kind'] == 'mark']
        if not marks:  # no marks (an old record): the calls' own stages and seconds
            for e in items:
                if e['kind'] in ('call', 'search'):
                    stages[e['stage'] or OTHER] += e['seconds']
        for mark, following in zip(marks, marks[1:] + [None]):
            stop = min(following['at'] if following else end, end)
            stages[mark['stage'] or OTHER] += max(0.0, stop - mark['at'])
        jobs[job] = max(0.0, end - items[0]['at'])
    return stages, jobs


def presentation(conn, sid: int, events: list[sqlite3.Row], statuses: dict[int, str]) -> tuple[list[str], float]:
    spent = sum(e['cost'] for e in events)
    stages, jobs = stage_times(events)
    money_by = defaultdict(float)
    for e in events:
        money_by[e['stage'] or OTHER] += e['cost']
    lost_jobs = {job for job in jobs if job is not None and statuses.get(job) in LOST_JOBS}
    lost_money = sum(e['cost'] for e in events if e['job_id'] in lost_jobs or not e['ok'])
    lost_time = (sum(jobs[job] for job in lost_jobs)
                 + sum(e['seconds'] for e in events if not e['ok'] and e['job_id'] not in lost_jobs))
    calls = [e for e in events if e['kind'] == 'call']
    unpriced = sorted({e['model'] for e in calls if costs.call_cost(e['model'], {'input': 1}, bool(e['images'])) is None})

    lines = [f'## Презентация {sid} — «{title(conn, sid)}»', '',
             f'Условия: {conditions(conn, sid)}.', '',
             f'**Итого: {money(spent)} · {minutes(sum(jobs.values()))} мин работы системы**', '',
             '| Этап | $ | мин |', '|---|---:|---:|']
    for key, name in [*costs.STAGES.items(), (OTHER, OTHER)]:
        # Every stage the presentation went through; «Прочее» (progress updates between stages) only when noticeable.
        if (key in money_by or key in stages) if key != OTHER else (money_by.get(key, 0) >= 0.005 or stages.get(key, 0) >= 6):
            lines.append(f'| {name} | {money(money_by.get(key, 0))} | {minutes(stages.get(key, 0))} |')
    lines += ['', f'Потери на сбоях и повторах: {money(lost_money)} · {minutes(lost_time)} мин.']
    if unpriced:
        lines.append(f'Нет цены в prices.yaml (посчитано как $0): {", ".join(unpriced)}.')
    return lines + [''], spent


def main():
    parser = argparse.ArgumentParser(description='Отчёт о расходах')
    parser.add_argument('--day', help='ГГГГ-ММ-ДД (UTC), по умолчанию — сегодня')
    parser.add_argument('--session', type=int, action='append', help='номер презентации; можно несколько')
    parser.add_argument('--db', type=Path, default=ROOT / os.getenv('DB_PATH', 'data/bot.db'))
    parser.add_argument('--output', type=Path, help='сохранить в файл (Markdown)')
    args = parser.parse_args()
    conn = sqlite3.connect(f'file:{args.db.as_posix()}?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row
    if not table(conn, 'cost_events'):
        sys.exit('В базе нет учёта расходов: она ещё не обновлялась новой версией бота.')
    statuses = job_statuses(conn)
    if args.session:
        heading, where, values = f'# Расходы по презентациям {", ".join(map(str, args.session))}', \
            f'session_id IN ({",".join("?" * len(args.session))})', args.session
    else:
        day = args.day or datetime.now(timezone.utc).strftime('%Y-%m-%d')
        start = datetime.strptime(day, '%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp()
        heading, where, values = f'# Расходы за {day[8:10]}.{day[5:7]}.{day[:4]} (UTC)', 'at >= ? AND at < ?', [start, start + 86400]
    events = conn.execute(f'SELECT * FROM cost_events WHERE {where} ORDER BY at', values).fetchall()
    by_session = defaultdict(list)
    for e in events:
        by_session[e['session_id']].append(e)
    lines, total = [heading, ''], 0.0
    for sid in sorted(s for s in by_session if s is not None):
        part, spent = presentation(conn, sid, by_session[sid], statuses)
        lines += part
        total += spent
    outside = sum(e['cost'] for e in by_session.get(None, []))
    count = len([s for s in by_session if s is not None])
    lines.append(f'**Всего: {money(total + outside)}** — {count} {plural(count, "презентация", "презентации", "презентаций")}'
                 + (f', вне презентаций {money(outside)}' if outside >= 0.005 else '') + '.')
    text = '\n'.join(lines) + '\n'
    if args.output:
        args.output.write_text(text, encoding='utf-8')
        print(f'Отчёт: {args.output}')
    else:
        sys.stdout.reconfigure(encoding='utf-8')
        print(text)


if __name__ == '__main__':
    main()
