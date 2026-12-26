"""test_patterns.py (v5.51) — the pattern watches, the shape test and the
minute-bar archive.

The watch pusher read the server's UTC clock and only started once somebody
opened the tab; the shape test handed one stock's volatility to the next; a
refused minute-bar call was filed as "nothing happened that day" for good.
Run:  python3 -m unittest test_patterns
"""
import json
import math
import os
import random
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

os.environ.setdefault("JERRY_NO_NET", "1")

import market_calendar as mc
import patterns as pt

ET = ZoneInfo("America/New_York")


class Module(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        keep = {k: getattr(pt, k) for k in ("_schwab_getter", "_universe_fn", "_data_dir", "_notify_fn",
                                            "_board_getter", "_minute_day_fn")}
        self.addCleanup(lambda: [setattr(pt, k, v) for k, v in keep.items()])


class TheWatchPusher(Module):
    WATCH = {"id": "NVDA::x", "symbol": "NVDA", "triggered": True, "checked": "2026-12-21", "sentence": "s"}

    def setUp(self):
        super().setUp()
        self.sent = []
        self.answer = None
        pt.configure(lambda: None, lambda: {}, self.tmp.name, notify_fn=self.push)
        pt.add_watch("NVDA", {"id": "x", "family": "gap", "params": {}})

    def push(self, title, _msg):
        self.sent.append(title)
        return self.answer

    def ping(self, *at, watch=None, restarted=True):
        self.sent.clear()
        if restarted:
            pt._PUSHED.clear()
        with mock.patch.object(pt, "check_watches", lambda: {"watches": [dict(watch or self.WATCH)]}):
            pt._ping_once(datetime(*at, tzinfo=ET))
        return len(self.sent)

    def test_it_keeps_the_exchange_s_hours(self):
        for at, want in (((2026, 12, 22, 4, 5), 0), ((2026, 12, 22, 9, 15), 0), ((2026, 12, 22, 9, 45), 1),
                         ((2026, 12, 22, 15, 45), 1), ((2026, 12, 22, 16, 5), 0),
                         ((2026, 12, 24, 12, 30), 1), ((2026, 12, 24, 14, 0), 0),   # half day
                         ((2026, 12, 25, 11, 0), 0), ((2026, 12, 26, 11, 0), 0)):    # holiday, Saturday
            (Path(self.tmp.name) / "pattern_pushed.json").unlink(missing_ok=True)
            self.assertEqual(want, self.ping(*at), at)

    def test_a_restart_does_not_push_it_again(self):
        self.assertEqual(1, self.ping(2026, 12, 22, 9, 45))
        self.assertEqual(0, self.ping(2026, 12, 22, 10, 15))
        self.assertEqual({"NVDA::x": "2026-12-21"},
                         json.loads((Path(self.tmp.name) / "pattern_pushed.json").read_text()))
        self.assertEqual(1, self.ping(2026, 12, 23, 9, 45, watch={**self.WATCH, "checked": "2026-12-22"}))

    def test_a_push_that_failed_is_tried_again(self):
        self.answer = {"ok": False}
        self.assertEqual(1, self.ping(2026, 12, 22, 9, 45))
        self.answer = {"ok": True}
        self.assertEqual(1, self.ping(2026, 12, 22, 10, 15))
        self.assertEqual(0, self.ping(2026, 12, 22, 10, 45))

    def test_a_full_disk_does_not_push_it_every_half_hour(self):
        with mock.patch.object(Path, "write_text", side_effect=OSError("disk full")):
            self.assertEqual(1, self.ping(2026, 12, 22, 9, 45))
            self.assertEqual(0, self.ping(2026, 12, 22, 10, 15, restarted=False))

    def test_the_server_starts_it(self):
        src = (Path(__file__).parent / "options_dashboard.py").read_text()
        boot = src[src.index("def serve("):src.index("httpd.serve_forever()")]
        self.assertIn("_patterns.ensure_pinger()", boot)


def walk(seed, sigma, n=700):
    r, c, out = random.Random(seed), 100.0, []
    for _ in range(n):
        o = c
        c *= math.exp(r.gauss(0, sigma))
        out.append({"date": "2026-01-01", "open": o, "high": max(o, c), "low": min(o, c), "close": c, "volume": 1e6})
    return out


class TheShapeTest(Module):
    def test_each_stock_is_measured_by_its_own_volatility(self):
        full = {"WILD": walk(1, .045), "CALM1": walk(2, .008), "CALM2": walk(3, .007), "CALM3": walk(4, .009),
                "MID": walk(5, .02)}

        class Broker:
            def get_price_history(s, sym, days=1000):
                return full[sym][-days:]                                      # a fresh list each call, as the client does
        pt.configure(lambda: Broker(), lambda: {}, None)
        params = {"medoid": [0.9, 0.9, 0.4, 0.9, 0.9], "theta": 2.1}
        want = {}
        for sym, bars in full.items():
            rets = [b["close"] / a["close"] - 1 for a, b in zip(bars, bars[1:])]
            m = sum(rets) / len(rets)
            vol = math.sqrt(sum((x - m) ** 2 for x in rets) / (len(rets) - 1))
            last = [x / vol for x in rets[-5:]]
            want[sym] = math.dist(last, params["medoid"]) <= 2.1
        together = {r["symbol"]: (r["n"], r["triggered"]) for r in pt.scan_pattern("shape", params, list(full))["rows"]}
        alone = {s: [(r["n"], r["triggered"]) for r in pt.scan_pattern("shape", params, [s])["rows"]][0]
                 for s in reversed(full)}
        self.assertEqual(alone, together)
        self.assertEqual(want, {s: t for s, (_n, t) in together.items()})
        self.assertGreater(min(n for n, _ in together.values()), 5)


class TheMinuteArchive(Module):
    """150 sessions up to Monday 2026-12-21, read on Tuesday the 22nd."""

    def setUp(self):
        super().setUp()
        self.days = []
        d = date(2026, 12, 22)
        while len(self.days) < 150:
            if mc.is_session(d):
                self.days.insert(0, d.isoformat())
            d -= timedelta(days=1)
        self.asked, self.refuse, self.short, self.usage = [], set(), {}, 0
        test = self

        class Broker:
            def rate_usage(s):
                return test.usage

            def get_price_history(s, sym, days=400):
                return [{"date": x + "T12:00:00-05:00", "open": 100, "high": 101, "low": 99, "close": 100,
                         "volume": 1e6} for x in test.days]
        pt.configure(lambda: Broker(), lambda: {}, self.tmp.name, minute_day_fn=self.minutes)
        self.now = datetime(2026, 12, 22, 11, 0, tzinfo=ET)
        self.slept = []
        p = mock.patch.object(pt.time, "sleep", self.sleep)
        p.start()
        self.addCleanup(p.stop)

    def sleep(self, s):
        self.slept.append(s)
        self.usage = 0

    def minutes(self, _sym, day):
        self.asked.append(day)
        if day in self.refuse:
            return None
        n = self.short.get(day, 390)
        return [{"ts": i, "open": 100 + .01 * i, "high": 100.1 + .01 * i, "low": 99.9 + .01 * i,
                 "close": 100 + .01 * i, "volume": 1000} for i in range(n)]

    def mine(self):
        self.asked.clear()
        with mock.patch.object(pt, "_now_et", lambda: self.now):
            return pt.mine_intraday("AAA")

    def archive(self):
        return json.loads((Path(self.tmp.name) / "pattern_intraday" / "AAA.json").read_text())

    def test_a_refused_call_is_asked_again(self):
        self.refuse = set(self.days[-40:-10:4])
        r = self.mine()
        self.assertEqual(130 - len(self.refuse), r["sessions"])
        self.assertFalse(self.refuse & set(self.archive()))
        self.assertTrue(any("8 sessions could not be read" in n for n in r["notes"]), r["notes"])
        missed, self.refuse = self.refuse, set()
        self.assertEqual(130, self.mine()["sessions"])
        self.assertEqual(missed, set(self.asked))

    def test_an_answered_empty_day_is_settled(self):
        self.short = {self.days[-30]: 0}
        self.mine()
        self.assertEqual(129, self.mine()["sessions"])
        self.assertEqual([], self.asked)

    def test_today_is_never_filed_while_it_trades(self):
        self.short = {self.days[-1]: 90}
        self.mine()
        self.assertNotIn(self.days[-1], self.archive())

    def test_what_was_filed_wrongly_before_is_asked_for_once_more(self):
        """The old archive cannot tell a refusal from an empty day, nor a
        session cut off at 11 AM from a whole one."""
        self.mine()
        path = Path(self.tmp.name) / "pattern_intraday" / "AAA.json"
        old = self.archive()
        old[self.days[-20]] = {"skip": True}
        old[self.days[-12]] = {**old[self.days[-12]], "n_minutes": 90, "close": 100.89}
        old[self.days[-12]].pop("done", None)
        path.write_text(json.dumps(old))
        self.assertEqual(130, self.mine()["sessions"])
        self.assertEqual({self.days[-20], self.days[-12]}, set(self.asked))
        self.assertEqual(103.89, round(self.archive()[self.days[-12]]["close"], 2))
        self.short = {self.days[-12]: 200}                                    # thinly traded, truly 200 minutes
        self.mine()
        self.assertEqual([], self.asked)

    def test_it_waits_for_room_under_the_broker_s_limit(self):
        self.usage = 105
        self.mine()
        self.assertTrue(self.slept)

    def test_it_gives_up_when_the_broker_is_down(self):
        self.refuse = set(self.days)
        self.assertIn("error", self.mine())
        self.assertLessEqual(len(self.asked), 5)


if __name__ == "__main__":
    unittest.main()
