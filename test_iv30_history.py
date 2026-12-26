"""test_iv30_history.py (v5.51) — the IV rank's history holds one measure.

The premium scan stores each day's 30-day IV. Opening a ticker, or the
watchlist scan, then stored the NEAREST expiry's instead: 32% became 85% in
an earnings week, and every later rank was measured against it.
Run:  python3 -m unittest test_iv30_history
"""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

os.environ.setdefault("JERRY_NO_NET", "1")

import numpy as np
import pandas as pd

import options_dashboard as od
import storage

ET = ZoneInfo("America/New_York")
TODAY = date(2026, 12, 15)


def chain(ivs):
    """{days out: IV} -> a Schwab chain with one at-the-money strike each."""
    row = lambda iv, d: {"strike": 100.0, "iv": iv, "bid": 2.0, "ask": 2.1, "delta": d, "volume": 50,
                         "openInterest": 500, "quote_age_s": 5}
    exps = {(TODAY + timedelta(days=n)).isoformat(): iv for n, iv in ivs.items()}
    return {"expirations": list(exps), "underlying": {"last": 100.0},
            "chains": {e: {"calls": [row(iv, 0.5)], "puts": [row(iv, -0.5)]} for e, iv in exps.items()}}


class TheIvHistory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        now = datetime(2026, 12, 15, 11, 0, tzinfo=ET)

        class D(date):
            @classmethod
            def today(cls):
                return TODAY

        tk = mock.Mock(earnings_dates=None, options=[])
        tk.history.return_value = pd.DataFrame({"Close": 100 + np.sin(np.arange(45))})
        for p in (mock.patch.object(storage, "_IV_HISTORY_DIR", Path(tmp.name)),
                  mock.patch.object(storage, "_et_now", lambda: now), mock.patch.object(od, "date", D),
                  mock.patch.object(od, "_et_today", lambda: TODAY),
                  mock.patch.object(od.yf, "Ticker", return_value=tk)):
            p.start(); self.addCleanup(p.stop)
        self.open = True
        p = mock.patch.object(od._intraday, "market_open", lambda now=None: self.open); p.start()
        self.addCleanup(p.stop)

    def scan(self, ivs):
        sc = mock.Mock(); sc.get_quote.return_value = {"last": 100.0, "close_prev": 99.0}
        sc.get_option_chain.return_value = chain(ivs) if ivs else None
        with mock.patch.object(od, "_schwab", return_value=sc):
            return od.build_scan_snapshot("X")

    def stored(self):
        return [r["iv"] for r in od._iv_history_load("X")]

    def test_the_front_week_never_replaces_it(self):
        od._iv_history_append("X", 0.32)                        # the premium scan
        self.scan({3: 0.85})
        self.assertEqual([0.32], self.stored())
        self.scan({3: 0.85, 10: 0.85})
        self.assertEqual([0.32], self.stored(), "ten days out is not thirty")

    def test_it_stores_the_same_thirty_day_measure(self):
        out = self.scan({3: 0.85, 24: 0.33, 45: 0.31})
        want = od._pedge.iv30(chain({3: 0.85, 24: 0.33, 45: 0.31}), TODAY, od._pedge.config()[0])["iv30"]
        self.assertEqual([want], self.stored())
        self.assertEqual((want, "30-day"), (out["iv30_avg"], out["iv30_basis"]))
        self.assertAlmostEqual(want / out["hv20"], out["richness"], places=2)
        # the range to the nearest expiry is still priced at that expiry's IV
        self.assertAlmostEqual(100 * 0.85 * (3 / 365) ** 0.5, out["expected_high"] - 100, delta=0.01)

    def test_the_rank_ranks_thirty_days_against_thirty_days(self):
        import market_calendar as mc
        days = [d for d in (TODAY - timedelta(days=n) for n in range(80, 0, -1)) if mc.is_session(d)][:40]
        rows = [{"date": d.isoformat(), "iv": 0.20 + i / 100} for i, d in enumerate(days)]
        import json
        storage._iv_history_path("X").write_text(json.dumps(rows))
        self.assertLess(self.scan({3: 0.85, 24: 0.33, 45: 0.31})["iv_rank"], 40)
        out = self.scan({3: 0.85})
        self.assertIsNone(out["iv_rank"], "no 30-day reading, no rank")
        self.assertEqual("nearest expiry", out["iv30_basis"])
        self.assertEqual(41, out["iv_rank_days"], "and the history is still counted")

    def test_after_hours_quotes_do_not_replace_the_sessions(self):
        self.scan({24: 0.33, 45: 0.31})
        before = self.stored()
        self.open = False
        out = self.scan({24: 0.60, 45: 0.60})
        self.assertEqual(before, self.stored())
        self.assertEqual(0.60, out["iv30_avg"], "shown, not stored")


class OneExpiryIsNotRankedAgainstThirtyDays(unittest.TestCase):
    """The 0DTE board, the expected-move page and the earnings-risk page each
    ranked the IV of the one expiry they price against the 30-day history."""

    def hist(self, last_day, n=60):
        return [{"date": str(last_day - timedelta(days=n - 1 - i)), "iv": 0.20 + 0.10 * i / n} for i in range(n)]

    def rank(self, hist, today):
        with mock.patch.object(od, "_iv_history_load", return_value=hist), \
                mock.patch.object(od, "_et_today", return_value=today):
            return od._iv30_rank("AAPL")

    def test_the_latest_thirty_day_reading_is_ranked(self):
        day = date(2026, 12, 24)
        h = self.hist(day)
        h[-1]["iv"] = 0.25
        r = self.rank(h, date(2026, 12, 28))
        self.assertTrue(45 <= r["iv_rank"] <= 60, r)
        self.assertEqual(60, r["iv_rank_days"])

    def test_an_old_or_missing_reading_ranks_nothing(self):
        self.assertIsNone(self.rank(self.hist(date(2026, 12, 18)), date(2026, 12, 28))["iv_rank"])
        self.assertIsNone(self.rank([], date(2026, 12, 28))["iv_rank"])

    def test_the_zero_dte_board_gets_that_one(self):
        with mock.patch.object(od, "_iv30_rank", return_value={"iv_rank": 41.0, "iv_pct": 40.0}):
            self.assertEqual(41.0, od._juice._IV_RANK_FN("AAPL", 0.95)["iv_rank"])


if __name__ == "__main__":
    unittest.main()
