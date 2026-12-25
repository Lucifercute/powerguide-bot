"""How long files stay (bot.web.retention): the client's materials, the working files, the results."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from PIL import Image as PILImage

from bot.db import Database
from bot.pipeline import STYLE_REF, BACKGROUND, user_image_kind, UserImage
from bot.sources import SourceFile
from bot.web import retention
from bot.web.storage import cleanup_deleted, project, row
from bot.web.worker import Worker


class RetentionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        self.files = self.root / 'sessions'
        self.db = Database(self.root / 'bot.db')
        await self.db.connect()
        self.preset = self.root / 'presets' / 'background.png'
        self.preset.parent.mkdir()
        self.preset.write_bytes(b'shared')

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    def put(self, sid, name, data=b'x'):
        path = self.files / str(sid) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    async def made(self, days):
        """A finished presentation of the editable mode, made so many days ago."""
        sid = await self.db.start_session(100 + days)
        await self.db.add_source_file(sid, SourceFile('Отчёт.docx', self.put(sid, 'sources/a.docx'), '', 'секретный текст'))
        self.put(sid, 'source-pictures/f/p1.jpg'); self.put(sid, 'own-pictures/u.jpg')
        photo = self.put(sid, 'photo.jpg')
        reference = self.put(sid, 'reference-1.pptx'); self.put(sid, 'reference-1.pages.json')
        png = io.BytesIO(); PILImage.new('RGB', (64, 36), 'white').save(png, 'PNG')
        for kind, value in {STYLE_REF: reference, BACKGROUND: self.preset, 'generation_mode': 'editable',
                            'editable_pdf': self.put(sid, 'editable/presentation.pdf'),
                            'editable_pptx': self.put(sid, 'editable/presentation.pptx'),
                            'editable_speech': self.put(sid, 'editable/Текст доклада.docx'),
                            'editable_html': self.put(sid, 'editable/presentation.html'),
                            'editable_slide_01': self.put(sid, 'editable/preview-slide-1.png', png.getvalue()),
                            user_image_kind(1): UserImage(str(photo), 10, 10).to_json()}.items():
            await self.db.save_artifact(sid, kind, str(value))
        self.put(sid, 'editable/slide-1.json')
        await self.db.finish_session(sid)
        await self.db.conn.execute("UPDATE sessions SET finished_at=datetime('now',?) WHERE id=?", (f'-{days} days', sid))
        await self.db.commit()
        return sid

    def left(self, sid):
        folder = self.files / str(sid)
        return {p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file()}

    async def test_the_materials_go_at_once_the_working_files_in_a_week_the_results_in_three_months(self):
        fresh, week, old = await self.made(0), await self.made(8), await self.made(91)
        await retention.run(self.db, self.files)
        await cleanup_deleted(self.db, self.files)
        results = {'editable/presentation.pdf', 'editable/presentation.pptx', 'editable/Текст доклада.docx'}
        self.assertEqual(self.left(fresh), results | {'editable/presentation.html', 'editable/preview-slide-1.png', 'editable/slide-1.json'})
        self.assertIsNone((await row(self.db, 'SELECT text FROM source_files WHERE session_id=?', (fresh,)))['text'])
        self.assertEqual(self.left(week), results | {'editable/preview-slide-1.jpg'})
        picture = Path(await self.db.get_artifact(week, 'editable_slide_01'))
        with PILImage.open(picture) as image:
            self.assertEqual((image.format, image.size), ('JPEG', (64, 36)))
        self.assertIsNone(await project(self.db, old))
        self.assertFalse((self.files / str(old)).exists())
        self.assertTrue(self.preset.is_file())  # a prepared style is shared
        before = self.left(week)
        await retention.run(self.db, self.files)  # the second time there is nothing to do
        self.assertEqual(self.left(week), before)

    async def test_an_unfinished_one_stays_three_months_from_the_last_action(self):
        async def draft(user, created, touched):
            sid = await self.db.start_session(user)
            self.put(sid, 'sources/a.pdf')
            await self.db.save_artifact(sid, 'description', 'текст')
            await self.db.conn.execute("UPDATE sessions SET created_at=datetime('now',?) WHERE id=?", (f'-{created} days', sid))
            await self.db.conn.execute("UPDATE artifacts SET created_at=datetime('now',?) WHERE session_id=?", (f'-{touched} days', sid))
            await self.db.commit()
            return sid
        abandoned, alive = await draft(1, 120, 100), await draft(2, 120, 10)
        await retention.run(self.db, self.files)
        await cleanup_deleted(self.db, self.files)
        self.assertIsNone(await project(self.db, abandoned))
        self.assertEqual(self.left(alive), {'sources/a.pdf'})

    async def test_a_presentation_with_a_live_job_is_not_touched(self):
        sid = await self.made(8)
        await self.db.conn.execute("INSERT INTO presentation_jobs(session_id,action,status) VALUES (?,'deliver','queued')", (sid,))
        await self.db.commit()
        before = self.left(sid)
        await retention.run(self.db, self.files)
        self.assertEqual(self.left(sid), before)

    async def test_without_the_setting_the_worker_deletes_nothing(self):
        sid = await self.made(91)
        settings = SimpleNamespace(db_path=self.root / 'bot.db', files_dir=self.files, storage_cleanup=False, concurrency=1)
        await Worker(settings, None, None).tidy(self.db)
        self.assertIsNone(await self.db.get_artifact(sid, 'delete_requested'))
        settings.storage_cleanup = True
        await Worker(settings, None, None).tidy(self.db)
        self.assertEqual(await self.db.get_artifact(sid, 'delete_requested'), 'expired')

    async def test_a_replaced_file_goes_unless_it_is_still_used(self):
        sid = await self.db.start_session(1)
        old, used = self.put(sid, 'old.jpg'), self.put(sid, 'used.jpg')
        found, reference = self.put(sid, 'source-pictures/f/p1.jpg'), self.put(sid, 'reference-2.pptx')
        self.put(sid, 'reference-2.pages.json')
        await self.db.save_artifact(sid, user_image_kind(2), UserImage(str(used), 1, 1).to_json())
        for path in (old, used, found, reference, self.preset):
            await retention.drop_replaced(self.db, sid, self.files, str(path))
        self.assertEqual(self.left(sid), {'used.jpg', 'source-pictures/f/p1.jpg'})
        self.assertTrue(self.preset.is_file())


class StoppedConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_job_stopped_at_any_moment_leaves_no_open_database(self):
        import asyncio
        import threading
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            settings = SimpleNamespace(db_path=Path(tmp) / 'bot.db', files_dir=Path(tmp), presets_dir=Path(tmp),
                                       storage_cleanup=False, concurrency=1)
            db = Database(settings.db_path)
            await db.connect()
            sid = await db.start_session(1)
            before = set(threading.enumerate())
            for steps in range(40):  # cancelled after so many turns of the loop
                task = asyncio.create_task(Worker(settings, None, None).run_job({'id': 1, 'session_id': sid, 'action': 'analyze'}))
                for _ in range(steps):
                    await asyncio.sleep(.0005 if steps % 2 else 0)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            for _ in range(100):
                left = [t for t in threading.enumerate() if t not in before and 'connection_worker' in t.name]
                if not left:
                    break
                await asyncio.sleep(.02)
            await db.close()
            self.assertEqual(left, [])


if __name__ == '__main__':
    unittest.main()
