"""Two clocks, one place (v5.51).

A broker's implied volatility is quoted per CALENDAR year. A volatility
measured on daily bars is quoted per SESSION (x sqrt 252). Multiplying a
session vol by sqrt(calendar days / 365) priced Monday-to-Friday as 2.76
sessions of movement instead of 4, so this week's options looked far safer
than they are. These tests pin the conversion by hand."""
import math
import os
import random
import unittest
from datetime import date, datetime, timedelta, timezone

os.environ.setdefault("JERRY_NO_NET", "1")

import market_calendar as mc  # noqa: E402
import premium_edge as pe  # noqa: E402
import sp_engine as E  # noqa: E402
import sp_probability as sp  # noqa: E402
from metrics import _bs_delta, _bs_price, _norm_cdf  # noqa: E402


class SessionsLeft(unittest.TestCase):
    def test_from_a_close_only_later_sessions_count(self):
        for now, exp, n in ((date(2027, 1, 4), date(2027, 1, 8), 4),       # Monday's close to Friday
                            (date(2027, 1, 8), date(2027, 1, 11), 1),      # Friday to Monday
                            (date(2026, 12, 28), date(2026, 12, 31), 3),   # the short week
                            (date(2026, 12, 31), date(2027, 1, 8), 5),     # across New Year's Day
                            (date(2026, 11, 23), date(2026, 11, 27), 3),   # across Thanksgiving
                            (date(2027, 1, 8), date(2027, 1, 8), 0)):
            self.assertEqual(n, mc.sessions_left(now, exp), (now, exp))

    def test_during_a_session_the_rest_of_today_counts(self):
        fri = date(2027, 1, 8)
        self.assertAlmostEqual(5.0, mc.sessions_left(datetime(2027, 1, 4, 8, 0), fri), msg="before the open")
        self.assertAlmostEqual(4.5, mc.sessions_left(datetime(2027, 1, 4, 12, 45), fri), msg="half the day gone")
        self.assertAlmostEqual(4.0, mc.sessions_left(datetime(2027, 1, 4, 16, 0), fri), msg="at the bell")
        self.assertAlmostEqual(5.0, mc.sessions_left(datetime(2027, 1, 3, 12, 0), fri), msg="on Sunday")

    def test_a_half_day_ends_at_one(self):
        eve = date(2026, 12, 24)
        self.assertAlmostEqual(0.5, mc.sessions_left(datetime(2026, 12, 24, 11, 15), eve))
        self.assertEqual(0.0, mc.sessions_left(datetime(2026, 12, 24, 14, 0), eve))

    def test_the_clock_is_new_yorks(self):
        # 20:00 UTC in January is 3 PM in New York: an hour of the day left.
        self.assertAlmostEqual(1 / 6.5, mc.sessions_left(datetime(2027, 1, 8, 20, 0, tzinfo=timezone.utc),
                                                         date(2027, 1, 8)))

    def test_calendar_time_runs_to_the_expirys_own_close(self):
        self.assertAlmostEqual(3 / 365 + 5.5 / 24 / 365,
                               mc.calendar_years(datetime(2026, 12, 28, 10, 30), date(2026, 12, 31)))
        self.assertAlmostEqual(2 / 24 / 365, mc.calendar_years(datetime(2026, 12, 24, 11, 0), date(2026, 12, 24)))
        self.assertEqual(0.0, mc.calendar_years(datetime(2026, 12, 24, 15, 0), date(2026, 12, 24)))


# 2% a day, a put 5% below, sold at Monday's close for Friday: four sessions.
# s = 0.02 x sqrt(4) = 0.04;  P(finish below) = N((ln 0.95 + s^2/2) / s) = 10.3%.
VOL = 0.02 * math.sqrt(252)
P_ITM = _norm_cdf((math.log(0.95) + 0.5 * 0.04 ** 2) / 0.04)
MON, FRI = date(2027, 1, 4), date(2027, 1, 8)


class TheForecastRunsOnSessions(unittest.TestCase):
    def test_the_hand_number(self):
        self.assertAlmostEqual(0.103, P_ITM, places=3)

    def test_contract_economics(self):
        row = {"strike": 95.0, "bid": 0.10, "ask": 0.11, "iv": 0.38, "delta": -0.10,
               "openInterest": 900, "volume": 50}
        m = pe.contract_economics(row, 100.0, "put", 4 / 365, VOL, {}, forecast_years=4 / 252)
        self.assertAlmostEqual(P_ITM, m["p_itm_model"], places=3)
        self.assertAlmostEqual(0.184, m["fair_at_erv"], places=3)
        self.assertEqual(-9, m["ev_per_contract"], "0.10 for something worth 0.184 loses money")
        # What the money earns a year is still about calendar days.
        self.assertAlmostEqual(0.10 / 95 * 100 * 365 / 4, m["annualized_pct"], places=1)

    def test_contract_probabilities(self):
        p = sp.contract_probabilities(100.0, 95.0, "put", 4, VOL, 0.10, sessions=4, iv_entry=0.38)
        self.assertAlmostEqual(P_ITM, p["p_itm"], places=4)
        self.assertEqual(4, p["paths"]["steps"], "four daily steps, not three")


