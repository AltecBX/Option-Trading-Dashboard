"""test_earnings_moves.py (v5.51) — how far a stock moved on its reports.

One company, three pages, three answers: the Earnings tab measured the close
before the report to the close after it, the earnings ladder measured the
NEXT day's open to its close (the overnight gap, most of the move, left out),
and the premium engine measured the day BEFORE an after-close report's
reaction. Meta read 7.8%, 1.7% and 0.6%.
Run:  python3 -m unittest test_earnings_moves
"""
import os
import unittest
from datetime import date, datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

os.environ.setdefault("JERRY_NO_NET", "1")

import pandas as pd

import earnings_scan as es
import market_calendar as mc
import options_dashboard as od

ET = ZoneInfo("America/New_York")
AFTER = ["2026-01-29 16:00", "2026-04-29 16:00", "2026-07-29 16:00", "2026-10-28 16:00"]
BEFORE = ["2026-01-29 07:00", "2026-04-29 07:00", "2026-07-29 07:00", "2026-10-28 07:00"]


def stamps(times):
    return pd.DatetimeIndex(sorted(times, reverse=True)).tz_localize("America/New_York")


def tape(reaction_days, jump=10.0, first=date(2025, 9, 2), last=date(2026, 12, 23), today_open=None):
    """A stock that never moves, except that it gaps `jump` % at the open of
    each reaction day and drifts 1% more by that close."""
    rows, d, px = [], first, 100.0
    while d <= last:
        if mc.is_session(d):
            o = px
            if d.isoformat() in reaction_days:
                o = px * (1 + jump / 100)
                px = o * 1.01
            rows.append((d, o, px * (1 + 0.004 * ((d.toordinal() % 2) * 2 - 1)) if d.isoformat() not in reaction_days
                         else px))
        d += timedelta(days=1)
    idx = pd.DatetimeIndex([r[0] for r in rows]).tz_localize("America/New_York")
    return pd.DataFrame({"Open": [r[1] for r in rows], "Close": [r[2] for r in rows]}, index=idx)


def yahoo(times, hist):
    ed = pd.DataFrame({"EPS Estimate": [1.0] * len(times)}, index=stamps(times))

    class Tk:
        def __init__(self, _s):
            self.earnings_dates = ed

        def get_earnings_dates(self, limit=12):
            return ed

        def history(self, **_k):
            return hist
    return Tk


def clock(*a):
    now = datetime(*a, tzinfo=ET)

    class D(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
    return D


class OneRule(unittest.TestCase):
    CLOSES = {"2026-10-27": 100.0, "2026-10-28": 101.0, "2026-10-29": 111.1, "2026-10-30": 111.1,
              "2026-11-02": 122.21}

    def move(self, when):
        got = es.earnings_reactions(stamps([when]), self.CLOSES)
        return round(got[0]["move_pct"], 2) if got else None

    def test_before_the_open_is_that_days_close(self):
        self.assertEqual(1.0, self.move("2026-10-28 07:00"))

    def test_after_the_close_is_the_next_sessions(self):
        self.assertEqual(10.0, self.move("2026-10-28 16:00"))
        self.assertEqual(10.0, self.move("2026-10-30 16:05"), "Friday night to Monday's close")

    def test_a_weekend_report_is_judged_on_monday(self):
        self.assertEqual(10.0, self.move("2026-10-31 08:00"))

    def test_no_hour_no_number(self):
        self.assertIsNone(self.move("2026-10-28 00:00"), "either day could be the reaction")

    def test_a_report_with_no_close_after_it_yet_is_left_out(self):
        self.assertIsNone(self.move("2026-11-02 16:00"))


class EveryPageAgrees(unittest.TestCase):
    """Measured 11.1% (a 10% gap, then 1%) on every page."""

    def numbers(self, times, reaction_days, **kw):
        hist = tape(reaction_days, **kw)
        bars = [{"date": str(i.date()), "close": float(c)} for i, c in hist["Close"].items()]
        od._EARN_CACHE.clear(); od._EDGE_EARN_CACHE.clear()
        with mock.patch.object(od.yf, "Ticker", yahoo(times, hist)), mock.patch.object(es, "yf", od.yf), \
                mock.patch.object(es, "_YF_OK", True), \
                mock.patch.object(od, "load_daily", return_value=bars), \
                mock.patch.object(od, "datetime", clock(2026, 12, 23, 20, 0)):
            ladder = od.build_earnings_ladder.__wrapped__("X", 8)
            edge = od._edge_earn_moves("X")
            tab = es._hist_moves("X")[0]
        return ladder, edge, tab

    def check(self, times, reaction_days):
        ladder, edge, tab = self.numbers(times, reaction_days)
        self.assertEqual(4, ladder["summary"]["n"], ladder)
        for name, got in (("ladder", ladder["summary"]["avg_realized"]), ("premium engine", edge["avg_abs"]),
                          ("Earnings tab", tab["avg_abs"])):
            self.assertAlmostEqual(11.1, got, delta=0.5, msg=name)

    def test_after_the_close(self):
        self.check(AFTER, {"2026-01-30", "2026-04-30", "2026-07-30", "2026-10-29"})

    def test_before_the_open(self):
        self.check(BEFORE, {t[:10] for t in BEFORE})

    def test_the_price_before_is_the_close_before_the_reaction(self):
        ladder, _, _ = self.numbers(AFTER, {"2026-10-29"})
        ev = ladder["events"][0]
        self.assertEqual("2026-10-28", ev["date"])
        self.assertAlmostEqual(ev["realized_move_pct"], 11.1, delta=0.5)
        self.assertAlmostEqual(100.0, ev["spot"], delta=0.5)

    def test_a_session_still_trading_is_not_a_reaction(self):
        # Reported last night; at 11 AM today's bar is only so far.
        times = AFTER + ["2026-12-22 16:00"]
        days = {"2026-01-30", "2026-04-30", "2026-07-30", "2026-10-29", "2026-12-23"}
        hist = tape(days)
        bars = [{"date": str(i.date()), "close": float(c)} for i, c in hist["Close"].items()]
        for hour, n in ((11, 4), (17, 5)):
            od._EARN_CACHE.clear(); od._EDGE_EARN_CACHE.clear()
            with self.subTest(hour=hour), mock.patch.object(od.yf, "Ticker", yahoo(times, hist)), \
                    mock.patch.object(od, "load_daily", return_value=bars), \
                    mock.patch.object(od, "datetime", clock(2026, 12, 23, hour, 0)):
                self.assertEqual(n, od._edge_earn_moves("X")["n"])
                self.assertEqual(n, od.build_earnings_ladder.__wrapped__("X", 8)["summary"]["n"])

    def test_the_ladder_claims_no_option_prices(self):
        # Its "implied move" was the stock's own quiet 20 days, so "sellers
        # won" said nothing about what an earnings option cost.
        ladder, _, _ = self.numbers(AFTER, {"2026-10-29"})
        flat = set(ladder["summary"]) | {k for e in ladder["events"] for k in e}
        self.assertFalse([k for k in flat if "implied" in k or "seller" in k or k in ("winner", "edge_pct")], flat)
        self.assertEqual(3, ladder["summary"]["inside_usual"], ladder["summary"])
        self.assertFalse(ladder["events"][0]["inside_usual"])


if __name__ == "__main__":
    unittest.main()
