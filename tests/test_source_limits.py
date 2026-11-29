"""Limits of source material in the regular version: words and scanned pages."""
import tempfile
import unittest
from pathlib import Path

import pikepdf

from bot.source_limits import measure, over_limit, MAX_WORDS


class SourceLimitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def pdf(self, name, pages):
        pdf = pikepdf.new()
        for _ in range(pages):
            pdf.add_blank_page()
        path = self.root / name
        pdf.save(path)
        return path

    def test_words_of_text_pdf_pages_and_tables(self):
        self.assertEqual(measure(self.root / 'a.txt', 'one two three'), (3, 0))
        self.assertEqual(measure(self.pdf('a.pdf', 10), None), (0, 10))  # blank pages: no text layer = scans
        self.assertEqual(measure(self.root / 'big.xlsx', 'x ' * 50000), (0, 0))
        self.assertEqual(measure(self.root / 'photo.jpg', None), (0, 1))

    def test_over_the_limit_and_within_it(self):
        ok = [(self.root / 'a.txt', 'word ' * 20000)]
        self.assertIsNone(over_limit(ok))
        too_much = ok + [(self.root / 'b.txt', 'word ' * (MAX_WORDS - 19999))]
        self.assertIn('слов', over_limit(too_much))
        scans = [(self.root / f'{n}.jpg', None) for n in range(101)]
        self.assertIn('сканов', over_limit(scans))


if __name__ == '__main__':
    unittest.main()
