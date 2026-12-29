"""Tests for week_extremes.py: where this week's high and low should end."""

import json
import math
import random
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

import market_calendar as mc
import week_extremes as we

FRI = date(2026, 12, 11)        # the last day of history; the week of Dec 14 is five full sessions


def history(end=FRI, n=560, vol=0.02, start=100.0, seed=3):
    """n sessions of random walk ending on `end`."""
    rnd = random.Random(seed)
    days, d = [], end
    while len(days) < n:
        if mc.is_session(d):
            days.append(d)
        d -= timedelta(days=1)
    out, c = [], start
    for d in reversed(days):
        path = [c * math.exp(rnd.gauss(0, vol * 0.3))]
        for _ in range(26):
            path.append(path[-1] * math.exp(rnd.gauss(0, vol / 5.4)))
        out.append({"date": d.isoformat(), "open": path[0], "high": max(path), "low": min(path), "close": path[-1]})
        c = path[-1]
    return out


def day(d, o, h, l, c):
    return {"date": d.isoformat(), "open": o, "high": h, "low": l, "close": c}


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hist = history()
        cls.c = cls.hist[-1]["close"]

    def go(self, now, extra=(), price=None, **kw):
        c = self.c
        bars = self.hist + [day(d, *(c * v for v in ohlc)) for d, *ohlc in extra]
        return we.build("T", bars, price * c if price else None, now, kw.pop("reports", ()), record=False, **kw)


MON, TUE, WED, THU = (date(2026, 12, 14) + timedelta(days=i) for i in range(4))


class TheAnswer(Base):
    def test_a_high_far_above_the_price_is_in(self):
        o = self.go(datetime(2026, 12, 17, 17), [(MON, 1, 1.15, 1, 1.1), (TUE, 1.1, 1.1, 1.0, 1.02),
                                                 (WED, 1.02, 1.03, .99, 1.0), (THU, 1.0, 1.01, .985, .99)])
        self.assertTrue(o["ok"])
        self.assertEqual("Mon", o["high"]["day"])
        self.assertGreater(o["high"]["in_pct"], 97)
        self.assertAlmostEqual(1.15 * self.c, o["high"]["likely"])
        self.assertLess(o["low"]["in_pct"], 60)
        self.assertIn("The high is almost surely in.", o["headline"])
        self.assertEqual(1, o["sessions_left"])

    def test_each_side_adds_up_to_one_over_the_days(self):
        for now, extra in ((datetime(2026, 12, 12, 9), ()),
                           (datetime(2026, 12, 14, 8), ()),
                           (datetime(2026, 12, 15, 11, 20), [(MON, 1, 1.02, .99, 1.01), (TUE, 1.01, 1.02, 1, 1.01)]),
                           (datetime(2026, 12, 15, 15, 50), [(MON, 1, 1.02, .99, 1.01), (TUE, 1.01, 1.02, 1, 1.01)]),
                           (datetime(2026, 12, 15, 20), [(MON, 1, 1.02, .99, 1.01), (TUE, 1.01, 1.02, 1, 1.01)])):
            o = self.go(now, extra)
            for side in we.SIDES:
                self.assertAlmostEqual(100, sum(s[side] for s in o["sessions"]), delta=0.4, msg=(now, side))
            self.assertLessEqual(o["high"]["likely"], o["high"]["one_in_5"])
            self.assertLess(o["high"]["one_in_5"], o["high"]["one_in_10"])
            self.assertGreaterEqual(o["low"]["likely"], o["low"]["one_in_5"])
            self.assertGreater(o["low"]["one_in_5"], o["low"]["one_in_10"])

    def test_an_end_is_never_inside_what_already_printed(self):
        extra = [(MON, 1, 1.02, .97, 1.0)]
        o = self.go(datetime(2026, 12, 14, 18), extra)
        self.assertGreaterEqual(o["high"]["likely"], 1.02 * self.c * 0.9999)
        self.assertLessEqual(o["low"]["likely"], .97 * self.c * 1.0001)

    def test_the_chance_rises_as_the_clock_runs(self):
        extra = [(MON, 1, 1.03, .99, 1.01), (TUE, 1.01, 1.02, 1, 1.01)]
        got = [self.go(datetime(2026, 12, 15, h, m), extra)["high"]["in_pct"]
               for h, m in ((10, 0), (11, 30), (13, 0), (14, 30), (15, 59))]
        self.assertEqual(sorted(got), got)

    def test_the_last_minute_runs_into_the_close(self):
        extra = [(MON, 1, 1.03, .99, 1.01), (TUE, 1.01, 1.02, 1, 1.01)]
        a = self.go(datetime(2026, 12, 15, 15, 59, 59), extra)["high"]
        b = self.go(datetime(2026, 12, 15, 16, 0), extra)["high"]
        # Not to the decimal: at the bell the day joins the volatility reading.
        self.assertAlmostEqual(a["in_pct"], b["in_pct"], delta=3)
        self.assertAlmostEqual(a["one_in_10"], b["one_in_10"], delta=0.01 * self.c)

    def test_a_new_live_high_belongs_to_today(self):
        o = self.go(datetime(2026, 12, 15, 11), [(MON, 1, 1.02, .99, 1.01)], price=1.05)
        self.assertEqual("Tue", o["high"]["day"])
        self.assertAlmostEqual(1.05 * self.c, o["high"]["so_far"])
        self.assertTrue(o["today_missing"])

    def test_a_wild_stock_gets_wider_ends(self):
        calm = we.build("T", history(vol=0.01), None, datetime(2026, 12, 12, 9), record=False)
        wild = we.build("T", history(vol=0.04), None, datetime(2026, 12, 12, 9), record=False)
        reach = lambda o: o["high"]["one_in_10"] / o["price"] - 1
        self.assertGreater(reach(wild), 3 * reach(calm))


