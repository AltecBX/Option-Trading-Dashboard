"""test_holiday_sessions.py (v5.51) — a holiday is no trading day.

The evening recorders and the morning scan asked only whether it was a
weekday, so on Christmas or New Year's Day the frozen quotes of the day
before were filed as a new reading, and the "prime setups" push went out
with the market shut.
Run:  python3 -m unittest test_holiday_sessions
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

import edge_scan as es
import gap_scan as gs
import intraday_option_store as tape
import premium_edge as pe
import storage
import watchlist_table as wt

ET = ZoneInfo("America/New_York")
THU, HOLIDAY, SAT, MON = (2026, 12, 31), (2027, 1, 1), (2027, 1, 2), (2027, 1, 4)


def at(day, h=16, m=6):
    return datetime(*day, h, m, tzinfo=ET)


class Stop(Exception):
    pass


class PremiumEdge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(lambda: (es.configure(lambda: None, lambda: None), pe.configure(None)))
        self.addCleanup(es._STATE.update, {k: es._STATE.get(k) for k in ("eod_recorded_for", "rows", "as_of",
                                                                         "last_scan_ts", "scanning")})
        es.configure(schwab_getter=lambda: mock.Mock(rate_usage=lambda: 0), board_getter=lambda: {"rows": []},
                     market_open_fn=lambda now=None: False, data_dir=self.tmp.name)
        es._STATE.update(eod_recorded_for=None, last_scan_ts=9e12, scanning=False)

    def test_the_evening_reading_is_taken_on_sessions_only(self):
        for day, want in ((THU, True), (HOLIDAY, False), (SAT, False), (MON, True)):
            asked = []
            with mock.patch.object(es, "_now_et", lambda: at(day)), \
                    mock.patch.object(es, "_stage1_candidates", lambda cfg: ["AAA"]), \
                    mock.patch.object(es, "analyze_symbol", lambda s, intent=None, record=None: asked.append(record)):
                es._scan_worker()
            self.assertEqual([want], asked, day)

    def test_the_scheduler_does_not_start_one_either(self):
        for day, want in ((THU, 1), (HOLIDAY, 0), (SAT, 0)):
            es._STATE["eod_recorded_for"] = None
            started = []

            class Inline:
                def __init__(self, target=None, **_k): self.target = target
                def start(self): self.target()
            with mock.patch.object(es, "_now_et", lambda: at(day)), \
                    mock.patch.object(es, "trigger_scan", lambda *a, **k: started.append(1)), \
                    mock.patch.object(es.threading, "Thread", Inline), \
                    mock.patch.object(es.time, "sleep", side_effect=Stop):
                try:
                    es.start_scheduler()
                except Stop:
                    pass
            self.assertEqual(want, len(started), day)

    def test_readings_already_filed_under_a_holiday_do_not_count(self):
        for d in ("2026-12-24", "2026-12-25", "2026-12-26", "2026-12-28"):
            pe.record_observation("AAA", {"date": d, "vrp_ratio": 1.2, "vrp_points": 3.0, "erv30": .2})
        self.assertEqual(["2026-12-24", "2026-12-28"], [o["date"] for o in es._observations("AAA")])
        pe.record_observation("BBB", {"date": "2026-12-24", "vrp_ratio": 1.2})
        pe.record_observation("BBB", {"date": "2026-12-25", "vrp_ratio": 9.9})
        self.assertEqual((1.2, "measured 2d ago"), es._measured_richness("BBB", "2026-12-26"))


class IvHistory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(storage, "_IV_HISTORY_DIR", Path(self.tmp.name))
        p.start()
        self.addCleanup(p.stop)

    def put(self, iv, *when):
        with mock.patch.object(storage, "_et_now", lambda: datetime(*when, tzinfo=ET)):
            storage._iv_history_append("AAA", iv)

    def rows(self):
        return [(r["date"], r["iv"]) for r in storage._iv_history_load("AAA")]

    def test_one_reading_a_session_on_new_york_s_date(self):
        self.put(.30, 2026, 12, 24, 12, 0)
        self.put(.31, 2026, 12, 24, 21, 0)          # already the 25th on the server
        self.put(.99, 2026, 12, 25, 11, 0)
        self.put(.99, 2026, 12, 26, 11, 0)
        self.put(.32, 2026, 12, 28, 11, 0)
        self.assertEqual([("2026-12-24", .31), ("2026-12-28", .32)], self.rows())

    def test_holiday_rows_already_on_file_are_dropped_and_no_others(self):
        good = [{"date": "2026-12-23", "iv": .3}, {"date": "2026-12-24", "iv": .3}, {"date": "2026-12-28", "iv": .3}]
        storage._iv_history_path("AAA").write_text(json.dumps(
            good[:2] + [{"date": "2026-12-25", "iv": .3}, {"date": "2026-12-27", "iv": .3}] + good[2:]))
        self.assertEqual([r["date"] for r in good], [d for d, _ in self.rows()])


class TheMorningBoard(unittest.TestCase):
    def test_no_scan_and_no_push_on_a_holiday(self):
        keep = {k: wt._STATE.get(k) for k in ("auto_fired", "last_auto", "scanning")}
        self.addCleanup(wt._STATE.update, keep)
        self.addCleanup(setattr, wt, "_ALERT_PENDING", wt._ALERT_PENDING)
        for day, want in ((THU, 1), (HOLIDAY, 0), (SAT, 0)):
            wt._STATE.update(auto_fired=[], scanning=False)
            scans = []
            with mock.patch.object(wt, "_now_et", lambda: at(day, 9, 5)), mock.patch.object(wt, "_persist", lambda: None), \
                    mock.patch.object(wt, "trigger_scan", lambda syms: scans.append(syms) or {}):
                wt._maybe_auto_scan(lambda: ["AAA"])
            self.assertEqual(want, len(scans), day)


class GapScanner(unittest.TestCase):
    def test_nothing_runs_on_a_holiday(self):
        keep = dict(gs._SCHED)
        self.addCleanup(gs._SCHED.update, keep)
        for day, want in ((THU, 1), (HOLIDAY, 0)):
            gs._SCHED.update(last_tick_scan=0, recorded_for=None)
            scans, records = [], []

            class Inline:
                def __init__(self, target=None, **_k): self.target = target
                def start(self): self.target()
            with mock.patch.object(gs, "trigger_scan", lambda: scans.append(1) or {"started": True}), \
                    mock.patch.object(gs, "record_today", lambda: records.append(1)), \
                    mock.patch.object(gs.threading, "Thread", Inline):
                for h, m in ((9, 0), (16, 15)):
                    with mock.patch.object(gs, "_now_et", lambda: at(day, h, m)):
                        gs._tick()
            self.assertEqual((want, want), (len(scans), len(records)), day)

    def test_recording_by_hand_refuses_a_holiday(self):
        with mock.patch.dict(os.environ), mock.patch.object(gs, "_SCHWAB_FN", lambda: mock.Mock()), \
                mock.patch.object(gs, "_now_et", lambda: at(HOLIDAY)):
            os.environ.pop("JERRY_NO_NET", None)
            self.assertEqual({"recorded": 0, "reason": "market closed"}, gs.record_today())


class OptionTape(unittest.TestCase):
    def test_the_weekly_expiry_is_the_last_session_of_the_week(self):
        with mock.patch.object(tape, "_JUICE_FN", lambda: [{"symbol": "NVDA"}]), \
                mock.patch.object(tape, "_CANDIDATES_FN", None), mock.patch.dict(tape._INTEREST, clear=True):
            for day, want in ((THU, ["NVDA"]), ((2026, 12, 18), ["NVDA"]), ((2026, 12, 17), []),
                              ((2026, 12, 30), [])):
                self.assertEqual(want, list(tape._tracked(at(day, 11, 0))), day)

    def test_the_clean_up_waits_for_a_session(self):
        for day, want in ((THU, 1), (HOLIDAY, 0), (SAT, 0)):
            ran = []

            class Inline:
                def __init__(self, target=None, **_k): self.target = target
                def start(self): self.target()
            with mock.patch.object(tape, "_now_et", lambda: at(day, 16, 31)), \
                    mock.patch.object(tape, "compact_retention", lambda: ran.append(1)), \
                    mock.patch.object(tape, "_persist_sessions", lambda d: None), \
                    mock.patch.object(tape.threading, "Thread", Inline), \
                    mock.patch.object(tape.time, "sleep", side_effect=Stop):
                try:
                    tape.start_scheduler()
                except Stop:
                    pass
            self.assertEqual(want, len(ran), day)


if __name__ == "__main__":
    unittest.main()
