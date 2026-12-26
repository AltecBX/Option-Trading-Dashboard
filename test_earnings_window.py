"""test_earnings_window.py (v5.51) — Earnings Opportunities around the report.

Four faults, one row each: the expected move was priced off an expiry before
the report; the first reading was kept for good; a stock reporting tonight
was called "reported" at 10:30 AM; and every name left the board the morning
after it reported, so the post-earnings half was always empty.
Run:  python3 -m unittest test_earnings_window
"""
import json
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

import earnings_scan as es
import intraday
import market_calendar as mc
import watchlist_table as wt

ET = ZoneInfo("America/New_York")
PAST = ["2025-10-28 16:05", "2026-01-27 16:05", "2026-04-28 16:05", "2026-07-28 16:05"]
MOVES = (1.06, .95, 1.07, .94)


class Scan(unittest.TestCase):
    """One row at a time, on a stock that has moved about 6% on its reports."""

    def setUp(self):
        self.getters = (es._SCHWAB_GETTER, es._WLBOARD_GETTER, es._CHAIN_LOADER, es._DATA_DIR)
        self.asked = []
        self.store = {}

    def tearDown(self):
        es.configure(*self.getters)

    def row(self, now, report, chg=0.4, price=100.0, report_time="16:05", reaction=1.0,
            straddle=5.8, expiries=None, broker_has_today=False, today_open=None):
        """`reaction` is what the stock did on its reaction day, once past."""
        rep = date.fromisoformat(report)
        idx = pd.DatetimeIndex([pd.Timestamp(d, tz=ET) for d in PAST]
                               + [pd.Timestamp(f"{report} {report_time}", tz=ET),
                                  pd.Timestamp("2027-01-26 00:00", tz=ET)])
        react = rep if report_time < "09:30" else mc.next_session(rep)
        days = pd.bdate_range("2025-06-02", now.date(), tz=ET)
        lvl = np.full(len(days), 100.0)
        for e, m in zip(idx, MOVES):
            lvl[np.array([x.date() > e.date() for x in days])] *= m
        lvl *= 100.0 / lvl[-1]
        lvl[np.array([x.date() >= react for x in days])] *= reaction

        class Ticker:
            def __init__(s, x): pass
            def get_earnings_dates(s, limit=16): return pd.DataFrame({"x": range(len(idx))}, index=idx)
            def history(s, period=None, auto_adjust=False):
                return pd.DataFrame({k: lvl for k in ("Open", "High", "Low", "Close", "Volume")}, index=days)
        bars = [{"date": str(d.date()) + "T12:00:00-04:00", "open": v, "high": v * 1.01, "low": v * .99,
                 "close": v, "volume": 5e6} for d, v in zip(days, lvl)
                if d.date() < now.date() or broker_has_today][-12:]

        class Broker:
            def get_quote(s, x):
                return {"last": price, "regular_last": price, "change_pct": chg, "open": today_open or price,
                        "high": price * 1.01, "low": price * .99, "volume": 2e6,
                        "trade_time_ms": int(now.timestamp() * 1000)}
            def get_price_history(s, x, days=30): return bars
            def get_intraday(s, x, extended=False): return []

        def loader(sym, fri, _exp):
            exps = [e for e in (expiries or ["2026-10-23", "2026-10-30", "2026-11-06", "2026-11-20"])
                    if mc.expiry_friday(date.fromisoformat(e)) >= fri]
            self.asked.append(exps[0] if exps else None)
            leg = {"strike": price, "bid": straddle / 2 - .01, "ask": straddle / 2 + .01, "volume": 9000,
                   "openInterest": 30000, "iv": .4}
            return ([leg], [dict(leg)], exps[0], exps) if exps else ([], [], None, [])
        es.configure(lambda: Broker(), lambda: {"rows": []}, loader, None)
        with mock.patch.object(es, "yf", mock.Mock(Ticker=Ticker)), mock.patch.object(es, "_YF_OK", True), \
                mock.patch.object(es, "_et_now", lambda: now), mock.patch.object(intraday, "_now_et", lambda: now):
            return es._build_row({"symbol": "AAA", "market_cap": 5e10, "avg_volume": 5e6, "next_earnings": report,
                                  "days_to_earnings": (rep - now.date()).days}, 0.2, self.store)

    # (a) the expected move
    def test_the_move_is_priced_off_an_expiry_that_contains_the_report(self):
        now = datetime(2026, 10, 21, 10, 30, tzinfo=ET)                   # Wednesday
        r = self.row(now, "2026-10-29")                                     # Thursday next week, after the bell
        self.assertEqual("2026-10-30", self.asked[-1])
        self.assertEqual("2026-10-30", r["implied_expiry"])
        self.row(now, "2026-10-23")                                         # Friday after the bell: that day's
        self.assertEqual("2026-10-30", self.asked[-1])                      # options are gone by then
        self.row(now, "2026-10-23", report_time="07:00")                    # Friday before the open
        self.assertEqual("2026-10-23", self.asked[-1])

    def test_only_an_expiry_before_the_report_is_no_reading(self):
        r = self.row(datetime(2026, 10, 21, 10, 30, tzinfo=ET), "2026-10-29", expiries=["2026-10-23"])
        self.assertIsNone(r["implied"])
        self.assertEqual({}, self.store)

    def test_the_last_reading_before_the_report_is_the_one_kept(self):
        self.row(datetime(2026, 10, 21, 10, 30, tzinfo=ET), "2026-10-27", straddle=4.0)
        self.row(datetime(2026, 10, 27, 15, 30, tzinfo=ET), "2026-10-27", straddle=5.8)
        self.assertEqual({"AAA|2026-10-27": 5.8}, self.store)
        r = self.row(datetime(2026, 10, 28, 10, 30, tzinfo=ET), "2026-10-27", straddle=1.5, chg=12.0, price=112.0)
        self.assertEqual({"AAA|2026-10-27": 5.8}, self.store)
        self.assertEqual(5.8, r["actual_vs_expected"]["expected"])

    def test_frozen_quotes_never_replace_a_live_reading(self):
        """7:30 AM, the report is out, the stock is up 10% before the bell and
        the option quotes are last night's: that straddle means nothing."""
        self.store = {"AAA|2026-10-27": 5.8}
        self.row(datetime(2026, 10, 27, 7, 30, tzinfo=ET), "2026-10-27", report_time="07:00", price=110.0,
                 chg=10.0, straddle=11.0)
        self.row(datetime(2026, 10, 26, 20, 0, tzinfo=ET), "2026-10-27", straddle=11.0)
        self.assertEqual({"AAA|2026-10-27": 5.8}, self.store)
        self.store = {}
        self.row(datetime(2026, 10, 26, 20, 0, tzinfo=ET), "2026-10-27", straddle=5.0)
        self.assertEqual({"AAA|2026-10-27": 5.0}, self.store)               # better than none

    # (c) reporting tonight is not reported
    def test_reporting_tonight_is_still_ahead_at_1030(self):
        now = datetime(2026, 10, 27, 10, 30, tzinfo=ET)
        r = self.row(now, "2026-10-27", straddle=9.0)
        self.assertEqual("AMC", r["timing"])
        self.assertFalse(r["reported_recently"])
        self.assertIsNone(r["actual_vs_expected"])
        self.assertIn("earnings today", r["alerts"])
        self.assertNotIn("moved below expected move", r["alerts"])
        self.assertEqual("sell_premium", r["action"])                       # rich, liquid, still ahead
        self.assertEqual({"AAA|2026-10-27": 9.0}, self.store)

    def test_an_unknown_hour_claims_nothing_on_the_day(self):
        now = datetime(2026, 10, 27, 10, 30, tzinfo=ET)
        r = self.row(now, "2026-10-27", report_time="00:00", straddle=9.0)
        self.assertEqual("unknown", r["timing"])
        self.assertFalse(r["reported_recently"])
        self.assertEqual(("no_trade", "no_trade"), (r["setup"], r["action"]))
        self.assertEqual({}, self.store)                                    # may already hold the crush

    # (d) the reaction day, not today
    def test_the_reaction_is_the_day_after_not_today(self):
        self.store = {"AAA|2026-10-27": 7.2}
        now = datetime(2026, 10, 30, 10, 30, tzinfo=ET)
        r = self.row(now, "2026-10-27", reaction=1.12, chg=0.3, price=112.3)
        self.assertEqual(-3, r["days_to"])
        self.assertTrue(r["reported_recently"])
        self.assertEqual((12.0, 7.2, "exceeded"),
                         tuple(r["actual_vs_expected"][k] for k in ("actual", "expected", "label")))
        self.assertNotEqual("post_earnings_reversal", r["setup"])
        self.assertEqual(6.0, r["hist"]["avg_abs"])               # past reports only

    def test_the_morning_after_uses_the_live_move(self):
        self.store = {"AAA|2026-10-27": 7.2}
        now = datetime(2026, 10, 28, 10, 30, tzinfo=ET)
        r = self.row(now, "2026-10-27", chg=12.0, price=112.0, today_open=110.0)
        self.assertEqual(12.0, r["actual_vs_expected"]["actual"])
        self.assertEqual(10.0, r["gap"]["gap_pct"])                         # today's gap, not yesterday's
        self.assertEqual(100.0, r["gap"]["fill_level"])

    def test_no_reaction_yet_is_missing(self):
        r = self.row(datetime(2026, 10, 27, 17, 30, tzinfo=ET), "2026-10-27", chg=3.0, price=103.0)
        self.assertTrue(r["reported_recently"])
        self.assertIsNone(r["actual_vs_expected"])


