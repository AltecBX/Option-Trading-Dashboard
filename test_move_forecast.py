"""move_forecast.py: how far a stock should move, with report days left out."""
import json
import math
import random
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

import market_calendar as mc
import move_forecast as mf
import setup_scan
import sp_engine
import sp_evidence
import sp_probability as sp
import trigger_sell as ts
import vol_forecast as vf
import weekly_sell as ws


def bars(n=700, vol=lambda i: 0.01, reports=(), jump=0.12, seed=3, end=date(2026, 6, 26)):
    """Daily bars of a driftless walk ending on `end`; a report's reaction day
    gaps by `jump`."""
    days, d = [], end
    while len(days) < n:
        if mc.is_session(d):
            days.append(d)
        d -= timedelta(days=1)
    days.reverse()
    reacts = {mf.reaction_date(r) for r in reports}
    rnd, c, out = random.Random(seed), 100.0, []
    for i, d in enumerate(days):
        o = c * math.exp((jump if i % 2 else -jump) if d in reacts else 0.0)
        path = [o]
        for _ in range(20):
            path.append(path[-1] * math.exp(rnd.gauss(0, vol(i) / math.sqrt(20))))
        c = path[-1]
        out.append({"date": d.isoformat(), "open": o, "high": max(path), "low": min(path), "close": c})
    return out


REPORTS = [datetime(2024, 2, 7, 16, 5) + timedelta(days=91 * i) for i in range(10)]    # last: 2026-05-06


class Forecast(unittest.TestCase):
    def test_a_steady_stock_is_forecast_at_its_own_pace(self):
        m = mf.Moves(bars(), [])
        for k in (1, 3, 5, 21, 42):
            self.assertAlmostEqual(math.sqrt(m.daily_var(k)) / 0.01, 1.0, delta=0.15)

    def test_the_blend_is_the_one_already_shipped(self):
        b = bars(420)
        old = vf.expected_rv30(b)["erv30"]
        self.assertAlmostEqual(math.sqrt(mf.Moves(b, []).state[-1][0] * mf.TD), old, delta=0.0015)

    def test_a_report_jump_does_not_raise_the_forecast(self):
        cut = date(2026, 5, 13)
        with_jump = [b for b in bars(reports=REPORTS) if b["date"] <= cut.isoformat()]
        calm = [b for b in bars() if b["date"] <= cut.isoformat()]
        a, b = mf.Moves(with_jump, REPORTS).sigma(5), mf.Moves(calm, REPORTS).sigma(5)
        self.assertAlmostEqual(a, b, places=6)
        self.assertGreater(vf.expected_rv30(with_jump)["erv30"], a * 1.5)

    def test_no_later_bar_is_read(self):
        b = bars()
        i = 500
        whole, cut = mf.Moves(b, REPORTS), mf.Moves(b[:i + 1], REPORTS)
        self.assertEqual(whole.state[i], cut.state[i])
        a = whole.windows(5, last=i)
        self.assertEqual(a, cut.windows(5))
        self.assertTrue(a)

    def test_short_history_says_nothing(self):
        m = mf.Moves(bars(100), [])
        self.assertIsNone(m.sigma(5))
        self.assertEqual(m.windows(5), [])
        self.assertIsNone(mf.Moves([], []).sigma(5))

    def test_horizons_between_and_beyond_the_fitted_ones(self):
        m = mf.Moves(bars(vol=lambda i: 0.03 if i > 690 else 0.01), [])
        v = [m.daily_var(k) for k in (0.3, 1, 1.5, 2, 7, 10, 30, 42, 90)]
        self.assertEqual(v[0], v[1])
        self.assertEqual(v[-1], v[-2])
        self.assertTrue(min(v[1], v[3]) <= v[2] <= max(v[1], v[3]))
        self.assertGreater(v[1], 3 * 0.01 ** 2)      # the burst counts
        self.assertLess(v[1], 0.03 ** 2)              # and is not taken as lasting


