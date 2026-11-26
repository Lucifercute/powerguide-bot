"""The user's photo on an editable slide: frame in its proportions, nothing on top, never cropped hard (26.11.2026)."""
import base64
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

from PIL import Image

from bot.editable.browser import chrome_path, render
from bot.editable.html import slide_contract, template, text_fallback_markup, text_fallback_spec, validate_markup
from bot.editable.layout import slide_issues
from bot.editable.models import VisualPlan
from bot.editable.service import photo_preview


def spec():
    return VisualPlan.model_validate({'title': 'T', 'slides': [
        dict(number=1, title='Команда', message='m', visual_type='text', form=None, composition='',
             nodes=[{'id': 'a', 'label': 'Один', 'detail': '', 'icon': ''}], edges=[], metrics=[], evidence=[])]}).slides[0]


PHOTO = SimpleNamespace(width=1200, height=800)


class UserPhotoRuleTests(unittest.TestCase):
    def test_contract_gives_the_photo_proportions(self):
        row = json.loads(slide_contract(spec(), True, PHOTO).split('TARGET_SLIDE\n')[1].split('\n')[0])
        self.assertIn('1200:800', row['user_image_frame'])
        self.assertIn('height = width × 0.667', row['user_image_frame'])
        self.assertIn('object-fit:cover', row['user_image_frame'])
        no_photo = json.loads(slide_contract(spec()).split('TARGET_SLIDE\n')[1].split('\n')[0])
        self.assertIsNone(no_photo['user_image_frame'])

    def test_code_fallback_frames_the_photo_in_its_proportions(self):
        text = text_fallback_spec(spec())
        markup = text_fallback_markup(text, True, PHOTO)
        validate_markup(markup, text, True)
        self.assertIn('aspect-ratio:1200/800', markup.html)
        self.assertIn('object-fit:cover', markup.html)

    def test_frame_and_cover_findings_become_hints(self):
        found = slide_issues({'userPhotos': [{'slide': 2, 'items': [
            {'own': 1.5, 'frame': .75, 'off': .5, 'fit': 'contain', 'covered': ['Подпись'], 'badFrame': True}]}]})
        self.assertEqual(len(found[2]), 2)
        self.assertIn('height = width / 1.500', found[2][0])
        self.assertIn('Подпись', found[2][1])

    def test_drone_and_phone_mpo_photos_are_accepted(self):
        from bot.web.uploads import inspect_image
        out = io.BytesIO()
        Image.new('RGB', (64, 36), 'green').save(out, format='MPO', save_all=True,
                                                 append_images=[Image.new('RGB', (64, 36), 'blue')])
        self.assertEqual(Image.open(io.BytesIO(out.getvalue())).format, 'MPO')
        self.assertEqual(inspect_image(out.getvalue()), ((64, 36), '.jpg'))

    def test_model_sees_a_small_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'big.png'
            Image.new('RGB', (3000, 1500), 'red').save(path)
            data, mime = photo_preview(path)
            self.assertEqual(mime, 'image/jpeg')
            self.assertEqual(Image.open(io.BytesIO(data)).size, (1024, 512))


