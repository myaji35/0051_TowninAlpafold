#!/usr/bin/env python3
"""calc_trend 표준 라이브러리 단위 테스트."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from calc_trend import CATEGORY_LAYER_MAP, UNMAPPED, build_output, calc_trend


def fake_dong(name="테스트동"):
    layers = {layer: [100.0] * 24 for layer in CATEGORY_LAYER_MAP.values()}
    return {"name": name, "layers": layers}


class CalcTrendTest(unittest.TestCase):
    def test_up(self):
        self.assertEqual(calc_trend([100] * 12 + [110] * 12), "up")

    def test_down(self):
        self.assertEqual(calc_trend([100] * 12 + [90] * 12), "down")

    def test_flat(self):
        self.assertEqual(calc_trend([100] * 12 + [103] * 12), "flat")

    def test_positive_threshold_is_up(self):
        self.assertEqual(calc_trend([100] * 12 + [105] * 12), "up")

    def test_negative_threshold_is_down(self):
        self.assertEqual(calc_trend([100] * 12 + [95] * 12), "down")

    def test_short_series_is_unavailable(self):
        self.assertIsNone(calc_trend([100] * 23))

    def test_zero_previous_average_is_unavailable(self):
        self.assertIsNone(calc_trend([0] * 12 + [10] * 12))

    def test_unmapped_categories_are_unavailable(self):
        categories = build_output([fake_dong()])["categories"]
        for category in UNMAPPED:
            with self.subTest(category=category):
                self.assertIsNone(categories[category]["value"])
                self.assertEqual(categories[category]["marker"], "unavailable")

    def test_mapped_categories_have_trend(self):
        categories = build_output([fake_dong()])["categories"]
        for category in CATEGORY_LAYER_MAP:
            with self.subTest(category=category):
                self.assertIn(categories[category]["value"], {"up", "flat", "down"})
                self.assertEqual(categories[category]["marker"], "real")


if __name__ == "__main__":
    unittest.main(verbosity=2)