class Windows(unittest.TestCase):
    def width(self, w):
        t = ws.terminal_band(w, 0.15)
        return t["high"] - t["low"]

    def test_past_weeks_are_replayed_at_todays_size(self):
        b = bars(vol=lambda i: 0.03 if i > 660 else 0.01)
        plain, sized = ws.forward_windows(b[-505:], 5), mf.Moves(b, []).windows(5)
        self.assertGreater(self.width(sized), 1.8 * self.width(plain))
        b = bars(vol=lambda i: 0.01 if i > 600 else 0.03)
        self.assertLess(self.width(mf.Moves(b, []).windows(5)), 0.6 * self.width(ws.forward_windows(b[-505:], 5)))

    def test_windows_that_held_a_report_are_left_out(self):
        b = bars(reports=REPORTS)
        m = mf.Moves(b, REPORTS)
        reacts = {mf.reaction_date(r) for r in REPORTS}
        w = m.windows(5)
        dates = [x["date"] for x in m.bars]
        for x in w:
            i = dates.index(x["date"])
            self.assertFalse(reacts & set(dates[i + 1:i + 6]))
        self.assertLess(max(abs(x["term"]) for x in w), 0.09)

    def test_a_report_ahead_widens_them_by_this_stocks_own_reports(self):
        m = mf.Moves(bars(reports=REPORTS), REPORTS)
        self.assertAlmostEqual(math.sqrt(m.report_var()), 0.12, delta=0.02)
        self.assertGreater(self.width(m.windows(5, report_ahead=True)), 3 * self.width(m.windows(5)))
        few = mf.Moves(bars(reports=REPORTS[-2:]), REPORTS[-2:])
        self.assertEqual(few.windows(5, report_ahead=True), [])

    def test_part_of_a_session_is_a_smaller_move(self):
        m = mf.Moves(bars(), [])
        a, b = m.windows(1), m.windows(1, sessions=0.25)
        self.assertAlmostEqual(self.width(b) / self.width(a), 0.5, delta=0.02)

    def test_weeks_before_the_reports_are_known_are_not_used(self):
        m = mf.Moves(bars(reports=REPORTS), REPORTS[-2:])
        first = m.report_moves[0][0]
        self.assertGreaterEqual(min(m.scales(5, back=10 ** 6)), first - mf.QUARTER)


class ReportInside(unittest.TestCase):
    wed = datetime(2026, 5, 6, 11, 0)

    def test_the_reaction_decides_not_the_report_day(self):
        after_close = [datetime(2026, 5, 6, 16, 5)]
        self.assertFalse(mf.report_inside(after_close, self.wed, date(2026, 5, 6)))
        self.assertTrue(mf.report_inside(after_close, self.wed, date(2026, 5, 8)))

    def test_a_report_already_traded_on_is_behind(self):
        before_open = [datetime(2026, 5, 6, 7, 0)]
        self.assertFalse(mf.report_inside(before_open, self.wed, date(2026, 5, 8)))
        self.assertTrue(mf.report_inside(before_open, self.wed.replace(hour=8), date(2026, 5, 8)))
        # Another source still naming today's date must not bring it back.
        self.assertFalse(mf.report_inside(before_open, self.wed, date(2026, 5, 8), "2026-05-06"))

    def test_another_source_is_used_when_the_list_has_nothing_to_come(self):
        old = [datetime(2026, 2, 4, 16, 5)]
        self.assertTrue(mf.report_inside(old, self.wed, date(2026, 5, 8), "2026-05-07"))
        self.assertFalse(mf.report_inside(old, self.wed, date(2026, 5, 8), "2026-05-20"))
        self.assertFalse(mf.report_inside(old, self.wed, date(2026, 5, 8), "soon"))


