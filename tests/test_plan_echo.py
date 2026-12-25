"""The plan check sometimes repeats the brief and the data before the plan: the plan is taken out of the answer."""
import unittest
from unittest.mock import AsyncMock, MagicMock

from bot.pipeline import RU_LANGUAGE_NOTE, SLIDE_LIMIT_NOTE, Pipeline
from bot.plan import missing_data, only_plan, plan_slides

PLAN = '''СЛАЙД 1
ЗАГОЛОВОК: Переезд офиса
ТИП: титульный
СОДЕРЖАНИЕ: План и сроки

СЛАЙД 2
ЗАГОЛОВОК: Каждый сотрудник собирает свои вещи
ТИП: текст
СОДЕРЖАНИЕ:
- Подпишите коробки

НЕ ХВАТАЕТ ДАННЫХ
Слайд 2: сроки сборов

ОПОРА НА СТРУКТУРУ
Слайд 1: 1.1
Слайд 2: 1.2'''
DATA = 'ГЛАВНАЯ ИДЕЯ\n1. Переезд\n***\nНЕ ХВАТАЕТ ДАННЫХ\n- Сроки\n***'
ECHO = f'ТЕХНИЧЕСКОЕ ЗАДАНИЕ НА ПРЕЗЕНТАЦИЮ\n\nСлайд 1: титульный\n\nСТРУКТУРА ДАННЫХ\n\n{DATA}\n\nПОСЛАЙДОВЫЙ ПЛАН ПРЕЗЕНТАЦИИ\n\n'


class PlanEchoTests(unittest.IsolatedAsyncioTestCase):
    def test_the_repeated_request_is_cut_off(self):
        for note in ('', SLIDE_LIMIT_NOTE, '\n\nОБЪЁМ: 3–4 слайда, так выбрал заказчик.' + RU_LANGUAGE_NOTE,
                     '\n\nLANGUAGE OF THE PRESENTATION: English. Write every text in English.'):
            self.assertEqual(only_plan(ECHO + PLAN + note), PLAN)

    def test_the_corrected_plan_is_the_last_one(self):
        self.assertEqual(only_plan(ECHO + PLAN.replace('Подпишите', 'Старое:') + '\n\n' + PLAN), PLAN)

    def test_a_usual_answer_and_one_without_slides_stay(self):
        self.assertEqual(only_plan(PLAN), PLAN)
        marked = PLAN.replace('СЛАЙД 1', '**СЛАЙД 1**').replace('ЗАГОЛОВОК: П', '**ЗАГОЛОВОК:** П')
        self.assertEqual(only_plan(marked), marked)
        self.assertEqual(only_plan('Ошибок нет.'), 'Ошибок нет.')

    async def test_check_plan_uses_the_correction(self):
        pipeline = Pipeline.__new__(Pipeline)
        pipeline.prompts_dir = MagicMock()
        pipeline.llm = MagicMock(generate=AsyncMock(return_value=(ECHO + PLAN + RU_LANGUAGE_NOTE, 'model')))
        from unittest.mock import patch
        with patch('bot.pipeline.load_corridor_prompt', return_value='CHECK'):
            checked = await pipeline.check_plan({'tz': 'ТЗ', 'data': DATA}, 'старый план')
        self.assertEqual(list(plan_slides(checked)), [1, 2])
        self.assertEqual(missing_data(checked)[0], {2: ['сроки сборов']})


if __name__ == '__main__':
    unittest.main()
