"""The personal style from the user's reference: the PPTX reference, the passport's checks by code,
the Mini App flow with the sample slide, the passport in the generation. No model, no Chrome."""
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from pptx import Presentation
from pptx.util import Inches, Pt

from bot.editable.passport import Passport, PassportAnswer, Fonts, finish, style_note, fix_contrast, solid, contrast, measured_zones
from bot.editable.reference import picked, slides_deck, layout_deck, pptx_fonts, slide_number, add_slide_numbers, kind_of, pdf_pages
from bot.pipeline import STYLE_PASSPORT, STYLE_PASSPORT_ALT, STYLE_SAMPLE, STYLE_REF, BACKGROUND_CHOICE, BACKGROUND
from bot.background_spec import BackgroundSpec, Band, Fill, render, drawable, Layout, Area, Seam, compose, title_area, title_color
from bot.editable.passport import title_zones
from bot.editable.zones import check_zones
from unittest.mock import AsyncMock
from PIL import Image as PILImage

from tests import test_miniapp
from tests.test_miniapp import FAKE_PASSPORT

NUMBER_FIELD = ('<a:fld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'id="{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}" type="slidenum"><a:rPr lang="ru-RU" sz="1400"/><a:t>2</a:t></a:fld>')


def deck(path: Path, slides=6, numbered=False):
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    for n in range(1, slides + 1):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1))
        run = box.text_frame.paragraphs[0].add_run()
        run.text = f'Слайд {n} — длинный текст для подсчёта шрифта'
        run.font.name = 'Arial Narrow'
        run.font.size = Pt(24)
        if numbered:
            num = slide.shapes.add_textbox(Inches(12), Inches(7), Inches(1), Inches(0.4))
            p = num.text_frame.paragraphs[0]._p
            from lxml import etree
            p.append(etree.fromstring(NUMBER_FIELD))
    prs.save(path)


class ReferenceDeckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_picked_slides_and_layout_slide(self):
        self.assertEqual(picked(1), [1])
        self.assertEqual(picked(5), [1, 2, 3, 4, 5])
        self.assertEqual(picked(8), [1, 2, 4, 6, 8])
        self.assertEqual(picked(40), [1, 4, 15, 27, 38])
        src = self.root / 'ref.pptx'
        deck(src)
        deck(src, slides=12)
        slides_deck(src, self.root / 's.pptx')
        self.assertEqual(len(Presentation(self.root / 's.pptx').slides), 5)
        layout_deck(src, self.root / 'l.pptx')
        empty = Presentation(self.root / 'l.pptx').slides
        self.assertEqual(len(empty), 1)
        self.assertFalse(any(s.has_text_frame and s.text_frame.text for s in empty[0].shapes))

    def test_fonts_and_slide_number(self):
        src = self.root / 'ref.pptx'
        deck(src)
        self.assertEqual(pptx_fonts(src)[0], 'Arial Narrow')
        self.assertIsNone(slide_number(src))
        deck(src, numbered=True)
        spec = slide_number(src)
        self.assertAlmostEqual(spec['x'], 12 / 13.333 * 100, places=0)
        self.assertEqual(spec['size'], 14)

    def test_numbers_added_to_all_slides_but_the_title(self):
        src = self.root / 'out.pptx'
        deck(src, slides=3)
        add_slide_numbers(src, {'x': 90, 'y': 92, 'w': 6, 'h': 5, 'size': 12, 'color': '336699', 'align': 'r'}, 'Inter')
        with zipfile.ZipFile(src) as z:
            xml = [z.read(f'ppt/slides/slide{n}.xml').decode() for n in (1, 2, 3)]
        self.assertNotIn('type="slidenum"', xml[0])
        self.assertTrue(all('type="slidenum"' in x and '336699' in x and 'typeface="Inter"' in x for x in xml[1:]))

    def test_a_long_pdf_gives_the_cover_and_pages_spread_over_it(self):
        import pikepdf
        pdf = pikepdf.new()
        for n in range(40):
            pdf.add_blank_page(page_size=(200 + n, 100))  # the width tells the page apart
        src = self.root / 'long.pdf'
        pdf.save(src)
        with pikepdf.open(io.BytesIO(pdf_pages(src))) as small:
            widths = [int(p.mediabox[2]) for p in small.pages]
        self.assertEqual(len(widths), 5)
        self.assertEqual(widths[0], 200)            # the cover
        self.assertGreater(widths[-1], 230)          # pages from the whole document
        short = self.root / 'short.pdf'
        pikepdf.new().save(short)
        self.assertEqual(pdf_pages(short), short.read_bytes())

    def test_kind(self):
        self.assertEqual([kind_of(x) for x in ('a.PNG', 'b.pdf', 'c.pptx')], ['image', 'pdf', 'pptx'])


