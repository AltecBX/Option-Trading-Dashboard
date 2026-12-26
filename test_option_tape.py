"""test_option_tape.py (v5.51) — the 0DTE option tape on disk.

A tape cannot be recorded twice. A restart after the close wrote an empty
session over the day's; one at midday lost the morning; and the clean-up of
old days renamed its own output every evening until nothing could be read.
Run:  python3 -m unittest test_option_tape
"""
import json
import os
import tempfile
import unittest
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

os.environ.setdefault("JERRY_NO_NET", "1")

import intraday_option_store as tape

ET = ZoneInfo("America/New_York")
DAY = "2026-12-18"
KEY = f"NVDA|{DAY}|call|200"


class Stop(Exception):
    pass


class Tape(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        keep = {k: getattr(tape, k) for k in ("_DATA_DIR", "_CHAIN_FN", "_SCHWAB_GETTER", "_CANDIDATES_FN",
                                              "_JUICE_FN", "_CFG_FN", "_ET")}
        self.addCleanup(lambda: [setattr(tape, k, v) for k, v in keep.items()])
        self.bid = 1.0
        self.candidates = [{"key": KEY, "expiry": DAY, "symbol": "NVDA"}]
        self.juice = None
        tape.configure(self.tmp.name, self.chain, candidates_fn=lambda: self.candidates,
                       cfg_fn=lambda: ({"tape": {"retention_full_sessions": 1}}, "h"), et_tz=ET)
        self.restart()
        self.addCleanup(self.restart)

    def chain(self, _sym, expiry):
        return {"underlying": {"last": 199.0},
                "chains": {expiry: {"calls": [{"strike": 200.0, "bid": self.bid, "ask": self.bid + .02,
                                               "delta": .4, "last": self.bid}]}}}

    def restart(self):
        tape._SESSION.clear()
        tape._LAST_FETCH.clear()
        tape._STATS.update(day=None, running=False, snapshots_today=0)

    def collect(self, *hhmm):
        """One turn of the collector at that time."""
        now = datetime(2026, 12, 18, *hhmm, tzinfo=ET)
        with mock.patch.object(tape, "_now_et", lambda: now), mock.patch.object(tape.time, "sleep", side_effect=Stop):
            tape._collector_loop()

    def evening(self, day=DAY):
        """What the scheduler does once after the close."""
        now = datetime.fromisoformat(day + "T16:31:00").replace(tzinfo=ET)
        ran = []
        with mock.patch.object(tape, "_now_et", lambda: now), \
                mock.patch.object(tape, "compact_retention", lambda: ran.append(1)), \
                mock.patch.object(tape.time, "sleep", side_effect=Stop), \
                mock.patch.object(tape.threading, "Thread", self.Inline):
            try:
                tape.start_scheduler()
            except Stop:
                pass
        return len(ran)

    class Inline:
        def __init__(self, target=None, **_k): self.target = target
        def start(self): self.target()

    def high(self):
        with mock.patch.object(tape, "_now_et", lambda: datetime(2026, 12, 21, 9, 0, tzinfo=ET)):
            return tape.session_benchmarks(KEY, DAY)

    def test_a_restart_after_the_close_keeps_the_day(self):
        self.bid = 3.0
        self.collect(10, 0)
        self.restart()
        self.evening()
        self.restart()
        self.assertEqual(3.0, self.high()["exec_high"])

    def test_a_restart_at_midday_keeps_the_morning(self):
        self.bid = 3.0
        self.collect(10, 0)
        self.restart()
        self.bid = 1.5
        self.collect(13, 0)
        self.restart()
        h = self.high()
        self.assertEqual((3.0, 2, "2026-12-18T10:00:00-05:00"), (h["exec_high"], h["n_snaps"], h["exec_high_ts"]))

    def write_old_day(self, high_at="10:30"):
        dd = tape._tape_dir(DAY)
        (dd / "NVDA.jsonl").write_text("".join(json.dumps(
            {"ts": f"{DAY}T{10 + i // 60:02d}:{i % 60:02d}:00-05:00", "key": KEY, "bid": 1 + i * .01}) + "\n"
            for i in range(200)))
        if high_at:
            (dd / "session.json").write_text(json.dumps(
                {KEY: {"exec_high": 2.0, "exec_high_ts": f"{DAY}T{high_at}:00-05:00"}}))
        for d in ("2026-12-21", "2026-12-22"):
            tape._tape_dir(d)
        return dd

    def test_the_clean_up_leaves_its_own_output_alone(self):
        dd = self.write_old_day()
        for _ in range(3):
            tape.compact_retention()
        self.assertEqual(21, len(tape.read_contract_day(KEY, DAY)))         # 10:20 to 10:40
        self.assertEqual({"session.json", "NVDA.events.jsonl"}, {p.name for p in dd.iterdir()})

    def test_what_it_had_renamed_is_found_again(self):
        dd = self.write_old_day()
        tape.compact_retention()
        (dd / "NVDA.events.jsonl").rename(dd / "NVDA.events.events.events.jsonl")
        tape.compact_retention()
        self.assertEqual(21, len(tape.read_contract_day(KEY, DAY)))

    def test_a_day_without_its_session_keeps_the_whole_tape(self):
        self.write_old_day(high_at=None)
        (tape._tape_dir(DAY) / "session.json").write_text("{}")
        tape.compact_retention()
        self.assertEqual(200, len(tape.read_contract_day(KEY, DAY)))


if __name__ == "__main__":
    unittest.main()
