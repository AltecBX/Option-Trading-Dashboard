"""test_state_files.py (v5.51) — the saved files: journal, picks, IV history,
sent alerts. Two writers at once must not lose either change, a failed save
must say so, and a file that cannot be read is never written over. IV history
gets the most attention: a lost day of it cannot be fetched again.

Run:  python3 test_state_files.py
"""

import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

os.environ.setdefault("JERRY_NO_NET", "1")
os.environ.setdefault("JERRY_DATA_DIR", tempfile.mkdtemp(prefix="jerry_state_"))
os.environ.pop("API_KEY", None)
os.environ.pop("ORIGIN_SECRET", None)

import market_calendar  # noqa: E402
import options_dashboard as od  # noqa: E402
import storage  # noqa: E402

PATHS = {"_TRADE_JOURNAL_PATH": "trade_journal.json", "_PICK_JOURNAL_PATH": "pick_journal.json",
         "_FADE_STAGES_PATH": "fade_stages.json", "_DISMISSED_ALERTS_PATH": "dismissed_alerts.json",
         "_SENT_ALERTS_PATH": "sent_alerts.json", "_PREFS_PATH": "ui_prefs.json",
         "_WATCHLIST_PATH": "watchlist.json", "_WATCHLIST_BAK": "watchlist.json.bak",
         "_IV_HISTORY_DIR": "iv_history"}


def together(n, fn):
    """Run fn(i) on n threads that all start at the same moment."""
    gate = threading.Barrier(n)

    def go(i):
        gate.wait()
        fn(i)
    ts = [threading.Thread(target=go, args=(i,)) for i in range(n)]
    [t.start() for t in ts]
    [t.join(30) for t in ts]


class Files(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="jerry_state_case_")
        self.dir = Path(self.tmp.name)
        self.patches = [mock.patch.object(storage, k, self.dir / v) for k, v in PATHS.items()]
        [p.start() for p in self.patches]
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(lambda: [p.stop() for p in self.patches])

    def aside(self, name):
        return sorted(p for p in self.dir.rglob(f"{name}.unreadable-*"))


NOW = datetime(2026, 12, 23, 15, 0, tzinfo=ZoneInfo("America/New_York"))      # a Wednesday, market open


def year_of_iv(n=251):
    """The n market days before NOW: a reading on any other day is ignored."""
    days, d = [], NOW.date()
    while len(days) < n:
        d -= timedelta(days=1)
        if market_calendar.is_session(d):
            days.append(d.isoformat())
    return [{"date": d, "iv": 0.2 + i / 1000} for i, d in enumerate(reversed(days))]


