"""Pictures from the customer's source files, placed on plan slides by the model (26.11.2026)."""
import io
import json
import random
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import img2pdf
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches

from bot.db import Database
from bot.pipeline import PLAN, PICTURE_PLACEMENTS, SOURCE_PICTURES, PicturePlacement, user_image_kind, valid_placements
from bot.presentation import place_source_pictures
from bot.source_images import extract, extract_all
from bot.sources import SourceFile
from bot.user_images import UserImage


def photo(width, height, seed):
    """A picture of large colored blocks: not a flat fill even when shrunk, distinct for each seed.
    (Pixel noise would not do: shrunk, it averages out to a flat grey.)"""
    rng = random.Random(seed)
    image = Image.new('RGB', (width, height), (rng.randrange(256), rng.randrange(256), rng.randrange(256)))
    draw = ImageDraw.Draw(image)
    for _ in range(12):
        x, y = rng.randrange(width), rng.randrange(height)
        draw.rectangle((x, y, x + width // 3, y + height // 3),
                       fill=(rng.randrange(256), rng.randrange(256), rng.randrange(256)))
    out = io.BytesIO()
    image.save(out, format='PNG')
    return out.getvalue()


def plan(count=3):
    return ''.join(f'СЛАЙД {n}\nЗАГОЛОВОК: Тема {n}\nТИП: текст\nСОДЕРЖАНИЕ: пункт\n\n' for n in range(1, count + 1))


class ExtractTests(unittest.TestCase):
    def test_pictures_are_taken_and_junk_dropped(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            big, logo, strip = photo(640, 480, 1), photo(120, 60, 2), photo(1600, 200, 3)
            decoration = photo(500, 400, 4)
            deck = Presentation()
            for i in range(4):
                slide = deck.slides.add_slide(deck.slide_layouts[6])
                for data in [logo, decoration] + ([big, strip] if i == 1 else []):
                    slide.shapes.add_picture(io.BytesIO(data), Inches(1), Inches(1))
            deck.save(root / 'deck.pptx')
            (root / 'scan.pdf').write_bytes(img2pdf.convert(photo(800, 600, 5)))
            (root / 'photo.jpg').write_bytes(photo(400, 700, 6))
            sources = [SimpleNamespace(name=n, path=root / n) for n in ('deck.pptx', 'scan.pdf', 'photo.jpg', 'broken.pdf')]
            (root / 'broken.pdf').write_bytes(b'%PDF-broken')
            pictures = extract(sources, root / 'out')
            places = sorted(p.source for p in pictures)
            # Kept: the big picture of slide 2, the PDF page picture, the photo file. Dropped: the small
            # logo, the thin strip, the picture repeated on every slide; the broken file loses nothing else.
            self.assertEqual(places, ['deck.pptx, слайд 2', 'photo.jpg', 'scan.pdf, стр. 1'])
            for p in pictures:
                self.assertTrue(Path(p.path).is_file())
            on_slide = next(p for p in pictures if p.source == 'deck.pptx, слайд 2')
            self.assertEqual((on_slide.width, on_slide.height), (640, 480))
            self.assertEqual(Path(on_slide.path).read_bytes(), big)  # unchanged

    def test_large_picture_made_smaller_and_file_scanned_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'big.png').write_bytes(photo(3000, 2000, 9))
            sources = [SimpleNamespace(name='big.png', path=root / 'big.png')]
            first = extract_all(sources, root / 'out')
            picture = first.pictures[0]
            self.assertEqual((picture.width, picture.height), (1500, 1000))
            with Image.open(picture.path) as image:
                self.assertEqual(image.size, (1500, 1000))
            with patch('bot.source_images._pictures_of', side_effect=AssertionError('scanned again')):
                self.assertEqual(extract_all(sources, root / 'out').pictures, first.pictures)

    def test_limit_counts_distinct_large_pictures_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            logo, big_logo = photo(120, 60, 10), photo(600, 400, 11)
            deck = Presentation()
            for i in range(6):
                slide = deck.slides.add_slide(deck.slide_layouts[6])
                for data in (logo, big_logo, photo(640, 480, 20 + i)):
                    slide.shapes.add_picture(io.BytesIO(data), Inches(1), Inches(1))
            deck.save(root / 'deck.pptx')
            sources = [SimpleNamespace(name='deck.pptx', path=root / 'deck.pptx')]
            with patch('bot.source_images.MAX_SCANNED', 7):  # 6 photos + the large logo, counted once
                found = extract_all(sources, root / 'out')
            self.assertEqual((len(found.pictures), found.unread), (6, 0))
            self.assertEqual(found.dropped, 2)  # the small logo and the large one repeated on every slide
            with patch('bot.source_images.MAX_SCANNED', 4):
                found = extract_all(sources, root / 'other')
            self.assertEqual((len(found.pictures), found.unread), (3, 3))


class PlacementTests(unittest.IsolatedAsyncioTestCase):
    def test_only_valid_placements_are_kept(self):
        pictures = [SimpleNamespace(id=f'p{i}') for i in range(1, 7)]
        given = [PicturePlacement(slide=s, picture=p, fit=f, reason='') for s, p, f in
                 [(1, 'p1', 'cover'), (1, 'p2', 'cover'), (2, 'p1', 'cover'), (9, 'p3', 'cover'),
                  (3, 'p9', 'cover'), (2, 'p4', 'odd'), (3, 'p5', 'whole'), (4, 'p6', 'cover'), (5, 'p2', 'cover')]]
        kept = valid_placements(given, {1: '', 2: '', 3: '', 4: '', 5: ''}, pictures)
        self.assertEqual([(p.slide, p.picture, p.fit) for p in kept],
                         [(1, 'p1', 'cover'), (2, 'p4', 'cover'), (3, 'p5', 'whole'), (4, 'p6', 'cover')])

    async def test_placed_pictures_become_slide_pictures_once(self):
        # The database is closed after the folder is left (cleanup below), so its file may still be open here.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            db = Database(root / 'test.db')
            await db.connect()
            # Closed even when an assertion fails: an open connection keeps the test process alive.
            self.addAsyncCleanup(db.close)
            sid = await db.start_session(1)
            (root / 'a.jpg').write_bytes(photo(640, 480, 7))
            (root / 'b.jpg').write_bytes(photo(480, 640, 8))
            for name in ('a.jpg', 'b.jpg'):
                await db.add_source_file(sid, SourceFile(name, root / name, 'image/jpeg', None))
            await db.save_artifact(sid, PLAN.kind, plan(3))
            own = UserImage('own.jpg', 100, 100, 'моё')
            await db.save_artifact(sid, user_image_kind(3), own.to_json(), 'user')
            calls = []

            async def place_pictures(text, pictures, **_):
                calls.append([p.id for p in pictures])
                by_source = {p.source: p.id for p in pictures}
                return [PicturePlacement(slide=1, picture=by_source['a.jpg'], fit='cover', reason='вид объекта'),
                        PicturePlacement(slide=3, picture=by_source['b.jpg'], fit='whole', reason='схема')]
            pipeline = SimpleNamespace(place_pictures=place_pictures)

            async def progress(text):
                pass
            await place_source_pictures(db, pipeline, sid, progress)
            await place_source_pictures(db, pipeline, sid, progress)  # done once
            artifacts = await db.get_artifacts(sid)
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(json.loads(artifacts[SOURCE_PICTURES])), 2)
            placed = UserImage.from_json(artifacts[user_image_kind(1)])
            self.assertEqual((placed.source, placed.fit, placed.caption), ('a.jpg', 'cover', None))
            self.assertEqual(UserImage.from_json(artifacts[user_image_kind(3)]), own)  # the user's own stays
            self.assertNotIn(user_image_kind(2), artifacts)
            self.assertIn(PICTURE_PLACEMENTS, artifacts)


if __name__ == '__main__':
    unittest.main()
