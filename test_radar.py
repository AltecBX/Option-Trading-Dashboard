"""test_radar.py (v5.51) — Reversal Radar: its signal log and its flow points.

Run:  python3 -m unittest test_radar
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

import intraday as it
import watchlist_table as wt

ET = ZoneInfo("America/New_York")
MON = date(2026, 12, 21)


class SignalsLeftOverFromEarlierDays(unittest.TestCase):
    """A signal nobody could look up used to be closed as "expired" with no
    result, and counted as a miss in the hit rate that tunes the radar."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        keep = {k: getattr(it, k) for k in ("_SCHWAB_GETTER", "_BOARD_GETTER", "_DATA_DIR", "_EM_GETTER",
                                            "_FLOW_FN", "_CHAIN_FN", "_MINUTE_DAY_FN", "_NOTIFY_FN")}
        self.addCleanup(lambda: [setattr(it, k, v) for k, v in keep.items()])
        self.bars = self.daily = None
        test = self

        class Broker:
            def get_price_history(s, sym, days=30):
                return test.daily
        it.configure(lambda: Broker(), lambda: {}, self.tmp.name, minute_day_fn=lambda sym, d: self.bars)
        ts = datetime(2026, 12, 21, 10, 0, tzinfo=ET)
        (Path(self.tmp.name) / "radar_signals.json").write_text(json.dumps([
            {"date": MON.isoformat(), "symbol": "AAA", "side": "long", "score": 82, "entry": 100.0, "stop": 99.0,
             "t1": 102.0, "ts_iso": ts.isoformat(), "ts_ms": int(ts.timestamp() * 1000)}]))

    def report(self, days_later=1):
        at = datetime(2026, 12, 21, 11, 0, tzinfo=ET) + timedelta(days=days_later)
        with mock.patch.object(it, "_now_et", lambda: at):
            return it.radar_report()["buckets"][0]

    def day(self, *closes):
        t0 = int(datetime(2026, 12, 21, 10, 0, tzinfo=ET).timestamp() * 1000)
        return [{"ts": t0 + (i + 1) * 60000, "open": c, "high": c, "low": c, "close": c, "volume": 1}
                for i, c in enumerate(closes)]

    def test_no_answer_leaves_it_open_until_there_is_one(self):
        r = self.report()
        self.assertEqual((1, 0, None), (r["open"], r["expired"], r["hit_rate"]))
        self.bars = self.day(100.5, 102.1)
        r = self.report()
        self.assertEqual((0, 1, 100.0, 2.0), (r["open"], r["t1"], r["hit_rate"], r["avg_r"]))

    def test_a_refused_minute_call_does_not_settle_for_the_close(self):
        self.daily = [{"date": "2026-12-21T12:00:00-05:00", "close": 100.4}]
        self.assertEqual(1, self.report()["open"])
        self.bars = self.day(100.5, 102.1, 100.4)                   # it did reach T1 that day
        self.assertEqual(1, self.report()["t1"])

    def test_a_day_the_broker_has_no_minutes_for_is_marked_at_its_close(self):
        self.bars, self.daily = [], [{"date": "2026-12-21T12:00:00-05:00", "close": 100.4}]
        r = self.report()
        self.assertEqual((1, 0.4), (r["expired"], r["avg_r"]))

    def test_after_a_week_without_minutes_the_close_will_do(self):
        self.daily = [{"date": "2026-12-21T12:00:00-05:00", "close": 100.4}]
        self.assertEqual(1, self.report(days_later=8)["expired"])

    def test_after_a_month_nothing_more_will_come(self):
        self.assertEqual(1, self.report(days_later=8)["open"])
        r = self.report(days_later=31)
        self.assertEqual((1, 0, 0, None), (r["signals"], r["open"], r["expired"], r["hit_rate"]))

    def test_one_closed_blind_before_is_looked_up_again(self):
        p = Path(self.tmp.name) / "radar_signals.json"
        old = json.loads(p.read_text())
        old[0]["resolved"] = {"outcome": "expired", "r": None, "ts_ms": None}
        p.write_text(json.dumps(old))
        self.bars = self.day(100.5, 102.1)
        self.assertEqual(1, self.report()["t1"])


class FlowPoints(unittest.TestCase):
    """The board writes "bull"/"bear"; the radar looked for the long words,
    so the options-flow points were never given."""

    def score(self, side, flow):
        q = {"last": 100.0, "rng_pct": 1.0, "chg_pct": -1.0, "rvol_t": 1.0}
        ev = {"climax": True, "climax_z": 4, "decel": True, "extreme": 99.0}
        r = it.score_candidate(side, q, {"stretch": -2.5 if side == "long" else 2.5}, ev, [], {}, flow,
                               now=datetime(2026, 12, 22, 12, 0, tzinfo=ET))
        return r["score"], [x for x in r["reasons"] if "flow" in x]

    def board(self, bullish, bearish):
        return wt._flow_metrics({"data_available": True, "overall": 70, "bullish": bullish, "bearish": bearish}, "up")

    def test_the_board_s_own_words_count(self):
        bull, bear = self.board(80, 10), self.board(10, 80)
        base, none = self.score("long", {})
        self.assertEqual([], none)
        self.assertEqual((base + 3, ["options flow bullish"]), self.score("long", bull))
        self.assertEqual((base, []), self.score("long", bear))
        base = self.score("short", {})[0]
        self.assertEqual((base + 3, ["options flow bearish"]), self.score("short", bear))
        self.assertEqual((base, []), self.score("short", bull))


if __name__ == "__main__":
    unittest.main()