class PassportFinishTests(unittest.TestCase):
    EXAMPLE = '# СТИЛЬ 3\n\n## ОБЩЕЕ ДЛЯ ВСЕХ СТИЛЕЙ\n- общее правило\n\n## ФОН\n- пример\n'
    BODY = ('# ПЕРСОНАЛЬНЫЙ СТИЛЬ — проба\n\n## ОБЩЕЕ ДЛЯ ВСЕХ СТИЛЕЙ\n- переписано моделью\n\n## ФОН\n'
            '- Зона заголовка: x 5–80 %, y 5–20 %.\n- Зона контента: x 5–95 %, y 20–92 %.\n\n## ТОКЕНЫ\n```css\n:root{\n'
            '  --bg:#121418; --surface:#1D2128; --primary:#0088B2; --primary-dark:#006688; --on-primary:#FFFFFF;\n'
            '  --text:#FFFFFF; --text-muted:#5A5A5A; --series-1:#0088B2;\n}\n```\n')

    def test_common_section_fonts_contrast_and_substitution(self):
        answer = PassportAnswer(passport=self.BODY, fonts=Fonts(heading='Montserrat', body='Comic Sans', numbers='Montserrat'),
                                details_color='text-muted', notes='')
        available = {'Montserrat': {'coverage': [[32, 1200]]}, 'Inter': {'coverage': [[32, 1200]]},
                     'Roboto Condensed': {'coverage': [[32, 1200]]}}
        p = finish(answer, self.EXAMPLE, available, ['Arial Narrow', 'Impact'], '## ДЕТАЛИ\n- правило\n- Цвет детали: text.')
        self.assertIn('- общее правило', p.passport)
        self.assertNotIn('переписано моделью', p.passport)
        self.assertEqual(p.fonts['body'], 'Inter')  # not in the set
        col = solid(p.passport)
        self.assertGreaterEqual(contrast(col['text-muted'], col['bg']), 4.5)
        self.assertGreaterEqual(contrast(col['on-primary'], col['primary']), 4.5)  # the accent got darker
        self.assertTrue(p.details.endswith('Блоки с деталями — не на primary.'))
        self.assertEqual(p.details.count('Цвет детали'), 1)
        self.assertEqual(p.substitutions[0], 'Arial Narrow → Inter')  # the most used font is the body text's
        self.assertIn('Arial Narrow', style_note(p.to_json()))
        self.assertEqual(Passport.from_json(p.to_json()), p)


class MeasuredZonesTests(unittest.TestCase):
    def test_code_zones_replace_the_models_and_a_patterned_background_keeps_them(self):
        model = ('## ФОН\n- Базовый цвет: #FFFFFF.\n- Зона заголовка: x 35–84 %, y 5–20 %.\n- Зона контента: x 35–95 %, y 20–92 %.\n'
                 '- Зоны без текста: x 0–34 %, y 0–100 % (дуга).\n\n## ТОКЕНЫ\n')
        code = 'Зона заголовка: x 5–84 %, y 5–20 %.\nЗона контента: x 5–95 %, y 20–92 %.\nЗоны без текста: x 85–96 %, y 3–22 %.'
        out = measured_zones(model, code)
        self.assertIn('- Зона контента: x 5–95 %', out)
        self.assertNotIn('35–95', out)
        self.assertNotIn('дуга', out)
        self.assertLess(out.index('Зоны без текста'), out.index('## ТОКЕНЫ'))
        self.assertEqual(measured_zones(model, 'Фон пёстрый: занято 50% площади.'), model)


SIMPLE = BackgroundSpec(simple=True, other='', field=Fill(color='#FFFFFF'),
                        bands=[Band(edge='top', offset=0, size=4, fill=Fill(color='#1D4E89', color2='#2FB3C2'))])


