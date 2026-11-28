import base64
import io
import unittest
from zipfile import ZipFile

from bot.editable.fonts import drop_unused_fonts, font_bundle
from bot.editable.html import template

RUN = ('<a:r><a:rPr lang="ru-RU"><a:latin typeface="{0}"/></a:rPr><a:t>Текст</a:t></a:r>')


def deck(used):
    """A one-slide PPTX with Montserrat (and the Inter fallback) embedded and `used` in the text."""
    files = {n: base64.b64decode(v) for n, v in
             template(1, 1600, 900, font_bundle({'body': 'Montserrat', 'heading': 'Montserrat',
                                                 'numbers': 'Montserrat'})['faces']).items()}
    slide = files['ppt/slides/slide1.xml'].decode('utf-8')
    body = ('<p:sp><p:nvSpPr><p:cNvPr id="9" name="t"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr><p:spPr/>'
            '<p:txBody><a:bodyPr/><a:p>' + ''.join(RUN.format(f) for f in used) + '</a:p></p:txBody></p:sp>')
    files['ppt/slides/slide1.xml'] = slide.replace('</p:spTree>', body + '</p:spTree>').encode('utf-8')
    out = io.BytesIO()
    with ZipFile(out, 'w') as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


def embedded(data):
    with ZipFile(io.BytesIO(data)) as z:
        xml = z.read('ppt/presentation.xml').decode('utf-8')
        rels = z.read('ppt/_rels/presentation.xml.rels').decode('utf-8')
        fonts = sorted(n for n in z.namelist() if n.startswith('ppt/fonts/'))
    return xml, rels, fonts


class DropUnusedFontsTests(unittest.TestCase):
    def test_unused_fallback_is_removed(self):
        xml, rels, fonts = embedded(drop_unused_fonts(deck(['Montserrat'])))
        self.assertIn('typeface="Montserrat"', xml)
        self.assertNotIn('typeface="Inter"', xml)
        self.assertEqual(len(fonts), 2)  # Montserrat regular and bold
        self.assertEqual(rels.count('/font"'), 2)
        for name in fonts:
            self.assertIn(name.removeprefix('ppt/'), rels)

    def test_used_fallback_stays(self):
        data = deck(['Montserrat', 'Inter'])
        self.assertIs(drop_unused_fonts(data), data)

    def test_nothing_used_removes_the_list(self):
        xml, rels, fonts = embedded(drop_unused_fonts(deck(['Arial'])))
        self.assertNotIn('embeddedFontLst', xml)
        self.assertNotIn('embedTrueTypeFonts', xml)
        self.assertEqual(fonts, [])
        self.assertNotIn('/font"', rels)


if __name__ == '__main__':
    unittest.main()