class Engines(unittest.TestCase):
    def test_unknown_report_dates_keep_the_old_forecast(self):
        b = bars(420)
        self.assertIsNone(mf.sized_windows(b, None, datetime(2026, 6, 26, 11), date(2026, 7, 2)))
        self.assertEqual(vf.expected_rv30(b), vf.expected_rv30(b, reports=None))

    def test_premium_edge_counts_the_mean_square_of_past_reports(self):
        b = bars(reports=REPORTS)
        e = vf.expected_rv30(b, earnings_within_horizon=True, reports=REPORTS)
        rep = mf.Moves(b, REPORTS).report_var()
        self.assertAlmostEqual(e["erv30_event"] ** 2 - e["erv30"] ** 2, rep * mf.TD / 21, delta=0.002)
        self.assertEqual(e["event_adj"]["hist_n"], 8)

    def test_sell_board_prices_the_report_only_when_it_can(self):
        b = bars(reports=REPORTS)
        m = mf.Moves(b, REPORTS)
        plain = sp.sigma_for_horizon(b, 5, moves=m)
        through = sp.sigma_for_horizon(b, 5, moves=m, report_ahead=True)
        self.assertGreater(through["sigma"], 2 * plain["sigma"])
        self.assertTrue(through["report_sized"])
        self.assertFalse(sp.sigma_for_horizon(b, 5, report_ahead=True, moves=mf.Moves(b, [])).get("report_sized"))
        cfg = sp_engine.config()[0]
        c = {"dte": 5, "side": "put", "expiration": "2026-07-02", "report_sized": False}
        ok, why, _ = sp_engine._gate_events(c, {"earnings_date": "2026-06-30", "earnings_in_days": 4}, cfg, True)
        self.assertFalse(ok)
        self.assertIn("cannot be priced", " ".join(why))
        ok, _, _ = sp_engine._gate_events({**c, "report_sized": True},
                                          {"earnings_date": "2026-06-30", "earnings_in_days": 4}, cfg, True)
        self.assertTrue(ok)

    def test_breach_rates_are_in_the_forecasts_own_units(self):
        b = bars(reports=REPORTS)
        t = sp_evidence.breach_table(b, horizons=(5,), moves=mf.Moves(b, REPORTS))
        cell = t["cells"]["all"][5][1.0]
        self.assertGreater(cell["n"], 50)
        for side in ("put_itm", "call_itm"):        # one unit away: about 16%
            self.assertAlmostEqual(cell[side], 0.16, delta=0.08)

    def test_best_setup_touch_rates_follow_todays_size(self):
        c, up = [100.0] * 4, [102.0] * 4
        plain = setup_scan.touch_curve(c, up, up, range(4), [3], True)
        sized = setup_scan.touch_curve(c, up, up, range(4), [3], True, scale={0: 2.0, 1: 2.0, 2: 1.0})
        self.assertEqual((plain[3]["rate"], plain[3]["n"]), (0.0, 4))
        self.assertEqual((sized[3]["rate"], sized[3]["n"]), (66.67, 3))

    def test_the_weekly_plan_uses_them(self):
        b = bars(vol=lambda i: 0.03 if i > 660 else 0.01)
        now = datetime(2026, 6, 29, 10, 0)
        spot = b[-1]["close"]
        kw = dict(spot=spot, bars=b[-260:], calls=[], puts=[], expiration="2026-07-02", now=now)
        old = ws.build_plan(**kw)
        new = ws.build_plan(**kw, windows_fn=mf.sized_windows(b, [], now, date(2026, 7, 2)))
        self.assertFalse(old["sample"]["sized"])
        self.assertTrue(new["sample"]["sized"])
        self.assertGreater(new["band"]["zone"]["high"]["pct"], 1.4 * old["band"]["zone"]["high"]["pct"])


