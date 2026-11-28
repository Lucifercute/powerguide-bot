import unittest

from bot.plan import PHOTO_NOT_WIDE, PHOTO_TOO_SMALL, photo_problem


class PhotoThresholdTests(unittest.TestCase):
    def test_photo_slide_size(self):
        self.assertIsNone(photo_problem(1280, 720))   # 16:9 at the limit
        self.assertIsNone(photo_problem(1500, 1000))  # 3:2
        self.assertIsNone(photo_problem(1778, 1000))  # a large photo after extraction (1000 px short side)
        self.assertEqual(photo_problem(583, 556), PHOTO_TOO_SMALL)   # the brochure photo of the 28.11 test
        self.assertEqual(photo_problem(1279, 900), PHOTO_TOO_SMALL)
        self.assertEqual(photo_problem(2000, 719), PHOTO_TOO_SMALL)
        self.assertEqual(photo_problem(900, 1600), PHOTO_NOT_WIDE)
        self.assertEqual(photo_problem(1000, 1000), PHOTO_NOT_WIDE)


if __name__ == "__main__":
    unittest.main()
