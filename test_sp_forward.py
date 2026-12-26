"""test_sp_forward.py — the forward-test grader and its calibration tables.

Invariants a seller would want proven before trusting a calibration page:
  * a put that never traded below the strike grades worthless + untouched;
  * a touch without a finish is a touch, not a loss;
  * a spread's modeled loss is capped at the width;
  * a condor grades on whichever wing broke;
  * nothing is graded before expiry or when the bars stop short of it;
  * grading is idempotent (a second pass grades nothing);
  * Brier / log loss / ECE are exact on known inputs; Wilson is the
    textbook interval; the Brier decomposition adds up;
  * slices under min_n are ACCRUING, never MEASURED;
  * the learning check reports, and is ACCRUING below its floor.
"""
import json
import math
import os
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

import market_calendar
import sp_forward as fw


def _bars(start: date, closes, lows=None, highs=None):
    out = []
    d = start
    for i, c in enumerate(closes):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        lo = lows[i] if lows else c - 1
        hi = highs[i] if highs else c + 1
        out.append({"date": d.isoformat(), "open": c, "high": hi, "low": lo, "close": c, "volume": 1})
        d += timedelta(days=1)
    return out


def _rec(**kw):
    base = {"day": "2026-01-05", "key": "K", "symbol": "T", "mode": "balanced", "strategy": "cash_secured_put",
            "side": "put", "expiration": "2026-01-30", "dte": 25, "dte_bucket": "22-45", "delta": -0.15,
            "short_strike": 90.0, "long_strike": None, "spot": 100.0, "sigma_h": 0.30, "credit": 1.0,
            "net_credit": 0.9, "max_loss_per_share": 89.0, "p0_model": 0.9, "p0_conservative": 0.85,
            "p0_measured": 0.88, "p_touch": 0.2, "p_touch_measured": 0.18, "p_profit": 0.85}
    base.update(kw)
    return base


TODAY = date(2026, 3, 1)


class GradeRecord(unittest.TestCase):
    def test_put_never_reached_grades_worthless_untouched(self):
        bars = _bars(date(2026, 1, 6), [100] * 20)
        g = fw.grade_record(_rec(), bars, TODAY)
        self.assertEqual(g["expired_worthless"], 1)
        self.assertEqual(g["touched"], 0)
        self.assertAlmostEqual(g["pnl_per_share"], 0.9)
        self.assertEqual(g["profitable"], 1)
        self.assertEqual(g["basis"]["finish"], "MEASURED")
        self.assertIn("MODELED", g["basis"]["pnl"])
        self.assertIn("UNAVAILABLE", g["basis"]["early_profit_targets"])

    def test_touch_without_finish_is_a_touch_not_a_loss(self):
        lows = [99] * 20
        lows[7] = 88.0                       # one session dipped through 90
        bars = _bars(date(2026, 1, 6), [100] * 20, lows=lows)
        g = fw.grade_record(_rec(), bars, TODAY)
        self.assertEqual(g["touched"], 1)
        self.assertEqual(g["expired_worthless"], 1)
        self.assertGreater(g["max_excursion_sigma"], 0)

    def test_finish_through_strike_is_a_loss_bounded_by_width(self):
        closes = [100] * 18 + [70.0]      # 19 sessions: January 6 through January 30
        bars = _bars(date(2026, 1, 6), closes, lows=[c - 1 for c in closes])
        g = fw.grade_record(_rec(long_strike=85.0, width=5.0, max_loss_per_share=4.1), bars, TODAY)
        self.assertEqual(g["expired_worthless"], 0)
        # loss = (90-70) - (85-70) = 5 → pnl = 0.9 - 5
        self.assertAlmostEqual(g["pnl_per_share"], 0.9 - 5.0)
        self.assertEqual(g["profitable"], 0)
        self.assertAlmostEqual(g["loss_fraction_of_max"], round(5.0 / 4.1, 4))

    def test_call_side_uses_highs(self):
        highs = [101] * 20
        highs[3] = 115.0
        bars = _bars(date(2026, 1, 6), [100] * 20, highs=highs)
        g = fw.grade_record(_rec(side="call", short_strike=110.0, delta=0.15), bars, TODAY)
        self.assertEqual(g["touched"], 1)
        self.assertEqual(g["expired_worthless"], 1)

    def test_condor_grades_on_the_wing_that_broke(self):
        closes = [100] * 18 + [121.0]
        bars = _bars(date(2026, 1, 6), closes, highs=[c + 1 for c in closes])
        g = fw.grade_record(_rec(side="both", strategy="iron_condor", short_strike=90.0, long_strike=85.0,
                                 short_call=110.0, long_call=115.0, width=5.0, net_credit=1.5), bars, TODAY)
        self.assertEqual(g["expired_worthless"], 0)
        self.assertAlmostEqual(g["pnl_per_share"], 1.5 - 5.0)

    def test_not_graded_before_expiry(self):
        bars = _bars(date(2026, 1, 6), [100] * 20)
        self.assertIsNone(fw.grade_record(_rec(), bars, date(2026, 1, 20)))

    def test_not_graded_when_bars_stop_short(self):
        bars = _bars(date(2026, 1, 6), [100] * 5)      # ends Jan 12, expiry Jan 30
        self.assertIsNone(fw.grade_record(_rec(), bars, TODAY))

    def test_the_close_that_settles_it_must_be_there(self):
        """v5.51: bars ending a day or two before the expiration were graded on
        that earlier close, and the grade was final. A put that finished $3 in
        the money on Friday went down as a win on Thursday's price."""
        week = _bars(date(2026, 1, 26), [100, 99, 98, 97, 87])     # Monday to Friday January 30
        self.assertIsNone(fw.grade_record(_rec(), week[:4], TODAY), "Friday's bar has not arrived")
        g = fw.grade_record(_rec(), week, TODAY)
        self.assertEqual(("2026-01-30", 0), (g["bars_through"], g["expired_worthless"]))

    def test_a_holiday_friday_settles_on_thursday(self):
        rec = _rec(day="2025-04-14", expiration="2025-04-18")      # Good Friday
        week = _bars(date(2025, 4, 15), [100, 99, 87])             # Tuesday to Thursday
        self.assertIsNone(fw.grade_record(rec, week[:2], TODAY))
        self.assertEqual("2025-04-17", fw.grade_record(rec, week, TODAY)["bars_through"])

    def test_entry_bar_excluded_from_window(self):
        # a low on the entry day itself must not count as a touch
        bars = _bars(date(2026, 1, 5), [100] * 21, lows=[50.0] + [99] * 20)
        g = fw.grade_record(_rec(), bars, TODAY)
        self.assertEqual(g["touched"], 0)


