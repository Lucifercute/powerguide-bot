"""/stats for the code admins (22.12.2026): how people use the service, from the activity log
(events), projects (sessions), jobs and costs. Counts only — no texts or materials of people."""
from bot.web.storage import row, rows

STAGES = ['sources', 'survey', 'plan', 'style', 'select_style', 'background', 'mode', 'generate', 'complete']
NAMES = {'sources': 'материалы', 'survey': 'бриф', 'plan': 'план', 'style': 'стиль', 'select_style': 'выбор стиля',
         'background': 'фон', 'mode': 'режим', 'generate': 'генерация', 'complete': 'готово', 'chat': 'в чате бота',
         'site': 'сайт', 'telegram': 'Telegram', 'dev': 'тест'}


def name(value) -> str:
    return NAMES.get(value, str(value))


def counted(items) -> str:
    return ', '.join(f'{name(k)} {n}' for k, n in items) or '—'


async def stats_text(db, days: int = 7) -> str:
    since = f'-{days} days'
    ev = lambda kind: rows(db, "SELECT detail, channel, user_id, session_id FROM events WHERE kind=? AND created_at>=datetime('now',?)", (kind, since))
    opens, logins, downloads, errors, clicks = [await ev(k) for k in ('open', 'login', 'download', 'error', 'click')]
    people = {e['user_id'] for e in opens}
    by = lambda items, key: sorted({v: sum(1 for i in items if key(i) == v) for v in {key(i) for i in items}}.items(), key=lambda x: -x[1])
    days_seen = await rows(db, "SELECT user_id, count(DISTINCT date(created_at)) AS d FROM events WHERE kind='open' "
                               "AND created_at>=datetime('now',?) GROUP BY user_id", (since,))
    sessions = await rows(db, "SELECT id, user_id, status, origin, stage FROM sessions WHERE created_at>=datetime('now',?)", (since,))
    first = await row(db, "SELECT count(*) AS n FROM (SELECT user_id, min(created_at) AS f FROM sessions GROUP BY user_id) "
                          "WHERE f>=datetime('now',?)", (since,))
    reached = await rows(db, "SELECT detail, count(DISTINCT session_id) AS n FROM events WHERE kind='stage' "
                             "AND created_at>=datetime('now',?) GROUP BY detail", (since,))
    reached = {r['detail']: r['n'] for r in reached}
    stuck = [s for s in sessions if s['status'] == 'in_progress']
    failed = await row(db, "SELECT count(*) AS n FROM presentation_jobs WHERE status='failed' AND created_at>=datetime('now',?)", (since,))
    cost = await row(db, "SELECT COALESCE(sum(cost),0) AS c FROM cost_events WHERE at>=strftime('%s','now',?)", (since,))
    done = [s for s in sessions if s['status'] == 'completed']
    lines = [
        f'📊 За {days} дн.',
        '',
        f'Люди: открывали сервис {len(people)}, из них в разные дни {sum(1 for d in days_seen if d["d"] > 1)}; '
        f'впервые начали презентацию {first["n"]}',
        f'  где: {counted(by(opens, lambda e: e["channel"]))}',
        f'  устройство: {counted(by(opens, lambda e: (e["detail"] or "?").replace("desktop", "компьютер").replace("mobile", "телефон")))}',
        f'Вход по коду: успешно {sum(1 for e in logins if e["detail"] == "ok")}, отказ {sum(1 for e in logins if e["detail"] != "ok")}'
        + (f' ({counted(by([e for e in logins if e["detail"] != "ok"], lambda e: e["detail"]))})' if any(e['detail'] != 'ok' for e in logins) else ''),
        '',
        f'Презентации: начато {len(sessions)} ({counted(by(sessions, lambda s: "chat" if s["origin"] == "chat" else "site"))}), '
        f'готово {len(done)}, отменено {sum(1 for s in sessions if s["status"] == "cancelled")}, в работе {len(stuck)}',
        f'  дошли до шага: {", ".join(f"{name(s)} {reached[s]}" for s in STAGES if s in reached) or "—"}',
        f'  в работе стоят на: {counted(by(stuck, lambda s: s["stage"] if s["origin"] != "chat" else "chat"))}',
        f'Скачивания: {len(downloads)} ({counted(by(downloads, lambda e: e["channel"]))}), '
        f'презентаций скачано {len({e["session_id"] for e in downloads})} из {len(done)} готовых',
        '',
        f'Сбои генерации: {failed["n"]}',
        f'Ошибки на экране: {len(errors)}' + ''.join(f'\n  {n} × {d[:80]}' for d, n in by(errors, lambda e: e["detail"])[:5]),
        f'Нажатия: {counted(by(clicks, lambda e: e["detail"]))}',
        f'Расходы на нейросети: ${cost["c"]:.2f}',
    ]
    return '\n'.join(lines)
