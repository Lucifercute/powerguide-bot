"""Ceiling on waiting for illustrations (11.12.2026): a picture not made in time is left out, the slide goes without it."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from bot.editable import service
from bot.llm import Image, LLMError


class SlowImages:
    def __init__(self, behaviour):
        self.behaviour = behaviour  # per call: 'ok' | 'hang' | 'fail'
        self.calls = 0

    async def generate(self, contents, aspect_ratio, *, usage=None):
        what = self.behaviour[self.calls]
        self.calls += 1
        if what == 'hang':
            await asyncio.sleep(60)
        if what == 'fail':
            raise LLMError('quota', quota_exceeded=True)
        return Image(b'\x89PNG\r\n\x1a\n' + b'0' * 20, 'image/png'), 'vertex/test'


class ImageWaitTests(unittest.IsolatedAsyncioTestCase):
    async def run_images(self, behaviour, wait=0.2, total=5):
        svc = object.__new__(service.EditableService)
        svc.images = SlowImages(behaviour)
        deck = SimpleNamespace(images=[SimpleNamespace(id=f'img-{n}', slide=n, prompt='p', aspect_ratio='16:9')
                                       for n in range(1, len(behaviour) + 1)])
        messages = []

        async def status(text):
            messages.append(text)
        with tempfile.TemporaryDirectory() as folder, patch.object(service, 'IMAGE_WAIT', wait), \
                patch.object(service, 'image_data', lambda path: (path.read_bytes(), 'image/png')):
            assets = await svc._illustrations(Path(folder), deck, SimpleNamespace(IMAGE='i'), {}, (b'bg', 'image/png'),
                                              status, service.time.monotonic() + total)
        return assets, messages, svc.images.calls

    async def test_a_slow_or_failed_picture_is_left_out_and_the_rest_are_made(self):
        assets, messages, calls = await self.run_images(['ok', 'hang', 'fail', 'ok'])
        self.assertEqual(sorted(assets), ['img-1', 'img-4'])
        self.assertEqual(calls, 4)
        self.assertEqual(sum('не готова вовремя' in m for m in messages), 2)

    async def test_past_the_deadline_no_more_pictures_are_asked(self):
        assets, messages, calls = await self.run_images(['ok', 'ok'], total=-1)
        self.assertEqual((assets, calls), ({}, 0))


if __name__ == '__main__':
    unittest.main()
