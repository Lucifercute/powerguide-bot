"""The presentation's language is that of the request (17.12.2026): detection, the note for the model,
the check of the plan and its one translation."""
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

from bot import i18n
from bot.pipeline import Pipeline, language_note, plan_language, wrong_language

RU_PLAN = """СЛАЙД 1
ЗАГОЛОВОК: Машины «Синяя птица» устанавливали рекорды скорости
ТИП: титульный
СОДЕРЖАНИЕ: Развитие серии Blue Bird в 1924–1964 годах

СЛАЙД 2
ЗАГОЛОВОК: Малкольм Кэмпбелл преодолел рубеж в 150 миль в час
ТИП: текст
СОДЕРЖАНИЕ:
* 1924: первый рекорд на Sunbeam — 146 миль/ч
* 1925: Sunbeam превысил порог в 150 миль/ч
"""

EN_PLAN = """СЛАЙД 1
ЗАГОЛОВОК: Blue Bird cars set land speed records
ТИП: титульный
СОДЕРЖАНИЕ: The evolution of the series in 1924–1964

СЛАЙД 2
ЗАГОЛОВОК: Malcolm Campbell broke the 150 mph barrier
ТИП: текст
СОДЕРЖАНИЕ:
* 1924: the first record on a Sunbeam — 146 mph
* 1925: the Sunbeam went past 150 mph
"""


class RequestLanguageTests(unittest.TestCase):
    def tearDown(self):
        i18n.LANG.set(None)
        i18n.DECK.set(None)

    def test_letters_of_the_description(self):
        self.assertEqual(i18n.request_language('History of Blue Bird series race cars. Needs photos', 'ru'), 'en')
        self.assertEqual(i18n.request_language('История машин Blue Bird и рекорды Napier-Campbell', 'en'), 'ru')

    def test_an_explicit_ask_wins(self):
        self.assertEqual(i18n.request_language('Презентация о гибридной работе, на английском', 'ru'), 'en')
        self.assertEqual(i18n.request_language('Hybrid work for HR directors, in Russian please', 'en'), 'ru')

    def test_nothing_to_judge_falls_back_to_the_interface(self):
        self.assertEqual(i18n.request_language(None, 'en'), 'en')
        self.assertEqual(i18n.request_language('KPI 2026', 'ru'), 'ru')

    def test_deck_defaults_to_the_interface_and_picks_the_prompts(self):
        i18n.LANG.set('ru')
        self.assertEqual(i18n.deck(), 'ru')
        i18n.DECK.set('en')
        self.assertEqual(i18n.current(), 'ru')  # the messages stay in the interface language
        self.assertEqual(i18n.deck(), 'en')
        self.assertIn('LANGUAGE OF THE PRESENTATION: English', language_note())

    def test_other_scripts_and_latin_languages(self):
        self.assertEqual(i18n.request_language('ประวัติศาสตร์ของอาณาจักรอยุธยา สำหรับนักเรียนมัธยม', 'en'), 'th')
        self.assertEqual(i18n.request_language('中国茶的历史', 'en'), 'zh')
        self.assertEqual(i18n.request_language('Geschichte der Rennwagen von Mercedes für Schüler', 'en'), 'de')
        self.assertEqual(i18n.request_language('Historien om svenska bilar för elever på gymnasiet', 'en'), i18n.AUTO)
        i18n.DECK.set('th')
        self.assertIn('LANGUAGE OF THE PRESENTATION: Thai', language_note())
        self.assertTrue(wrong_language(EN_PLAN))
        i18n.DECK.set(i18n.AUTO)
        i18n.DECK_SAMPLE.set('Geschichte der Rennwagen')
        self.assertIn('«Geschichte der Rennwagen»', language_note())
        self.assertFalse(wrong_language(EN_PLAN))  # Latin against Latin is not judged
        self.assertTrue(wrong_language(RU_PLAN))
        i18n.DECK_SAMPLE.set(None)

    def test_plan_language_ignores_the_russian_labels(self):
        self.assertEqual(plan_language(EN_PLAN), 'en')
        self.assertEqual(plan_language(RU_PLAN), 'ru')
        i18n.DECK.set('en')
        self.assertTrue(wrong_language(RU_PLAN))
        self.assertFalse(wrong_language(EN_PLAN))


