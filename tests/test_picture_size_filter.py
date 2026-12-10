"""Icon filter by the longer side (10.12.2026): a wide 500×289 scheme is a picture, small squares are icons."""
import unittest

from bot.source_images import _usable
from tests.test_source_pictures import photo


class PictureSizeFilterTests(unittest.TestCase):
    def test_wide_scheme_is_kept(self):
        self.assertEqual(_usable(photo(500, 289, 1)), (500, 289))

    def test_icons_and_thumbnails_are_dropped(self):
        for size in ((280, 280), (250, 200), (310, 300)):
            self.assertIsNone(_usable(photo(*size, 2)), size)


if __name__ == '__main__':
    unittest.main()
