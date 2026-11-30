"""A brand book as a PDF reference: which pages the models see; its named fonts in the user's note."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from bot.editable import brandbook
from bot.editable.brandbook import Book, Terms
from bot.editable.passport import PassportAnswer, Fonts, finish

FILLER = ' '.join(['описание правила оформления материалов компании'] * 10)
RU = Terms(brandbook=True, language='русский', slides=['презентац', 'слайд', 'powerpoint'],
           style=['палитр', 'фирменные цвета', 'шрифт', 'гарнитур'], graphics=['паттерн', 'графический элемент'],
           logo=['логотип'], skip=['содержание', 'глоссарий'])


def book(pages: dict, count=30, sections=()):
    """A PDF's text: the given pages, the rest plain text about the brand."""
    return Book([pages.get(n, f'{n} {FILLER}') for n in range(1, count + 1)], [50] * count, list(sections))


class PickTests(unittest.TestCase):
    def test_not_a_brand_book(self):
        b = book({5: f'презентация отчёта {FILLER}'})
        self.assertIsNone(brandbook.pick(b, RU.model_copy(update={'brandbook': False})))

    def test_slides_then_palette_and_fonts_plus_calm_pages(self):
        b = book({
            2: f'содержание логотип 4 цвета 8 шрифты 10 презентация 20 {FILLER}',
            4: f'охранное поле логотипа {FILLER}',
            8: f'фирменные цвета pantone {FILLER}', 10: f'шрифт гарнитура {FILLER}',
            12: f'паттерн и графический элемент {FILLER}',
            19: '06.04. презентация',  # a section title page
            20: f'шаблон презентации powerpoint, формат слайдов {FILLER}',
            21: f'внутренний слайд в одну колонку {FILLER}'})
        b.drawn[14] = 0  # page 15: text without drawings
        got = brandbook.pick(b, RU)
        self.assertTrue({20, 21, 8, 10, 12, 4} <= set(got))
        self.assertNotIn(2, got)  # contents
        self.assertNotIn(19, got)
        self.assertIn(15, got)  # the calm page
        self.assertNotIn(22, got)  # only the pages where something was found: no neighbours
        self.assertEqual(got, sorted(got))

    def test_at_most_thirty_pages(self):
        b = book({n: f'слайд {n} {FILLER}' for n in range(2, 60)}, count=60)
        self.assertEqual(len(brandbook.pick(b, RU)), brandbook.MAX_PAGES)

    def test_bookmarks_first(self):
        # The section «Шаблоны презентаций» (pp. 20–22) by its bookmark; the word on p. 5 is not taken then.
        b = book({5: 'как в презентации ' + ' '.join(['описание правила'] * 5)}, sections=[('логотип', 2, 4), ('шаблоны презентаций', 20, 22),
                                                                  ('носители', 23, 30)])
        got = brandbook.pick(b, RU)
        self.assertTrue({20, 21, 22} <= set(got))
        self.assertNotIn(5, got)

    def test_words_of_the_documents_language(self):
        # Thai is written without spaces: the term is found inside the line.
        thai = Terms(brandbook=True, language='тайский', slides=['สไลด์'], style=['สี'])
        b = Book([f'หน้า{n}ข้อความทั่วไปของแบรนด์' * 4 for n in range(1, 21)], [50] * 20)
        b.texts[9] = 'รูปแบบสไลด์นำเสนอ' * 6
        self.assertIn(10, brandbook.pick(b, thai))
        # An English word inside another is not taken: «slide» is not in «landslides».
        self.assertFalse(brandbook.has('landslides of data', ['slide']))
        self.assertTrue(brandbook.has('slide template', ['slide']))

    def test_contents_by_growing_page_numbers(self):
        self.assertTrue(brandbook.contents('о компании 4 ценности 6 принципы 8 бренд 10 логотип 14 цвета 18', 30))
        self.assertFalse(brandbook.contents('основные цвета cmyk 0 0 0 100 rgb 255 255 255 0 0 0', 30))


class ClassifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def pdf(self, texts: list[str], bookmarks=()) -> Path:
        """A PDF with a text layer (Helvetica: Latin) and bookmarks (title, page)."""
        import pikepdf
        pdf = pikepdf.new()
        font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                                                    BaseFont=pikepdf.Name.Helvetica))
        for text in texts:
            pdf.add_blank_page()
            page = pdf.pages[-1]
            page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
            page.Contents = pdf.make_stream(f'BT /F1 10 Tf 10 10 Td ({text}) Tj ET 0 0 5 5 re f'.encode('latin-1'))
        with pdf.open_outline() as tree:
            for title, n in bookmarks:
                tree.root.append(pikepdf.OutlineItem(title, n - 1))
        path = Path(self.tmp.name) / 'book.pdf'
        pdf.save(path)
        return path

    def test_bookmarks_are_read_with_their_ranges(self):
        path = self.pdf(['page text'] * 12, [('Logo', 2), ('Presentation templates', 6), ('Signs', 9)])
        self.assertEqual(brandbook.read(path).sections,
                         [('logo', 2, 5), ('presentation templates', 6, 8), ('signs', 9, 12)])

    def test_the_prompt_decides_and_the_pages_are_cached(self):
        from bot.editable.reference import classify, pages_of
        filler = ' '.join(['the rules of the corporate design of the company'] * 3)
        texts = [f'{n} {filler}' for n in range(1, 13)]
        texts[6] = f'slide template {filler}'
        path = self.pdf(texts)
        en = Terms(brandbook=True, language='английский', slides=['slide'], style=['colour'])
        ask = AsyncMock(return_value=en)
        asyncio.run(classify(path, ask))
        self.assertIn('Страницы:', ask.await_args.args[0])
        pages, book_ = pages_of(path)
        self.assertTrue(book_)
        self.assertIn(7, pages)
        self.assertEqual(json.loads(path.with_suffix('.pages.json').read_text(encoding='utf-8'))['terms']['language'],
                         'английский')
        asyncio.run(classify(path, ask))  # cached: asked once
        ask.assert_awaited_once()

    def test_without_text_or_on_failure_the_usual_pages(self):
        from bot.editable.reference import classify, pages_of
        from bot.llm import LLMError
        path = self.pdf([''] * 12)  # no text layer: only OCR would read it
        ask = AsyncMock()
        asyncio.run(classify(path, ask))
        ask.assert_not_awaited()
        self.assertFalse(pages_of(path)[1])
        path.with_suffix('.pages.json').unlink()
        path = self.pdf([' '.join(['readable text of the page'] * 5)] * 12)
        ask = AsyncMock(side_effect=LLMError('down', False))
        with self.assertLogs('bot.editable.reference', level='WARNING'):
            asyncio.run(classify(path, ask))
        self.assertFalse(path.with_suffix('.pages.json').exists())  # asked again next time


class BrandFontsTests(unittest.TestCase):
    def test_named_fonts_go_to_the_note(self):
        body = '# ПЕРСОНАЛЬНЫЙ СТИЛЬ — проба\n\n## ФОН\n- фон\n\n## ТОКЕНЫ\n```css\n:root{ --bg:#FFFFFF; --text:#111111; }\n```\n'
        answer = PassportAnswer(passport=body, fonts=Fonts(heading='Montserrat', body='Inter', numbers='Inter'),
                                brand_fonts=['RussianRail', 'Inter'])
        available = {'Montserrat': {'coverage': [[32, 1200]]}, 'Inter': {'coverage': [[32, 1200]]}}
        p = finish(answer, '## ФОН\n', available, [], '## ДЕТАЛИ\n')
        self.assertEqual(p.substitutions, ['RussianRail → Inter'])


class LogoTests(unittest.TestCase):
    def test_cut_from_its_page_and_put_in_a_corner(self):
        import io
        from PIL import Image as P, ImageDraw
        from bot import background_spec as bs
        page = P.new('RGB', (1000, 700), 'white')
        ImageDraw.Draw(page).rectangle((400, 300, 599, 379), fill=(200, 20, 30))  # the logo: 200×80
        buf = io.BytesIO(); page.save(buf, 'PNG')
        logo = bs.logo_cutout(buf.getvalue(), (38, 40, 25, 18))  # the model's frame, a little wider
        self.assertEqual(P.open(io.BytesIO(logo)).size, (200, 80))
        bg = io.BytesIO(); P.new('RGB', (1600, 900), (10, 40, 90)).save(bg, 'PNG')
        out = P.open(io.BytesIO(bs.place_logo(bg.getvalue(), logo, 'top-right', 10))).convert('RGB')
        self.assertEqual(out.getpixel((1600 - 36 - 10, 36 + 10)), (200, 20, 30))  # 4 % margin, 90 px high
        self.assertEqual(out.getpixel((10, 10)), (10, 40, 90))
        choice = bs.BrandbookChoice(clean_page=3, slide=False, palette_page=2, example_page=2)
        self.assertEqual(choice.style_pages(), [2])


class SlideSampleTests(unittest.TestCase):
    def test_a_book_without_slides_has_no_sample(self):
        b = book({4: f'охранное поле {FILLER}', 8: f'фирменные цвета {FILLER}',
                  9: f'representation of the brand {FILLER}'})
        en = RU.model_copy(update={'slides': ['presentation', 'slide']})
        found = brandbook.pages(b, en)
        self.assertIsNotNone(found)
        self.assertEqual(found[1], [])  # «representation» is not «presentation»: no slide sample


if __name__ == '__main__':
    unittest.main()