def bars_with(vol, end, seed):
    rnd, out, c, d = random.Random(seed), [], 100.0, date(2024, 6, 3)
    while d <= end:
        if mc.is_session(d):
            o, path = c, [c]
            for _ in range(26):
                path.append(path[-1] * math.exp(rnd.gauss(0, vol / math.sqrt(26))))
            c = path[-1]
            out.append({"date": d.isoformat(), "open": o, "high": max(path), "low": min(path), "close": c})
        d += timedelta(days=1)
    k = 100.0 / out[-1]["close"]
    return [{**b, **{f: b[f] * k for f in ("open", "high", "low", "close")}} for b in out]


class SameWeekSales(unittest.TestCase):
    """The board's own path: a put quoted 5% BELOW what it is worth must show
    a loss. It showed +$30 a contract and qualified."""

    def setUp(self):
        self.cfg = E.config()[0]
        self.bars = bars_with(0.035, MON, 1)
        self.sigma = sp.sigma_for_horizon(self.bars, 4, {})["sigma"]

    def _row(self, k, side, sessions, years):
        worth = _bs_price(100.0, k, sessions / 252, self.sigma, side, r=0.0)
        iv = self.sigma * math.sqrt((sessions / 252) / years)
        return {"strike": float(k), "bid": round(worth * 0.95, 2), "ask": round(worth * 0.99 + 0.01, 2),
                "iv": iv, "delta": _bs_delta(100.0, k, years, iv, side, r=0.0),
                "openInterest": 3000, "volume": 500, "quote_age_s": 5}

    def _cands(self, now=MON, clock=None, sessions=4, strategies=("cash_secured_put",)):
        yrs = (FRI - now).days / 365
        chain = {"underlying": {"last": 100.0}, "source": "schwab", "chains": {FRI.isoformat(): {
            "calls": [self._row(k, "call", sessions, yrs) for k in range(101, 114)],
            "puts": [self._row(k, "put", sessions, yrs) for k in range(88, 100)]}}}
        return E.build_candidates("XYZ", chain, self.bars, now, self.cfg, strategies=strategies,
                                  **({"clock": clock} if clock else {}))

    def test_a_put_sold_under_its_worth_loses(self):
        cands = [c for c in self._cands() if c["credit"] >= 0.25]
        self.assertGreater(len(cands), 3)
        for c in cands:
            self.assertLess(c["ev_per_contract"], 0, c["short_strike"])
            self.assertEqual(4, c["sessions"])
            s = self.sigma * math.sqrt(4 / 252)
            true = _norm_cdf((math.log(c["short_strike"] / 100) + s * s / 2) / s)
            self.assertAlmostEqual(true, c["probs"]["p_itm"], places=3)
            # The distance the ticker's own history is looked up at.
            self.assertAlmostEqual(abs(math.log(c["short_strike"] / 100)) / s, c["k_sigma"], places=2)
            self.assertEqual("rejected", E.evaluate(c, {}, self.cfg)["verdict"])

    def test_a_spread_prices_its_wing_on_the_same_clock(self):
        for c in self._cands(strategies=("put_credit_spread",)):
            s_t = 4 / 252
            worth = (_bs_price(100.0, c["short_strike"], s_t, self.sigma, "put", r=0.0)
                     - _bs_price(100.0, c["long_strike"], s_t, self.sigma, "put", r=0.0))
            self.assertAlmostEqual(c["credit"] - worth, c["ev_per_share"], delta=0.03)

    def test_what_is_left_of_today_is_counted(self):
        # Monday 12:45 PM: half of Monday and four whole sessions.
        c = self._cands(clock=datetime(2027, 1, 4, 12, 45))[0]
        self.assertEqual(4.5, c["sessions"])

    def test_the_edge_tab_agrees(self):
        # Premium Edge starts at seven days: Monday to Friday of next week is
        # eleven calendar days and nine sessions.
        exp = date(2027, 1, 15)
        put = _bs_price(100.0, 90.0, 9 / 252, self.sigma, "put", r=0.0)
        row = {"strike": 90.0, "bid": round(put, 2), "ask": round(put + 0.02, 2), "iv": self.sigma,
               "delta": -0.2, "openInterest": 3000, "volume": 500}
        chain = {"underlying": {"last": 100.0}, "chains": {exp.isoformat(): {"calls": [], "puts": [row]}}}
        got = pe.select_structures(chain, MON, "want_stock", {"erv30": self.sigma}, pe.config()[0])
        self.assertAlmostEqual(put, got["structures"][0]["fair_at_erv"], places=3)


if __name__ == "__main__":
    unittest.main()