class TheClock(Base):
    def test_the_last_bell_starts_the_next_week(self):
        w = we._where(datetime(2026, 12, 18, 15, 59))
        self.assertEqual((date(2026, 12, 14), False), (w["monday"], w["next_week"]))
        w = we._where(datetime(2026, 12, 18, 16, 0))
        self.assertEqual((date(2026, 12, 21), True), (w["monday"], w["next_week"]))
        # Christmas Eve ends at one, and Friday is Christmas.
        w = we._where(datetime(2026, 12, 24, 13, 0))
        self.assertEqual(date(2026, 12, 28), w["monday"])
        self.assertEqual(4, len(we._where(datetime(2026, 12, 22, 9))["days"]))

    def test_a_half_day_runs_faster(self):
        self.assertAlmostEqual(3.25, we._where(datetime(2026, 12, 24, 11, 15))["hour"])
        self.assertAlmostEqual(3.25, we._where(datetime(2026, 12, 23, 12, 45))["hour"])

    def test_a_weekend_says_the_week_has_not_started(self):
        o = self.go(datetime(2026, 12, 12, 9))
        self.assertTrue(o["next_week"])
        self.assertFalse(o["started"])
        self.assertIsNone(o["high"]["in_pct"])
        self.assertAlmostEqual(self.c, o["base"])
        self.assertIn("has not started", o["headline"])


class Reports(Base):
    NIGHT = datetime(2026, 12, 16, 16, 5)

    def test_the_session_that_trades_on_it(self):
        self.assertEqual(date(2026, 12, 17), we.reaction_date(self.NIGHT))
        self.assertEqual(date(2026, 12, 16), we.reaction_date(datetime(2026, 12, 16, 7)))
        self.assertEqual(date(2026, 12, 28), we.reaction_date(datetime(2026, 12, 24, 16, 5)))

    def test_ahead_out_and_done(self):
        extra = [(MON, 1, 1.02, .99, 1.01), (TUE, 1.01, 1.02, 1, 1.01), (WED, 1.01, 1.02, 1, 1.01)]
        reach = lambda o: o["high"]["one_in_10"] / o["price"] - 1
        at = datetime(2026, 12, 16, 17, 30)
        none = self.go(at, extra)
        ahead = self.go(at, extra, reports=[self.NIGHT], price_time=datetime(2026, 12, 16, 16, 0))
        out = self.go(at, extra, reports=[self.NIGHT], price_time=datetime(2026, 12, 16, 17, 20))
        self.assertEqual(("Thu", "Wed after the close"), (ahead["report"]["day"], ahead["report"]["when"]))
        self.assertEqual("Wed before the open", we.report_when(datetime(2026, 12, 16, 7)))
        self.assertEqual("Wed", we.report_when(datetime(2026, 12, 16)))
        self.assertIsNone(out["report"])
        self.assertTrue(out["report_out"])
        self.assertLess(reach(none), reach(out))
        self.assertLess(reach(out), reach(ahead))
        live = self.go(datetime(2026, 12, 17, 11), extra + [(THU, 1.01, 1.02, 1, 1.01)], reports=[self.NIGHT])
        self.assertTrue(live["report_out"])
        after = self.go(datetime(2026, 12, 17, 17), extra + [(THU, 1.01, 1.02, 1, 1.01)], reports=[self.NIGHT])
        self.assertFalse(after["report_out"])

    def test_unread_report_dates_are_said(self):
        self.assertFalse(self.go(datetime(2026, 12, 12, 9), reports=None)["reports_known"])
        self.assertTrue(self.go(datetime(2026, 12, 12, 9), reports=[])["reports_known"])


