"""test_spike_evidence.py — what a stock does after it has already run.

The module answers one question with real money behind it: if I sell a call
struck above the level this stock has already reached today, what does the
measured record say it pays back? The guards below are the properties that
have to hold for that answer to be trustworthy.

  * sigma is the unit, and it is computed point-in-time (a session never
    sees its own return in its own volatility);
  * a strike further out is never MORE likely to be closed above, and never
    settles for more;
  * you cannot close above a strike you never touched;
  * less of the session left, a smaller run and no report are never more risk;
  * the shipped numbers were right on dates and stocks they were not fitted on.
"""
import math
import unittest

import spike_evidence as se


def _walk(n=400, start=100.0, step=0.01, seed=3):
    """A deterministic series with a known, steady daily sigma."""
    import random
    rng = random.Random(seed)
    out, px = [], start
    for i in range(n):
        r = rng.gauss(0, step)
        o = px
        px = px * math.exp(r)
        hi, lo = max(o, px) * 1.004, min(o, px) * 0.996
        out.append({"date": f"2024-{1 + i // 31:02d}-{1 + i % 28:02d}",
                    "open": o, "high": hi, "low": lo, "close": px, "volume": 1e6})
    return out


class Sigma(unittest.TestCase):
    def test_daily_sigma_is_point_in_time(self):
        bars = _walk(120)
        # a huge move appended must not change the sigma computed BEFORE it
        before = se.daily_sigma(bars, end=len(bars))
        bars2 = bars + [{"date": "2024-12-31", "open": 100, "high": 200,
                         "low": 100, "close": 190, "volume": 1}]
        self.assertAlmostEqual(before, se.daily_sigma(bars2, end=len(bars)), places=12)

    def test_sigma_needs_enough_bars(self):
        self.assertIsNone(se.daily_sigma(_walk(6)))

    def test_in_sigma_converts_a_move_to_the_stocks_own_units(self):
        # a 16% run on a stock whose daily sigma is 3.2% is about five sigma
        s = se.in_sigma(116.0, 100.0, 0.032)
        self.assertAlmostEqual(s, math.log(1.16) / 0.032, places=9)
        self.assertAlmostEqual(s, 4.64, places=1)

    def test_in_sigma_refuses_nonsense(self):
        for args in ((0, 100, 0.03), (100, 0, 0.03), (100, 100, 0), (None, 100, 0.03)):
            self.assertIsNone(se.in_sigma(*args))

    def test_the_same_percentage_is_a_different_event_on_a_wilder_stock(self):
        quiet = se.in_sigma(103.6, 100.0, 0.015)
        wild = se.in_sigma(103.6, 100.0, 0.051)
        self.assertGreater(quiet, 2.0)
        self.assertLess(wild, 1.0)


class LeftFromHere(unittest.TestCase):
    HOURS = (0.0, 0.1, 0.25, 0.5, 0.75, 0.93, 0.98)

    def test_a_further_strike_is_safer_and_cheaper(self):
        for run in (1.0, 2.0, 4.0, 9.0):
            for e in self.HOURS:
                last = {"p_close": 1.1, "p_touch": 1.1, "settle_sigma": 1e9}
                for beyond in (0.0, 0.1, 0.3, 0.5, 1.0, 2.0, 5.0, 50.0):
                    x = se.left_from_here(run, beyond, e)
                    self.assertGreaterEqual(x["p_touch"], x["p_close"] - 1e-9)
                    for k in last:
                        self.assertLessEqual(x[k], last[k] + 1e-9, (k, run, e, beyond))
                        self.assertGreaterEqual(x[k], 0.0)
                    last = x

    def test_later_is_never_more_risk_and_the_bell_ends_it(self):
        for run in (1.5, 4.0):
            costs = [se.left_from_here(run, 0.5, e)["settle_sigma"] for e in self.HOURS + (1.0,)]
            self.assertEqual(costs, sorted(costs, reverse=True))
            self.assertLess(costs[-1], 1e-3)

    def test_a_bigger_run_and_a_report_leave_more_to_come(self):
        self.assertGreater(se.left_from_here(5, .5, .5)["left_sigma"], se.left_from_here(2, .5, .5)["left_sigma"])
        self.assertGreater(se.left_from_here(3, .5, .5, True)["p_close"], se.left_from_here(3, .5, .5)["p_close"])

    def test_the_shipped_odds_held_on_what_they_were_not_fitted_on(self):
        study = se.left_model()["study"]
        self.assertEqual({"2026", "unseen stocks"}, set(study))
        for name, cells in study.items():
            for c in cells:
                if c["n"] < 1000:
                    continue
                said, was = c["close"]
                self.assertAlmostEqual(said, was, delta=0.06, msg=(name, c))

    def test_the_cushion_covers_big_runs_and_reports_better_than_the_average_does(self):
        for cells in se.left_model()["study"].values():
            for c in cells:
                if c["when"] in ("run 3-5", "report day") and c["beyond"] <= .5:
                    said, was = c["pays"]
                    self.assertGreaterEqual(said * se.CUSHION, was * 0.95, c)


