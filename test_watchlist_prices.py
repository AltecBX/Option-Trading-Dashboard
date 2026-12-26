"""test_watchlist_prices.py (v5.51) — a real 35% day is not a bad print.

The board replaced any last close more than 35% off the recent median with
that median, for three sessions: after a -45% earnings report it said the
stock was at its old price, then "up 83%" the next day. It now asks a second
source (Yahoo's own quote), and failing that the volume, before believing or
refusing such a bar; what nobody can confirm is shown as missing.
Run:  python3 -m unittest test_watchlist_prices
"""
import os
import unittest
from unittest import mock

os.environ.setdefault("JERRY_NO_NET", "1")

import numpy as np
import pandas as pd

import watchlist_table as wt

BASE = [100.0 + (i % 5) * 0.2 for i in range(260)]     # ends on 100.8


def frame(tail, vols=None):
    c = np.array(BASE + list(tail), dtype=float)
    v = np.full(len(c), 1e6)
    if vols:
        v[-len(vols):] = vols
    idx = pd.bdate_range(end="2026-12-23", periods=len(c))
    return pd.DataFrame({"Open": c, "High": c * 1.005, "Low": c * 0.995, "Close": c, "Volume": v}, index=idx)


class LastBar(unittest.TestCase):
    def row(self, tail, vols=None, quote=None):
        self.asked = []

        def q(sym):
            self.asked.append(sym)
            return quote
        with mock.patch.object(wt, "_fundamentals", lambda s: {}), \
                mock.patch.object(wt, "_yahoo_quote", q, create=True):
            return wt._scan_one("CRSH", frame(tail, vols), None, False, None)

    def test_a_crash_the_quote_confirms_shows_as_it_is(self):
        r = self.row([55.0], quote=(55.2, 100.8))
        self.assertEqual((55.0, -45.44), (r["last"], r["change"]))
        self.assertEqual(55.0, r["low_52w"])

    def test_heavy_volume_confirms_it_when_the_quote_is_unavailable(self):
        r = self.row([55.0], vols=[9e6])
        self.assertEqual((55.0, -45.44), (r["last"], r["change"]))
        r = self.row([162.0], vols=[1.2e7])                 # a buyout
        self.assertEqual((162.0, 60.71), (r["last"], r["change"]))

    def test_the_days_after_a_crash_are_ordinary_days(self):
        self.assertEqual((54.0, -1.82), tuple(self.row([55.0, 54.0], [9e6, 4e6])[k] for k in ("last", "change")))
        self.assertEqual((53.5, -0.93), tuple(self.row([55.0, 54.0, 53.5], [9e6, 4e6, 2e6])[k]
                                              for k in ("last", "change")))
        self.assertEqual([], self.asked)

    def test_a_bad_print_takes_the_quote_instead(self):
        for bad in (1008.0, 10.1):
            r = self.row([bad], quote=(101.5, 100.8))
            self.assertEqual((101.5, 0.69), (r["last"], r["change"]), bad)
            self.assertLess(r["high_52w"], 102)
            self.assertGreater(r["low_52w"], 99)
            self.assertLess(abs(r["wtd"]), 2)

    def test_a_split_the_history_has_not_caught_up_with_is_not_a_crash(self):
        """10 for 1: the bar and the quote agree on $10, but the quote's own
        previous close is $10 too. Ten times the shares, the same dollars."""
        r = self.row([10.1], vols=[1e7], quote=(10.1, 10.08))
        self.assertEqual((None, None), (r["last"], r["change"]))
        self.assertGreater(r["low_52w"], 99)

    def test_nothing_to_confirm_it_means_missing_not_a_guess(self):
        for bad, vol in ((1008.0, 1e6), (55.0, 1.1e6), (10.1, 1e7)):
            r = self.row([bad], vols=[vol])
            self.assertEqual((None, None, None), (r["last"], r["change"], r["open"]), bad)
            self.assertLess(abs(r["wtd"]), 2)

    def test_an_ordinary_day_asks_nobody(self):
        r = self.row([88.0])
        self.assertEqual(88.0, r["last"])
        self.assertEqual([], self.asked)


class EarlierBars(unittest.TestCase):
    def test_a_stray_print_inside_the_history_is_still_smoothed(self):
        self.assertAlmostEqual(100.4, wt._despike([100, 100, 1000, 100.8, 101, 101])[2], 1)

    def test_a_pop_that_really_reversed_is_kept(self):
        """Up 60% on eleven times the volume, back the next day: today's
        change is -37%, not flat."""
        c = BASE[-20:] + [160.0, 100.0]
        v = [1e6] * 20 + [1.1e7, 8e6]
        self.assertEqual(160.0, wt._despike(c, v)[-2])
        self.assertAlmostEqual(100.4, wt._despike(c, [1e6] * 22)[-2], 1)


if __name__ == "__main__":
    unittest.main()
