"""test_backtest_fills.py: what the backtester's trades are filled at (v5.51).

A stop is an order, not a promise: when the market opens past it, it fills
at the open. The other tests hold the short side's costs and a long
option's calendar. Hand-checked numbers, no network.

Run:  python3 -m unittest test_backtest_fills -v
"""
import os
import unittest
from datetime import date, timedelta

os.environ.setdefault("JERRY_NO_NET", "1")

import backtest as bt
import bt_options as bo


def bars_of(rows, start=date(2026, 1, 5)):
    """[(open, high, low, close)] or [close] on consecutive weekdays."""
    out, d = [], start
    for r in rows:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        o, h, l, c = r if isinstance(r, tuple) else (r, r, r, r)
        out.append({"date": d.isoformat(), "open": float(o), "high": float(h), "low": float(l),
                    "close": float(c), "volume": 10_000_000})
        d += timedelta(days=1)
    return out


def trade(rows, exits, direction="long", options=None, i=0, slip=0.0):
    bars = bars_of(rows)
    rules = {"direction": direction, "exit": exits}
    return bars, bt._simulate_daily_trade(rules, "XYZ", bars, bt._Ctx(bars, {}), i, slip, 0.0,
                                          10_000, bool(options), options, [])


STOP5 = [{"type": "stop_pct", "value": 5}, {"type": "time_days", "value": 20}]
TRAIL5 = [{"type": "trailing_stop_pct", "value": 5}, {"type": "time_days", "value": 20}]


class AStopFillsWhereTheMarketIs(unittest.TestCase):
    def fill(self, *a, **k):
        _, t = trade(*a, **k)
        self.assertEqual("stop", t["reason"])
        return t["exit_px"]

    def test_a_long_stock_that_opens_below_its_stop(self):
        got = self.fill([50, 50, 50, (35, 36, 34, 35), 35], STOP5)
        self.assertAlmostEqual(35.0, got, delta=0.1)

    def test_a_short_stock_that_opens_above_its_stop(self):
        got = self.fill([50, 50, 50, (65, 66, 64, 65), 65], STOP5, "short")
        self.assertAlmostEqual(65.0, got, delta=0.1)

    def test_a_stop_reached_during_the_day_fills_at_the_stop(self):
        self.assertAlmostEqual(47.5, self.fill([50, 50, 50, (50, 50, 44, 45), 45], STOP5), delta=0.15)
        self.assertAlmostEqual(52.5, self.fill([50, 50, 50, (50, 56, 50, 55), 55], STOP5, "short"), delta=0.15)

    def test_a_trailing_stop_is_not_a_gap_when_the_day_made_the_high(self):
        """Opens at 49, runs to 60, falls back: out at 57. The open is only
        the fill when it is already past the stop that stood overnight."""
        self.assertAlmostEqual(57.0, self.fill([50, 50, 50, (49, 60, 49, 50), 50], TRAIL5), delta=0.15)
        self.assertAlmostEqual(42.0, self.fill([50, 50, 50, (51, 51, 40, 50), 50], TRAIL5, "short"), delta=0.15)
        self.assertAlmostEqual(35.0, self.fill([50, 50, 50, (35, 60, 34, 50), 50], TRAIL5), delta=0.1)

    def test_a_long_option_after_a_gap(self):
        closes = [100 + (1 if i % 2 else -1) for i in range(30)]
        opts = {"right": "call", "dte": 60, "strike": {"mode": "atm"}}
        _, t = trade(closes + [(85, 85, 84, 84), 84], [{"type": "stop_pct", "value": 20}, {"type": "hold_to_expiry"}],
                     options=opts, i=25)
        self.assertEqual("stop", t["reason"])
        self.assertLess(t["exit_px"], t["entry_px"] * 0.3, "15% lower at the open: nowhere near a 20% loss")

    def test_a_minute_bar_that_opens_past_the_stop(self):
        minutes = [{"open": 50.0, "high": 50.0, "low": 50.0, "close": 50.0, "volume": 10**6} for _ in range(60)]
        for m in minutes[20:]:
            m.update(open=44.0, high=44.5, low=43.5, close=44.0)
        daily = bars_of([50] * 40)
        for direction, turn, want in (("long", 1, 44.0), ("short", -1, 56.0)):
            day = [{k: (v if k == "volume" else 50 + turn * (v - 50)) for k, v in m.items()} for m in minutes]
            if turn < 0:
                for m in day:
                    m["high"], m["low"] = m["low"], m["high"]
            real, bt._minute_day_fn = bt._minute_day_fn, lambda s, d: day
            clock, bt.datetime = bt.datetime, type("At", (bt.datetime,), {
                "now": classmethod(lambda cls, tz=None: cls(2026, 3, 2))})
            try:
                rules = {"direction": direction, "entry": [{"type": "gap_pct", "op": ">=", "value": -1}],
                         "exit": [{"type": "stop_pct", "value": 5}]}
                trades, _ = bt._run_intraday(rules, ["XYZ"], {"XYZ": daily}, {"XYZ": bt._Ctx(daily, {})}, 60, 0.0,
                                             0.0, 1, 1000, {}, [], None)
            finally:
                bt._minute_day_fn, bt.datetime = real, clock
            self.assertTrue(trades)
            self.assertEqual({"stop"}, {t["reason"] for t in trades})
            self.assertAlmostEqual(want, trades[0]["exit_px"], delta=0.1)

    def test_a_short_put_after_a_gap(self):
        """Sold for about 1.90, stop at twice that. The stock opens at 70:
        the put is worth its 26 points and more before anyone can act."""
        bars = bars_of([100] * 6 + [70] * 60)
        t = bo.simulate_position(bars, 0, "short_put", [.35] * 66, {"stop_x_credit": 2.0}, params={"dte": 45})
        k = t["legs"][0]["strike"]
        self.assertEqual("stop", t["reason"])
        self.assertLess(t["pnl"], (t["credit"] - (k - 70)) * 100)
        # Reached during the day, the stop is what it costs.
        bars = bars_of([100] * 6 + [(100, 100, 70, 70)] + [70] * 60)
        t = bo.simulate_position(bars, 0, "short_put", [.35] * 67, {"stop_x_credit": 2.0}, params={"dte": 45})
        self.assertAlmostEqual(-t["credit"] * 100, t["pnl"], delta=30)

    def test_a_long_leg_after_a_gap(self):
        bars = bars_of([100] * 6 + [80] * 60)
        t = bo.simulate_position(bars, 0, "long_call", [.35] * 66, {"stop_x_credit": 0.5},
                                 params={"dte": 45, "strike": {"mode": "atm"}})
        self.assertEqual("stop", t["reason"])
        self.assertLess(t["pnl"], -0.9 * t["credit"] * 100, "half the debit was long gone at the open")


