"""The queue informer (08.12.2026): the place and the start when every place is busy, the estimates by history,
the chat line that changes when the job starts. Fake jobs only: no models."""
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from aiogram import Bot

from bot import chat_feed
from bot.db import Database
from tests.test_chat_feed import CHAT, FakeSession


def ago(minutes: float) -> str:
    return datetime.fromtimestamp(time.time() - minutes * 60, timezone.utc).strftime('%Y-%m-%d %H:%M:%S')


class QueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(Path(self.folder.name) / 'bot.db')
        await self.db.connect()
        chat_feed._history.clear()

    async def asyncTearDown(self):
        chat_feed._path = None
        await self.db.close()
        self.folder.cleanup()

    async def job(self, action='generate', status='queued', started=None, finished=None, user=None):
        sid = await self.db.start_session(user or 1000 + len(await self.rows()))
        cur = await self.db.conn.execute(
            'INSERT INTO presentation_jobs(session_id,action,status,started_at,finished_at) VALUES (?,?,?,?,?)',
            (sid, action, status, started, finished))
        await self.db.commit()
        return cur.lastrowid

    async def rows(self):
        async with self.db.conn.execute('SELECT id FROM presentation_jobs') as cur:
            return await cur.fetchall()

    async def test_a_free_place_means_no_queue(self):
        await self.job(status='running', started=ago(1))
        self.assertIsNone(await chat_feed.queue_wait(self.db, 3))
        await self.job(action='deliver', status='running', started=ago(0))  # deliveries do not take a place
        await self.job(status='running', started=ago(0))
        self.assertIsNone(await chat_feed.queue_wait(self.db, 3))

    async def test_the_place_and_the_start_by_the_running_jobs(self):
        for minutes in (1, 3, 5):  # generate: 4–11 min each
            await self.job(status='running', started=ago(minutes))
        # No plan in these sessions: a short one, 3–7 min; the oldest frees its place in 0 (3−5) … 2 (7−5) min.
        self.assertEqual(await chat_feed.queue_wait(self.db, 3), (1, 0, 2))
        mine = await self.job()
        self.assertEqual(await chat_feed.queue_wait(self.db, 3, mine), (1, 0, 2))
        later = await self.job()
        self.assertEqual((await chat_feed.queue_wait(self.db, 3, later))[0], 2)  # one more ahead
        self.assertEqual((await chat_feed.queue_wait(self.db, 3, mine))[0], 1)  # the later one is not ahead

    async def test_a_short_step_has_its_own_places(self):
        for _ in range(3):
            await self.job(status='running', started=ago(1))
        self.assertIsNotNone(await chat_feed.queue_wait(self.db, 3))
        self.assertIsNone(await chat_feed.queue_wait(self.db, 3, action='analyze'))

    async def test_estimates_come_from_the_history_when_there_is_enough(self):
        sid = await self.db.start_session(7)
        from bot.pipeline import PLAN
        await self.db.save_artifact(sid, PLAN.kind, '\n'.join(f'СЛАЙД {n}\nЗаголовок: т' for n in range(1, 7)))
        self.assertEqual(await chat_feed.estimate(self.db, sid, 'generate'), chat_feed.ESTIMATES['generate'])
        # Half minutes: whole ones sit right on the rounding border (julianday keeps them as 5.9999… or 6.0001…).
        for minutes in (5.5, 6.5, 6.5, 7.5, 8.5, 9.5):
            await self.job(status='succeeded', started=ago(minutes + 1), finished=ago(1))
        chat_feed._history.clear()
        lo, hi = await chat_feed.estimate(self.db, sid, 'generate')
        self.assertEqual((lo, hi), (6, 9))  # the 25th and the 85th percentile: 6.5 down, 8.5 up

    def test_mini_app_lines(self):
        self.assertEqual(chat_feed.job_estimate('generate', None, (4, 11), (2, 3, 9)),
                         {'estimate': 'Вы 2-й в очереди, начнём примерно через 3–9 мин, сама работа займёт 4–11 мин'})
        # The delay counts from the start of the work, not from the queueing.
        self.assertNotIn('overdue', chat_feed.job_estimate('generate', ago(5), (4, 11)))
        self.assertIn('overdue', chat_feed.job_estimate('generate', ago(12), (4, 11)))

    async def test_the_chat_line_in_the_queue_and_after_the_start(self):
        session = FakeSession()
        bot = Bot('42:TEST', session=session)
        chat_feed.install(bot, self.db.path)
        self.db.queue_settings = SimpleNamespace(concurrency=1)
        await self.job(status='running', started=ago(2))  # other people's slides do not hold up a plan
        for _ in range(chat_feed.LANES['short'][1]):
            await self.job(action='plan', status='running', started=ago(0))
        sid = await self.db.start_session(CHAT)
        await chat_feed.start_wait(bot, CHAT, self.db, sid, 'plan')
        texts = [t for _, (t, _) in sorted(session.chat.items())]
        self.assertTrue(texts[1].startswith('Составляю план: вы 1-й в очереди, начнём примерно через 1–5 мин, '
                                            'сама работа займёт 2–5 мин.'), texts[1])
        await chat_feed.job_started(bot, CHAT)
        texts = [t for _, (t, _) in sorted(session.chat.items())]
        self.assertTrue(texts[1].startswith('Составляю план. Это займёт 2–5 мин.'), texts[1])
        note = (await chat_feed._wait_rows(CHAT))['line'][1]
        self.assertEqual((note['lo'], note['hi'], note['queued']), (2, 5, False))
        await bot.session.close()


if __name__ == '__main__':
    unittest.main()
