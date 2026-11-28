import unittest

from bot.pipeline import PLACE_ON_TITLE, PicturePlacement, picture_slides_note, restrict_placements
from bot.plan import picture_slides, title_slide


def slide(n, kind, content):
    return f"СЛАЙД {n}\nЗАГОЛОВОК: Слайд {n}\nТИП: {kind}\nСОДЕРЖАНИЕ: {content}"


FIVE = "\n".join(f"- Пункт {i} с фактом" for i in range(1, 6))
FOUR = "\n".join(f"- Пункт {i} с фактом" for i in range(1, 5))
LONG = "- " + " ".join(["слово"] * 46)
PLAN = "\n\n".join([
    slide(1, "титульный", "Подзаголовок"),
    slide(2, "текст", FIVE),             # 5 points: dense
    slide(3, "текст", FOUR),             # 4 points, short: a picture fits
    slide(4, "схема", "- А\n- Б"),
    slide(5, "текст + иллюстрация", FIVE),
    slide(6, "текст", LONG),             # 1 point, 46 words: dense
    slide(7, "таблица", "- А"),
])


def place(n, picture="p1"):
    return PicturePlacement(slide=n, picture=picture, fit="cover", reason="по смыслу")


class PictureSlidesTests(unittest.TestCase):
    def test_which_slides(self):
        self.assertEqual(picture_slides(PLAN), [1, 3, 5])
        self.assertEqual(title_slide(PLAN), 1)
        self.assertIn("МОЖНО СТАВИТЬ ИЗОБРАЖЕНИЯ: 1, 3, 5", picture_slides_note(PLAN))

    def test_only_allowed_slides_kept(self):
        kept = restrict_placements([place(2, "p1"), place(3, "p2"), place(4, "p3")], PLAN)
        self.assertEqual([(p.slide, p.picture) for p in kept], [(3, "p2")])

    def test_at_least_one_on_the_title(self):
        kept = restrict_placements([place(2, "p1"), place(4, "p2")], PLAN)
        self.assertEqual([(p.slide, p.picture, p.reason) for p in kept], [(1, "p1", PLACE_ON_TITLE)])

    def test_none_placed_none_added(self):
        self.assertEqual(restrict_placements([], PLAN), [])

    def test_no_title_type_first_slide(self):
        plan = "\n\n".join([slide(1, "текст", FIVE), slide(2, "схема", "- А")])
        self.assertEqual(picture_slides(plan), [])
        kept = restrict_placements([place(2)], plan)
        self.assertEqual([p.slide for p in kept], [1])


if __name__ == "__main__":
    unittest.main()