class Stats(unittest.TestCase):
    def test_brier_and_log_loss_exact(self):
        pairs = [(0.9, 1), (0.1, 0)]
        self.assertAlmostEqual(fw.brier(pairs), 0.01)
        self.assertAlmostEqual(fw.log_loss(pairs), -math.log(0.9))
        self.assertIsNone(fw.brier([]))

    def test_wilson_matches_textbook(self):
        lo, hi = fw.wilson(8, 10)
        self.assertAlmostEqual(lo, 0.4902, places=3)
        self.assertAlmostEqual(hi, 0.9433, places=3)
        self.assertEqual(fw.wilson(0, 0), (0.0, 1.0))

    def test_reliability_and_ece(self):
        pairs = [(0.92, 1)] * 9 + [(0.92, 0)] + [(0.6, 1)] * 5 + [(0.6, 0)] * 5
        b = fw.reliability(pairs)
        self.assertEqual(len(b), 2)
        hi = [x for x in b if x["bucket"].startswith("90%")][0]
        self.assertEqual(hi["n"], 10)
        self.assertAlmostEqual(hi["observed"], 0.9)
        self.assertTrue(hi["inside_ci"])
        self.assertAlmostEqual(fw.ece(b), (10 * 0.02 + 10 * 0.1) / 20, places=6)

    def test_decomposition_adds_up(self):
        pairs = [(0.92, 1)] * 9 + [(0.92, 0)] + [(0.6, 1)] * 5 + [(0.6, 0)] * 5
        b = fw.reliability(pairs)
        d = fw.brier_decomposition(pairs, b)
        # Murphy: Brier = REL − RES + UNC holds exactly when buckets are pure
        self.assertAlmostEqual(d["reliability"] - d["resolution"] + d["uncertainty"], fw.brier(pairs), places=4)

    def test_platt_recovers_identity_on_calibrated_data(self):
        import random
        rng = random.Random(3)
        pairs = []
        for _ in range(2000):
            p = rng.choice([0.7, 0.8, 0.9, 0.95])
            pairs.append((p, 1 if rng.random() < p else 0))
        a, b = fw.platt_fit(pairs)
        self.assertAlmostEqual(a, 1.0, delta=0.25)
        self.assertAlmostEqual(b, 0.0, delta=0.25)

    def test_learning_check_accrues_below_floor(self):
        out = fw.learning_check([(0.9, 1)] * 20)
        self.assertEqual(out["status"], "ACCRUING")
        self.assertFalse(out["recommended"])

    def test_learning_check_recommends_only_when_oos_better(self):
        import random
        rng = random.Random(5)
        # over-confident claims: says 0.95, delivers 0.75 → adjustment should help OOS
        pairs = [(0.95, 1 if rng.random() < 0.75 else 0) for _ in range(400)]
        out = fw.learning_check(pairs)
        self.assertEqual(out["status"], "MEASURED")
        self.assertTrue(out["recommended"])
        self.assertLess(out["brier_adjusted_oos"], out["brier_raw_oos"])
        # calibrated claims → nothing to learn
        pairs2 = [(0.8, 1 if rng.random() < 0.8 else 0) for _ in range(400)]
        self.assertFalse(fw.learning_check(pairs2)["recommended"])


