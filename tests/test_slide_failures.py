"""A cut or unusable slide answer must not stop the whole deck (25.11.2026)."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from bot import llm
from bot.editable.html import text_fallback_markup, text_fallback_spec, validate_markup
from bot.editable.models import SlideMarkup, VisualPlan
from bot.editable.service import EditableService


def plan():
    return VisualPlan.model_validate({'title': 'T', 'slides': [
        dict(number=1, title='Steps', message='m', visual_type='process', form='steps', composition='',
             nodes=[{'id': 'a', 'label': 'Один', 'detail': 'первый', 'icon': 'flag'},
                    {'id': 'b', 'label': 'Два', 'detail': '', 'icon': 'star'}],
             edges=[{'source': 'a', 'target': 'b', 'label': ''}], metrics=[], evidence=[])]})


class SlideFailureTests(unittest.TestCase):
    def test_cut_answer_is_rejected_with_quote_hint(self):
        spec = plan().slides[0]
        cut = SlideMarkup(css='.x{color:red}', html="<section class='slide' data-slide='1'><svg viewBox=")
        with self.assertRaisesRegex(ValueError, 'одинарные кавычки'):
            validate_markup(cut, spec)
        with self.assertRaisesRegex(ValueError, 'оборван'):
            validate_markup(SlideMarkup(css='.x{color:', html='</section>'), spec)

    def test_code_fallback_passes_the_text_contract(self):
        text = text_fallback_spec(plan().slides[0])
        markup = text_fallback_markup(text)
        validate_markup(markup, text)
        self.assertIn('Один', markup.html)
        self.assertIn('первый', markup.html)
        self.assertEqual(text.visual_type, 'text')
        self.assertFalse(any(n.icon for n in text.nodes))

    def test_failed_slide_becomes_text_and_failed_repair_is_dropped(self):
        service = object.__new__(EditableService)
        service.parallel = 2
        service.simplified = set()
        p = plan()

        async def stage(folder, name, *args, **kwargs):
            raise ValueError(f'Не удалось проверить этап {name}')
        service._json_stage = stage
        out = asyncio.run(service._slides(None, p, [1], lambda s, extra='': '', {}, None))
        self.assertEqual(p.slides[0].visual_type, 'text')
        self.assertEqual(service.simplified, {1})
        self.assertIn('Один', out[1].html)
        out = asyncio.run(service._slides(None, p, [1], lambda s, extra='': '', {}, None,
                                          suffix='-repair', simplify=False))
        self.assertEqual(out, {})


class EmptyAnswerTests(unittest.TestCase):
    def test_empty_text_answer_is_retried_on_the_same_model(self):
        answers = [SimpleNamespace(text='', candidates=[SimpleNamespace(finish_reason='FinishReason.STOP')]),
                   SimpleNamespace(text='ok', candidates=[], usage_metadata=None)]

        async def generate_content(**kwargs):
            return answers.pop(0)
        target = SimpleNamespace(name='m', model='m', client=SimpleNamespace(
            aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))))
        with patch.object(llm, '_usage', lambda r: ''):
            text, _ = asyncio.run(llm._generate_with_fallback([target], 'q', None, lambda r: r.text or None,
                                                              retry_delays=(0, 0), retry_empty=True))
        self.assertEqual(text, 'ok')


if __name__ == '__main__':
    unittest.main()
