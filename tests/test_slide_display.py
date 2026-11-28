"""Each slide is exported with its own display: one slide's flex row must not lay out another (28.11)."""
import json
import re
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from bot.editable.browser import chrome_path, render
from bot.editable.html import template


class SlideDisplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_block_slide_keeps_title_above_content(self):
        try:
            chrome_path()
        except RuntimeError:
            self.skipTest('Chrome required')
        exporter = Path(__file__).resolve().parents[1] / 'bot/editable/export-pptx.js'
        source = f'''<!DOCTYPE html><html><head><style>body{{margin:0}}
            .slide{{width:1600px;height:900px;position:relative;background:#fff;font-family:Arial;padding:90px 112px;box-sizing:border-box}}
            section[data-slide="1"]{{display:flex}}
            h1{{margin:0 0 30px;font-size:44px}} p{{margin:0;font-size:24px}}</style></head><body><div id="presentation-viewport">
            <section class="slide" data-slide="1" data-visual-type="cover"><h1>Титул</h1><p>Подзаголовок</p></section>
            <section class="slide" data-slide="2" data-visual-type="text" style="display:none"><h1>Заголовок слайда</h1>
            <p>Текст под заголовком</p></section>
            </div><script>POWERGUIDE_EXPORT_CONFIG={{width:1600,height:900,slideCount:2}};
            POWERGUIDE_PPTX_TEMPLATE={json.dumps(template(2, 1600, 900))};</script><script>{exporter.read_text()}</script></body></html>'''
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            p = Path(directory)
            (p / 'test.html').write_text(source, encoding='utf-8')
            await render(p / 'test.html', p / 'test.pptx', 2, 1600, 900)
            with ZipFile(p / 'test.pptx') as z:
                xml = z.read('ppt/slides/slide2.xml').decode()

        def box(text):
            shape = next(s for s in xml.split('<p:sp>') if f'>{text}<' in s)
            x, y = re.search(r'<a:off x="(\d+)" y="(\d+)"', shape).groups()
            return int(x), int(y)

        title, body = box('Заголовок слайда'), box('Текст под заголовком')
        # Block layout: the text is under the title at the same left edge, not beside it (flex row).
        self.assertGreater(body[1], title[1])
        self.assertEqual(body[0], title[0])


if __name__ == '__main__':
    unittest.main()