class SimpleBackgroundTests(unittest.TestCase):
    def test_field_and_a_gradient_band_are_drawn_exactly(self):
        im = PILImage.open(io.BytesIO(render(SIMPLE))).convert('RGB')
        self.assertEqual(im.size, (1600, 900))
        self.assertEqual(im.getpixel((800, 450)), (255, 255, 255))
        self.assertEqual(im.getpixel((0, 10)), (0x1D, 0x4E, 0x89))
        self.assertEqual(im.getpixel((1599, 10)), (0x2F, 0xB3, 0xC2))
        self.assertEqual(im.getpixel((800, 40)), (255, 255, 255))  # 4 % of 900 = 36 px

    def test_only_a_simple_background_with_nothing_else_is_drawn_by_code(self):
        self.assertTrue(drawable(SIMPLE))
        self.assertTrue(drawable(SIMPLE.model_copy(update={'other': 'тонкая сетка в полосе'})))  # small things are left out
        self.assertFalse(drawable(SIMPLE.model_copy(update={'simple': False})))
        self.assertFalse(drawable(None))


class LayoutComposeTests(unittest.TestCase):
    def test_field_area_seams_and_graphics_through_the_mask(self):
        art = io.BytesIO()
        PILImage.new('RGB', (1600, 900), (10, 200, 10)).save(art, 'PNG')  # the image model drew green everywhere
        layout = Layout(plain_field=True, field='#FFFFFF', areas=[
            Area(kind='band', x=0, y=0, w=100, h=5, content='graphic', color='#00AA00', seam=Seam(kind='line', width=4, color='#FF0000')),
            Area(kind='corner', x=80, y=70, w=20, h=30, content='solid', color='#0000FF', seam=Seam(kind='soft', width=5))])
        im = PILImage.open(io.BytesIO(compose(layout, art.getvalue()))).convert('RGB')
        self.assertEqual(im.getpixel((800, 450)), (255, 255, 255))      # the field stays clean
        self.assertEqual(im.getpixel((800, 20)), (10, 200, 10))         # graphics only in their area
        self.assertEqual(im.getpixel((800, 45)), (255, 0, 0))           # the divider on the band's border
        self.assertEqual(im.getpixel((1590, 890)), (0, 0, 255))         # the corner, full at the slide's edge
        mid = im.getpixel((1280, 800))                                  # its soft border: between the two
        self.assertTrue(0 < mid[0] < 255 and mid[2] == 255)


class TitleFieldTests(unittest.TestCase):
    BAND = Area(kind='band', role='title', x=0, y=0, w=100, h=10, content='solid', color='#F37021', seam=Seam(kind='hard'))

    def test_zones_put_the_title_inside_the_field_and_the_content_below(self):
        zones = ('Зона заголовка: x 5–95 %, y 5–20 % (≈).\nЗона контента: x 5–95 %, y 20–92 % (≈).\n'
                 'Зоны без текста: x 0–100 %, y 0–11 %; x 88–96 %, y 90–99 %.')
        out = title_zones(zones, (0, 0, 100, 10), '#FFFFFF')
        self.assertIn('Поле заголовка: x 0–100 %, y 0–10 %', out)
        self.assertIn('цвет заголовка #FFFFFF', out)
        self.assertIn('Зона заголовка: x 5–95 %, y 0–10 %', out)
        self.assertIn('Зона контента: x 5–95 %, y 13–', out)
        self.assertNotIn('x 0–100 %, y 0–11 %', out)   # the field itself is not a place without text
        self.assertIn('x 88–96 %, y 90–99 %', out)

    def test_title_colour_follows_the_fields_pixels(self):
        bg = compose(Layout(plain_field=True, field='#FFFFFF', areas=[self.BAND]))
        self.assertEqual(title_area(Layout(plain_field=True, field='#FFFFFF', areas=[self.BAND])), self.BAND)
        self.assertEqual(title_color(bg, self.BAND), '#FFFFFF')
        light = self.BAND.model_copy(update={'color': '#F4F4F4'})
        self.assertEqual(title_color(compose(Layout(plain_field=True, field='#FFFFFF', areas=[light])), light), '#1A1A1A')
        self.assertIsNone(title_area(Layout(plain_field=True, field='#FFFFFF', areas=[self.BAND.model_copy(update={'role': 'decor'})])))

    def test_the_render_check_leaves_the_title_field_free(self):
        bg = compose(Layout(plain_field=True, field='#FFFFFF', areas=[self.BAND]))
        busy = check_zones(bg)['busy']
        free = check_zones(bg, (0, 0, 100, 10))['busy']
        self.assertIn('1', ''.join(busy[:5]))
        self.assertNotIn('1', ''.join(free[:9]))


