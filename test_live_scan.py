"""The Live Scanner engine (v5.29), driven with fake quotes and a fake clock.

Every trigger is exercised by walking a symbol through the prices that
should fire it — and the prices just short of it — rather than by calling
the trigger function with hand-made state, so the sweep, the per-symbol
memory, the cooldowns and the conditions are all in the path.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import live_scan as LS

ET = ZoneInfo("America/New_York")
DAY = datetime(2026, 9, 24, tzinfo=ET)        # a Thursday, a full session


def at(h, m, s=0, day=DAY):
    return day.replace(hour=h, minute=m, second=s)


def row(sym, avg=5_000_000, cap=5e10, hi52=None, lo52=None):
    return {"symbol": sym, "avg_volume": avg, "market_cap": cap,
            "high_52w": hi52, "low_52w": lo52, "sector": "Technology"}


def quote(last, prev=100.0, opn=None, high=None, low=None, vol=1_000_000,
          ext=None, ext_vol=None):
    return {"regular_last": last, "last": last, "close_prev": prev,
            "open": opn if opn is not None else prev,
            "high": high if high is not None else last,
            "low": low if low is not None else last,
            "volume": vol, "extended_last": ext, "extended_volume": ext_vol,
            "name": "Fake"}


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.quotes = {}
        self.rows = [row("AAA"), row("BBB")]
        self.pushes = []
        self.clock = at(9, 30)
        LS.configure(quotes_fn=lambda syms: {s: self.quotes[s] for s in syms if s in self.quotes},
                     universe_fn=lambda: self.rows,
                     notify_fn=lambda t, m, p=0: self.pushes.append((t, m)),
                     now_fn=lambda: self.clock, data_dir=self.tmp.name)

    def tearDown(self):
        LS.stop_scheduler()
        self.tmp.cleanup()

    def only(self, *ids):
        """Keep just these setups switched on, so one trigger is tested at a time."""
        items = LS.setups()
        for s in items:
            s["enabled"] = s["id"] in ids
        LS.save_setups(items)

    def step(self, when, **quotes):
        self.clock = when
        self.quotes.update(quotes)
        return LS.sweep(when)

    def alerts(self, setup_id=None):
        a = LS.snapshot()["alerts"]
        return [x for x in a if setup_id is None or x["setup_id"] == setup_id]


class TheClock(unittest.TestCase):
    def test_the_phases_of_a_session_day(self):
        self.assertEqual("closed", LS.phase(at(3, 59)))
        self.assertEqual("pre", LS.phase(at(4, 0)))
        self.assertEqual("pre", LS.phase(at(9, 29)))
        self.assertEqual("open", LS.phase(at(9, 30)))
        self.assertEqual("open", LS.phase(at(15, 59)))
        self.assertEqual("post", LS.phase(at(16, 0)))
        self.assertEqual("closed", LS.phase(at(20, 0)))
        self.assertEqual("closed", LS.phase(at(11, 0, day=datetime(2026, 9, 26, tzinfo=ET))))  # Saturday

    def test_volume_is_u_shaped_not_linear(self):
        # A third of the way through the day by the clock is well under
        # half of it by volume, but the first half hour is heavy.
        self.assertEqual(0.0, LS.volume_fraction(at(9, 30)))
        self.assertAlmostEqual(0.13, LS.volume_fraction(at(10, 0)), places=2)
        self.assertEqual(1.0, LS.volume_fraction(at(16, 0)))
        steps = [LS.volume_fraction(at(9, 30) + timedelta(minutes=m)) for m in range(0, 391, 15)]
        self.assertEqual(steps, sorted(steps))


class NewHighOfDay(Harness):
    def test_fires_on_a_new_high_with_its_reason(self):
        self.only("new_hod")
        self.step(at(10, 0), AAA=quote(101, high=101, vol=2_000_000))
        self.assertEqual([], self.alerts(), "the first look only sets the baseline")
        self.step(at(10, 0, 30), AAA=quote(101.5, high=101.5, vol=2_100_000))
        a = self.alerts("new_hod")
        self.assertEqual(1, len(a))
        self.assertEqual("long", a[0]["side"])
        self.assertEqual("AAA", a[0]["symbol"])
        self.assertIn("New high of the day at $101.50", a[0]["why"])

    def test_the_cooldown_holds_the_next_one(self):
        self.only("new_hod")
        self.step(at(10, 0), AAA=quote(101, high=101, vol=2_000_000))
        self.step(at(10, 0, 30), AAA=quote(102, high=102, vol=2_100_000))
        self.step(at(10, 1), AAA=quote(103, high=103, vol=2_200_000))
        self.assertEqual(1, len(self.alerts("new_hod")))
        self.step(at(10, 16), AAA=quote(104, high=104, vol=2_400_000))    # 15 min later
        self.assertEqual(2, len(self.alerts("new_hod")))

    def test_the_first_minutes_are_ignored(self):
        self.only("new_hod")
        self.step(at(9, 31), AAA=quote(101, high=101, vol=300_000))
        self.step(at(9, 31, 30), AAA=quote(102, high=102, vol=400_000))
        self.assertEqual([], self.alerts())

    def test_conditions_stop_it_and_setup_check_says_which(self):
        self.only("new_hod")
        self.rows = [row("AAA", avg=200_000)]            # too thin
        self.step(at(10, 0), AAA=quote(101, high=101, vol=2_000_000))
        self.step(at(10, 0, 30), AAA=quote(102, high=102, vol=2_100_000))
        self.assertEqual([], self.alerts())
        chk = LS.check("AAA", at(10, 0, 30))
        hod = next(r for r in chk["setups"] if r["setup_id"] == "new_hod")
        self.assertTrue(hod["live"])
        self.assertTrue(any("average volume" in b for b in hod["blocked"]), hod)
        self.assertIn("Trigger is live, but", hod["verdict"])


class SetupCheckStatus(Harness):
    def test_an_ineligible_setup_is_never_reported_live(self):
        """Codex (#417): the check sorted on the raw trigger, so a switched-
        off setup, or a pre-market one during the session, whose trigger
        happened to be live ranked above the setups that explain things.
        Each row now carries one status, and eligibility decides it first."""
        items = LS.setups()
        for s in items:
            s["enabled"] = s["id"] != "new_hod"          # new_hod switched off
        LS.save_setups(items)
        self.step(at(10, 0), AAA=quote(101, high=101, vol=2_000_000))
        self.step(at(10, 0, 30), AAA=quote(102, high=102, vol=2_100_000))
        rows = {r["setup_id"]: r for r in LS.check("AAA", at(10, 0, 30))["setups"]}
        self.assertEqual("off", rows["new_hod"]["status"])
        self.assertEqual("session", rows["premarket_mover"]["status"])
        self.assertIn(rows["gap_down_extending"]["status"], ("idle", "blocked"))
        for r in rows.values():
            self.assertIn(r["status"], ("fired", "live", "live_blocked", "blocked", "idle", "session", "off"))


class Gaps(Harness):
    def test_gap_up_holding_fires_once_a_day(self):
        self.only("gap_up_holding")
        self.step(at(9, 50), AAA=quote(104, opn=103, high=104, vol=3_000_000))
        self.step(at(9, 50, 30), AAA=quote(104.1, opn=103, high=104.1, vol=3_100_000))
        a = self.alerts("gap_up_holding")
        self.assertEqual(1, len(a))
        self.assertIn("Gapped up 3.0%", a[0]["why"])
        self.step(at(10, 30), AAA=quote(104.5, opn=103, high=104.5, vol=4_000_000))
        self.assertEqual(1, len(self.alerts("gap_up_holding")))

    def test_gap_up_fading_is_a_short(self):
        self.only("gap_up_fading")
        self.step(at(10, 0), AAA=quote(103.5, opn=103, high=104, vol=3_000_000))
        self.step(at(10, 0, 30), AAA=quote(102.0, opn=103, high=104, vol=3_100_000))
        a = self.alerts("gap_up_fading")
        self.assertEqual(1, len(a))
        self.assertEqual("short", a[0]["side"])

    def test_a_small_gap_is_not_a_gap(self):
        self.only("gap_up_holding")
        self.step(at(9, 50), AAA=quote(101.2, opn=101, vol=3_000_000))
        self.step(at(9, 50, 30), AAA=quote(101.3, opn=101, vol=3_100_000))
        self.assertEqual([], self.alerts())


class BreakoutOnVolume(Harness):
    def test_a_break_needs_the_volume_too(self):
        self.only("range_break_up")
        t = at(10, 0)
        vol = 1_000_000
        # half an hour of quiet trade between 100 and 100.4, 10k shares/30s
        for i in range(70):
            vol += 10_000
            self.step(t + timedelta(seconds=30 * i), AAA=quote(100 + (i % 5) * 0.1, vol=vol))
        # a break on thin volume: nothing
        t2 = t + timedelta(seconds=30 * 70)
        self.step(t2, AAA=quote(100.8, vol=vol + 10_000))
        self.assertEqual([], self.alerts())
        # pull back, then break again on heavy volume
        self.step(t2 + timedelta(seconds=30), AAA=quote(100.3, vol=vol + 20_000))
        self.step(t2 + timedelta(seconds=60), AAA=quote(101.2, vol=vol + 500_000))
        a = self.alerts("range_break_up")
        self.assertEqual(1, len(a))
        self.assertIn("the recent 5-minute volume", a[0]["why"])


class HistoryIsLongEnough(unittest.TestCase):
    def test_the_tick_memory_covers_the_breakout_window(self):
        """The breakout compares the last 5 minutes with the 30 before, so
        it needs 35 minutes of ticks and a margin. At 35 exactly the oldest
        tick was always just gone and the trigger could never fire."""
        need = (5 + 30) * 60 + LS.SWEEP_OPEN_S * 2
        self.assertGreaterEqual(LS.TICKS_KEEP * LS.SWEEP_OPEN_S, need)


class FiveMinuteMove(Harness):
    def test_a_fast_move_either_way(self):
        self.only("move_5m")
        t = at(11, 0)
        for i in range(11):
            self.step(t + timedelta(seconds=30 * i), AAA=quote(100 - i * 0.15, vol=2_000_000 + i))
        a = self.alerts("move_5m")
        self.assertEqual(1, len(a))
        self.assertEqual("short", a[0]["side"])
        self.assertIn("in five minutes", a[0]["why"])


class AGapInSweeps(Harness):
    def test_ten_minutes_is_not_reported_as_five(self):
        self.only("move_5m")
        self.step(at(11, 0), AAA=quote(100, vol=2_000_000))
        self.step(at(11, 10), AAA=quote(98, vol=2_100_000))     # no sweeps in between
        self.assertEqual([], self.alerts())


class PreMarket(Harness):
    def test_premarket_mover_uses_the_extended_tape(self):
        self.only("premarket_mover", "new_hod")
        self.step(at(8, 0), AAA=quote(100, ext=101, ext_vol=10_000))
        self.step(at(8, 1), AAA=quote(100, ext=103, ext_vol=80_000))
        a = self.alerts()
        self.assertEqual(["premarket_mover"], [x["setup_id"] for x in a],
                         "only the pre-market setup runs before the bell")
        self.assertEqual("long", a[0]["side"])
        self.assertIn("Pre-market +3.0%", a[0]["why"])
        r = LS.snapshot()["rankings"]
        self.assertEqual("AAA", r["pm_gainers"][0]["symbol"])
        self.assertEqual([], r["gainers"], "before the bell the regular lists describe yesterday")


class PriorDayRange(Harness):
    def test_yesterdays_range_comes_from_the_scanner_itself(self):
        self.only("above_prior_high")
        for i in range(10):
            self.step(at(15, 50) + timedelta(seconds=30 * i),
                      AAA=quote(105, high=108, low=99, vol=5_000_000 + i))
        self.assertTrue(LS._path("session_hl.json").exists())
        nxt = DAY + timedelta(days=1)
        self.step(at(10, 0, day=nxt), AAA=quote(107, prev=105, high=107, low=104, vol=3_000_000))
        self.step(at(10, 0, 30, day=nxt), AAA=quote(108.5, prev=105, high=108.5, low=104, vol=3_100_000))
        a = self.alerts("above_prior_high")
        self.assertEqual(1, len(a))
        self.assertIn("yesterday's high of $108.00", a[0]["why"])

    def test_without_a_record_it_says_so(self):
        self.step(at(10, 0), AAA=quote(107, vol=3_000_000))
        chk = LS.check("AAA", at(10, 0))
        r = next(x for x in chk["setups"] if x["setup_id"] == "above_prior_high")
        self.assertIn("not known yet", r["detail"])


class Grading(Harness):
    def test_each_alert_is_graded_and_setups_carry_a_record(self):
        self.only("new_hod")
        self.step(at(10, 0), AAA=quote(100, high=100, vol=2_000_000))
        self.step(at(10, 0, 30), AAA=quote(100.5, high=100.5, vol=2_100_000))
        self.assertEqual(1, len(self.alerts()))
        # The day's high stays 100.5, so nothing else fires while it grades.
        self.step(at(10, 16), AAA=quote(101.0, high=100.5, vol=2_500_000))
        self.step(at(10, 31), AAA=quote(99.5, high=100.5, vol=2_600_000))
        self.step(at(11, 1), AAA=quote(102.0, high=100.5, vol=2_700_000))
        self.assertEqual(1, len(self.alerts()))
        g = self.alerts()[0]["grade"]
        self.assertAlmostEqual(0.5, g["r15"], places=1)
        self.assertAlmostEqual(-1.0, g["r30"], places=1)
        self.assertTrue(g["done"])
        rec = LS.track_records(fresh=True)["new_hod"]
        self.assertEqual(1, rec["n"])
        self.assertEqual(0, rec["followed"], "down at 30 minutes is not follow-through")

    def test_a_short_is_graded_in_its_own_direction(self):
        self.only("new_lod")
        self.step(at(10, 0), AAA=quote(100, low=100, vol=2_000_000))
        self.step(at(10, 0, 30), AAA=quote(99.5, low=99.5, vol=2_100_000))
        self.step(at(10, 31), AAA=quote(98.5, low=98.5, vol=2_600_000))
        # oldest first: the list is newest-first, and a later new low fires too
        g = [a for a in self.alerts() if a["setup_id"] == "new_lod"][-1]["grade"]
        self.assertGreater(g["r30"], 0, "a short that falls followed through")


def ms(dt):
    return int(dt.timestamp() * 1000)


class PreMarketUsesTheNewestTrade(Harness):
    """Jerry, with the Pre-market gainers list at 8:55: "Why is this stale.
    It should have the realtime on it." AKAM read $133.91, +21.28% on the
    list while the sidebar had it live at $126.37, +14.45%. The list read
    Schwab's EXTENDED price unconditionally; the newest pre-market trade
    was in the regular quote, and the extended field held an older print.
    The sidebar picks by trade time. So does the scanner now."""

    def aapl(self, reg, reg_t, ext, ext_t, vol=900_000, ext_vol=300_000, prev=110.41):
        q = quote(reg, prev=prev, vol=vol, ext=ext, ext_vol=ext_vol)
        q.update({"regular_trade_ms": ms(reg_t), "extended_trade_ms": ms(ext_t)})
        return q

    def test_the_newer_regular_print_wins_over_an_old_extended_one(self):
        yesterday_post = at(19, 30, day=DAY - timedelta(days=1))
        self.step(at(8, 54), AAA=self.aapl(126.0, at(8, 54), 133.91, yesterday_post))
        self.step(at(8, 55), AAA=self.aapl(126.37, at(8, 55), 133.91, yesterday_post))
        top = LS.snapshot()["rankings"]["pm_gainers"][0]
        self.assertEqual("AAA", top["symbol"])
        self.assertAlmostEqual(126.37, top["last"], places=2)
        self.assertAlmostEqual(14.45, top["pm_change_pct"], places=1)

    def test_a_newer_extended_print_wins_the_other_way(self):
        self.step(at(8, 54), AAA=self.aapl(110.41, at(16, 0, day=DAY - timedelta(days=1)), 118.0, at(8, 54)))
        top = LS.snapshot()["rankings"]["pm_gainers"][0]
        self.assertAlmostEqual(118.0, top["last"], places=2)

    def test_nothing_traded_today_is_not_a_premarket_mover(self):
        # Both prints are from yesterday: it has not traded pre-market yet.
        y = DAY - timedelta(days=1)
        self.step(at(8, 55), AAA=self.aapl(110.41, at(16, 0, day=y), 133.91, at(19, 30, day=y)))
        self.assertEqual([], LS.snapshot()["rankings"]["pm_gainers"])

    def test_a_tie_on_time_never_compares_volumes(self):
        """Codex (#418): the same time and price on both blocks fell through
        to comparing volumes, and a missing one raised mid-sweep."""
        q = self.aapl(120.0, at(8, 55), 120.0, at(8, 55), vol=None, ext_vol=50_000)
        price, _v = LS._premarket_print(q, at(8, 55))
        self.assertEqual(120.0, price)

    def test_after_the_bell_the_lists_keep_the_last_premarket_print(self):
        """Codex (#418): a regular-session trade is also "after 4:00", so the
        pre-market lists would have tracked intraday prices all day."""
        y = DAY - timedelta(days=1)
        self.step(at(9, 20), AAA=self.aapl(121.0, at(9, 20), 133.91, at(19, 30, day=y)))
        self.step(at(9, 29), AAA=self.aapl(122.0, at(9, 29), 133.91, at(19, 30, day=y)))
        self.step(at(10, 30), AAA=self.aapl(131.0, at(10, 30), 133.91, at(19, 30, day=y), vol=5_000_000))
        self.step(at(10, 30, 30), AAA=self.aapl(132.0, at(10, 30, 30), 133.91, at(19, 30, day=y), vol=5_100_000))
        top = LS.snapshot()["rankings"]["pm_gainers"][0]
        self.assertAlmostEqual(122.0, top["pm_last"], places=2, msg="the last pre-market print, not 10:30's")

    def test_premarket_sweeps_are_every_30_seconds(self):
        self.assertEqual(30, LS.SWEEP_PRE_S)


class TheBrokerClientCarriesBothPrintTimes(unittest.TestCase):
    """The scanner can only pick the newest print if the broker client
    hands over BOTH prints' times. Drives the real SchwabClient.get_quotes
    with a Schwab-shaped response (AKAM at 8:55, Jerry's case) instead of
    trusting a fake to have the fields."""

    def test_get_quotes_keeps_the_regular_and_extended_trade_times(self):
        import threading as _th
        import schwab_client as sc
        c = object.__new__(sc.SchwabClient)
        c._lock, c._cache = _th.RLock(), {}
        t_reg = ms(at(8, 55))
        t_ext = ms(at(19, 30, day=DAY - timedelta(days=1)))
        c._get = lambda url, params: {"AKAM": {
            "quote": {"lastPrice": 126.37, "closePrice": 110.41, "tradeTime": t_reg,
                      "totalVolume": 900_000, "openPrice": 0, "highPrice": 0, "lowPrice": 0},
            "extended": {"lastPrice": 133.91, "tradeTime": t_ext, "totalVolume": 300_000},
            "reference": {"description": "Akamai"}}}
        q = c.get_quotes(["AKAM"])["AKAM"]
        self.assertEqual(t_reg, q["regular_trade_ms"])
        self.assertEqual(t_ext, q["extended_trade_ms"])
        self.assertEqual(126.37, q["last"], "the client already picks the newer print")
        price, _vol = LS._premarket_print(q, at(8, 55))
        self.assertEqual(126.37, price, "and now the scanner does too")


class PreMarketGrading(Harness):
    def test_a_premarket_alert_is_graded_on_the_premarket_tape(self):
        """Codex (#416): before the bell `last` is cleared by design, so a
        pre-market alert went ungraded until 9:30 and then every horizon
        got the opening price."""
        self.only("premarket_mover")
        self.step(at(8, 0), AAA=quote(100, ext=101, ext_vol=10_000))
        self.step(at(8, 1), AAA=quote(100, ext=103, ext_vol=80_000))
        self.step(at(8, 16), AAA=quote(100, ext=104, ext_vol=90_000))
        self.step(at(8, 31), AAA=quote(100, ext=102, ext_vol=95_000))
        g = self.alerts()[0]["grade"]
        self.assertAlmostEqual((104 / 103 - 1) * 100, g["r15"], places=1)
        self.assertAlmostEqual((102 / 103 - 1) * 100, g["r30"], places=1)


class RestartKeepsYesterday(Harness):
    def test_a_restart_in_the_session_keeps_yesterdays_range(self):
        """Codex (#416): the day's own record overwrote yesterday's in the
        one file, so a restart mid-session lost the prior-day range."""
        self.only("above_prior_high")
        for i in range(10):
            self.step(at(15, 50) + timedelta(seconds=30 * i),
                      AAA=quote(105, high=108, low=99, vol=5_000_000 + i))
        nxt = DAY + timedelta(days=1)
        for i in range(10):                     # today's record gets written
            self.step(at(10, 0, day=nxt) + timedelta(seconds=30 * i),
                      AAA=quote(106, prev=105, high=107, low=104, vol=3_000_000 + i))
        LS.configure(quotes_fn=lambda syms: {s: self.quotes[s] for s in syms if s in self.quotes},
                     universe_fn=lambda: self.rows, now_fn=lambda: self.clock,
                     data_dir=self.tmp.name)
        self.only("above_prior_high")
        self.step(at(10, 30, day=nxt), AAA=quote(107, prev=105, high=107, low=104, vol=3_500_000))
        self.step(at(10, 30, 30, day=nxt), AAA=quote(108.5, prev=105, high=108.5, low=104, vol=3_600_000))
        a = self.alerts("above_prior_high")
        self.assertEqual(1, len(a), "yesterday's high survived the restart")
        self.assertIn("$108.00", a[0]["why"])


class Restart(Harness):
    def test_a_restart_does_not_fire_a_once_a_day_alert_again(self):
        self.only("gap_up_holding")
        self.step(at(9, 50), AAA=quote(104, opn=103, vol=3_000_000))
        self.step(at(9, 50, 30), AAA=quote(104.1, opn=103, vol=3_100_000))
        self.assertEqual(1, len(self.alerts()))
        LS.configure(quotes_fn=lambda syms: {s: self.quotes[s] for s in syms if s in self.quotes},
                     universe_fn=lambda: self.rows, now_fn=lambda: self.clock,
                     data_dir=self.tmp.name)
        self.step(at(10, 0), AAA=quote(104.2, opn=103, vol=3_200_000))
        self.step(at(10, 0, 30), AAA=quote(104.3, opn=103, vol=3_300_000))
        self.assertEqual(1, len(self.alerts("gap_up_holding")))


class Rankings(Harness):
    def test_lists_are_ordered_and_skip_untradeable_names(self):
        self.rows = [row("AAA"), row("BBB"), row("TINY", avg=50_000)]
        self.step(at(11, 0), AAA=quote(103), BBB=quote(98), TINY=quote(150))
        r = LS.snapshot()["rankings"]
        self.assertEqual(["AAA", "BBB"], [x["symbol"] for x in r["gainers"]])
        self.assertEqual("BBB", r["losers"][0]["symbol"])
        self.assertNotIn("TINY", [x["symbol"] for x in r["gainers"]])

    def test_every_row_carries_its_group(self):
        """Jerry: the empty space between Price and the percentage should
        show the stock's tag, so the same tag down a list reads as a sector
        moving. His own watchlist tag and the sector both reach the row; a
        stock with no tag carries None, not an empty string."""
        tagged = dict(row("AAA"), tag="Semis")
        self.rows = [tagged, row("BBB")]
        self.clock = at(8, 0)
        self.step(at(8, 0), AAA=quote(None, ext=104, ext_vol=900_000),
                  BBB=quote(None, ext=102, ext_vol=900_000))
        self.step(at(11, 0), AAA=quote(103), BBB=quote(98))
        r = LS.snapshot()["rankings"]
        for key in ("gainers", "losers", "active"):
            got = {x["symbol"]: (x.get("tag"), x.get("sector")) for x in r[key]}
            self.assertEqual(("Semis", "Technology"), got["AAA"], key)
            self.assertEqual((None, "Technology"), got["BBB"], key)
        pm = {x["symbol"]: x.get("tag") for x in r["pm_gainers"]}
        self.assertEqual("Semis", pm.get("AAA"), "the pre-market lists lost the tag")


class SetupsAreData(Harness):
    def test_unknown_triggers_are_refused_by_name_and_numbers_clamped(self):
        items = LS.setups()
        items[0]["params"]["after_min"] = 9999
        items.append({"name": "Mystery", "trigger": "telepathy"})
        out = LS.save_setups(items)
        self.assertEqual(["Mystery"], out["refused"])
        self.assertEqual(120, out["setups"][0]["params"]["after_min"])
        on_disk = json.loads(LS._path("setups.json").read_text())
        self.assertEqual(len(out["setups"]), len(on_disk))

    def test_a_list_with_nothing_valid_never_wipes_the_setups(self):
        before = LS.setups()
        out = LS.save_setups([{"name": "x", "trigger": "nope"}])
        self.assertFalse(out["ok"])
        self.assertEqual(before, LS.setups())
        self.assertFalse(LS.save_setups([])["ok"])
        self.assertEqual(before, LS.setups())

    def test_a_duplicate_keeps_both(self):
        items = LS.setups()
        dup = dict(items[0], name="New high of day, tight")
        out = LS.save_setups(items + [dup])
        ids = [s["id"] for s in out["setups"]]
        self.assertEqual(len(ids), len(set(ids)))


class Push(Harness):
    def test_a_setup_can_push_and_the_phone_is_rate_limited(self):
        items = LS.setups()
        for s in items:
            s["enabled"] = s["id"] == "new_hod"
            s["notify"] = s["id"] == "new_hod"
            s["cooldown_s"] = 0
        LS.save_setups(items)
        self.rows = [row(f"S{i}") for i in range(30)]
        t = at(10, 0)
        self.step(t, **{f"S{i}": quote(100, high=100, vol=2_000_000) for i in range(30)})
        self.step(t + timedelta(seconds=30), **{f"S{i}": quote(101, high=101, vol=2_000_000) for i in range(30)})
        self.assertEqual(30, len(self.alerts()))
        self.assertEqual(LS.PUSH_PER_HOUR, len(self.pushes))
        self.assertIn("New high of day", self.pushes[0][0])


if __name__ == "__main__":
    unittest.main(verbosity=2)


class UnusualWhalesLevels(Harness):
    """v5.34. Jerry: Live Scanner alerts when a stock crosses its gamma
    flip or one of the day's big dark pool levels. The levels come from
    Unusual Whales for the stocks in play, a few at a time."""

    def setUp(self):
        super().setUp()
        self.levels = {"AAA": {"gamma_flip": 100.0, "dark": [[102.0, 500_000], [98.5, 50_000]]}}
        self.fetched = []

        def levels_fn(sym):
            self.fetched.append(sym)
            return self.levels.get(sym)
        LS.configure(quotes_fn=lambda syms: {s: self.quotes[s] for s in syms if s in self.quotes},
                     universe_fn=lambda: self.rows,
                     notify_fn=lambda t, m, p=0: self.pushes.append((t, m)),
                     now_fn=lambda: self.clock, data_dir=self.tmp.name, levels_fn=levels_fn)

    def warm(self, px=99.0):
        self.step(at(10, 0), AAA=quote(px, vol=5_000_000))
        self.assertEqual(1, LS.refresh_levels(at(10, 0)), "the stock in play got its levels")

    def test_crossing_the_gamma_flip_fires_both_ways(self):
        self.only("gamma_flip_cross")
        self.warm(99.0)
        self.step(at(10, 1), AAA=quote(100.4, vol=5_100_000))
        a = self.alerts("gamma_flip_cross")
        self.assertEqual(1, len(a))
        self.assertEqual("long", a[0]["side"])
        self.assertIn("Crossed above the gamma flip at $100.00", a[0]["why"])
        self.clock = at(10, 40)
        self.step(at(10, 40), AAA=quote(99.5, vol=6_000_000))
        a = self.alerts("gamma_flip_cross")
        self.assertEqual(2, len(a), "the other way, after the cooldown")
        self.assertEqual("short", a[0]["side"] if a[0]["ts"] > a[1]["ts"] else a[1]["side"])

    def test_crossing_a_dark_pool_level_names_the_shares(self):
        self.only("dark_pool_level")
        self.warm(101.5)
        self.step(at(10, 1), AAA=quote(102.2, vol=5_100_000))
        a = self.alerts("dark_pool_level")
        self.assertEqual(1, len(a))
        self.assertEqual("long", a[0]["side"])
        self.assertIn("Crossed above $102.00", a[0]["why"])
        self.assertIn("500.0K shares traded in dark pools today", a[0]["why"])

    def test_a_thin_dark_pool_level_is_ignored(self):
        self.only("dark_pool_level")
        self.warm(98.9)
        self.step(at(10, 1), AAA=quote(98.3, vol=5_100_000))
        self.assertEqual([], self.alerts("dark_pool_level"), "50K shares is under the 100K floor")

    def test_setup_check_says_when_there_are_no_levels(self):
        self.step(at(10, 0), BBB=quote(99, vol=5_000_000))
        rows = {r["trigger"]: r for r in LS.check("BBB", at(10, 0))["setups"]}
        self.assertIn("No Unusual Whales levels", rows["gamma_flip_cross"]["detail"])
        self.assertIn("No Unusual Whales levels", rows["dark_pool_level"]["detail"])

    def test_levels_are_refreshed_on_a_timer_a_few_at_a_time_and_only_in_session(self):
        self.warm(99.0)
        self.assertEqual(0, LS.refresh_levels(at(10, 5)), "fresh levels are not refetched")
        self.assertEqual(1, LS.refresh_levels(at(10, 11)), "ten minutes later they are")
        self.assertEqual(0, LS.refresh_levels(at(8, 0)), "not before the open")
        with LS._LOCK:
            LS._STATE["rankings"] = {"gainers": [{"symbol": f"S{i:02d}"} for i in range(25)],
                                     "losers": [{"symbol": f"L{i:02d}"} for i in range(25)]}
        want = LS.levels_wanted()
        self.assertEqual(LS.LEVEL_SYMS, len(want))
        self.assertEqual(["S00", "L00", "S01", "L01"], want[:4], "lists take turns")
        self.fetched.clear()
        self.assertEqual(LS.LEVEL_FETCH_PER_PASS, LS.refresh_levels(at(10, 30)))


class NewTriggersReachASavedList(unittest.TestCase):
    """A setups.json saved before v5.34 gets the two new setups once;
    deleting one afterwards sticks."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "live_scan"
        self.dir.mkdir()
        old = [s for s in LS.default_setups() if s["trigger"] in LS.TRIGGERS_BEFORE_V534][:3]
        (self.dir / "setups.json").write_text(json.dumps(old))

    def tearDown(self):
        LS.stop_scheduler()
        self.tmp.cleanup()

    def load(self):
        LS.configure(quotes_fn=lambda s: {}, universe_fn=lambda: [], data_dir=self.tmp.name)
        return [s["trigger"] for s in LS.setups()]

    def test_offered_once(self):
        got = self.load()
        self.assertEqual(8, len(got), "the two v5.34 setups, v5.38's When to sell, v5.42's shorted drop "
                                      "and v5.43's shorted new low")
        self.assertIn("gamma_flip_cross", got)
        self.assertIn("dark_pool_level", got)
        self.assertIn("sell_trigger_tap", got)
        self.assertIn("shorted_debt_drop", got)
        self.assertIn("shorted_debt_new_low", got)
        keep = [s for s in LS.setups() if s["trigger"] != "dark_pool_level"]
        self.assertTrue(LS.save_setups(keep)["ok"])
        self.assertNotIn("dark_pool_level", self.load(), "a deleted setup came back")

    def test_a_list_saved_after_v534_is_offered_when_to_sell_once(self):
        # v5.38: offered.json already lists the v5.34 triggers, not the new one.
        (self.dir / "offered.json").write_text(json.dumps(sorted(set(LS.TRIGGERS) - {"sell_trigger_tap"})))
        got = self.load()
        self.assertIn("sell_trigger_tap", got)
        self.assertNotIn("gamma_flip_cross", got, "a v5.34 setup already offered is not offered again")
        tap = [s for s in LS.setups() if s["trigger"] == "sell_trigger_tap"][0]
        self.assertTrue(tap["notify"], "the tap goes to the phone")
        self.assertEqual(0, tap["conditions"]["min_avg_volume"])
        keep = [s for s in LS.setups() if s["trigger"] != "sell_trigger_tap"]
        self.assertTrue(LS.save_setups(keep)["ok"])
        self.assertNotIn("sell_trigger_tap", self.load())

    def test_a_fresh_install_that_deletes_one_keeps_it_deleted(self):
        """Codex, #421: no offered.json on a fresh install used to read as a
        pre-v5.34 list after the first save, and the deleted setup came back."""
        (self.dir / "setups.json").unlink()
        self.load()
        keep = [s for s in LS.setups() if s["trigger"] != "gamma_flip_cross"]
        self.assertTrue(LS.save_setups(keep)["ok"])
        self.assertNotIn("gamma_flip_cross", self.load())

    def test_a_fresh_install_has_them_by_default(self):
        (self.dir / "setups.json").unlink()
        got = self.load()
        self.assertIn("gamma_flip_cross", got)
        self.assertEqual(len(LS.DEFAULT_SETUPS), len(got))


class WhenToSell(Harness):
    """v5.38: this week's When to sell trigger, watched live for the stocks
    in Jerry's regime table, and an alert (to the phone) on the tap."""

    def setUp(self):
        super().setUp()
        self.table = ["AAA", "ZZZ"]           # ZZZ is in the table but not on the board
        self.asked = []
        self.failing = set()

        def sell_fn(sym, d):
            self.asked.append((sym, d))
            if sym in self.failing:
                return {"ok": False, "symbol": sym, "reason": "not enough history"}
            if d.weekday() >= 5:
                d = d + timedelta(days=7 - d.weekday())
            mon = (d - timedelta(days=d.weekday())).isoformat()
            return {"ok": True, "symbol": sym, "week": mon, "anchor": 100.0,
                    "trigger_pct": 0.05, "trigger_price": 105.0,
                    "regime": {"on": True, "quintile": 5, "prior_week_pct": 11.0, "why": "regime"}}

        self.sell_fn = sell_fn
        self.reconfigure()

    def reconfigure(self):
        LS.configure(quotes_fn=lambda syms: {s: self.quotes[s] for s in syms if s in self.quotes},
                     universe_fn=lambda: self.rows,
                     notify_fn=lambda t, m, p=0: self.pushes.append((t, m)),
                     now_fn=lambda: self.clock, data_dir=self.tmp.name,
                     sell_fn=self.sell_fn, sell_symbols_fn=lambda: self.table)

    def test_triggers_are_set_once_a_week(self):
        self.assertEqual(2, LS.refresh_sell(at(9, 0)))
        self.assertEqual(0, LS.refresh_sell(at(9, 30)), "already set for this week")
        lst = LS.sell_list(at(9, 30))
        self.assertEqual("2026-09-21", lst["week"])
        self.assertEqual({"AAA", "ZZZ"}, {r["symbol"] for r in lst["rows"]})
        nxt = at(9, 0, day=datetime(2026, 9, 28, tzinfo=ET))
        self.assertEqual(2, LS.refresh_sell(nxt), "a new week sets new triggers")

    def test_last_weeks_high_is_not_a_tap(self):
        """v5.51: at Monday's bell the quote still carries Friday's high
        until the stock's first trade; a tap on it would say "sell the call"."""
        self.only("sell_trigger_tap")
        mon = datetime(2026, 9, 21, tzinfo=ET)
        LS.refresh_sell(at(9, 0, day=mon))
        fri = {**quote(100.0, high=106.0), "regular_trade_ms": at(16, 0, day=datetime(2026, 9, 18, tzinfo=ET)).timestamp() * 1000}
        for s in (10, 40):
            self.step(at(9, 30, s, day=mon), AAA=fri)
        self.assertEqual([], self.alerts())
        self.assertIsNone([r for r in LS.sell_list(at(9, 31, day=mon))["rows"] if r["symbol"] == "AAA"][0].get("tapped"))

    def test_the_weekend_shows_the_coming_week(self):
        sat = at(11, 0, day=datetime(2026, 9, 26, tzinfo=ET))
        LS.refresh_sell(sat)
        self.assertEqual("2026-09-28", LS.sell_list(sat)["week"])
        self.assertEqual(2, len(LS.sell_list(sat)["rows"]))
        self.assertAlmostEqual(5.0, LS.sell_list(sat)["rows"][0]["to_go_pct"],
                               msg="with no live price the distance is from Friday's close")

    def test_the_tap_fires_once_with_its_reason_and_goes_to_the_phone(self):
        self.only("sell_trigger_tap")
        LS.refresh_sell(at(9, 0))
        self.step(at(10, 0), AAA=quote(103.0))
        self.step(at(10, 0, 30), AAA=quote(104.9))
        self.assertEqual([], self.alerts(), "just short of the trigger")
        self.step(at(10, 1), AAA=quote(105.2))
        a = self.alerts("sell_trigger_tap")
        self.assertEqual(1, len(a))
        self.assertEqual("short", a[0]["side"])
        self.assertIn("When to sell trigger of $105.00", a[0]["why"])
        self.assertIn("row 5 of 5", a[0]["why"])
        self.assertEqual(1, len(self.pushes))
        self.step(at(10, 1, 30), AAA=quote(104.0))
        self.step(at(10, 2), AAA=quote(105.5))
        self.assertEqual(1, len(self.alerts("sell_trigger_tap")), "once")
        row = [r for r in LS.sell_list(at(10, 2))["rows"] if r["symbol"] == "AAA"][0]
        self.assertEqual("tapped", row["status"])
        self.assertEqual("2026-09-24", row["tapped"])

    def test_a_gap_over_the_trigger_still_fires(self):
        self.only("sell_trigger_tap")
        LS.refresh_sell(at(9, 0))
        self.step(at(9, 30), AAA=quote(107.0, opn=107.0))
        self.step(at(9, 30, 30), AAA=quote(107.5, opn=107.0))
        self.assertEqual(1, len(self.alerts("sell_trigger_tap")))

    def test_a_stock_off_the_board_is_watched_too(self):
        self.only("sell_trigger_tap")
        LS.refresh_sell(at(9, 0))
        self.step(at(10, 0), ZZZ=quote(100.0))
        self.step(at(10, 0, 30), ZZZ=quote(106.0))
        self.assertEqual(["ZZZ"], [a["symbol"] for a in self.alerts("sell_trigger_tap")])

    def test_a_tap_earlier_in_the_week_is_not_alerted_again_even_after_a_restart(self):
        self.only("sell_trigger_tap")
        tue = datetime(2026, 9, 22, tzinfo=ET)
        LS.refresh_sell(at(9, 0, day=tue))
        self.step(at(10, 0, day=tue), AAA=quote(103.0))
        self.step(at(10, 0, 30, day=tue), AAA=quote(105.5))
        self.assertEqual(1, len(self.alerts("sell_trigger_tap")))
        self.reconfigure()                                   # a deploy on Wednesday
        wed = datetime(2026, 9, 23, tzinfo=ET)
        LS.refresh_sell(at(9, 0, day=wed))
        self.step(at(10, 0, day=wed), AAA=quote(104.0))
        self.step(at(10, 0, 30, day=wed), AAA=quote(106.0))
        self.assertEqual([], self.alerts("sell_trigger_tap"), "Wednesday's alerts are empty: Tuesday already tapped")
        chk = {r["setup_id"]: r for r in LS.check("AAA", at(10, 1, day=wed))["setups"]}
        self.assertIn("When to sell trigger", chk["sell_trigger_tap"]["detail"])

    def test_a_stock_without_a_trigger_says_why(self):
        self.only("sell_trigger_tap")
        self.step(at(10, 0), BBB=quote(100.0))
        chk = {r["setup_id"]: r for r in LS.check("BBB", at(10, 0))["setups"]}
        self.assertIn("No When to sell trigger", chk["sell_trigger_tap"]["detail"])

    def test_last_weeks_trigger_is_not_used(self):
        self.only("sell_trigger_tap")
        LS.refresh_sell(at(9, 0))
        nxt = datetime(2026, 9, 28, tzinfo=ET)
        self.sell_fn, real = (lambda s, d: None), self.sell_fn   # this week's cannot be set
        self.reconfigure()
        self.step(at(10, 0, day=nxt), AAA=quote(100.0))
        self.step(at(10, 0, 30, day=nxt), AAA=quote(110.0))
        self.assertEqual([], self.alerts("sell_trigger_tap"))

    def test_a_failure_is_listed_and_retried_later(self):
        self.failing = {"ZZZ"}
        LS.refresh_sell(at(9, 0))
        lst = LS.sell_list(at(9, 0))
        self.assertEqual(["ZZZ"], [m["symbol"] for m in lst["missing"]])
        self.assertEqual(["AAA"], [r["symbol"] for r in lst["rows"]])
        self.assertEqual(0, LS.refresh_sell(at(9, 10)))
        self.failing = set()
        self.assertEqual(1, LS.refresh_sell(at(9, 0) + timedelta(seconds=LS.SELL_RETRY_S)))
        self.assertEqual(2, len(LS.sell_list(at(10, 0))["rows"]))

    def test_the_snapshot_carries_the_list(self):
        LS.refresh_sell(at(9, 0))
        self.assertEqual(2, len(LS.snapshot()["sell"]["rows"]))

    # Codex, #427
    def test_a_touch_between_two_sweeps_still_counts(self):
        # Through the trigger and back inside 30 seconds: the quote's high
        # of day remembers it even though no sampled price was above it.
        self.only("sell_trigger_tap")
        LS.refresh_sell(at(9, 0))
        self.step(at(10, 0), AAA=quote(103.0, high=103.0))
        self.step(at(10, 0, 30), AAA=quote(104.0, high=105.6))
        a = self.alerts("sell_trigger_tap")
        self.assertEqual(1, len(a))
        self.assertIn("Touched its When to sell trigger of $105.00", a[0]["why"])
        row = [r for r in LS.sell_list(at(10, 1))["rows"] if r["symbol"] == "AAA"][0]
        self.assertEqual("tapped", row["status"])

    def test_a_high_from_before_the_trigger_existed_is_not_a_tap_on_the_first_look(self):
        # The first look only sets the baseline, as for every setup.
        self.only("sell_trigger_tap")
        LS.refresh_sell(at(9, 0))
        self.step(at(10, 0), AAA=quote(103.0, high=103.0))
        self.assertEqual([], self.alerts())

    def test_the_universe_counts_the_table_stocks_too(self):
        LS.refresh_sell(at(9, 0))
        self.step(at(10, 0), AAA=quote(101.0), BBB=quote(99.0), ZZZ=quote(50.0))
        snap = LS.snapshot()
        self.assertEqual(3, snap["universe_n"], "AAA and BBB on the board, ZZZ from the table")
        self.assertLessEqual(snap["quoted_n"], snap["universe_n"])



class ShortedDebtDrop(Harness):
    """v5.42: a push when a stock on the Shorted high-debt list drops."""

    ROWS = [{"symbol": "AAA", "level": "High", "short_pct": 15.2, "si_chg": 14.0, "si_rises": 1,
             "si_run": 14.0, "reason": "Net debt is 12.1x a year of operating profit (EBITDA)."},
            {"symbol": "ZZZ", "level": "Elevated", "short_pct": 6.0, "si_rises": 3, "si_run": 26.0}]

    def setUp(self):
        super().setUp()
        self.reads = 0

        def shorted():
            self.reads += 1
            return self.ROWS
        self.shorted = shorted
        LS.configure(quotes_fn=lambda syms: {s: self.quotes[s] for s in syms if s in self.quotes},
                     universe_fn=lambda: self.rows,
                     notify_fn=lambda t, m, p=0: self.pushes.append((t, m)),
                     now_fn=lambda: self.clock, data_dir=self.tmp.name, shorted_fn=self.shorted)
        self.only("shorted_debt_drop")
        LS.refresh_shorted(at(9, 30))

    def test_a_drop_fires_once_with_its_reason_and_pushes(self):
        self.step(at(10, 0), AAA=quote(98.0))           # -2%: not yet
        self.step(at(10, 0, 30), AAA=quote(97.5))
        self.assertEqual([], self.alerts())
        self.step(at(10, 1), AAA=quote(96.8))           # -3.2%
        a = self.alerts("shorted_debt_drop")
        self.assertEqual(1, len(a))
        self.assertEqual("short", a[0]["side"])
        self.assertIn("Down 3.2% today at $96.80", a[0]["why"])
        self.assertIn("a High-debt stock with 15.2% of its float short", a[0]["why"])
        self.assertIn("shorts +14% in the latest report", a[0]["why"])
        self.assertIn("Net debt is 12.1x", a[0]["why"])
        self.assertEqual(1, len(self.pushes), "it goes to the phone")
        self.step(at(10, 1, 30), AAA=quote(95.0))
        self.step(at(11, 0), AAA=quote(93.0))
        self.assertEqual(1, len(self.alerts("shorted_debt_drop")), "once a day")

    def test_a_stock_off_the_list_never_fires(self):
        self.step(at(10, 0), BBB=quote(99.0))
        self.step(at(10, 0, 30), BBB=quote(90.0))
        self.assertEqual([], self.alerts())
        chk = {r["setup_id"]: r for r in LS.check("BBB", at(10, 1))["setups"]}
        self.assertIn("Not on the Shorted high-debt list", chk["shorted_debt_drop"]["detail"])

    def test_the_run_of_rising_reports_is_named(self):
        self.rows = self.rows + [{"symbol": "ZZZ", "avg_volume": 5e6, "market_cap": 5e10}]
        self.step(at(10, 0), ZZZ=quote(99.0))
        self.step(at(10, 0, 30), ZZZ=quote(96.0))
        a = self.alerts("shorted_debt_drop")
        self.assertIn("an Elevated-debt stock", a[0]["why"])
        self.assertIn("shorts up 3 reports in a row (+26%)", a[0]["why"])

    def test_the_threshold_is_a_setting(self):
        items = LS.setups()
        for it in items:
            if it["trigger"] == "shorted_debt_drop":
                it["params"]["drop_pct"] = 5.0
        LS.save_setups(items)
        self.step(at(10, 0), AAA=quote(98.0))
        self.step(at(10, 0, 30), AAA=quote(96.0))
        self.assertEqual([], self.alerts(), "-4% is short of a 5% setting")
        self.step(at(10, 1), AAA=quote(94.9))
        self.assertEqual(1, len(self.alerts("shorted_debt_drop")))

    def test_the_list_is_read_every_five_minutes_and_kept_on_failure(self):
        n = self.reads
        LS.refresh_shorted(at(9, 31))
        self.assertEqual(n, self.reads, "a minute later the list is not read again")
        LS.refresh_shorted(at(9, 36))
        self.assertEqual(n + 1, self.reads)

        def broken():
            raise RuntimeError("board unavailable")
        LS._SHORTED_FN = broken
        self.assertEqual(2, LS.refresh_shorted(at(9, 45), force=True), "a failed read keeps the list it had")
        self.step(at(10, 0), AAA=quote(99.0))
        self.step(at(10, 0, 30), AAA=quote(96.0))
        self.assertEqual(1, len(self.alerts("shorted_debt_drop")), "and still alerts on it")

    def test_no_answer_mid_scan_keeps_the_list(self):
        # Codex, #428: while the watchlist scans, its board holds only the
        # stocks done so far; the server answers None rather than half a list.
        LS._SHORTED_FN = lambda: None
        self.assertEqual(2, LS.refresh_shorted(at(9, 45), force=True))
        self.step(at(10, 0), AAA=quote(99.0))
        self.step(at(10, 0, 30), AAA=quote(96.0))
        self.assertEqual(1, len(self.alerts("shorted_debt_drop")), "AAA is still on the list")



class ShortedDebtNewLow(Harness):
    """v5.43: a push when a stock on the Shorted high-debt list breaks to a
    new 52-week low."""

    ROWS = ShortedDebtDrop.ROWS

    def setUp(self):
        super().setUp()
        self.rows = [row("AAA", lo52=95.0), row("BBB", lo52=95.0)]
        LS.configure(quotes_fn=lambda syms: {s: self.quotes[s] for s in syms if s in self.quotes},
                     universe_fn=lambda: self.rows,
                     notify_fn=lambda t, m, p=0: self.pushes.append((t, m)),
                     now_fn=lambda: self.clock, data_dir=self.tmp.name, shorted_fn=lambda: self.ROWS)
        self.only("shorted_debt_new_low")
        LS.refresh_shorted(at(9, 30), force=True)

    def test_breaking_the_low_fires_once_with_its_reason_and_pushes(self):
        self.step(at(10, 0), AAA=quote(96.0, prev=97.0))
        self.step(at(10, 0, 30), AAA=quote(95.5, prev=97.0))
        self.assertEqual([], self.alerts(), "above the low")
        self.step(at(10, 1), AAA=quote(94.8, prev=97.0))
        a = self.alerts("shorted_debt_new_low")
        self.assertEqual(1, len(a))
        self.assertEqual("short", a[0]["side"])
        self.assertIn("New 52-week low at $94.80, under the $95.00 low of the last year", a[0]["why"])
        self.assertIn("a High-debt stock with 15.2% of its float short", a[0]["why"])
        self.assertEqual(1, len(self.pushes))
        self.step(at(10, 1, 30), AAA=quote(96.0, prev=97.0))
        self.step(at(10, 2), AAA=quote(94.0, prev=97.0))
        self.assertEqual(1, len(self.alerts("shorted_debt_new_low")), "once a day")

    def test_a_stock_already_below_at_the_first_look_is_not_news(self):
        self.step(at(10, 0), AAA=quote(94.0, prev=94.5))
        self.step(at(10, 0, 30), AAA=quote(93.8, prev=94.5))
        self.assertEqual([], self.alerts(), "it broke the low before the scanner looked")

    def test_off_the_list_or_without_a_range(self):
        self.step(at(10, 0), BBB=quote(96.0))
        self.step(at(10, 0, 30), BBB=quote(90.0))
        self.assertEqual([], self.alerts(), "BBB is not on the shorted list")
        self.rows = [row("AAA")]
        self.step(at(10, 1), AAA=quote(96.0))
        self.step(at(10, 1, 30), AAA=quote(80.0))
        self.assertEqual([], self.alerts())
        chk = {r["setup_id"]: r for r in LS.check("AAA", at(10, 2))["setups"]}
        self.assertIn("No 52-week range", chk["shorted_debt_new_low"]["detail"])



class ThroughTheYearsRangeAtTheOpen(Harness):
    """v5.51: a stock that opened below its 52-week low was already below at
    the scanner's first look of the session, and so never news: the worst
    breaks were the only silent ones."""

    def setUp(self):
        super().setUp()
        self.rows = [row("AAA", lo52=95.0, hi52=120.0)]
        LS.configure(quotes_fn=lambda syms: {s: self.quotes[s] for s in syms if s in self.quotes},
                     universe_fn=lambda: self.rows,
                     notify_fn=lambda t, m, p=0: self.pushes.append((t, m)),
                     now_fn=lambda: self.clock, data_dir=self.tmp.name,
                     shorted_fn=lambda: ShortedDebtDrop.ROWS)
        LS.refresh_shorted(at(9, 30), force=True)
        self.only("shorted_debt_new_low", "low_52w", "high_52w", "gap_up_fading", "move_5m")

    def fired(self):
        return sorted(a["trigger"] for a in self.alerts())

    def test_a_gap_below_the_low_is_news_once(self):
        self.step(at(9, 25), AAA={**quote(100.0, prev=100.0), "extended_last": 94.0, "extended_volume": 9e5})
        self.step(at(9, 30, 20), AAA=quote(94.0, opn=93.8, low=93.8, high=94.2))
        self.assertEqual(["low_52w", "shorted_debt_new_low"], self.fired())
        self.assertEqual(1, len(self.pushes))
        for i in range(1, 8):
            self.step(at(9, 30 + i), AAA=quote(94.0 - i / 10, opn=93.8, low=93.0))
        self.assertEqual(["low_52w", "shorted_debt_new_low"], self.fired())

    def test_a_gap_above_the_high_too(self):
        self.step(at(9, 30, 20), AAA=quote(121.0, opn=121.0))
        self.assertEqual(["high_52w"], self.fired())

    def test_already_below_the_night_before_is_not(self):
        self.step(at(9, 30, 20), AAA=quote(94.0, prev=94.5, opn=94.2))
        self.step(at(9, 31), AAA=quote(93.0, prev=94.5, opn=94.2))
        self.assertEqual([], self.fired())

    def test_nor_is_a_break_the_scanner_was_not_there_for(self):
        self.step(at(10, 30), AAA=quote(94.0, opn=96.0))
        self.step(at(10, 30, 30), AAA=quote(93.9, opn=96.0))
        self.assertEqual([], self.fired())

    def test_nor_is_a_split(self):
        self.step(at(9, 30, 20), AAA=quote(50.0, prev=100.0, opn=50.0))
        self.step(at(9, 31), AAA=quote(50.1, prev=100.0, opn=50.0))
        self.assertEqual([], self.fired())

    def test_until_the_first_trade_the_quote_is_yesterdays(self):
        """The day's open, high, low and volume are the last session's until
        the stock opens; they are not today's news, and yesterday's dip under
        the line must not hide today's break."""
        y = {**quote(100.0, prev=100.0, opn=108.0, high=109.0, low=94.5, vol=9e6),
             "regular_trade_ms": at(16, 0, day=DAY - timedelta(days=1)).timestamp() * 1000}
        for s in (10, 40):
            self.step(at(9, 30, s), AAA=y)
        self.step(at(9, 37), AAA=y)
        self.assertEqual([], self.fired())
        self.step(at(9, 37, 30), AAA={**quote(94.0, opn=94.1, low=93.9, high=94.2),
                                      "regular_trade_ms": at(9, 37, 20).timestamp() * 1000})
        self.assertEqual(["low_52w", "shorted_debt_new_low"], self.fired())


class ShortedDipsBetweenSweeps(Harness):
    """Codex, #428: a dip below the line and back inside 30 seconds still
    shows in the quote's low of the day."""

    def setUp(self):
        super().setUp()
        self.rows = [row("AAA", lo52=95.0)]
        LS.configure(quotes_fn=lambda syms: {s: self.quotes[s] for s in syms if s in self.quotes},
                     universe_fn=lambda: self.rows,
                     notify_fn=lambda t, m, p=0: self.pushes.append((t, m)),
                     now_fn=lambda: self.clock, data_dir=self.tmp.name,
                     shorted_fn=lambda: ShortedDebtDrop.ROWS)
        LS.refresh_shorted(at(9, 30), force=True)

    def test_a_new_low_touched_between_sweeps(self):
        self.only("shorted_debt_new_low")
        self.step(at(10, 0), AAA=quote(96.0, prev=97.0, low=95.5))
        self.step(at(10, 0, 30), AAA=quote(95.8, prev=97.0, low=94.7))
        a = self.alerts("shorted_debt_new_low")
        self.assertEqual(1, len(a))
        self.assertIn("Touched a new 52-week low of $94.70", a[0]["why"])
        self.assertIn("it is $95.80 now", a[0]["why"])

    def test_a_drop_touched_between_sweeps(self):
        self.only("shorted_debt_drop")
        self.step(at(10, 0), AAA=quote(98.0, prev=100.0, low=98.0))
        self.step(at(10, 0, 30), AAA=quote(98.5, prev=100.0, low=96.6))
        a = self.alerts("shorted_debt_drop")
        self.assertEqual(1, len(a))
        self.assertIn("Fell 3.4% today (low $96.60) and is down 1.5% at $98.50", a[0]["why"])



class PushRetry(Harness):
    """Codex, #428: a push the provider failed to send is tried again; the
    alert is recorded as fired for the day, so it would otherwise be lost."""

    def setUp(self):
        super().setUp()
        self.answers = []
        self.sent = []

        def notify(t, m, p=0):
            self.sent.append((t, m))
            return self.answers.pop(0) if self.answers else {"ok": True}
        self.rows = [row("AAA", lo52=95.0)]
        LS.configure(quotes_fn=lambda syms: {s: self.quotes[s] for s in syms if s in self.quotes},
                     universe_fn=lambda: self.rows, notify_fn=notify,
                     now_fn=lambda: self.clock, data_dir=self.tmp.name,
                     shorted_fn=lambda: ShortedDebtDrop.ROWS)
        LS.refresh_shorted(at(9, 30), force=True)
        self.only("shorted_debt_drop")

    def test_a_failed_push_is_sent_again_a_minute_later(self):
        self.answers = [{"ok": False, "configured": True, "error": "ntfy timed out"}]
        self.step(at(10, 0), AAA=quote(98.0))
        self.step(at(10, 0, 30), AAA=quote(96.5))
        self.assertEqual(1, len(self.alerts("shorted_debt_drop")))
        self.assertEqual(1, len(self.sent))
        self.step(at(10, 1), AAA=quote(96.4))
        self.assertEqual(1, len(self.sent), "not before a minute has passed")
        self.step(at(10, 1, 30), AAA=quote(96.4))
        self.assertEqual(2, len(self.sent), "tried again")
        self.assertEqual(self.sent[0], self.sent[1], "the same push, on time enough to say nothing")
        self.step(at(10, 3), AAA=quote(96.4))
        self.assertEqual(2, len(self.sent), "and not again once it went through")

    def test_a_late_push_says_so(self):
        fail = {"ok": False, "configured": True}
        self.answers = [fail, fail, fail]
        self.step(at(10, 0), AAA=quote(98.0))
        self.step(at(10, 0, 30), AAA=quote(96.5))        # 1: fails
        self.step(at(10, 2, 0), AAA=quote(96.4))         # 2: fails, 90 s late
        self.step(at(10, 3, 30), AAA=quote(96.4))        # 3: fails
        self.step(at(10, 4, 30), AAA=quote(96.4))        # 4: goes through
        self.assertEqual(4, len(self.sent))
        self.assertNotIn("min late", self.sent[1][1])
        self.assertIn("(sent 4 min late)", self.sent[-1][1])

    def test_ten_minutes_on_it_is_dropped(self):
        self.answers = [{"ok": False, "configured": True}] * 40
        self.step(at(10, 0), AAA=quote(98.0))
        self.step(at(10, 0, 30), AAA=quote(96.5))
        for m in range(1, 11):
            self.step(at(10, m, 30), AAA=quote(96.4))
        self.assertEqual(11, len(self.sent), "the first try and one a minute for ten minutes")
        for m in range(11, 15):
            self.step(at(10, m, 30), AAA=quote(96.4))
        self.assertEqual(11, len(self.sent), "then it is old news")

    def test_no_phone_set_up_is_not_retried(self):
        self.answers = [{"ok": False, "configured": False}]
        self.step(at(10, 0), AAA=quote(98.0))
        self.step(at(10, 0, 30), AAA=quote(96.5))
        self.step(at(10, 2), AAA=quote(96.4))
        self.assertEqual(1, len(self.sent))

    def test_retries_go_on_after_the_close(self):
        # Codex, #428: the background loop sweeps only before and during the
        # session; a retry due after 4 PM still goes.
        self.answers = [{"ok": False, "configured": True}]
        self.step(at(15, 58), AAA=quote(98.0))
        self.step(at(15, 59, 30), AAA=quote(96.5))
        self.assertEqual(1, len(self.sent))
        self.assertEqual("post", LS.phase(at(16, 1)))
        LS._tick(at(16, 1))
        self.assertEqual(2, len(self.sent))
        self.assertEqual(self.sent[0][0], self.sent[1][0])

    def test_a_restart_does_not_lose_a_waiting_push(self):
        # Codex, #428: the alert is saved and will not fire again; the push
        # still owed to the phone is saved with it.
        self.answers = [{"ok": False, "configured": True}]
        self.step(at(10, 0), AAA=quote(98.0))
        self.step(at(10, 0, 30), AAA=quote(96.5))
        self.assertEqual(1, len(self.sent))
        notify = LS._NOTIFY_FN
        LS.configure(quotes_fn=lambda syms: {s: self.quotes[s] for s in syms if s in self.quotes},
                     universe_fn=lambda: self.rows, notify_fn=notify,
                     now_fn=lambda: self.clock, data_dir=self.tmp.name,
                     shorted_fn=lambda: ShortedDebtDrop.ROWS)
        LS.refresh_shorted(at(10, 1), force=True)
        self.step(at(10, 1, 30), AAA=quote(96.4))
        self.assertEqual(2, len(self.sent), "sent after the restart")
        self.assertEqual(1, len(self.alerts("shorted_debt_drop")), "and not raised twice")
        self.step(at(10, 3), AAA=quote(96.4))
        LS.configure(quotes_fn=lambda syms: {s: self.quotes[s] for s in syms if s in self.quotes},
                     universe_fn=lambda: self.rows, notify_fn=notify,
                     now_fn=lambda: self.clock, data_dir=self.tmp.name)
        self.step(at(10, 4), AAA=quote(96.4))
        self.assertEqual(2, len(self.sent), "a delivered push is not saved as owed")
