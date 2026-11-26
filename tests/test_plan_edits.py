"""User-authored plans do not require the model's internal scheme notation."""
import unittest

from bot.plan import (PHOTO_TYPE, SlideFormatError, compose_slide, missing_data, parse_slide_edit, photo_numbers,
                      photo_slide, plan_slides, reorder, slide_fields)


class PlanEditTests(unittest.TestCase):
    def test_scheme_accepts_ordinary_description_without_inventing_structure(self):
        text = ('ЗАГОЛОВОК: Цикл работы\nТИП: схема\nСОДЕРЖАНИЕ:\n'
                '* Подготовить материалы.\n* Проверить результат.\n* Исправить ошибки.')
        self.assertEqual(parse_slide_edit(text, 6), text)

    def test_scheme_preserves_existing_explicit_structure(self):
        text = ('ЗАГОЛОВОК: Процесс\nТИП: схема\nСОДЕРЖАНИЕ:\nФорма: этапы\n'
                'Блоки: Подготовка; Проверка; Результат\nСвязи: Подготовка → Проверка → Результат')
        self.assertEqual(parse_slide_edit(text, 1), text)

    def test_relaxed_scheme_check_still_rejects_invalid_slide_structure(self):
        cases = [
            'ЗАГОЛОВОК: Процесс\nТИП: схема\nСОДЕРЖАНИЕ: ',
            'ЗАГОЛОВОК: \nТИП: схема\nСОДЕРЖАНИЕ: Факты',
            'ЗАГОЛОВОК: Процесс\nСОДЕРЖАНИЕ: Факты\nТИП: схема',
            'СЛАЙД 2\nЗАГОЛОВОК: Процесс\nТИП: схема\nСОДЕРЖАНИЕ: Факты',
        ]
        for text in cases:
            with self.subTest(text=text), self.assertRaises(SlideFormatError):
                parse_slide_edit(text, 1)


class SlideFormTests(unittest.TestCase):
    def test_fields_round_trip_and_unsplittable_slide(self):
        from bot.plan import compose_slide, slide_fields
        text = compose_slide("Заголовок\nв две строки", "текст + иллюстрация", "- пункт 1\n- пункт 2", 3)
        self.assertEqual(text, "ЗАГОЛОВОК: Заголовок в две строки\nТИП: текст + иллюстрация\nСОДЕРЖАНИЕ:\n- пункт 1\n- пункт 2")
        fields = slide_fields(text)
        self.assertEqual((fields.title, fields.type, fields.content),
                         ("Заголовок в две строки", "текст + иллюстрация", "- пункт 1\n- пункт 2"))
        self.assertEqual(slide_fields("**ЗАГОЛОВОК:** Итоги\n**ТИП:** Текст+иллюстрация.\n**СОДЕРЖАНИЕ:** Факты").type,
                         "текст + иллюстрация")
        broken = slide_fields("Просто текст без полей")
        self.assertEqual((broken.title, broken.type, broken.content), ("", "", "Просто текст без полей"))


class ReorderTests(unittest.TestCase):
    PLAN = ("СЛАЙД 1\nЗАГОЛОВОК: A\nТИП: текст\nСОДЕРЖАНИЕ: a\n\nСЛАЙД 2\nЗАГОЛОВОК: B\nТИП: текст\nСОДЕРЖАНИЕ: b\n\n"
            "СЛАЙД 3\nЗАГОЛОВОК: C\nТИП: схема\nСОДЕРЖАНИЕ: c\n\nНЕ ХВАТАЕТ ДАННЫХ\n[Слайд 3, цифры]\n[Слайд 2: дата]\n"
            "[общее]\n\nОПОРА НА СТРУКТУРУ\nСлайд 1: 1.0\nСлайд 2: 1.2\n- Слайд 3: 1.1\n")

    def test_slides_moved_inserted_removed_with_their_notes(self):
        plan, moved = reorder(self.PLAN, [3, 1, photo_slide("Цех  №1")])
        self.assertEqual(moved, {3: 1, 1: 2})
        self.assertEqual([slide_fields(t).title for t in plan_slides(plan).values()], ["C", "A", "Цех №1"])
        self.assertEqual(missing_data(plan), ({1: ["цифры"]}, ["общее"]))  # slide 2 removed with its note
        self.assertIn("ОПОРА НА СТРУКТУРУ\nСлайд 2: 1.0\n- Слайд 1: 1.1", plan)
        self.assertEqual(photo_numbers(plan), {3})

    def test_photo_slide_keeps_its_type(self):
        self.assertEqual(slide_fields(photo_slide("Подпись")).type, PHOTO_TYPE)
        self.assertIn("ТИП: фото", compose_slide("Новая", PHOTO_TYPE, "Новая", 2, photo=True))
        with self.assertRaises(SlideFormatError):
            compose_slide("Новая", "текст", "Новая", 2, photo=True)
        with self.assertRaises(SlideFormatError):  # an ordinary slide does not become a photo slide by hand
            parse_slide_edit("ЗАГОЛОВОК: Х\nТИП: фото\nСОДЕРЖАНИЕ: х", 1)