class IvHistory(Files):
    def setUp(self):
        super().setUp()
        clock = mock.patch.object(storage, "_et_now", return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def seed(self, sym="NVDA", rows=None):
        p = storage._iv_history_path(sym)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(rows if rows is not None else year_of_iv()))
        return p

    def test_scans_pricing_the_same_stock_at_once_keep_every_day(self):
        # Slow the write down, as a busy disk does: with one shared .tmp name
        # and no lock, one scan truncates the file another is about to rename.
        real = Path.write_text

        def slow(p, text, *a, **k):
            half = len(text) // 2
            with open(p, "w") as fh:
                fh.write(text[:half]); fh.flush(); time.sleep(0.002); fh.write(text[half:])
            return len(text)
        for _ in range(12):
            self.seed()
            with mock.patch.object(Path, "write_text", slow):
                together(6, lambda i: storage._iv_history_append("NVDA", 0.30 + i / 100))
            self.assertEqual(len(storage._iv_history_load("NVDA")), 252)
        self.assertEqual(real, Path.write_text)
        self.assertEqual([p.name for p in self.dir.rglob("*.tmp")], [], "no temp files left behind")

    def test_a_damaged_history_is_kept_beside_the_new_one(self):
        whole = json.dumps(year_of_iv())
        p = self.seed()
        p.write_text(whole[:-40])                       # cut off mid-write
        storage._iv_history_append("NVDA", 0.4)
        kept = self.aside("NVDA.json")
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(), whole[:-40])
        self.assertEqual(len(storage._iv_history_load("NVDA")), 1)

    def test_a_history_the_disk_will_not_give_is_left_alone(self):
        # "Too many open files" on the read, gone again by the write: the old
        # code read that as an empty history and saved one day over the year.
        p = self.seed()
        before = p.read_text()
        reals = {n: getattr(Path, n) for n in ("read_text", "read_bytes")}
        failed = []

        def flaky(name):
            def read(path, *a, **k):
                if path == p and not failed:
                    failed.append(name)
                    raise OSError(24, "Too many open files")
                return reals[name](path, *a, **k)
            return read
        with mock.patch.object(Path, "read_text", flaky("read_text")), \
             mock.patch.object(Path, "read_bytes", flaky("read_bytes")):
            storage._iv_history_append("NVDA", 0.4)
        self.assertTrue(failed)
        self.assertEqual(p.read_text(), before)

    def test_a_damaged_file_that_cannot_be_moved_is_not_written_over(self):
        p = self.seed()
        p.write_text("[{")
        with mock.patch.object(Path, "rename", side_effect=OSError("read-only")), \
             mock.patch("os.link", side_effect=OSError("read-only")):
            storage._iv_history_append("NVDA", 0.4)
        self.assertEqual(p.read_text(), "[{")

    def test_an_ordinary_day_replaces_only_itself_and_the_year_is_capped(self):
        self.seed(rows=year_of_iv(300))
        storage._iv_history_append("NVDA", 0.31)
        storage._iv_history_append("NVDA", 0.33)
        rows = storage._iv_history_load("NVDA")
        self.assertEqual(len(rows), 252)
        self.assertEqual((rows[-1]["date"], rows[-1]["iv"]), (NOW.date().isoformat(), 0.33))
        self.assertEqual(self.aside("NVDA.json"), [])


class Savers(Files):
    ALL = [("_save_trade_journal", [{"a": 1}]), ("_save_pick_journal", [{"a": 1}]),
           ("_save_fade_stages", [{"a": 1}]), ("_save_dismissed_alerts", {"a": "2026-12-26"}),
           ("_save_sent_alerts", {"a": "2026-12-26"}), ("_save_prefs", {"a": 1})]

    def test_every_saver_says_whether_it_saved(self):
        for name, data in self.ALL:
            with self.subTest(name):
                self.assertIs(getattr(storage, name)(data), True)
                with mock.patch.object(Path, "replace", side_effect=OSError(28, "No space left on device")), \
                     mock.patch("os.replace", side_effect=OSError(28, "No space left on device")):
                    self.assertIs(getattr(storage, name)(data), False)
        self.assertEqual([p.name for p in self.dir.rglob("*.tmp")], [])

    def test_no_saver_writes_over_a_file_it_cannot_read(self):
        for name, data in self.ALL:
            with self.subTest(name):
                fname = {"_save_trade_journal": "trade_journal.json", "_save_pick_journal": "pick_journal.json",
                         "_save_fade_stages": "fade_stages.json", "_save_dismissed_alerts": "dismissed_alerts.json",
                         "_save_sent_alerts": "sent_alerts.json", "_save_prefs": "ui_prefs.json"}[name]
                (self.dir / fname).write_bytes(b'[{"ticker": "NVDA"}] trailing \xff')
                self.assertTrue(getattr(storage, name)(data))
                kept = self.aside(fname)
                self.assertEqual([p.read_bytes() for p in kept], [b'[{"ticker": "NVDA"}] trailing \xff'])

    def test_a_damaged_watchlist_is_kept_when_the_backup_takes_over(self):
        wl = {"version": 1, "symbols": [{"symbol": "NVDA"}], "tag_order": []}
        self.assertTrue(storage._save_watchlist(wl))
        (self.dir / "watchlist.json").write_text('{"symbols": [')
        self.assertEqual(storage._load_watchlist()["symbols"], wl["symbols"])
        self.assertEqual([p.read_text() for p in self.aside("watchlist.json")], ['{"symbols": ['])

    def test_a_watchlist_the_disk_will_not_give_is_not_replaced_by_the_seed(self):
        wl = {"version": 1, "symbols": [{"symbol": "MINE"}], "tag_order": []}
        self.assertTrue(storage._save_watchlist(wl))
        mine = {self.dir / "watchlist.json", self.dir / "watchlist.json.bak"}
        todo = set(mine)
        reals = {n: getattr(Path, n) for n in ("read_text", "read_bytes")}

        def flaky(name):
            def read(path, *a, **k):
                if path in todo:
                    todo.discard(path)
                    raise OSError(24, "Too many open files")
                return reals[name](path, *a, **k)
            return read
        with mock.patch.object(Path, "read_text", flaky("read_text")), \
             mock.patch.object(Path, "read_bytes", flaky("read_bytes")):
            self.assertTrue(storage._load_watchlist()["_seeded"])
        for p in mine:
            self.assertEqual(json.loads(p.read_text()), wl)


