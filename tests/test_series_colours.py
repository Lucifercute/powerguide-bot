"""Every prepared style has five solid chart colours that differ (a donut has up to five parts)."""
import unittest
from pathlib import Path

from bot.editable.passport import SERIES, distance, fill_series, solid

PRESETS = Path(__file__).resolve().parents[1] / 'presets'


@unittest.skipUnless((PRESETS / '1' / 'style_html.md').is_file(), 'The presets are not in git')
class SeriesTests(unittest.TestCase):
    def test_five_different_colours_the_same_in_both_languages(self):
        for n in range(1, 7):
            found = []
            for folder in (PRESETS / str(n), PRESETS / 'en' / str(n)):
                text = (folder / 'style_html.md').read_text(encoding='utf-8')
                colours = solid(text)
                series = [colours[f'series-{i}'] for i in range(1, SERIES + 1)]
                for i, a in enumerate(series):
                    for b in series[i + 1:]:
                        self.assertGreater(distance(a, b), 9, (n, a, b))
                found.append(series)
            self.assertEqual(*found)

    def test_transparent_and_repeated_colours_are_replaced_the_good_ones_stay(self):
        text = (':root{ --surface:#FFFFFF; --primary:#0E5FC4; --series-1:#0E5FC4; --series-2:rgba(14,95,196,.4);'
                ' --series-3:#0F60C5; --series-4:#E74C3C; }')
        out, fixes = fill_series(text)
        colours = solid(out)
        self.assertEqual((colours['series-1'], colours['series-4']), ((14, 95, 196), (231, 76, 60)))
        self.assertEqual([f.split(':')[0] for f in fixes], ['series-2', 'series-3', 'series-5'])
        self.assertEqual(fill_series(out), (out, []))


if __name__ == '__main__':
    unittest.main()
