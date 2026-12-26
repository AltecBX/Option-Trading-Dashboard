"""test_weekly_rows.py (v5.51) — which weeks are finished, where a short week
opened, and what today's daily bar closes at.

The weekly highs, lows and safe % on the Trade tab are built from finished
weeks. The app called a week finished when its newest bar was before "today"
in UTC, so every Tuesday to Friday morning the days already traded entered the
statistics as a whole week.
Run:  python3 -m unittest test_weekly_rows
"""
import os
import unittest
from datetime import date, datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

os.environ.setdefault("JERRY_NO_NET", "1")

import pandas as pd

import market_calendar as mc
import options_dashboard as od

ET = ZoneInfo("America/New_York")


def at(*a):
    """The server's clock: UTC, with New York time only when asked for."""
    now = datetime(*a, tzinfo=ET)

    class D(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)

        @classmethod
        def today(cls):
            return cls.now()

    class Dt(date):
        @classmethod
        def today(cls):
            return D.now().date()

    p = mock.patch.multiple(od, datetime=D, date=Dt)
    return p


def bars(first, last, price=lambda d: 100.0, skip=()):
    out, d = [], first
    while d <= last:
        if mc.is_session(d) and d not in skip:
            p = price(d)
            out.append({"date": f"{d.isoformat()}T12:00:00-05:00", "open": p, "high": p * 1.01,
                        "low": p * 0.99, "close": p, "volume": 1000})
        d += timedelta(days=1)
    return out


def broker(hist, **quote):
    q = dict({"last": None}, **quote) if quote else None
    return mock.Mock(get_price_history=mock.Mock(return_value=hist), get_quote=mock.Mock(return_value=q),
                     get_quotes=mock.Mock(return_value={"X": q} if q else None),
                     get_option_chain=mock.Mock(return_value=None))


class WhichWeeksAreFinished(unittest.TestCase):
    def newest(self, hist):
        with mock.patch.object(od, "_schwab", return_value=broker(hist)), \
                mock.patch.object(od, "_SCHWAB_AVAILABLE", True):
            return od.load_weekly_data("X", 12, False).iloc[0]["week_start"]

    def test_thursday_before_the_open_is_not_a_finished_week(self):
        with at(2026, 12, 17, 8, 0):
            self.assertEqual("2026-12-07", self.newest(bars(date(2026, 9, 1), date(2026, 12, 16))))

    def test_a_feed_a_day_behind_does_not_finish_the_week(self):
        with at(2026, 12, 16, 11, 0):
            self.assertEqual("2026-12-07", self.newest(bars(date(2026, 9, 1), date(2026, 12, 15))))

    def test_monday_evening_is_not_a_finished_week(self):
        # 8:30 PM Eastern is already Tuesday on the server's clock.
        with at(2026, 12, 14, 20, 30):
            self.assertEqual("2026-12-07", self.newest(bars(date(2026, 9, 1), date(2026, 12, 14))))

    def test_the_weekend_after_is(self):
        with at(2026, 12, 19, 9, 0):
            self.assertEqual("2026-12-14", self.newest(bars(date(2026, 9, 1), date(2026, 12, 18))))

    def test_a_week_that_ends_on_thursday_is_finished_on_friday(self):
        # Christmas Day 2026 is a Friday.
        with at(2026, 12, 25, 9, 0):
            self.assertEqual("2026-12-21", self.newest(bars(date(2026, 9, 1), date(2026, 12, 24))))

    def test_a_missing_friday_bar_is_waited_for(self):
        hist = bars(date(2026, 9, 1), date(2026, 12, 17))
        with at(2026, 12, 19, 9, 0):
            self.assertEqual("2026-12-07", self.newest(hist), "Monday to Thursday is not the week")

    def test_an_old_week_with_a_missing_day_still_counts(self):
        hist = bars(date(2026, 9, 1), date(2026, 12, 18), skip={date(2026, 11, 13)})
        with at(2026, 12, 21, 9, 0), mock.patch.object(od, "_schwab", return_value=broker(hist)), \
                mock.patch.object(od, "_SCHWAB_AVAILABLE", True):
            weeks = list(od.load_weekly_data("X", 12, False)["week_start"])
        self.assertIn("2026-11-09", weeks)