class HolderBoxTests(unittest.TestCase):
    def test_exact_borders_of_the_holder_and_too_small_ones_dropped(self):
        from bot.background_spec import holder_box
        im = PILImage.new('RGB', (1600, 900), 'white')
        d = __import__('PIL.ImageDraw', fromlist=['ImageDraw']).Draw(im)
        d.rectangle([0, 18, 1600, 117], fill=(0, 160, 160))     # a header band: y 2-13 %
        d.rectangle([20, 130, 120, 150], fill=(0, 160, 160))    # a small label
        raw = io.BytesIO(); im.save(raw, 'PNG')
        box = holder_box(raw.getvalue(), (5, 0, 80, 10))       # the model's rough guess
        self.assertAlmostEqual(box[1], 2, delta=1)
        self.assertAlmostEqual(box[1] + box[3], 13, delta=1)
        self.assertGreater(box[2], 95)
        self.assertIsNone(holder_box(raw.getvalue(), (0, 14, 8, 3)))   # too small for a title


class PersonalStyleFlowTests(unittest.IsolatedAsyncioTestCase):
    # The Mini App fixtures of tests.test_miniapp (its own tests run there).
    asyncSetUp, asyncTearDown = test_miniapp.MiniAppTests.asyncSetUp, test_miniapp.MiniAppTests.asyncTearDown
    create, command, get, work, to_plan = (test_miniapp.MiniAppTests.create, test_miniapp.MiniAppTests.command, test_miniapp.MiniAppTests.get,
                                           test_miniapp.MiniAppTests.work, test_miniapp.MiniAppTests.to_plan)

    async def test_pdf_reference_gives_the_sample_and_the_passport_reaches_the_generation(self):
        p = await self.to_plan()
        p = await self.command(p, 'accept_plan')
        r = await self.client.post(f'/api/v1/projects/{p["id"]}/uploads', params={'kind': 'reference', 'revision': p['revision']},
                                   files={'file': ('brand.pdf', b'%PDF-1.4 fake', 'application/pdf')})
        self.assertLess(r.status_code, 300, r.text)
        p = await self.get(p)
        self.assertEqual((p['reference_kind'], p['reference_name']), ('pdf', 'brand.pdf'))
        p = await self.command(p, 'select_style')
        await self.work()
        p = await self.get(p)
        self.assertEqual(p['stage'], 'background')
        self.assertTrue(p['backgrounds'][0]['url'].endswith('/assets/' + STYLE_SAMPLE))
        self.assertEqual((await self.client.get(p['backgrounds'][0]['url'])).status_code, 200)
        self.assertTrue(p['can_redraw_background'])
        self.assertIn('Roboto Condensed', p['style_note'])
        refs, background = self.pipeline.editable_service.passport.await_args.args[:2]
        self.assertEqual(refs[0].mime_type, 'application/pdf')  # the model reads the PDF itself
        a = await self.db.get_artifacts(p['id'])
        self.assertEqual(Passport.from_json(a[STYLE_PASSPORT]), FAKE_PASSPORT)

    async def to_background_with_pdf(self):
        p = await self.to_plan()
        p = await self.command(p, 'accept_plan')
        r = await self.client.post(f'/api/v1/projects/{p["id"]}/uploads', params={'kind': 'reference', 'revision': p['revision']},
                                   files={'file': ('brand.pdf', b'%PDF-1.4 fake', 'application/pdf')})
        self.assertLess(r.status_code, 300, r.text)
        p = await self.command(await self.get(p), 'select_style')
        await self.work()
        return await self.get(p)

    async def test_a_simple_inner_background_is_drawn_by_code_without_the_image_model(self):
        self.pipeline.background_spec = AsyncMock(return_value=SIMPLE)
        p = await self.to_background_with_pdf()
        self.assertEqual(p['stage'], 'background')
        self.pipeline.background.assert_not_awaited()
        background = (await self.db.get_artifacts(p['id']))[BACKGROUND]
        self.assertEqual(PILImage.open(background).convert('RGB').getpixel((800, 450)), (255, 255, 255))

    async def test_with_a_reference_the_image_model_gets_the_references_mood(self):
        self.pipeline.background_spec = AsyncMock(return_value=SIMPLE.model_copy(update={'simple': False, 'other': 'волны по полю'}))
        await self.to_background_with_pdf()
        fields = self.pipeline.background.await_args.args[0]
        self.assertEqual(fields.mood, 'как на приложенном референсе')

    async def test_a_title_field_of_the_layout_reaches_the_passport(self):
        layout = Layout(plain_field=True, field='#FFFFFF', areas=[TitleFieldTests.BAND])
        self.pipeline.background_layout = AsyncMock(return_value=layout)
        p = await self.to_background_with_pdf()
        self.assertEqual(p['stage'], 'background')
        self.pipeline.background.assert_not_awaited()
        title_field = self.pipeline.editable_service.passport.await_args.args[4]
        self.assertEqual(title_field, ((0, 0, 100, 10), '#FFFFFF'))

    async def test_a_picture_reference_page_is_edited_into_the_background(self):
        self.pipeline.background_from_page = AsyncMock(return_value=(self.image, 'fake-image'))
        self.pipeline.background_cleanup = AsyncMock(return_value=None)  # nothing left to clean
        self.pipeline.background_title = AsyncMock(return_value=None)  # the title stands on the field
        p = await self.to_plan()
        p = await self.command(p, 'accept_plan')
        raw = io.BytesIO()
        PILImage.new('RGB', (400, 300), (10, 90, 160)).save(raw, 'PNG')
        r = await self.client.post(f'/api/v1/projects/{p["id"]}/uploads', params={'kind': 'reference', 'revision': p['revision']},
                                   files={'file': ('slide.png', raw.getvalue(), 'image/png')})
        self.assertLess(r.status_code, 300, r.text)
        p = await self.command(await self.get(p), 'select_style')
        await self.work()
        p = await self.get(p)
        self.assertEqual(p['stage'], 'background')
        page, ratio = self.pipeline.background_from_page.await_args.args
        self.assertEqual(page.mime_type, 'image/png')
        self.pipeline.background.assert_not_awaited()
        self.pipeline.background_cleanup.assert_awaited_once()

    async def test_redraw_is_refused_for_the_users_own_layout(self):
        p = await self.to_plan()
        p = await self.command(p, 'accept_plan')
        p = await self.command(p, 'select_style')
        await self.work()
        await self.db.save_artifact(p['id'], STYLE_REF, str(self.root / 'brand.pptx'), 'user')
        await self.db.commit()
        p = await self.get(p)
        self.assertFalse(p['can_redraw_background'])
        r = await self.client.post(f'/api/v1/projects/{p["id"]}/commands',
                                   json={'revision': p['revision'], 'action': 'change_background', 'change': 'redraw'})
        self.assertGreaterEqual(r.status_code, 400)
        self.assertIn('из вашей презентации', r.text)


class PassportContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_chosen_passport_is_the_style_of_the_generation(self):
        from types import SimpleNamespace
        from bot.db import Database
        from bot.editable.service import EditableService
        from bot.pipeline import PLAN
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            db = Database(folder / 'bot.db')
            await db.connect()
            sid = await db.start_session(42)
            await db.save_artifact(sid, PLAN.kind, 'СЛАЙД 1\nЗАГОЛОВОК: Тест\nТИП: титульный\nСОДЕРЖАНИЕ: —')
            second = Passport('# ВТОРОЙ', {'heading': 'Oswald', 'body': 'Roboto Condensed', 'numbers': 'Oswald'}, '- Деталь',
                              slide_number={'x': 90, 'y': 92, 'w': 6, 'h': 5, 'size': 12, 'color': None, 'align': 'r'})
            await db.save_artifact(sid, STYLE_PASSPORT, FAKE_PASSPORT.to_json())
            await db.save_artifact(sid, STYLE_PASSPORT_ALT, second.to_json())
            await db.save_artifact(sid, BACKGROUND_CHOICE, '2')
            service = EditableService(SimpleNamespace(), SimpleNamespace(), presets_dir=folder / 'presets')
            (folder / 'job').mkdir()
            context, *_ = await service._context(db, sid, folder / 'job', [1], (b'png', 'image/png'))
            await db.close()
        self.assertEqual(context['style_description'], '# ВТОРОЙ')
        self.assertEqual(context['font_policy']['body'], 'Roboto Condensed')
        self.assertEqual(context['slide_number']['x'], 90)


if __name__ == '__main__':
    unittest.main()