class Refusals(Base):
    def test_too_little_history(self):
        o = we.build("NEW", self.hist[-30:], None, datetime(2026, 12, 12, 9))
        self.assertFalse(o["ok"])
        self.assertIn("60 days", o["reason"])
        self.assertFalse(we.build("NONE", [], None, datetime(2026, 12, 12, 9))["ok"])

    def test_a_missing_day_is_not_guessed_over(self):
        o = self.go(datetime(2026, 12, 16, 11), [(MON, 1, 1.02, .99, 1.01)])
        self.assertFalse(o["ok"])
        self.assertIn("Tue", o["reason"])

    def test_a_day_nobody_traded_is_not_waited_for(self):
        """A thin stock can skip a session. Once a later bar is in, that day
        is not coming."""
        o = self.go(datetime(2026, 12, 16, 18), [(MON, 1, 1.02, .99, 1.01), (WED, 1.01, 1.02, 1, 1.01)])
        self.assertTrue(o["ok"], o)

    def test_a_split_that_is_not_in_the_history(self):
        self.assertFalse(self.go(datetime(2026, 12, 12, 9), price=0.1)["ok"])

    def test_bad_bars_are_dropped(self):
        bars = self.hist + [{"date": "2026-12-14", "open": None, "high": 1, "low": 1, "close": 1},
                            {"date": "nonsense"}, {"date": "2026-12-14", "open": float("nan"), "high": 1, "low": 1, "close": 1}]
        self.assertEqual(len(self.hist), len(we.clean(bars)))


class TheRecord(Base):
    def test_nothing_later_is_used(self):
        """A forecast must not change when what came after it does."""
        m, rows = we.model(), we.clean(self.hist)
        a = list(we.replay(m, rows, set(), FRI))
        cut = rows[-120]["date"]
        changed = [dict(b, high=b["high"] * 2, close=b["close"] * 1.5, open=b["open"] * 1.4)
                   if b["date"] >= cut else b for b in rows]
        b = list(we.replay(m, changed, set(), FRI))
        same = [i for i, r in enumerate(a) if r["week"] + timedelta(days=7) <= cut]
        self.assertGreater(len(same), 100)
        for i in same:
            self.assertEqual(a[i], b[i])

    def test_the_replay_is_the_live_forecast(self):
        rows = we.clean(self.hist)
        r = [q for q in we.replay(we.model(), rows, set(), FRI + timedelta(days=1)) if q["done"] == 2][-1]
        wed = r["week"] + timedelta(days=2)
        o = we.build("T", [b for b in rows if b["date"] < wed], None,
                     datetime.combine(wed, datetime.min.time()).replace(hour=8), record=False)
        for side in we.SIDES:
            self.assertAlmostEqual(r["f"][side]["likely"], o[side]["likely"], places=9)

    def test_what_it_reports(self):
        t = we.track_record(we.model(), we.clean(self.hist), set(), FRI)
        self.assertGreaterEqual(t["weeks"], 60)
        self.assertLess(t["miss_pct"], t["line_miss_pct"])
        self.assertGreater(t["sure_right_pct"], 70)
        self.assertIsNone(we.track_record(we.model(), we.clean(self.hist)[-150:], set(), FRI))


class TheModel(unittest.TestCase):
    def test_the_tables_are_whole(self):
        m = we.model()
        self.assertEqual(we.SCHEMA, m["schema"])
        self.assertEqual(sorted(m["p"]), m["p"])
        curves = [c for t in ("reach", "reach_report") for s in ("up", "down") for c in m[t][s]]
        curves += [c for s in ("up", "down") for a in m["reach_live"][s] for c in a]
        self.assertEqual(10 + 10 + 70, len(curves))
        for c in curves:
            self.assertEqual(len(m["p"]), len(c))
            self.assertEqual(sorted(c), c)
        for s in we.SIDES:
            for k, groups in enumerate(m["land"][s]):
                for g in groups:
                    self.assertEqual(k + 1, len(g))
                    self.assertAlmostEqual(1, sum(g), places=2)

    def test_it_was_right_as_often_as_it_said(self):
        """The scorecard kept with the model, on weeks and stocks it was not
        fitted on: within five points, or seven on fewer than 1,000 cases."""
        for name in ("from_the_close", "unseen_stocks", "during_the_day", "during_the_day_unseen_stocks",
                     "on_a_report_day", "report_ahead", "live_report_ahead"):
            s = we.model()["study"][name]
            for said, was, n in s["said_vs_was_pct"]:
                self.assertLessEqual(abs(said - was), 5 if n >= 1000 else 7, (name, said, was, n))
            self.assertLessEqual(s["passed_10_pct"], 13, name)


