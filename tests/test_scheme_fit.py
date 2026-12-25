"""A short scheme stands in the middle of the free height; a photo close to the title is found."""
import json
import tempfile
import unittest
from pathlib import Path

from bot.editable.browser import chrome_path, render
from bot.editable.html import template
from bot.editable.layout import PHOTO_GAP, layout_issues
from bot.editable.placement import area, with_photo
from tests.test_editable_clipping import EXPORTER

PIXEL = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=='
ROW = ('<div class="g" data-infographic="process" style="position:absolute;left:100px;top:200px;width:1300px;height:520px">'
       '<div data-node="a" class="n" style="left:0">Step one</div><div data-node="b" class="n" style="left:600px">Step two</div></div>')
SLIDES = [
    f'<section class="slide" data-visual-type="process"><h1>Short scheme</h1>{ROW}</section>',
    f'<section class="slide" data-visual-type="process"><h1>With a line under it</h1>{ROW}<p class="p">The conclusion of the slide</p></section>',
    f'<section class="slide" data-visual-type="text"><h1>A photo</h1><img data-user-slide="3" src="{PIXEL}" '
    'style="position:absolute;left:100px;top:136px;width:500px;height:500px"></section>',
]


class SchemeFitTests(unittest.IsolatedAsyncioTestCase):
    async def test_rendered_slides(self):
        try:
            chrome_path()
        except RuntimeError:
            self.skipTest('Chrome is required')
        source = f'''<!DOCTYPE html><html><head><meta charset="utf-8"><style>*{{box-sizing:border-box}}body{{margin:0}}
        .slide{{width:1600px;height:900px;position:relative;background:#fff;font:26px Arial}}
        h1{{position:absolute;left:100px;top:70px;margin:0;font:700 48px/60px Arial}} .p{{position:absolute;left:100px;top:760px;margin:0}}
        .n{{position:absolute;top:0;width:300px;height:160px;background:#7AC943}}</style></head>
        <body><div id="presentation-viewport">{''.join(SLIDES)}</div><script>
        POWERGUIDE_EXPORT_CONFIG={json.dumps(dict(width=1600, height=900, slideCount=3))};
        POWERGUIDE_PPTX_TEMPLATE={json.dumps(template(3, 1600, 900))};
        </script><script>{EXPORTER.read_text(encoding='utf-8')}</script></body></html>'''
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / 'test.html'
            page.write_text(source, encoding='utf-8')
            result = await render(page, Path(tmp) / 'test.pptx', 3, 1600, 900)
        short, line, photo = result['layout']
        middle = short['content']['y'] + short['content']['h'] / 2
        self.assertAlmostEqual(middle, (short['titleBottom'] + 24 + 810) / 2, delta=3)
        self.assertEqual(short['content']['h'], 160)  # the transparent container is not content
        self.assertEqual(line['content']['y'], 200)  # something stands under the scheme: it stays
        self.assertLess(photo['photoGap'], 12)
        found = {(i['slide'], i['reason']) for i in result['layoutIssues']}
        self.assertIn((1, 'small_scheme'), found)
        self.assertIn((3, PHOTO_GAP), found)
        self.assertEqual(next(i for i in result['layoutIssues'] if i['reason'] == PHOTO_GAP)['title_bottom'], photo['titleBottom'])

    def test_a_long_title_moves_the_photo_and_the_scheme_down(self):
        style = '- Зона контента: x 7–93 %, y 10–92 %.'
        usual, lower = with_photo(style, 1600, 900, 4 / 3, 'process'), with_photo(style, 1600, 900, 4 / 3, 'process', title_bottom=282)
        for name in ('photo', 'scheme'):
            self.assertGreaterEqual(lower[name][1], 282 + 24)
            self.assertLessEqual(lower[name][1] + lower[name][3], sum(area(style, 1600, 900)[1::2]) + 1)
        self.assertAlmostEqual(lower['photo'][2] / lower['photo'][3], 4 / 3, delta=.02)
        self.assertEqual(with_photo(style, 1600, 900, 4 / 3, 'process', title_bottom=150), usual)

    def test_other_slides_keep_their_thresholds(self):
        row = {'slide': 1, 'visualType': 'text', 'region': {'y': 200, 'h': 600}, 'content': {'y': 220, 'h': 300}}
        self.assertEqual([i['reason'] for i in layout_issues([row])], ['undersized_content'])
        self.assertEqual(layout_issues([{**row, 'visualType': 'process'}]), [])


if __name__ == '__main__':
    unittest.main()