class TheMorningAfter(unittest.TestCase):
    """(b) The board only ever knew the next report."""

    def setUp(self):
        self.state = dict(wt._STATE)

    def tearDown(self):
        wt._STATE.clear()
        wt._STATE.update(self.state)
        wt._FUND_CACHE.pop("AAA", None)

    def at(self, y, m, d, h=10):
        return mock.patch.object(wt, "_now_et", lambda: datetime(y, m, d, h, 30, tzinfo=ET))

    def test_the_board_rolls_a_passed_report_over_by_itself(self):
        wt._STATE["rows"] = [{"symbol": "AAA", "next_earnings": "2026-10-27", "days_to_earnings": 1}]
        wt._STATE["settled"] = None
        for read in (lambda: wt.get_board()["rows"][0], lambda: wt.settled_rows()[0],
                     lambda: wt.get_board(with_strat=True)["rows"][0]):
            with self.at(2026, 10, 27, 21):                                 # UTC is already the 28th
                self.assertEqual(("2026-10-27", 0), (read()["next_earnings"], read()["days_to_earnings"]))
            with self.at(2026, 10, 28):
                r = read()
                self.assertEqual((None, None, "2026-10-27"),
                                 (r["next_earnings"], r["days_to_earnings"], r["last_earnings"]))
        self.assertEqual("2026-10-27", wt._STATE["rows"][0]["next_earnings"])  # reading does not write

    def test_a_scan_keeps_the_report_just_past(self):
        idx = pd.DatetimeIndex([pd.Timestamp(d, tz=ET) for d in ("2026-07-28", "2026-10-27", "2027-01-26")])
        tk = mock.Mock(info={"shortName": "A", "marketCap": 5e10})
        tk.get_earnings_dates.return_value = pd.DataFrame({"x": [1, 2, 3]}, index=idx)
        with self.at(2026, 10, 28), mock.patch.object(wt, "yf", mock.Mock(Ticker=lambda s: tk)):
            f = wt._fundamentals("AAA")
        self.assertEqual(("2027-01-26", "2026-10-27"), (f["next_earnings"], f["last_earnings"]))

    def test_names_that_reported_this_week_are_scanned(self):
        rows = [{"symbol": "JUST", "next_earnings": "2027-01-26", "days_to_earnings": 90, "last_earnings": "2026-10-27"},
                {"symbol": "OLD", "next_earnings": "2027-01-20", "days_to_earnings": 84, "last_earnings": "2026-10-21"},
                {"symbol": "SOON", "next_earnings": "2026-10-30", "days_to_earnings": 2, "last_earnings": "2026-07-30"}]
        now = datetime(2026, 10, 28, 10, 30, tzinfo=ET)
        with mock.patch.object(es, "_et_now", lambda: now):
            got = {c["symbol"]: (c["next_earnings"], c["days_to_earnings"]) for c in es._candidates(rows)}
        self.assertEqual({"JUST": ("2026-10-27", -1), "SOON": ("2026-10-30", 2)}, got)


class TheStore(unittest.TestCase):
    def test_it_is_replaced_whole(self):
        with tempfile.TemporaryDirectory() as tmp:
            old, es._DATA_DIR = es._DATA_DIR, Path(tmp)
            try:
                es._em_store_save({"A|2026-10-27": 5.0})
                real = Path.write_text

                def half(path, text, *a, **k):                  # the disk fills up part way
                    real(path, text[:6])
                    raise OSError("disk full")
                with mock.patch.object(Path, "write_text", half):
                    es._em_store_save({"B|2026-10-27": 6.0})
                self.assertEqual({"A|2026-10-27": 5.0}, es._em_store_load())
            finally:
                es._DATA_DIR = old


if __name__ == "__main__":
    unittest.main()
