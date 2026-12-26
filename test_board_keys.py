"""test_board_keys.py (v5.51) — the scanners read the real watchlist board.

The board's rows are keyed by "symbol". Premium Edge, the Gap scanner and two
lookups in options_dashboard read "ticker", so every row was skipped: Edge fell
back to the top of the raw watchlist, and the Gap scanner's volume floor never
applied. The older tests fed rows with a hand-made "ticker" and passed. These
build the rows with watchlist_table itself.
Run:  python3 -m unittest test_board_keys
"""
import os
import unittest
from datetime import date, timedelta
from unittest import mock

os.environ.setdefault("JERRY_NO_NET", "1")

import numpy as np
import pandas as pd

import edge_scan as es
import gap_scan as gs
import watchlist_table as wt


def frame(price, volume, sigma, seed, n=300):
    idx = pd.bdate_range(end="2026-12-24", periods=n)
    c = price * np.exp(np.cumsum(np.random.default_rng(seed).normal(0, sigma, n)))
    c = c * price / c[-1]
    return pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c,
                         "Volume": np.full(n, volume)}, index=idx)


def fundamentals(sym):
    nxt = date.today() + timedelta(days=80)
    return {"company": sym, "market_cap": 5e10, "sector": "Technology",
            "next_earnings": nxt.isoformat(), "days_to_earnings": 80}


class RealBoard(unittest.TestCase):
    def setUp(self):
        self.state = dict(wt._STATE)
        with mock.patch.object(wt, "_fundamentals", fundamentals):
            rows = [wt._scan_one(s, frame(p, v, sig, i), None, False, None)
                    for i, (s, p, v, sig) in enumerate((("AAAA", 120, 5e6, .02), ("BBBB", 90, 8e6, .02),
                                                        ("PENNY", 8, 5e6, .02), ("THIN", 60, 20_000, .02)))]
        self.assertNotIn("ticker", rows[0])
        wt._STATE.update(rows=rows, scanning=False)

    def tearDown(self):
        wt._STATE.clear()
        wt._STATE.update(self.state)
        es.configure(lambda: None, lambda: None)
        gs.configure()

    def test_premium_edge_screens_the_board_not_the_raw_watchlist(self):
        es.configure(lambda: None, wt.get_board,
                     watchlist_fn=lambda: {"starred": ["ZZZZ"], "all": ["YYYY"]})
        self.assertEqual({"AAAA", "BBBB"}, set(es._stage1_candidates(es._cfg())))

    def test_the_gap_scanner_applies_its_volume_floor(self):
        class SC:
            def get_quotes(self, syms):
                return {s: {"last": 110.0, "close_prev": 100.0} for s in syms if s in ("AAAA", "THIN")}
        gs.configure(schwab_getter=lambda: SC(), board_fn=wt.get_board,
                     watchlist_fn=lambda: {"starred": [], "all": ["AAAA", "THIN"]})
        self.assertEqual(["AAAA"], [s for s, _q in gs._stage1(gs._cfg())[0]])

    def test_the_dashboard_finds_earnings_and_sector_on_the_board(self):
        import options_dashboard as od
        with mock.patch.object(od, "load_earnings_history", side_effect=AssertionError("asked Yahoo")):
            self.assertEqual({"next": (date.today() + timedelta(days=80)).isoformat()},
                             od._edge_next_earnings("AAAA"))
        self.assertEqual("XLK", od._gap_sector_etf("AAAA"))

    def test_the_scan_stays_inside_its_own_caps(self):
        """The whole board now competes, so the caps have to hold: at most
        stage2_n names plus the seller slots, two broker calls each."""
        proto = dict(wt._STATE["rows"][0])
        wt._STATE["rows"] = [dict(proto, symbol=f"S{i:03d}", rvol_rank=i % 100) for i in range(600)]
        es.configure(lambda: None, wt.get_board)
        sn = es._cfg()["scan"]
        picks = es._stage1_candidates(es._cfg())
        self.assertEqual(len(picks), len(set(picks)))
        self.assertGreaterEqual(len(picks), sn["stage2_n"])
        self.assertLessEqual(len(picks), sn["stage2_n"] + sn["stage2_seller_n"])


if __name__ == "__main__":
    unittest.main()
