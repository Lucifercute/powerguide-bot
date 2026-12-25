"""What PowerPoint can do and the exporter carries over: dashed borders, gradient directions, rings, turns."""
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from lxml import etree

from bot.editable.browser import chrome_path, render
from bot.editable.html import template
from tests.test_editable_clipping import EXPORTER, NS

SHAPES = '''<section class="slide"><h1>Figures</h1>
<div class="b" id="dashed" style="left:80px;border:4px dashed #E74C3C">Dashed block</div>
<div class="b" id="dotted" style="left:460px;border:6px dotted #0E5FC4">Dotted block</div>
<div class="b" id="under" style="left:840px;border-bottom:4px dashed #333">Dashed line</div>
<div class="b" id="right" style="left:1220px;background:linear-gradient(to right,#E74C3C,#0E5FC4)"></div>
<div class="b" id="corner" style="left:80px;top:340px;background:linear-gradient(to bottom right,#E74C3C,#0E5FC4)"></div>
<div class="b" id="deg" style="left:460px;top:340px;background:linear-gradient(135deg,#E74C3C,#0E5FC4)"></div>
<div class="b" id="turned" style="left:840px;top:340px;transform:rotate(20deg);background:#7AC943">Turned text</div>
<div class="b diamond" id="host" style="left:1220px;top:340px">Diamond</div>
<svg style="position:absolute;left:80px;top:560px" width="700" height="280" viewBox="0 0 700 280">
<path id="ring" fill="#0E5FC4" d="M140 10A130 130 0 1 1 139.9 10ZM140 70A70 70 0 1 0 140.1 70Z"/>
<path fill="#7AC943" fill-rule="evenodd" d="M300 20H500V220H300ZM350 70H450V170H350Z"/>
<rect x="560" y="80" width="100" height="100" fill="#FFB400" transform="rotate(45 610 130)"/></svg>
<div style="position:absolute;left:900px;top:580px;width:300px;height:240px;overflow:hidden;background:#EEE">
<div id="cut" style="position:absolute;left:180px;top:150px;width:160px;height:160px;background:#2E1A62;transform:rotate(45deg)"></div></div>
</section>'''


@unittest.skipUnless(shutil.which('node'), 'Node is required')
class ShapeXmlTests(unittest.TestCase):
    def js(self, expression):
        return json.loads(subprocess.check_output(['node', '-e',
            'require(process.argv[1]);const P=PowerGuidePptx;console.log(JSON.stringify(' + expression + '));', str(EXPORTER)], text=True))

    def test_gradient_directions(self):
        angle = lambda css, w=200, h=100: self.js(f'P.gradient("linear-gradient({css}, rgb(1,2,3), rgb(4,5,6))",{w},{h}).angle')
        for css, expected in {'to right': 90, 'to left': 270, 'to top': 0, 'to bottom': 180, '0deg': 0, '45deg': 45, '135deg': 135}.items():
            self.assertAlmostEqual(angle(css), expected, msg=css)
        self.assertAlmostEqual(angle('to bottom right', 100, 100), 135)
        self.assertAlmostEqual(angle('to bottom right', 200, 100), 153.435, places=2)  # steeper on a wide block
        self.assertEqual(self.js('P.gradient("linear-gradient(rgb(1,2,3), rgb(4,5,6))",9,9).angle'), 180)

    def test_a_turned_shape_cut_by_its_parent_becomes_a_contour(self):
        clip = '[[[0,0],[100,0],[100,100],[0,100]]]'
        inside, cut = self.js('[[40,40],[90,40]].map(([x,y])=>P.turnObjects([{type:"shape",x,y,w:20,h:20,fill:null}],[x+10,y+10],45,%s)[0])' % clip)
        self.assertEqual(inside['rot'], 45)
        self.assertNotIn('rot', cut)
        self.assertLessEqual(max(x + cut['x'] for x, _ in cut['paths'][0]['points']), 100.001)


class ShapesInChromeTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_figures_reach_powerpoint(self):
        try:
            chrome_path()
        except RuntimeError:
            self.skipTest('Chrome is required')
        source = f'''<!DOCTYPE html><html><head><meta charset="utf-8"><style>*{{box-sizing:border-box}}body{{margin:0}}
        .slide{{width:1600px;height:900px;position:relative;background:#fff;font:24px Arial}}
        .b{{position:absolute;top:120px;width:300px;height:150px;padding:20px}}
        .diamond::before{{content:'';position:absolute;left:100px;top:35px;width:80px;height:80px;background:#C75D00;transform:rotate(45deg)}}
        </style></head><body><div id="presentation-viewport">{SHAPES}</div><script>
        POWERGUIDE_EXPORT_CONFIG={json.dumps(dict(width=1600, height=900, slideCount=1))};
        POWERGUIDE_PPTX_TEMPLATE={json.dumps(template(1, 1600, 900))};
        </script><script>{EXPORTER.read_text(encoding='utf-8')}</script></body></html>'''
        with tempfile.TemporaryDirectory() as tmp:
            page, deck = Path(tmp) / 'test.html', Path(tmp) / 'test.pptx'
            page.write_text(source, encoding='utf-8')
            await render(page, deck, 1, 1600, 900)
            with ZipFile(io.BytesIO(deck.read_bytes())) as z:
                root = etree.fromstring(z.read('ppt/slides/slide1.xml'))
        find = lambda path: root.xpath(path, namespaces=NS)
        self.assertEqual(sorted(find('//a:ln/a:prstDash/@val')), ['dash', 'dash', 'sysDot'])
        self.assertEqual(find('//a:ln[a:prstDash]/@cap'), ['flat'] * 3)
        self.assertEqual([round(int(a) / 60000) for a in find('//a:gradFill/a:lin/@ang')], [0, 63, 45])
        # Both rings: one contour with the hole in it.
        self.assertEqual(sorted(len(p.findall('a:moveTo', NS)) for p in find('//a:path'))[-2:], [2, 2])
        turned = {t: find(f'//p:sp[p:nvSpPr/p:cNvPr[@name="{t}"]]//a:xfrm/@rot') for t in ('Turned text', 'Editable decoration')}
        self.assertEqual(turned, {'Turned text': ['1200000'], 'Editable decoration': ['2700000']})
        body = find('//p:sp[.//a:srgbClr[@val="7AC943"]]//a:xfrm[@rot="1200000"]')[0]  # the size is the block's own
        self.assertEqual([round(int(v) / 7620) for v in (body[0].get('x'), body[0].get('y'), body[1].get('cx'), body[1].get('cy'))],
                         [840, 340, 300, 150])
        cut = find('//p:sp[.//a:srgbClr[@val="2E1A62"]]//a:xfrm')[0]
        self.assertLessEqual(int(cut[0].get('x')) / 7620, 1200)
        self.assertIsNone(cut.get('rot'))


if __name__ == '__main__':
    unittest.main()