TRADE = {"ticker": "NVDA", "type": "put", "entry_premium": 4.8, "closed_premium": 1.1, "qty": -1,
         "opened_at": "2026-12-01", "closed_at": "2026-12-18", "plan_id": "p1"}


class Endpoints(Files):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), od.DashboardHandler)
        cls.srv.daemon_threads = True
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.quiet = mock.patch.object(od.DashboardHandler, "log_message", lambda *a: None)
        cls.quiet.start()

    @classmethod
    def tearDownClass(cls):
        cls.quiet.stop()
        cls.srv.shutdown()
        cls.srv.server_close()

    def call(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=20)
        try:
            c.request(method, path, None if body is None else json.dumps(body))
            r = c.getresponse()
            return r.status, json.loads(r.read())
        finally:
            c.close()

    def full_disk(self):
        return mock.patch("os.replace", side_effect=OSError(28, "No space left on device"))

    def test_trades_logged_at_the_same_moment_are_all_kept(self):
        for r in range(6):
            together(5, lambda i, r=r: self.call("POST", "/api/trade_journal", {**TRADE, "ticker": f"T{r}{i}"}))
        self.assertEqual(self.call("GET", "/api/trade_journal")[1]["count"], 30)

    def test_a_second_trade_on_the_same_dates_does_not_replace_the_first(self):
        # The plan form sends no strike or expiry, so premium, size and plan
        # are all that tell two puts on one stock apart.
        self.call("POST", "/api/trade_journal", TRADE)
        for other in ({"entry_premium": 9.6}, {"qty": -3}, {"closed_premium": 0.4}, {"plan_id": "p2"}):
            s, d = self.call("POST", "/api/trade_journal", {**TRADE, **other})
            self.assertEqual((s, d["replaced"]), (200, False), other)
        self.assertEqual(self.call("GET", "/api/trade_journal")[1]["count"], 5)

    def test_a_double_click_still_logs_one_trade(self):
        self.call("POST", "/api/trade_journal", TRADE)
        s, d = self.call("POST", "/api/trade_journal", TRADE)
        self.assertEqual((s, d["count"], d["replaced"]), (200, 1, True))

    # What My positions sends when a position is closed.
    CLOSED = {"ticker": "NVDA", "type": "call", "strike": 200, "expiration": "2027-01-15", "qty": -2,
              "entry_premium": 4.8, "closed_premium": 1.1, "opened_at": "2026-12-01",
              "closed_at": "2026-12-26T15:30:01.120Z"}

    def test_a_double_click_a_moment_later_is_the_same_trade(self):
        # The page stamps each click, so the two posts differ by milliseconds.
        self.call("POST", "/api/trade_journal", self.CLOSED)
        s, d = self.call("POST", "/api/trade_journal", {**self.CLOSED, "closed_at": "2026-12-26T15:30:01.480Z"})
        self.assertEqual((s, d["count"], d["replaced"]), (200, 1, True))

    def test_two_real_closed_positions_are_both_kept(self):
        self.call("POST", "/api/trade_journal", self.CLOSED)
        others = [{"strike": 205}, {"expiration": "2027-01-08"}, {"qty": -1}, {"entry_premium": 4.9},
                  {"closed_premium": 1.2}, {"type": "put"}, {"opened_at": "2026-12-02"},
                  {"closed_at": "2026-12-26T15:42:00.000Z"}, {"closed_at": "2026-12-24"},
                  {"position_id": "lot-1"}, {"position_id": "lot-2"}]
        for o in others:
            s, d = self.call("POST", "/api/trade_journal", {**self.CLOSED, **o})
            self.assertEqual((s, d["replaced"]), (200, False), o)
        self.assertEqual(self.call("GET", "/api/trade_journal")[1]["count"], 1 + len(others))

    def test_a_save_that_failed_is_not_answered_ok(self):
        posts = [("/api/trade_journal", TRADE), ("/api/pick_journal", {"symbol": "NVDA"}),
                 ("/api/pick_journal/delete", {"id": "x"}), ("/api/fade/save", {"ticker": "NVDA"}),
                 ("/api/watchlist_alerts/dismiss", {"id": "NVDA|x"})]
        for path, body in posts:
            with self.subTest(path), self.full_disk():
                s, d = self.call("POST", path, body)
                self.assertEqual(s, 500)
                self.assertFalse(d.get("ok"))
                self.assertIn("not saved", d["error"])

    def test_the_journal_survives_a_read_that_failed(self):
        self.call("POST", "/api/trade_journal", TRADE)
        p = self.dir / "trade_journal.json"
        before = p.read_bytes()
        reals = {n: getattr(Path, n) for n in ("read_text", "read_bytes")}
        failed = []

        def flaky(name):
            def read(path, *a, **k):
                if path == p and not failed:
                    failed.append(name)
                    raise OSError(24, "Too many open files")
                return reals[name](path, *a, **k)
            return read
        with mock.patch.object(Path, "read_text", flaky("read_text")), \
             mock.patch.object(Path, "read_bytes", flaky("read_bytes")):
            s, d = self.call("POST", "/api/trade_journal", {**TRADE, "ticker": "AMD"})
        self.assertEqual(s, 500)
        self.assertEqual(p.read_bytes(), before)

    def test_picks_saved_and_deleted_at_once(self):
        ids = [self.call("POST", "/api/pick_journal", {"symbol": f"A{i}"})[1]["id"] for i in range(5)]
        together(10, lambda i: self.call("POST", "/api/pick_journal/delete", {"id": ids[i]}) if i < 5
                 else self.call("POST", "/api/pick_journal", {"symbol": f"B{i}"}))
        self.assertEqual(sorted(e["symbol"] for e in storage._load_pick_journal()), [f"B{i}" for i in range(5, 10)])

    def test_tabs_and_presets_saved_at_once_both_stay(self):
        real = storage._load_prefs

        def slow(*a, **k):
            d = real(*a, **k)
            time.sleep(0.05)
            return d
        with mock.patch.object(storage, "_load_prefs", slow):
            together(2, lambda i: self.call("PUT", "/api/prefs", [{"tab_order": ["edge"]}, {"presets": ["NVDA"]}][i]))
        d = storage._load_prefs()
        self.assertEqual((d["tab_order"], d["presets"]), (["edge"], ["NVDA"]))

    ROLL = {"ticker": "NVDA", "position_id": "p", "strike": 200, "expiration": "2026-12-31", "dte": 3,
            "delta": 0.6, "type": "call"}

    def test_two_open_pages_send_one_roll_alert(self):
        sent, got = [], []

        def push(**k):
            sent.append(k["title"])
            time.sleep(0.1)
            return {"ok": True, "configured": True}
        with mock.patch.object(od, "_push_notify", push):
            together(3, lambda i: got.append(self.call("POST", "/api/push/roll_flag", self.ROLL)[1]))
        self.assertEqual(len(sent), 1)
        self.assertEqual(sorted(bool(d["skip"]) for d in got), [False, True, True])

    def test_a_roll_alert_that_failed_is_tried_by_the_next_page(self):
        answers = [{"ok": False, "configured": True, "error": "down"}, {"ok": True, "configured": True}]
        with mock.patch.object(od, "_push_notify", lambda **k: answers.pop(0)):
            first = self.call("POST", "/api/push/roll_flag", self.ROLL)
            second = self.call("POST", "/api/push/roll_flag", self.ROLL)
        self.assertEqual((first[0], second[0], second[1]["skip"]), (500, 200, False))


if __name__ == "__main__":
    unittest.main()