class Tables(unittest.TestCase):
    def _grades(self, n, side="put"):
        return [{"claims": {"p0_model": 0.9, "p_touch": 0.2}, "expired_worthless": 1 if i % 10 else 0,
                 "touched": 1 if i % 5 == 0 else 0, "side": side, "dte_bucket": "22-45", "delta": -0.15,
                 "mode": "balanced", "strategy": "cash_secured_put", "pnl_per_share": 0.5,
                 "profitable": 1, "max_excursion_sigma": 0.4} for i in range(n)]

    def test_status_labels_by_count(self):
        self.assertEqual(fw.build_calibration([])["status"], "UNAVAILABLE")
        self.assertEqual(fw.build_calibration(self._grades(10))["status"], "ACCRUING")
        c = fw.build_calibration(self._grades(40))
        self.assertEqual(c["status"], "MEASURED")
        self.assertEqual(c["fields"]["p0_model"]["overall"]["status"], "MEASURED")
        self.assertAlmostEqual(c["fields"]["p0_model"]["overall"]["observed_rate"], 0.9)
        # a slice with too few rows is ACCRUING even when the whole is MEASURED
        c2 = fw.build_calibration(self._grades(40) + self._grades(5, side="call"))
        self.assertEqual(c2["fields"]["p0_model"]["slices"]["side"]["call"]["status"], "ACCRUING")
        self.assertEqual(c2["fields"]["p0_model"]["slices"]["side"]["put"]["status"], "MEASURED")
        self.assertEqual(c2["labels"]["early_profit_targets"], "UNAVAILABLE")

    def test_a_condors_touch_ceiling_is_not_graded_as_a_prediction(self):
        """Its two sides' rates are added, and a week can touch both."""
        condors = [{**g, "side": "both", "strategy": "iron_condor", "claims": {"p0_model": 0.9, "p_touch": 0.8}}
                   for g in self._grades(40)]
        f = fw.build_calibration(self._grades(40) + condors)["fields"]
        self.assertEqual(80, f["p0_model"]["overall"]["n"])
        self.assertEqual(40, f["p_touch"]["overall"]["n"])
        self.assertNotIn("iron_condor", f["p_touch"]["slices"]["strategy"])

    def test_fields_without_claims_are_unavailable(self):
        c = fw.build_calibration(self._grades(40))
        self.assertEqual(c["fields"]["p_profit"]["overall"]["status"], "UNAVAILABLE")


class EndToEnd(unittest.TestCase):
    def test_grade_pending_is_idempotent_and_persists(self):
        tmp = tempfile.mkdtemp(prefix="spf_")
        import sell_scan as ss
        ss.configure(data_dir=tmp)
        Path(tmp, "sell", "predictions").mkdir(parents=True, exist_ok=True)
        rec = _rec(day="2026-01-05", expiration="2026-01-30")
        Path(tmp, "sell", "predictions", "2026-01-05.jsonl").write_text(json.dumps(rec) + "\n")
        bars = _bars(date(2026, 1, 6), [100] * 40)
        fw._STATE["graded_keys"] = None
        fw.configure(data_dir=tmp, bars_fn=lambda s: bars)
        # predictions() looks back 400 days from today; keep the record inside that window
        if (date.today() - date(2026, 1, 5)).days > 400:
            self.skipTest("fixture date outside the 400-day prediction window")
        out = fw.grade_pending()
        self.assertEqual(out["graded_now"], 1)
        self.assertEqual(fw.grade_pending()["graded_now"], 0)
        self.assertEqual(len(fw.load_grades()), 1)
        cal = fw.calibration(refresh=True)
        self.assertEqual(cal["n_graded"], 1)
        self.assertTrue(Path(tmp, "sell", "calibration.json").exists())
        ss._DATA_DIR = None