class SlideLimitTests(unittest.IsolatedAsyncioTestCase):
    """Standard version: at most MAX_SLIDES (6) slides in the plan."""

    @staticmethod
    def plan(count):
        slides = ''.join(f'СЛАЙД {n}\nЗАГОЛОВОК: Тема {n}\nТИП: текст\nСОДЕРЖАНИЕ: пункт {n}\n\n' for n in range(1, count + 1))
        return slides + 'НЕ ХВАТАЕТ ДАННЫХ\nнет\n'

    def test_limit_is_six_and_extra_slides_are_dropped(self):
        from bot.pipeline import MAX_SLIDES
        from bot.plan import keep_slides, missing_data, plan_slides
        self.assertEqual(MAX_SLIDES, 6)
        kept = keep_slides(self.plan(8), 6)
        self.assertEqual(list(plan_slides(kept)), [1, 2, 3, 4, 5, 6])
        self.assertIn('НЕ ХВАТАЕТ ДАННЫХ', kept)
        self.assertEqual(missing_data(kept), ({}, []))

    async def test_long_plan_is_shortened_by_the_model_or_cut(self):
        from bot.pipeline import Pipeline
        pipeline = object.__new__(Pipeline)
        answers = [self.plan(5), self.plan(9)]

        async def generate(prompt):
            self.assertIn('Сократи', prompt)
            return answers.pop(0), 'm'
        pipeline.llm = SimpleNamespace(generate=generate)
        self.assertEqual(len(plan_slides_of(await pipeline.fit_plan(self.plan(8)))), 5)
        self.assertEqual(len(plan_slides_of(await pipeline.fit_plan(self.plan(8)))), 6)  # model failed: cut
        self.assertEqual(await pipeline.fit_plan(self.plan(4)), self.plan(4))  # within the limit: no request


def plan_slides_of(plan):
    from bot.plan import plan_slides
    return plan_slides(plan)


class UserPhotoRenderTests(unittest.IsolatedAsyncioTestCase):
    async def test_frame_off_proportions_is_shown_whole_and_reported(self):
        try:
            chrome_path()
        except RuntimeError:
            self.skipTest('Chrome required')
        exporter = Path(__file__).resolve().parents[1] / 'bot/editable/export-pptx.js'
        out = io.BytesIO()
        Image.new('RGB', (300, 200), 'teal').save(out, format='PNG')
        src = 'data:image/png;base64,' + base64.b64encode(out.getvalue()).decode()
        source = f'''<!DOCTYPE html><html><head><style>body{{margin:0}}
            .slide{{width:1600px;height:900px;position:relative;background:#fff;font-family:Arial}}
            h1{{position:absolute;left:80px;top:40px;margin:0;font-size:48px}}
            img{{position:absolute;object-fit:cover}}
            .good{{left:100px;top:200px;width:450px;height:300px}}
            .bad{{left:900px;top:200px;width:300px;height:400px}}
            p{{position:absolute;left:120px;top:400px;margin:0;font-size:28px}}</style></head><body><div id="presentation-viewport">
            <section class="slide" data-slide="1" data-visual-type="text"><h1>Заголовок</h1>
            <img class="good" data-user-slide="1" src="{src}"><img class="bad" data-user-slide="1" src="{src}">
            <p>Подпись поверх</p></section>
            </div><script>POWERGUIDE_EXPORT_CONFIG={{width:1600,height:900,slideCount:1}};
            POWERGUIDE_PPTX_TEMPLATE={json.dumps(template(1, 1600, 900))};</script><script>{exporter.read_text(encoding='utf-8')}</script></body></html>'''
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)
            (p / 'test.html').write_text(source, encoding='utf-8')
            result = await render(p / 'test.html', p / 'test.pptx', 1, 1600, 900)
            good, bad = result['userPhotos'][0]['items']
            self.assertFalse(good['badFrame'])
            self.assertEqual(good['fit'], 'cover')
            self.assertEqual(good['covered'], ['Подпись поверх'])
            self.assertTrue(good['small'])  # 450×300 on 1600×900 is about 9 % of the slide
            self.assertTrue(any('35 %' in h for h in result['issues'][1]))
            self.assertTrue(bad['badFrame'])
            self.assertEqual(bad['fit'], 'contain')  # 50 % would be cut: shown whole instead
            self.assertTrue(any('не в его пропорциях' in h for h in result['issues'][1]))
            self.assertTrue(any('Текст лежит на фото' in h for h in result['issues'][1]))
            with ZipFile(p / 'test.pptx') as z:
                xml = z.read('ppt/slides/slide1.xml').decode()
            # Both photos are native pictures; the whole one has no crop.
            self.assertEqual(xml.count('<p:pic>'), 2)


if __name__ == '__main__':
    unittest.main()
