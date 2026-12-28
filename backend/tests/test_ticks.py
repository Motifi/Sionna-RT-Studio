import unittest

from backend.ticks import match_ticks


CASES = [
    ("exact endpoints, zero tolerance", ([0.0, 10.0], [0.0, 10.0], 0.0), [(0, 0), (1, 1)]),
    ("nonuniform, extra observed", ([0.5, 2.0, 7.0], [0.0, 0.5, 2.0, 7.0, 10.0], 0.0), [(0, 1), (1, 2), (2, 3)]),
    ("boundary tolerance, decimal error", ([-0.1, 10.1], [0.0, 10.0], 0.1), [(0, 0), (1, 1)]),
    ("decimal float error", ([0.1 + 0.2], [0.1, 0.3], 1e-12), [(0, 1)]),
    ("decimal offsets", ([0.095, 0.205, 0.305], [0.1, 0.2, 0.3], 0.01), [(0, 0), (1, 1), (2, 2)]),
    ("nonuniform, positive tolerance", ([0.05, 2.9, 9.95], [0.0, 1.0, 3.0, 10.0], 0.2), [(0, 0), (1, 2), (2, 3)]),
    ("far outside ignored, index order", ([-5.0, 1.0, 3.0, 15.0], [0.0, 1.0, 2.0, 3.0, 4.0], 0.0), [(1, 1), (2, 3)]),
    ("integer ticks, zero tolerance", ([1, 4, 9], [0, 1, 4, 9, 10], 0), [(0, 1), (1, 2), (2, 3)]),
    ("single-point axes", ([5.0], [5.0], 0.0), [(0, 0)]),
    ("one shared point", ([5.0, 20.0], [0.0, 5.0, 10.0], 0.5), [(0, 1)]),
    ("empty reference", ([], [1.0], 0.0), ValueError),
    ("empty observed", ([1.0], [], 0.0), ValueError),
    ("duplicate reference", ([0.0, 0.0], [0.0], 0.0), ValueError),
    ("duplicate observed", ([0.0], [0.0, 0.0], 0.0), ValueError),
    ("descending reference", ([2.0, 1.0], [1.0, 2.0], 0.0), ValueError),
    ("descending observed", ([1.0, 2.0], [2.0, 1.0], 0.0), ValueError),
    ("bool reference tick", ([True], [1.0], 0.0), ValueError),
    ("bool observed tick", ([1.0], [False], 0.0), ValueError),
    ("bool tolerance", ([0.0], [0.0], True), ValueError),
    ("non-numeric tick", ([0.0], ["1.0"], 0.0), ValueError),
    ("NaN reference tick", ([float("nan")], [0.0], 0.0), ValueError),
    ("infinite observed tick", ([0.0], [float("inf")], 0.0), ValueError),
    ("NaN tolerance", ([0.0], [0.0], float("nan")), ValueError),
    ("infinite tolerance", ([0.0], [0.0], float("inf")), ValueError),
    ("negative tolerance", ([0.0], [0.0], -0.1), ValueError),
    ("non-list reference", ((0.0,), [0.0], 0.0), ValueError),
    ("missing in-range tick", ([0.0, 5.0, 10.0], [0.0, 10.0], 0.0), ValueError),
    ("near-point ambiguity", ([1.1], [1.0, 1.2], 0.2), ValueError),
    ("multiple including used tick", ([0.0, 1.0], [0.0, 1.5], 1.0), ValueError),
    ("reused observed tick", ([0.0, 0.1], [0.0, 10.0], 0.2), ValueError),
    ("no common point", ([5.0, 6.0], [0.0, 1.0], 0.5), ValueError),
    ("outside tolerance", ([-0.5], [0.0, 1.0], 0.25), ValueError),
    ("zero tolerance decimal miss", ([0.1 + 0.2], [0.1, 0.3], 0.0), ValueError),
]


class TestMatchTicks(unittest.TestCase):
    def test_table(self):
        for name, args, expected in CASES:
            with self.subTest(name):
                if expected is ValueError:
                    with self.assertRaises(ValueError):
                        match_ticks(*args)
                    continue
                before = (args[0].copy(), args[1].copy())
                self.assertEqual(match_ticks(*args), expected)
                self.assertEqual((args[0], args[1]), before)