class TheStoreCountsEachTradeOnce(unittest.TestCase):
    """v5.51: the list of what was already recorded today lived in memory only,
    so every restart wrote today's sales again, and each copy was graded and
    counted in the calibration."""

    C = {"symbol": "XYZ", "strategy": "cash_secured_put", "side": "put", "short_strike": 95.0, "spot": 100.0,
         "dte": 3, "dte_bucket": "1-7", "legs": 1, "quote": {"bid": 0.5, "ask": 0.55, "iv": 0.4},
         "credit": 0.5, "net_credit": 0.493, "probability": {"p0_model": 0.9}}

    def setUp(self):
        import sell_scan as ss
        self.ss = ss
        self.dir = tempfile.TemporaryDirectory(prefix="spf_")
        self.addCleanup(self.dir.cleanup)
        # A Monday sale for that Friday, two or three weeks ago.
        self.mon = date.today() - timedelta(days=date.today().weekday() + 21)
        self.fri = market_calendar.weekly_expiry(self.mon + timedelta(days=4))
        self.sale = {**self.C, "expiration": self.fri.isoformat()}
        ss.configure(data_dir=self.dir.name, now_fn=lambda: self.mon)
        ss._STATE["recorded"].clear()
        fw._STATE.update(graded_keys=None, calibration=None)
        days = [self.mon + timedelta(days=i) for i in range(7)]
        self.bars = [{"date": d.isoformat(), "open": 100, "high": 101, "low": 99, "close": 100}
                     for d in days if market_calendar.is_session(d)]
        fw.configure(data_dir=self.dir.name, bars_fn=lambda s: self.bars)

        def reset():
            ss.configure(data_dir=None)
            fw.configure()
            ss._STATE["recorded"].clear()
            fw._STATE.update(graded_keys=None, calibration=None)
        self.addCleanup(reset)

    def files(self, sub):
        return sorted(Path(self.dir.name, "sell", sub).glob("*.jsonl"))

    def test_a_restart_does_not_record_it_again(self):
        for _ in range(3):
            self.ss._STATE["recorded"].clear()                    # what a restart leaves
            self.ss._record_predictions([self.sale], "balanced", "h")
        self.assertEqual(1, len(self.files("predictions")[0].read_text().splitlines()))

    def test_copies_already_on_disk_count_once(self):
        self.ss._record_predictions([self.sale], "balanced", "h")
        p = self.files("predictions")[0]
        p.write_text(p.read_text() * 4)
        self.assertEqual(1, len(self.ss.predictions(60)))
        self.assertEqual(1, fw.grade_pending()["graded_now"])
        g = self.files("grades")[0]
        g.write_text(g.read_text() * 4)                           # copies graded before the fix
        self.assertEqual(1, len(fw.load_grades()))
        self.assertEqual(1, fw.calibration(refresh=True)["n_graded"])
        self.assertEqual(4, len(g.read_text().splitlines()), "nothing on disk is thrown away")

    def test_a_grade_made_too_early_is_made_again(self):
        self.ss._record_predictions([self.sale], "balanced", "h")
        rec = self.ss.predictions(60)[0]
        early = {**fw.grade_record(rec, self.bars, date.today()),
                 "bars_through": self.bars[-2]["date"], "expired_worthless": 0}
        Path(self.dir.name, "sell", "grades", f"{date.today()}.jsonl").write_text(json.dumps(early) + "\n")
        self.assertEqual([], fw.load_grades(), "it was settled on the wrong day's close")
        self.assertEqual(1, fw.grade_pending()["graded_now"])
        self.assertEqual([1], [g["expired_worthless"] for g in fw.load_grades()])

    def test_a_calibration_counted_the_old_way_is_not_served(self):
        old = Path(self.dir.name, "sell", "calibration.json")
        old.write_text(json.dumps({"version": "sp-forward-1.0.0", "n_graded": 40}))
        self.assertEqual(0, fw.calibration()["n_graded"])


if __name__ == "__main__":
    unittest.main()
