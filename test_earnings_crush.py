"""test_earnings_crush.py (v5.51) — the Earnings vol crush card's builder.

The card never appeared: a hidden import made every symbol fail. Mended as
it stood it would have asked Yahoo twice for each of 1,276 watchlist names
inside one page load, so it now starts from the board's own earnings dates.
"""
import os
import unittest
from datetime import date, timedelta
from unittest import mock

os.environ.setdefault("JERRY_NO_NET", "1")

import numpy as np
import pandas as pd

import options_dashboard as od

TODAY = date(2026, 12, 28)


class Crush(unittest.TestCase):
    def setUp(self):
        self.asked = []
        test = self

        class T:
            def __init__(self, sym):
                self.sym = sym
                test.asked.append(sym)

            @property
            def earnings_dates(self):
                if self.sym == "BAD":
                    raise RuntimeError("429")
                days = [TODAY + timedelta(days=9)] + [TODAY - timedelta(days=91 * k) for k in range(1, 7)]
                return pd.DataFrame({"x": 1}, index=pd.DatetimeIndex(days))

            def history(self, **k):
                idx = pd.bdate_range(end=pd.Timestamp(TODAY), periods=600)
                past = [pd.Timestamp(TODAY - timedelta(days=91 * k)) for k in range(1, 7)]
                px, out = 100.0, []
                for i, d in enumerate(idx):        # 4% swings before a print, 1% after it
                    wild = any(0 < (p - d).days <= 9 for p in past)
                    px *= 1 + (0.04 if wild else 0.01) * (1 if i % 2 else -1)
                    out.append(px)
                return pd.DataFrame({"Close": np.array(out)}, index=idx)
        self.p = [mock.patch.object(od.yf, "Ticker", T), mock.patch.object(od, "_et_today", return_value=TODAY)]
        [p.start() for p in self.p]

    def tearDown(self):
        [p.stop() for p in self.p]

    def board(self, rows):
        return mock.patch.object(od._wltable, "get_board", return_value={"rows": rows})

    def test_the_reporters_and_their_crush(self):
        with self.board([{"symbol": "AAA", "days_to_earnings": 9}, {"symbol": "FAR", "days_to_earnings": 40},
                         {"symbol": "NOPE", "days_to_earnings": None}, {"symbol": "BAD", "days_to_earnings": 3}]):
            rows = od._earnings_crush_rows(14, 6)
        self.assertEqual(["AAA"], [r["symbol"] for r in rows], "one that fails does not take the rest down")
        self.assertEqual((9, 6), (rows[0]["days_to_earnings"], rows[0]["sample_count"]))
        self.assertGreater(rows[0]["median_crush_pct"], 50, "4% swings before, 1% after")
        self.assertNotIn("FAR", self.asked)

    def test_a_long_watchlist_does_not_flood_yahoo(self):
        with self.board([{"symbol": f"S{i}", "days_to_earnings": i % 14} for i in range(400)]):
            od._earnings_crush_rows(14, 6)
        self.assertLessEqual(len(self.asked), od._CRUSH_MAX)
        self.assertEqual("S0", self.asked[0], "the soonest first")


if __name__ == "__main__":
    unittest.main()
