"""The desktop window takes its height from the content."""

import unittest

import kumanda_desktop as desk


class FittedHeightTest(unittest.TestCase):
    def test_grows_by_missing_content(self):
        # 660 outer, 632 inner (28 title bar), content 700 → 728
        self.assertEqual(desk.fitted_height(660, 700, 632, 1080), 728)

    def test_shrinks_to_content(self):
        self.assertEqual(desk.fitted_height(660, 560, 632, 1080), 588)

    def test_clamped_to_screen(self):
        self.assertEqual(desk.fitted_height(660, 1400, 632, 900), 900 - desk.SCREEN_MARGIN)

    def test_minimum_height(self):
        self.assertEqual(desk.fitted_height(660, 100, 632, 1080), desk.WINDOW_MIN_HEIGHT)

    def test_no_change_when_it_fits(self):
        self.assertIsNone(desk.fitted_height(660, 633, 632, 1080))

    def test_bad_values(self):
        self.assertIsNone(desk.fitted_height(0, 500, 400))
        self.assertIsNone(desk.fitted_height(660, 0, 632))


class WindowApiTest(unittest.TestCase):
    def test_without_window(self):
        self.assertFalse(desk.WindowApi().fit(700, 632))


if __name__ == "__main__":
    unittest.main()