class AShortPaysToGetOut(unittest.TestCase):
    def test_the_spread_is_paid_both_ways(self):
        """A flat stock, sold and bought back: a loss, the same as a long's.
        Leaving on time booked the buy-back below the market."""
        for exits, n in (([{"type": "time_days", "value": 5}], 12), ([{"type": "time_days", "value": 30}], 12)):
            _, long = trade([50] * n, exits, slip=.0005)
            _, short = trade([50] * n, exits, "short", slip=.0005)
            self.assertEqual(long["reason"], short["reason"])
            self.assertLess(short["pnl"], 0, short["reason"])
            self.assertAlmostEqual(long["pnl"], short["pnl"], delta=0.5)


class AnOptionExpiresOnItsDate(unittest.TestCase):
    OPTS = {"right": "call", "dte": 30, "strike": {"mode": "atm"}}
    CLOSES = [100 + (1 if i % 2 else -1) for i in range(120)]

    def held(self, exits):
        _, t = trade(self.CLOSES, exits, options=self.OPTS, i=25)
        return t, (date.fromisoformat(t["exit_date"]) - date.fromisoformat(t["entry_date"])).days

    def test_thirty_days_are_calendar_days(self):
        """A 30-day option lived 30 sessions, six weeks, for the price of four."""
        t, days = self.held([{"type": "hold_to_expiry"}])
        self.assertEqual("expiry", t["reason"])
        self.assertIn(days, (28, 29, 30))

    def test_no_rule_keeps_it_past_its_expiry(self):
        for exits in ([{"type": "time_days", "value": 35}], [{"type": "profit_pct", "value": 900}]):
            t, days = self.held(exits)
            self.assertEqual("expiry", t["reason"])
            self.assertLessEqual(days, 30)

    def test_a_shorter_hold_loses_the_nights_and_weekends_too(self):
        """Ten sessions are fourteen days of time value."""
        t, days = self.held([{"type": "time_days", "value": 10}])
        self.assertEqual("time", t["reason"])
        self.assertEqual(14, days)
        bars = bars_of(self.CLOSES)
        k = next(i for i, b in enumerate(bars) if b["date"] == t["exit_date"])
        iv = bt._realized_vol([b["close"] for b in bars], k - 1, 20) * 1.1
        worth = bt._bs_price(bars[k]["close"], t["option"]["strike"], (30 - 14) / 365.0, iv, "call")
        self.assertAlmostEqual(worth, t["exit_px"], delta=0.03 + worth * 0.02)


if __name__ == "__main__":
    unittest.main()
