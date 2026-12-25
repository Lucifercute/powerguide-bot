"""The place of schemes and photos by the passport's zones; the 4:3 format."""
import io
import unittest

from PIL import Image as PILImage, ImageDraw

from bot.editable.html import user_frame
from bot.editable.placement import area, scheme_box, with_photo
from bot.editable.service import crop_to_slide
from bot.editable.zones import busy_mask, check_zones, describe

PREPARED = '- Зона контента: x 13–85 %, y 9–88 % (≈ 205–1365 × 80–790 px).'
PERSONAL = '- Зона заголовка: x 8–70 %, y 5–20 %.\n- Зона контента: x 8–92 %, y 20–90 %.'


def picture(w, h, fmt='PNG'):
    im = PILImage.new('RGB', (w, h), 'white')
    ImageDraw.Draw(im).ellipse((w / 2 - h * .4, h * .1, w / 2 + h * .4, h * .9), outline='red', width=20)
    out = io.BytesIO(); im.save(out, fmt)
    return out.getvalue(), 'image/png' if fmt == 'PNG' else 'image/jpeg'


class PlacementTests(unittest.TestCase):
    def test_a_scheme_takes_the_content_zone_of_its_style(self):
        self.assertEqual(scheme_box(PREPARED, 1600, 900), (1152, 522))
        self.assertEqual(scheme_box(PREPARED, 1600, 1200), (1152, 696))
        self.assertEqual(area(PERSONAL, 1600, 900)[1], 180)  # the title has its own zone above
        self.assertEqual(scheme_box('без зон', 1600, 900), (1312, 522))  # as before

    def test_the_photo_and_the_scheme_share_the_zone(self):
        for style in (PREPARED, PERSONAL):
            for size in ((1600, 900), (1600, 1200)):
                for ratio in (.5, .75, 1.05, 1.5, 1.78, 3):
                    for kind in ('process', 'network'):
                        for share in (.5, .6):
                            found = with_photo(style, *size, ratio, kind, share)
                            left, top, w, h = area(style, *size)
                            (px, py, pw, ph), (sx, sy, sw, sh) = found['photo'], found['scheme']
                            self.assertAlmostEqual(pw / ph, ratio, delta=ratio * .02)
                            for x, y, bw, bh in (found['photo'], found['scheme']):
                                self.assertGreaterEqual((x, y), (left, 0)); self.assertGreaterEqual(y, top)
                                self.assertLessEqual(x + bw, left + w + 1); self.assertLessEqual(y + bh, top + h + 1)
                            self.assertTrue(px + pw <= sx or py + ph <= sy)  # they do not overlap
                            self.assertGreaterEqual(sw * sh / (w * h), share * .9)

    def test_a_panorama_goes_above_a_long_scheme_a_square_photo_beside_a_compact_one(self):
        self.assertFalse(with_photo(PREPARED, 1600, 900, 3, 'process')['side'])
        self.assertTrue(with_photo(PREPARED, 1600, 900, 1.05, 'network')['side'])

    def test_the_least_photo_area_is_not_asked_beside_a_scheme(self):
        self.assertIn('не меньше 35%', user_frame(400, 300))
        self.assertNotIn('35%', user_frame(400, 300, 'cover', True))


class FormatTests(unittest.TestCase):
    def test_a_background_is_cut_to_4_3_and_circles_stay_circles(self):
        for fmt in ('PNG', 'JPEG'):
            source = picture(1600, 900, fmt)
            self.assertIs(crop_to_slide(source, '16:9'), source)
            data, mime = crop_to_slide(source, '4:3')
            self.assertEqual(mime, source[1])
            with PILImage.open(io.BytesIO(data)) as im:
                self.assertEqual(im.size, (1200, 900))
                red = im.convert('RGB').point(lambda v: v).split()[1].point(lambda v: 255 if v < 100 else 0).getbbox()
            self.assertAlmostEqual(red[2] - red[0], red[3] - red[1], delta=3)

    def test_the_grid_follows_the_slide(self):
        data = picture(1200, 900)[0]
        rows = busy_mask(data)
        self.assertEqual((len(rows[0]), len(rows)), (160, 120))
        self.assertEqual(len(check_zones(data, ratio=4 / 3)['busy']), 120)
        self.assertEqual(len(check_zones(picture(1600, 900)[0])['busy']), 90)
        self.assertIn('Зона контента', describe(rows))

    def test_the_brief_names_the_chosen_format(self):
        from types import SimpleNamespace
        from bot.pipeline import TZ, RATIO_ANSWER_KEY, build_prompt
        survey = SimpleNamespace(groups=[])
        ask = lambda answers: build_prompt(TZ, 'формат слайда 16:9', survey, answers, {})
        self.assertIn('формат слайда 4:3', ask({RATIO_ANSWER_KEY: '4:3'}))
        self.assertIn('формат слайда 16:9', ask({}))


if __name__ == '__main__':
    unittest.main()
