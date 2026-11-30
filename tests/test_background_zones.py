"""Busy places of the background: the mask, the zones for a passport, the render check."""
import base64
import io
import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image, ImageDraw

from bot.editable.browser import render, chrome_path
from bot.editable.html import template
from bot.editable.layout import slide_issues
from bot.editable.zones import busy_mask, busy_boxes, check_zones, free_zones, is_mark


def background(logo=True, decor=True, size=(1600, 900)):
    """White, a logo top right (x 84–96 %, y 3–20 %), a large decor band along the left edge."""
    im = Image.new('RGB', size, 'white')
    d = ImageDraw.Draw(im)
    w, h = size
    if logo:
        d.rectangle([w * .84, h * .03, w * .96, h * .20], fill=(0, 90, 160))
    if decor:
        d.rectangle([0, h * .40, w * .08, h], fill=(200, 60, 60))
    buf = io.BytesIO()
    im.save(buf, 'PNG')
    return buf.getvalue()


class ZoneTests(unittest.TestCase):
    def test_title_strip_moves_below_a_top_band_and_a_label_under_it(self):
        im = Image.new('RGB', (1600, 900), 'white')
        d = ImageDraw.Draw(im)
        d.rectangle([0, 27, 1600, 126], fill=(0, 170, 160))   # a band: y 3–14 %
        d.rectangle([20, 117, 190, 175], fill=(0, 170, 160))  # a label under it: y 13–19 %
        buf = io.BytesIO()
        im.save(buf, 'PNG')
        zones = free_zones(busy_mask(buf.getvalue()))
        self.assertGreaterEqual(zones['title'][2], 19)
        self.assertEqual(zones['content'][2], zones['title'][3])
        self.assertEqual(free_zones(busy_mask(background(decor=False)))['title'][2], 5)  # a logo on the right: no move

    def test_title_strip_avoids_the_logo_and_content_spans_the_width(self):
        zones = free_zones(busy_mask(background(decor=False)))
        x0, x1, y0, y1 = zones['title']
        self.assertLessEqual(x1, 84)
        self.assertEqual((y0, y1), (5, 20))
        x0, x1, y0, y1 = zones['content']
        self.assertEqual((x0, x1), (5, 95))
        self.assertGreaterEqual(y0, 20)

    def test_bands_do_not_glue_side_decor_into_one_box(self):
        im = Image.new('RGB', (1600, 900), 'white')
        d = ImageDraw.Draw(im)
        d.rectangle([0, 0, 1600, 40], fill=(20, 60, 140))      # band along the top
        d.rectangle([0, 860, 1600, 900], fill=(20, 60, 140))   # band along the bottom
        d.rectangle([0, 40, 200, 860], fill=(120, 160, 220))   # decor on the left
        d.rectangle([1450, 600, 1600, 860], fill=(120, 160, 220))  # decor bottom right
        buf = io.BytesIO()
        im.save(buf, 'PNG')
        boxes = busy_boxes(busy_mask(buf.getvalue()))
        self.assertNotIn((0, 100, 0, 100), boxes)
        self.assertTrue(any(b[:2] == (0, 100) and b[3] <= 6 for b in boxes))  # the top band itself

    def test_corner_decor_on_the_left_keeps_one_left_edge(self):
        im = Image.new('RGB', (1600, 900), 'white')
        ImageDraw.Draw(im).rectangle([60, 20, 380, 280], fill=(30, 120, 60))  # decor in the top-left corner
        buf = io.BytesIO()
        im.save(buf, 'PNG')
        zones = free_zones(busy_mask(buf.getvalue()))
        self.assertEqual(zones['title'][0], zones['content'][0])

    def test_side_band_narrows_the_content_zone(self):
        x0, x1, _, _ = free_zones(busy_mask(background()))['content']
        self.assertGreaterEqual(x0, 8)

    def test_logo_is_a_mark_large_decor_is_not(self):
        cfg = check_zones(background())
        self.assertEqual(len(cfg['busyMarks']), 1)
        self.assertGreater(len(cfg['busyBoxes']), 1)
        self.assertFalse(is_mark((0, 30, 0, 50)))
        self.assertFalse(is_mark((80, 82, 60, 90)))  # a thin piece of a decor line

    def test_wider_background_is_cropped_like_cover(self):
        # 2:1 background: cover crops the sides; the logo at the right edge moves out of view.
        wide = busy_mask(background(decor=False, size=(1800, 900)))
        self.assertTrue(any('1' in r for r in wide))
        self.assertEqual(check_zones(b'not an image'), {'busy': [], 'busyBoxes': [], 'busyMarks': []})

    def test_calm_background_has_no_check(self):
        self.assertEqual(check_zones(background(logo=False, decor=False))['busy'], [])


