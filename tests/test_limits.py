"""Heavy programs take turns (bot.limits); a long PDF is counted once."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bot import source_limits, sources
from bot.limits import Slots


class SlotTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_more_than_the_places_and_a_cancelled_one_frees_its_place(self):
        slots, now, most = Slots(2), 0, 0

        async def work():
            nonlocal now, most
            async with slots.turn():
                now += 1
                most = max(most, now)
                await asyncio.sleep(.02)
                now -= 1
        await asyncio.gather(*(work() for _ in range(6)))
        self.assertEqual(most, 2)
        with slots, slots:
            waiting = asyncio.create_task(work())
            await asyncio.sleep(.05)
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)
        await asyncio.wait_for(work(), 2)

    async def test_office_files_are_converted_one_at_a_time(self):
        now = most = 0

        async def convert(soffice, path, pdf):
            nonlocal now, most
            now += 1
            most = max(most, now)
            await asyncio.sleep(.02)
            now -= 1
            return pdf
        with patch.object(sources, '_looks_like_office_file', return_value=True), patch.object(sources, '_convert', convert):
            await asyncio.gather(*(sources.convert_to_pdf('soffice', Path(f'{n}.docx')) for n in range(4)))
        self.assertEqual(most, 1)

    def test_a_pdf_is_counted_once_until_it_changes(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(source_limits, 'pdf_words', return_value=(10, 0)) as count:
            path = Path(folder) / 'a.pdf'
            path.write_bytes(b'%PDF-1')
            for _ in range(3):
                self.assertEqual(source_limits.measure(path, None), (10, 0))
            count.assert_called_once()
            path.write_bytes(b'%PDF-1.7 longer')
            source_limits.measure(path, None)
            self.assertEqual(count.call_count, 2)


if __name__ == '__main__':
    unittest.main()