class LabelRepairTests(unittest.TestCase):
    def test_a_label_with_a_look_alike_letter_is_read(self):
        from bot.plan import normalize_plan, plan_slides, slide_fields
        plan = ('СЛАЙД 1\nЗАГОЛОВОК: วัดอรุณ\nТИП: текст\nСОดЕРЖАНИЕ:\n* Заголовки: x\n\n'
                'СЛAЙД 2\nЗАГОЛОВОК: b\nТИП: текст\nСОДЕРЖАНИЕ: y')
        fixed, fixes = normalize_plan(plan)
        self.assertEqual([slide_fields(t).type for t in plan_slides(fixed).values()], ['текст', 'текст'])
        self.assertIn('* Заголовки: x', fixed)
        self.assertEqual(len([f for f in fixes if f.startswith('метка')]), 2)


class FixLanguageTests(unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        i18n.DECK.set(None)

    def pipeline(self, answer):
        calls = []

        async def generate(prompt, *args, **kwargs):
            calls.append(prompt)
            return answer, 'stub'
        return Pipeline(SimpleNamespace(generate=generate), None, None, Path('prompts'), 0), calls

    async def test_a_russian_plan_of_an_english_deck_is_translated(self):
        i18n.DECK.set('en')
        pipeline, calls = self.pipeline(EN_PLAN)
        self.assertEqual(await pipeline.fix_language(RU_PLAN), EN_PLAN.strip())
        self.assertEqual(len(calls), 1)
        self.assertIn('into English', calls[0])

    async def test_a_plan_in_the_right_language_costs_nothing(self):
        i18n.DECK.set('en')
        pipeline, calls = self.pipeline('unused')
        self.assertEqual(await pipeline.fix_language(EN_PLAN), EN_PLAN)
        self.assertEqual(calls, [])

    async def test_a_bad_translation_keeps_the_plan(self):
        i18n.DECK.set('en')
        pipeline, _ = self.pipeline(RU_PLAN)  # still Russian
        self.assertEqual(await pipeline.fix_language(RU_PLAN), RU_PLAN)


if __name__ == '__main__':
    unittest.main()


class LatinLanguagesTests(unittest.TestCase):
    """Latin-script languages named by their words and letters (18.12.2026); the brief's choice wins."""

    SAMPLES = {
        'es': 'Presentación de nuestro nuevo reloj inteligente para los clientes y distribuidores, con las funciones de salud',
        'pt': 'Apresentação do nosso novo relógio inteligente para os clientes, com as funções de saúde e não só',
        'fr': 'Présentation de notre nouvelle montre pour les clients et les distributeurs, avec des fonctions de santé',
        'de': 'Präsentation unserer neuen Smartwatch für die Kunden und Händler, mit den Gesundheitsfunktionen und nicht nur',
        'it': 'Presentazione del nostro nuovo orologio per i clienti e i distributori, con le funzioni della salute che sono utili',
        'nl': 'Presentatie van ons nieuwe horloge voor de klanten en dealers, met de functies voor gezondheid en het welzijn',
        'pl': 'Prezentacja naszego nowego zegarka dla klientów i dystrybutorów, z funkcjami zdrowia, które są ważne',
        'tr': 'Yeni akıllı saatimizin müşteriler ve bayiler için sunumu, sağlık özellikleri ile birlikte çok daha iyi',
        'vi': 'Bài thuyết trình về đồng hồ thông minh mới của chúng tôi cho khách hàng và các đại lý với tính năng sức khỏe',
        'id': 'Presentasi jam tangan pintar baru kami untuk pelanggan dan distributor, dengan fitur kesehatan yang lengkap',
        'en': 'Presentation of our new smart watch for customers and dealers, with the health features and what they mean',
    }

    def test_samples(self):
        from bot.i18n import text_language
        for code, text in self.SAMPLES.items():
            with self.subTest(code=code):
                self.assertEqual(text_language(text), code)

    def test_brief_choice_wins(self):
        from bot.i18n import presentation_language
        text = self.SAMPLES['es']
        self.assertEqual(presentation_language(text, None, 'ru'), 'es')
        self.assertEqual(presentation_language(text, '', 'ru'), 'es')
        self.assertEqual(presentation_language(text, 'en', 'ru'), 'en')
        self.assertEqual(presentation_language(text, 'xx', 'ru'), 'es')

    def test_plan_language_check(self):
        from bot import i18n
        from bot.pipeline import wrong_language
        cases = [('es', 'es', False), ('es', 'auto', False), ('es', 'fr', False), ('es', 'en', True), ('es', 'th', True),
                 ('auto', 'en', False), ('en', 'es', True), ('th', 'en', True)]
        for wanted, found, wrong in cases:
            with self.subTest(wanted=wanted, found=found):
                token = i18n.DECK.set(wanted)
                try:
                    with mock.patch('bot.pipeline.plan_language', return_value=found):
                        self.assertEqual(wrong_language('plan'), wrong)
                finally:
                    i18n.DECK.reset(token)
