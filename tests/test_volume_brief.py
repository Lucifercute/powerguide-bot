"""Volume chosen by a button and the brief before the plan (27.11.2026)."""
import unittest
from pathlib import Path

from bot.handlers import BRIEF_TITLE, brief_text, volume_keyboard
from bot.pipeline import (MAX_SLIDES, MAX_SLIDES_LARGE, SKIPPED_ANSWER, SLIDE_LIMIT_NOTE, VOLUME_CHOICES,
                          VOLUME_KEY, slide_ceiling, slide_limit_note, volume_choice)
from bot.presentation import volume_found
from bot.questions import QuestionBank

ROOT = Path(__file__).resolve().parents[1]


class VolumeTests(unittest.TestCase):
    def test_answers_map_to_buttons(self):
        small, large, _ = VOLUME_CHOICES
        cases = {small: small, large: large, '5-6 слайдов': large, '4': small, '3 слайда': small,
                 '5': large, '6 слайдов': large, '4–5 слайдов': large, '4 слайда, первый — титульный': small}
        for answer, choice in cases.items():
            self.assertEqual(volume_choice(answer), choice, answer)

    def test_no_button_for_minutes_words_or_more_than_the_limit(self):
        for answer in ('7', '10-15 слайдов', '20 минут', 'не знаю', SKIPPED_ANSWER, '', None, '0'):
            self.assertIsNone(volume_choice(answer), answer)

    def test_seven_to_ten_only_with_the_limit_ten(self):
        small, large, largest = VOLUME_CHOICES
        self.assertIsNone(volume_choice(largest))  # a 6-slide code: no such button, the question is asked again
        cases = {largest: largest, '8': largest, '7–10 слайдов': largest, '10 слайдов': largest, '5': large, '3': small}
        for answer, choice in cases.items():
            self.assertEqual(volume_choice(answer, MAX_SLIDES_LARGE), choice, answer)
        self.assertIsNone(volume_choice('12 слайдов', MAX_SLIDES_LARGE))
        self.assertEqual(slide_ceiling({VOLUME_KEY: largest}), MAX_SLIDES_LARGE)
        for answers in ({VOLUME_KEY: large}, {VOLUME_KEY: small}, {}, None):
            self.assertEqual(slide_ceiling(answers), MAX_SLIDES)
        self.assertIn(f'Больше {MAX_SLIDES_LARGE}', slide_limit_note({VOLUME_KEY: largest}))

    def test_plan_note_names_the_chosen_range(self):
        note = slide_limit_note({VOLUME_KEY: VOLUME_CHOICES[0]})
        self.assertIn(VOLUME_CHOICES[0], note)
        self.assertIn(f'Больше {MAX_SLIDES}', note)
        self.assertEqual(slide_limit_note({}), SLIDE_LIMIT_NOTE)  # older sessions keep the ceiling note
        self.assertEqual(slide_limit_note({VOLUME_KEY: '10-15 слайдов'}), SLIDE_LIMIT_NOTE)

    def test_found_volume_becomes_a_button_or_is_asked(self):
        self.assertEqual(volume_found({VOLUME_KEY: '5 слайдов', 'about.goal': 'x'}),
                         {VOLUME_KEY: VOLUME_CHOICES[1], 'about.goal': 'x'})
        self.assertEqual(volume_found({VOLUME_KEY: '10-15 слайдов', 'about.goal': 'x'}), {'about.goal': 'x'})

    def test_volume_keyboard_has_the_pro_button(self):
        texts = [b.text for row in volume_keyboard().inline_keyboard for b in row]
        self.assertEqual(texts, [*VOLUME_CHOICES[:2], '6+ слайдов в Pro-версии'])
        texts = [b.text for row in volume_keyboard(MAX_SLIDES_LARGE).inline_keyboard for b in row]
        self.assertEqual(texts, [*VOLUME_CHOICES, '10+ слайдов в Pro-версии'])


class BriefTests(unittest.TestCase):
    def test_brief_lists_every_point_in_short(self):
        survey = QuestionBank(ROOT / 'questions.yaml').load()
        text = brief_text(survey, {'about.goal': 'Купить <много>', VOLUME_KEY: VOLUME_CHOICES[0],
                                   'audience.viewers': SKIPPED_ANSWER})
        self.assertTrue(text.startswith(f'<b>{BRIEF_TITLE}</b>'))
        self.assertIn('<b>Цель:</b> Купить &lt;много&gt;', text)  # escaped
        self.assertIn(f'<b>Объём:</b> {VOLUME_CHOICES[0]}', text)
        self.assertIn('<b>Зрителей:</b> не указано', text)
        self.assertEqual(text.count('<b>') - 1, len(survey.questions))  # every point, found or typed


if __name__ == '__main__':
    unittest.main()