class TriggerSale(unittest.TestCase):
    def test_waiting_and_selling_now_are_charged_todays_movement(self):
        """Only the sale today was sized, so in a wild stock waiting looked
        better than it is."""
        b = bars(vol=lambda i: 0.02)
        now, fri = datetime(2026, 6, 29, 8, 0), date(2026, 7, 2)

        def at(size):
            fn = lambda k, sessions=None: [
                {"date": b[i]["date"] if isinstance(b[i]["date"], date) else date.fromisoformat(b[i]["date"]),
                 "size": size, **{x: w[x] for x in ("low", "high", "term")}}
                for i, w in zip(range(len(b) - k), ws.forward_windows(b, k))]
            return ts.decide(b[-1]["close"], b, now, fri, 0.32, windows_fn=fn)["wait"]["ev_at_tap"]
        plain = ts.decide(b[-1]["close"], b, now, fri, 0.32)["wait"]["ev_at_tap"]
        self.assertAlmostEqual(at(1.0), plain, places=9)
        self.assertLess(at(2.0), plain - 0.1)

    def test_a_later_sale_is_not_charged_a_report_it_comes_after(self):
        """Reports before Tuesday's bell: ahead for a sale on Monday, behind
        for the Thursday fallback. One on Thursday night is ahead for both."""
        now, fri = datetime(2026, 6, 22, 10, 0), date(2026, 6, 26)
        b = bars(reports=REPORTS, end=date(2026, 6, 19))
        width = lambda soon, k: max(w["high"] for w in mf.sized_windows(b, REPORTS + soon, now, fri)(k))
        for when, monday, thursday in ((datetime(2026, 6, 23, 7), True, False), (datetime(2026, 6, 25, 16, 5), True, True)):
            for k, ahead in ((5, monday), (2, thursday)):
                (self.assertGreater if ahead else self.assertEqual)(width([when], k), width([], k), (when, k))

    def test_a_trigger_week_with_a_report_in_it_is_left_out(self):
        b = bars(reports=REPORTS)
        fn = mf.sized_windows(b, REPORTS, datetime(2026, 6, 29, 8, 0), date(2026, 7, 2))
        sizes = {w["date"] for w in fn(3, 3)}
        weeks = ts.weekly_high_moves(b)
        self.assertGreater(len(sizes & {d["after"] for w in weeks for d in w["days"]}), 100)
        self.assertNotIn(mf.reaction_date(REPORTS[-1]) - timedelta(days=1), sizes)


class Weights(unittest.TestCase):
    def test_a_wild_day_never_lowers_the_forecast(self):
        for w in mf.model()["weights"]:
            self.assertGreaterEqual(min(w[1:1 + mf.MEMORIES]), 0.0)
            self.assertLess(sum(w[1 + mf.MEMORIES:]), 0.0)          # a fall raises it


class BestSetupClock(unittest.TestCase):
    def test_this_mornings_report_is_behind_once_the_bell_has_rung(self):
        """It was asked at midnight, so the report stayed ahead all day."""
        reports = REPORTS + [datetime(2026, 6, 29, 7, 0)]
        b = bars(reports=REPORTS)
        dates = [x["date"] for x in b]
        ask = lambda h: setup_scan._sized("X", b, dates, datetime(2026, 6, 29, h), date(2026, 7, 2), 4, None, 0.2)
        with mock.patch.object(setup_scan, "_edge", mock.Mock(reports_for=lambda s: reports)):
            (before, wide), (after, usual) = ask(8), ask(12)
        self.assertEqual(usual, 0.2)
        self.assertGreater(wide, 0.3)
        self.assertGreater(max(before.values()), max(after.values()))


class BestSetupSide(unittest.TestCase):
    def test_the_lean_breaks_ties_and_no_more(self):
        pick = setup_scan.SE.pick_side
        self.assertEqual(pick({"call": 40.0, "put": 60.0}, "call"), "put")
        self.assertEqual(pick({"call": 58.0, "put": 60.0}, "call"), "call")
        self.assertEqual(pick({"put": 10.0}, "call"), "put")
        self.assertEqual(pick({"call": 1.0, "put": 2.0}, None), "put")
        self.assertIsNone(pick({}, "call"))


class Study(unittest.TestCase):
    """What was measured on years and stocks the fit never saw."""

    def setUp(self):
        self.study = json.loads(mf.MODEL_PATH.read_text())["study"]

    def test_closer_than_the_old_forecast_everywhere(self):
        for k, cuts in self.study["forecast"].items():
            for name, c in cuts.items():
                self.assertLess(c["new_miss"], c["old_miss"], (k, name))
                self.assertAlmostEqual(c["new_bias"], 1.0, delta=0.06)

    def test_the_odds_came_true(self):
        for r in self.study["odds"]:
            slack = 0.05 if r["claim"] < 0.25 else 0.065
            for v in r["new"]:
                self.assertAlmostEqual(v, r["claim"], delta=slack, msg=r)


if __name__ == "__main__":
    unittest.main()