class TheServer(unittest.TestCase):
    def yahoo_only(self, quote):
        """week_extremes_for with Schwab down, at 1 PM on Monday, on a history
        that ends on Friday."""
        import options_dashboard as od
        now = datetime(2026, 12, 14, 13, 0, tzinfo=od._ET)
        clock = mock.Mock(wraps=datetime)
        clock.now.side_effect = lambda tz=None: now.astimezone(tz) if tz else now.replace(tzinfo=None)
        od._WEEKX_BARS.clear()
        self.addCleanup(od._WEEKX_BARS.clear)
        out = []
        with mock.patch.object(od, "datetime", clock), \
                mock.patch.object(od, "load_daily", return_value=history()) as daily, \
                mock.patch.object(od, "_schwab", return_value=None), \
                mock.patch.object(od, "_report_times", return_value=[]), \
                mock.patch.object(od, "_yahoo_day", side_effect=[q and dict(
                    q, regular_trade_ms=int(now.timestamp() * 1000), trade_time_ms=int(now.timestamp() * 1000))
                    for q in quote]):
            for _ in quote:
                out.append(od.week_extremes_for("T"))
        self.assertEqual(1, daily.call_count, "the history is kept between polls")
        return out

    def test_without_schwab_the_price_is_still_todays(self):
        """The kept history must not stand in for the price: a new high went
        unseen while the clock ran on."""
        c = history()[-1]["close"]
        q = lambda hi, last: {"last": c * last, "regular_last": c * last, "open": c, "high": c * hi, "low": c * .99}
        a, b = self.yahoo_only([q(1.01, 1.005), q(1.03, 1.02)])
        self.assertAlmostEqual(c * 1.01, a["high"]["so_far"])
        self.assertAlmostEqual(c * 1.03, b["high"]["so_far"])
        self.assertAlmostEqual(c * 1.02, b["price"])
        self.assertFalse(b["today_missing"])

    def test_no_price_while_the_market_is_open_is_no_forecast(self):
        o, = self.yahoo_only([None])
        self.assertFalse(o["ok"])
        self.assertIn("price did not load", o["reason"])

    def test_an_empty_report_list_is_not_no_report(self):
        """Yahoo answers a refusal with an empty list. Only a fund has no
        reports."""
        import pandas as pd
        import options_dashboard as od
        for kind, known in (("EQUITY", False), (None, False), ("ETF", True)):
            for said_by in ("profile", "chart"):      # the profile is often refused (v5.53)
                info = {"quoteType": kind} if kind and said_by == "profile" else {}
                day = {"kind": kind} if kind and said_by == "chart" else None
                with mock.patch.object(od, "_earnings_dates", return_value=pd.DataFrame()), \
                        mock.patch.dict(od._KIND, clear=True), \
                        mock.patch.object(od, "_ticker_info", return_value=info), \
                        mock.patch.object(od, "_yahoo_day", return_value=day):
                    self.assertEqual(known, od._report_times("T") is not None, (kind, said_by))
        frame = pd.DataFrame({"x": [1]}, index=pd.DatetimeIndex(["2026-12-16 21:05"], tz="UTC"))
        with mock.patch.object(od, "_earnings_dates", return_value=frame):
            self.assertEqual([datetime(2026, 12, 16, 16, 5)], od._report_times("T"))

    def test_todays_range_comes_off_the_quote(self):
        import options_dashboard as od
        hist = history()
        c = hist[-1]["close"]
        bars = hist + [day(MON, c, c * 1.01, c * .99, c)]
        now = datetime(2026, 12, 14, 13, 0, tzinfo=od._ET)
        ms = int(now.timestamp() * 1000) - 5000
        q = {"last": c * 1.02, "high": c * 1.04, "low": c * .98, "regular_last": c * 1.02,
             "regular_trade_ms": ms, "trade_time_ms": ms}
        clock = mock.Mock(wraps=datetime)
        clock.now.side_effect = lambda tz=None: now.astimezone(tz) if tz else now.replace(tzinfo=None)
        with mock.patch.object(od, "datetime", clock), \
                mock.patch.object(od, "load_daily", return_value=[dict(b) for b in bars]), \
                mock.patch.object(od, "_schwab", return_value=SimpleNamespace(get_quotes=lambda s: {"T": q})), \
                mock.patch.object(od, "_earnings_dates", side_effect=RuntimeError("no")):
            o = od.week_extremes_for("t")
        self.assertTrue(o["ok"], o)
        self.assertTrue(o["live"])
        self.assertAlmostEqual(c * 1.04, o["high"]["so_far"])
        self.assertAlmostEqual(c * .98, o["low"]["so_far"])
        self.assertFalse(o["reports_known"])
        self.assertGreater(o["record"]["weeks"], 50)
        json.dumps(o, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