class WhereAShortWeekOpened(unittest.TestCase):
    """Martin Luther King Day 2027 is Monday January 18: the week opens Tuesday."""

    def hist(self, last):
        return bars(date(2026, 12, 1), last, price=lambda d: 101.0 if d == date(2027, 1, 19) else
                    108.0 if d > date(2027, 1, 19) else 99.0)

    def test_the_baseline_is_tuesdays_open_all_week(self):
        for day in (20, 21, 22):
            with self.subTest(day=day), at(2027, 1, day, 11, 0), \
                    mock.patch.object(od, "_schwab", return_value=broker(
                        self.hist(date(2027, 1, day - 1)), last=110.0, open=109.0, close_prev=108.0)):
                cur = od.load_current_week("X", False)
            self.assertEqual(101.0, cur["monday_open"])
            self.assertEqual(101.0, cur["baseline_price"])

    def test_on_the_first_day_it_is_todays_open(self):
        with at(2027, 1, 19, 11, 0), mock.patch.object(od, "_schwab", return_value=broker(
                self.hist(date(2027, 1, 15)), last=102.0, open=100.5, close_prev=99.0)):
            self.assertEqual(100.5, od.load_current_week("X", False)["monday_open"])
            self.assertEqual(99.0, od.load_current_week("X", True)["baseline_price"], "the prior week's close")

    def test_sunday_evening_is_still_last_week(self):
        with at(2027, 1, 24, 20, 30), mock.patch.object(od, "_schwab", return_value=broker(
                self.hist(date(2027, 1, 22)), last=110.0, open=109.0, close_prev=108.0)):
            self.assertEqual("2027-01-18", od.load_current_week("X", False)["week_start"])


class TodaysBar(unittest.TestCase):
    """The broker's daily history lags the session, so today's bar comes from
    the quote. After the close that quote is the after-hours print."""

    def bar(self, when, **quote):
        df = pd.DataFrame({"Open": [100.0], "High": [101.0], "Low": [99.0], "Close": [100.0], "Volume": [1.0]},
                          index=pd.DatetimeIndex(["2026-12-14"]))
        ms = lambda *a: int(datetime(*a, tzinfo=ET).timestamp() * 1000)
        q = dict({"trade_time_ms": ms(*when), "regular_trade_ms": ms(2026, 12, 15, min(when[3], 16), 0),
                  "volume": 5}, **quote)
        with at(*when), mock.patch.object(od, "_schwab", return_value=broker([], **q)):
            out = od._append_today_bar(df, "X")
        return None if len(out) == 1 else tuple(out.iloc[-1][["Open", "High", "Low", "Close"]])

    def test_it_closes_at_the_bell_not_after_hours(self):
        self.assertEqual((100.0, 101.0, 99.5, 100.5), self.bar(
            (2026, 12, 15, 17, 30), session="extended", last=88.0, regular_last=100.5, extended_last=88.0,
            open=100.0, high=101.0, low=99.5))

    def test_during_the_session_it_follows_the_last_trade(self):
        self.assertEqual((100.0, 102.0, 99.5, 102.0), self.bar(
            (2026, 12, 15, 11, 0), session="regular", last=102.0, regular_last=102.0, open=100.0, high=101.0,
            low=99.5))

    def test_no_regular_price_no_bar(self):
        self.assertIsNone(self.bar((2026, 12, 15, 17, 30), session="extended", last=88.0, regular_last=None,
                                   open=100.0, high=101.0, low=99.5))

    def test_yesterdays_session_is_not_drawn_as_today(self):
        # Before the open the regular block is still yesterday's.
        yesterday = int(datetime(2026, 12, 14, 16, 0, tzinfo=ET).timestamp() * 1000)
        self.assertIsNone(self.bar((2026, 12, 15, 8, 0), session="extended", last=104.0, regular_last=100.0,
                                   regular_trade_ms=yesterday, open=99.0, high=101.0, low=98.0))


class NoLivePrice(unittest.TestCase):
    """Quote refused and Yahoo empty, cached history still served: the page
    showed the OLDEST week's close as the price."""

    def payload(self, friday):
        hist = bars(date(2025, 6, 2), date(2026, 12, 22), price=lambda d: 100.0 + (d - date(2025, 6, 2)).days / 10)
        tk = mock.Mock(options=[], earnings_dates=pd.DataFrame(), info={})
        tk.history.return_value = pd.DataFrame()
        with at(2026, 12, 23, 11, 0), mock.patch.object(od, "_schwab", return_value=broker(hist)), \
                mock.patch.object(od, "_SCHWAB_AVAILABLE", True), \
                mock.patch.object(od, "_ticker_info", return_value={}), \
                mock.patch.object(od.yf, "Ticker", return_value=tk):
            return od.build_payload("X", 12, friday), {b["date"][:10]: b["close"] for b in hist}

    def test_the_price_is_the_last_close(self):
        p, closes = self.payload(False)
        self.assertAlmostEqual(closes["2026-12-22"], p["current"]["current"])
        self.assertAlmostEqual(closes["2026-12-21"], p["current"]["baseline"], msg="this Monday's open")
        self.assertEqual("2026-12-21", p["current"]["week_start"])

    def test_the_friday_baseline_is_last_weeks_close(self):
        p, closes = self.payload(True)
        self.assertAlmostEqual(closes["2026-12-18"], p["current"]["baseline"])

    def test_without_a_chain_the_expiry_is_still_a_trading_day(self):
        # Friday is Christmas: that week's options end on Thursday.
        self.assertEqual("2026-12-24", self.payload(False)[0]["expiration"])


if __name__ == "__main__":
    unittest.main()