class BusyRenderTests(unittest.IsolatedAsyncioTestCase):
    async def test_panel_on_logo_and_text_on_decor_are_slide_issues(self):
        try:
            chrome_path()
        except RuntimeError:
            self.skipTest('Chrome required')
        exporter = Path(__file__).resolve().parents[1] / 'bot/editable/export-pptx.js'
        data = background()
        cfg = {'width': 1600, 'height': 900, 'slideCount': 3, **check_zones(data)}
        bg = 'data:image/png;base64,' + base64.b64encode(data).decode()
        source = f'''<!DOCTYPE html><html><head><style>body{{margin:0}}
            .slide{{width:1600px;height:900px;position:relative;background-image:url("{bg}");background-size:cover;font-family:Arial}}
            .card{{position:absolute;background:#f4f4f4;border:1px solid #ccc;padding:20px;font-size:24px}}
            .free{{position:absolute;font-size:28px}}</style></head><body><div id="presentation-viewport">
            <section class="slide" data-slide="1"><div class="card" style="left:1100px;top:150px;width:300px;height:200px">Карточка на логотипе</div></section>
            <section class="slide" data-slide="2"><div class="free" style="left:20px;top:600px">Подпись на декоре слева</div></section>
            <section class="slide" data-slide="3"><div class="card" style="left:20px;top:500px;width:400px;height:200px">Плотная карточка на декоре</div>
              <div class="free" style="left:300px;top:300px">Текст в свободной зоне</div></section>
            </div><script>POWERGUIDE_EXPORT_CONFIG={json.dumps(cfg)};
            POWERGUIDE_PPTX_TEMPLATE={json.dumps(template(3, 1600, 900))};</script><script>{exporter.read_text()}</script></body></html>'''
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)
            (p / 'test.html').write_text(source, encoding='utf-8')
            result = await render(p / 'test.html', p / 'test.pptx', 3, 1600, 900)
        busy = {r['slide']: r['items'] for r in result['busyBackground']}
        self.assertEqual([i[0] for i in busy[1]], ['panel'])
        self.assertEqual([i[0] for i in busy[2]], ['text'])
        self.assertEqual(busy[3], [])  # a dense panel may cover large decor; free text is fine
        issues = slide_issues(result)
        self.assertTrue(any('занятом месте фона' in h for h in issues[1]))
        self.assertFalse(any('занятом месте фона' in h for h in issues.get(3, [])))


class LargeBackgroundTests(unittest.TestCase):
    def test_background_past_the_url_limit_is_reencoded(self):
        import os
        from bot.editable.html import fit_background, MAX_BACKGROUND_BYTES
        noise = Image.frombytes('RGB', (1400, 800), os.urandom(1400 * 800 * 3))
        buf = io.BytesIO()
        noise.save(buf, 'PNG')
        data, mime = fit_background(buf.getvalue(), 'image/png')
        self.assertGreater(buf.tell(), MAX_BACKGROUND_BYTES)
        self.assertEqual(mime, 'image/jpeg')
        self.assertLessEqual(len(data), MAX_BACKGROUND_BYTES)
        small = background()
        self.assertEqual(fit_background(small, 'image/png'), (small, 'image/png'))

if __name__ == '__main__':
    unittest.main()
