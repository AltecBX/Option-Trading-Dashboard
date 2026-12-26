"""test_failed_lookups.py (v5.51) — a refused Yahoo call is not an answer.

One "too many requests" was kept as "this company never reported" for twelve
hours. The next gap refresh then rewrote its stored EARNINGS gaps as ordinary
ones, on disk, and they entered the odds shown for non-earnings gaps.
Run:  python3 -m unittest test_failed_lookups
"""
import os
import tempfile
import time
import unittest
from datetime import date, timedelta
from unittest import mock

os.environ.setdefault("JERRY_NO_NET", "1")

import pandas as pd

import gap_scan as gs
import market_calendar as mc
import options_dashboard as od

REPORT = date.today() - timedelta(days=60)
while not (mc.is_session(REPORT) and mc.is_session(REPORT + timedelta(days=1))):
    REPORT -= timedelta(days=1)
GAP_DAY = REPORT + timedelta(days=1)


class Yahoo:
    """answer: "ok", "raise" (429) or "empty" (how it often says 429)."""

    def __init__(self):
        self.answer, self.calls = "ok", 0

    def Ticker(self, _s):
        outer = self

        class Tk:
            @property
            def earnings_dates(self):
                outer.calls += 1
                if outer.answer == "raise":
                    raise RuntimeError("Too Many Requests")
                if outer.answer == "empty":
                    return pd.DataFrame()
                return pd.DataFrame({"EPS Estimate": [1.0]},
                                    index=pd.DatetimeIndex([f"{REPORT} 16:00"]).tz_localize("America/New_York"))
        return Tk()

    def Calendars(self):
        outer = self

        class Cal:
            def get_earnings_calendar(self, start=None, end=None, limit=100, offset=0, filter_most_active=False):
                outer.calls += 1
                if outer.answer == "second page empty" and offset:
                    return pd.DataFrame()
                if outer.answer == "raise" or (outer.answer == "second page" and offset):
                    raise RuntimeError("Too Many Requests")
                if outer.answer == "empty":
                    return pd.DataFrame()
                n = 100 if offset == 0 else 5
                return pd.DataFrame({"Event Start Date": [str(date.today())] * n, "Timing": ["AMC"] * n,
                                     "Company": ["X"] * n}, index=[f"S{offset + i}" for i in range(n)])
        return Cal()


class Base(unittest.TestCase):
    def setUp(self):
        self.yahoo = Yahoo()
        p = mock.patch.object(od, "yf", self.yahoo); p.start(); self.addCleanup(p.stop)
        self.clock = [time.time()]
        p = mock.patch.object(od.time, "time", lambda: self.clock[0]); p.start(); self.addCleanup(p.stop)
        self.forget()
        self.addCleanup(self.forget)

    def forget(self):
        for c in (od._EARN_CACHE, od._EARN_INFLIGHT, od._GAP_EARN_CACHE, od._DEEP_EARN_CACHE, od._EDGE_EARN_CACHE):
            c.clear()

    def later(self, minutes):
        self.clock[0] += minutes * 60


class PastReports(Base):
    def test_a_refusal_is_unknown_not_never(self):
        for bad in ("raise", "empty"):
            with self.subTest(bad):
                self.forget()
                self.yahoo.answer = bad
                self.assertIsNone(od._gap_earn_hist("X"))
                self.yahoo.answer = "ok"
                self.later(6)
                self.assertEqual({REPORT.isoformat()}, od._gap_earn_hist("X"))

    def test_the_last_good_answer_survives_a_refusal(self):
        good = od._gap_earn_hist("X")
        self.yahoo.answer = "raise"
        self.later(13 * 60)
        self.assertEqual(good, od._gap_earn_hist("X"))

    def test_a_refusal_is_not_hammered(self):
        self.yahoo.answer = "raise"
        for _ in range(20):
            od._gap_earn_hist("X")
        self.assertEqual(1, self.yahoo.calls)

    def test_the_swing_history_is_asked_again_too(self):
        with mock.patch.object(od, "_sec_filing_dates", return_value=["2016-03-10"]):
            self.yahoo.answer = "raise"
            self.assertEqual(0, od._deep_earn_hist("X")["meta"]["n_reported"])
            self.yahoo.answer = "ok"
            self.later(6)
            self.assertEqual(1, od._deep_earn_hist("X")["meta"]["n_reported"])
        with mock.patch.object(od, "_sec_filing_dates", return_value=[]):
            self.forget()
            self.assertEqual(0, od._deep_earn_hist("X")["meta"]["n_proxy_filings"])
        with mock.patch.object(od, "_sec_filing_dates", return_value=["2016-03-10"]):
            self.later(6)
            self.assertEqual(1, od._deep_earn_hist("X")["meta"]["n_proxy_filings"], "SEC did not answer either")

    def test_the_premium_engine_asks_again(self):
        self.yahoo.answer = "raise"
        stats = {"avg_abs": 7.8, "n": 8}
        with mock.patch.object(od, "load_daily", return_value=[{"date": "2026-01-02", "close": 1.0}]), \
                mock.patch("earnings_scan.hist_earnings_stats", return_value=stats):
            self.assertIsNone(od._edge_earn_moves("X"))
            self.yahoo.answer = "ok"
            self.later(6)
            self.assertEqual(stats, od._edge_earn_moves("X"))


