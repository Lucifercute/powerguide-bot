"""Illustration limit grows with the volume (10.12.2026): 3 up to 6 slides, 5 from 7."""
import unittest

from bot.editable.html import max_illustrations, validate_plan
from bot.editable.models import SlidePlan, VisualPlan


def plan(count: int, illustrated: int) -> VisualPlan:
    return VisualPlan(title='T', slides=[
        SlidePlan(number=n, title=f'S{n}', message='m', visual_type='text', composition='ФОРМА: text_list.',
                  illustration='сюжет' if n <= illustrated else '', nodes=[], edges=[], metrics=[], evidence=[])
        for n in range(1, count + 1)])


class IllustrationLimitTests(unittest.TestCase):
    def test_limit_by_volume(self):
        self.assertEqual([max_illustrations(n) for n in (3, 6, 7, 10)], [3, 3, 5, 5])

    def test_six_slides_keep_three(self):
        validate_plan(plan(6, 3), 6)
        with self.assertRaises(ValueError):
            validate_plan(plan(6, 4), 6)

    def test_ten_slides_allow_five(self):
        validate_plan(plan(10, 5), 10)
        with self.assertRaises(ValueError):
            validate_plan(plan(10, 6), 10)


if __name__ == '__main__':
    unittest.main()
