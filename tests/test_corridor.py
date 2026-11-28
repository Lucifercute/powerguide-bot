import tempfile
import unittest
from pathlib import Path

from bot.editable import prompts
from bot.pipeline import USAGE_CHOICES, USAGE_KEY, for_reading, load_corridor_prompt, usage_choice
from bot.plan import picture_slides

TALK, MAIL, BOTH = USAGE_CHOICES


class UsageTests(unittest.TestCase):
    def test_usage_choice(self):
        for answer, choice in (
            ("Только выступление", TALK), ("рассылка", MAIL), ("И выступление, и рассылка", BOTH),
            ("для выступления на конференции", TALK), ("рассылка клиентам по почте", MAIL),
            ("выступление и рассылка", BOTH), ("всё вместе", BOTH), ("на все случаи жизни", BOTH),
            ("Не указано", None), ("", None), ("инвесторам", None),
        ):
            self.assertEqual(usage_choice(answer), choice, answer)

    def test_for_reading(self):
        self.assertFalse(for_reading({}))
        self.assertFalse(for_reading({USAGE_KEY: TALK}))
        self.assertTrue(for_reading({USAGE_KEY: MAIL}))
        self.assertTrue(for_reading({USAGE_KEY: BOTH}))

    def test_corridor_prompts(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "universal").mkdir()
            (root / "03-1_plan.md").write_text("общий план", encoding="utf-8")
            (root / "universal" / "03-1_plan.md").write_text("план для чтения", encoding="utf-8")
            (root / "01_tz.md").write_text("общее ТЗ", encoding="utf-8")
            self.assertEqual(load_corridor_prompt(root, "03-1_plan", {USAGE_KEY: TALK}), "общий план")
            self.assertEqual(load_corridor_prompt(root, "03-1_plan", {USAGE_KEY: BOTH}), "план для чтения")
            self.assertEqual(load_corridor_prompt(root, "01_tz", {USAGE_KEY: BOTH}), "общее ТЗ")  # not in the corridor

    def test_editable_overrides(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "editable_html.md").write_text("вёрстка для чтения", encoding="utf-8")
            base = prompts.PromptSet(PLAN="план", HTML="вёрстка", IMAGE="картинка", REVIEW="ревью")
            result = prompts.with_overrides(base, root)
            self.assertEqual((result.PLAN, result.HTML, result.IMAGE, result.REVIEW), ("план", "вёрстка для чтения", "картинка", "ревью"))


class ReadingPictureTests(unittest.TestCase):
    def test_details_are_no_points(self):
        content = "- Тезис один\n- Тезис два\n" + "\n".join(f"Детали: пояснение номер {i} к тезису" for i in range(3))
        plan = f"СЛАЙД 1\nЗАГОЛОВОК: Т\nТИП: текст\nСОДЕРЖАНИЕ: {content}"
        self.assertEqual(picture_slides(plan), [1])  # 2 points, 21 words
        long = content + "\nДетали: " + " ".join(["слово"] * 40)  # about 62 words
        plan = f"СЛАЙД 1\nЗАГОЛОВОК: Т\nТИП: текст\nСОДЕРЖАНИЕ: {long}"
        self.assertEqual(picture_slides(plan), [])        # a talk: over 45
        self.assertEqual(picture_slides(plan, 70), [1])   # for reading: up to 70


if __name__ == "__main__":
    unittest.main()