class StoredGaps(Base):
    """The store on disk, through the scanner's own refresh and wiring."""

    def setUp(self):
        super().setUp()
        bars, d = [], REPORT - timedelta(days=150)
        while d < date.today():
            if mc.is_session(d):
                px = 100.0 if d < GAP_DAY else 110.0
                bars.append({"date": d.isoformat(), "open": px, "high": px + 1, "low": px - 1, "close": px,
                             "volume": 1000})
            d += timedelta(days=1)
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        for k, v in {"_DATA_DIR": __import__("pathlib").Path(tmp.name), "_DAILY_FN": lambda s, n: {"bars": bars},
                     "_ACTIONS_FN": None, "_OFFERING_FN": None, "_EVENT_FN": None,
                     "_EARN_HIST_FN": od._gap_earn_tags}.items():
            p = mock.patch.object(gs, k, v); p.start(); self.addCleanup(p.stop)
        (gs._DATA_DIR / "gap" / "events").mkdir(parents=True)

    def refresh(self):
        store = gs.refresh_daily_events("X", gs.load_store("X"))
        gs._save_store("X", store)
        return {e["date"]: e["catalyst_kind"] for e in gs.load_store("X")["events"]}

    def test_one_refusal_never_untags_an_earnings_gap(self):
        self.assertEqual({GAP_DAY.isoformat(): "EARNINGS"}, self.refresh())
        for bad in ("raise", "empty"):
            with self.subTest(bad):
                self.forget()                       # a restart, with Yahoo down
                self.yahoo.answer = bad
                self.assertEqual({GAP_DAY.isoformat(): "EARNINGS"}, self.refresh())

    def test_the_scanner_is_wired_to_it(self):
        with open(od.__file__, encoding="utf-8") as fh:
            self.assertIn("earn_hist_fn=_gap_earn_tags,", fh.read())

    def test_a_real_answer_still_decides(self):
        self.yahoo.answer = "raise"
        self.assertEqual({GAP_DAY.isoformat(): "UNTAGGED"}, self.refresh(), "nothing known, nothing claimed")
        self.yahoo.answer = "ok"
        self.later(6)
        self.assertEqual({GAP_DAY.isoformat(): "EARNINGS"}, self.refresh())


class WhoReportsThisWeek(Base):
    DAYS = 9          # a window nothing else asks for: the cache outlives this test

    def test_a_refusal_is_asked_again_and_an_answer_is_kept(self):
        for bad, got in (("raise", 0), ("empty", 0), ("second page", 100), ("second page empty", 100)):
            with self.subTest(bad):
                self.later(24 * 60)
                self.yahoo.answer = bad
                self.assertEqual(got, len(od._bulk_earnings_map(self.DAYS)))
                self.yahoo.answer = "ok"
                self.later(6)
                self.assertEqual(105, len(od._bulk_earnings_map(self.DAYS)))
                before = self.yahoo.calls
                self.later(20)
                od._bulk_earnings_map(self.DAYS)
                self.assertEqual(before, self.yahoo.calls, "a whole answer is kept for half an hour")


class CompanyProfile(unittest.TestCase):
    def test_a_refusal_is_not_a_company_without_a_sector(self):
        for fn in (od._symbol_profile, od._symbol_listing):
            info = mock.PropertyMock(side_effect=RuntimeError("Too Many Requests"))
            Tk = type("Tk", (), {"__init__": lambda s, x: None, "info": info})
            with self.subTest(fn.__name__), mock.patch.object(od.yf, "Ticker", Tk), \
                    mock.patch("requests.get", side_effect=RuntimeError("Too Many Requests")):
                self.assertIsNone(fn("ZZPROFILE")["sector"])
                info.side_effect, info.return_value = None, {"longName": "Z", "sector": "Energy", "exchange": "NYQ"}
                self.assertEqual("Energy", fn("ZZPROFILE")["sector"], "asked again, not blank for 12 hours")


if __name__ == "__main__":
    unittest.main()