class Assess(unittest.TestCase):
    def setUp(self):
        self.bars = _walk(400, step=0.032)

    def test_the_edge_is_the_credit_less_what_it_pays_back(self):
        a = se.assess(spot=116.0, strike=117.0, prev_close=100.0, bars=self.bars,
                      credit=1.15, elapsed_frac=0.5)
        self.assertAlmostEqual(a["edge_per_share"], 1.15 - a["settles"], places=9)
        self.assertAlmostEqual(a["edge_per_contract"], a["edge_per_share"] * 100, places=6)

    def test_the_same_strike_flips_from_bad_to_good_as_the_session_runs_out(self):
        early = se.assess(116.0, 117.0, 100.0, self.bars, credit=1.15, elapsed_frac=0.0)
        late = se.assess(116.0, 117.0, 100.0, self.bars, credit=1.15, elapsed_frac=0.9)
        self.assertLess(early["edge_per_share"], 0)
        self.assertGreater(late["edge_per_share"], 0)

    def test_big_runs_and_report_days_are_charged_more_than_the_average(self):
        big = se.assess(116.0, 117.0, 100.0, self.bars, credit=1.0, elapsed_frac=0.5)
        small = se.assess(106.0, 107.0, 100.0, self.bars, credit=1.0, elapsed_frac=0.5)
        told = se.assess(106.0, 107.0, 100.0, self.bars, credit=1.0, elapsed_frac=0.5, report_day=True)
        self.assertEqual((1.5, 1.0, 1.5), (big["cushion"], small["cushion"], told["cushion"]))
        self.assertAlmostEqual(big["settles"], 1.5 * big["settles_average"])
        self.assertGreater(told["settles"], 1.5 * small["settles"])

    def test_it_reports_the_move_in_both_units(self):
        a = se.assess(116.0, 117.0, 100.0, self.bars, credit=1.0)
        self.assertAlmostEqual(a["move_pct"], 16.0, places=6)
        self.assertAlmostEqual(a["strike_pct"], 17.0, places=6)
        self.assertGreater(a["strike_sigma"], a["move_sigma"])
        self.assertAlmostEqual(a["beyond_sigma"], a["strike_sigma"] - a["move_sigma"], places=9)

    def test_without_a_credit_it_still_reports_the_odds(self):
        a = se.assess(116.0, 117.0, 100.0, self.bars)
        self.assertNotIn("edge_per_share", a)
        self.assertIsNotNone(a["p_close_above"])

    def test_too_little_history_returns_nothing_rather_than_a_guess(self):
        self.assertIsNone(se.assess(116.0, 117.0, 100.0, _walk(5), credit=1.0))

    def test_a_strike_below_the_current_price_is_not_pretended_to_be_safe(self):
        a = se.assess(116.0, 110.0, 100.0, self.bars, credit=7.0, elapsed_frac=0.9)
        self.assertGreater(a["p_close_above"], 0.3)
        self.assertGreater(a["settles"], 5.0)


if __name__ == "__main__":
    unittest.main()
