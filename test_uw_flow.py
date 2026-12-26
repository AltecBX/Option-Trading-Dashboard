"""test_uw_flow.py (v5.51) — Unusual Whales rows are read by the names UW
really sends, and a UW call that failed reads as "unavailable", never as a
quiet tape. Row shapes follow UW's published OpenAPI schemas.

Run:  python3 test_uw_flow.py
"""

import http.client
import json
import os
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta
from http.server import ThreadingHTTPServer
from unittest import mock

os.environ.setdefault("JERRY_NO_NET", "1")
os.environ.setdefault("JERRY_DATA_DIR", tempfile.mkdtemp(prefix="jerry_uwflow_"))
os.environ.pop("API_KEY", None)
os.environ.pop("ORIGIN_SECRET", None)

import options_dashboard as od  # noqa: E402
import unusual_whales_client as uwc  # noqa: E402


def alert(ask=0.8, bid=0.1, prem=1_000_000, **k):
    """One row of /api/option-trades/flow-alerts: UW gives the premium that
    printed at each side in dollars, as strings, and no percentage."""
    row = {"alert_rule": "RepeatedHits", "created_at": "2026-12-24T16:35:52.168490Z",
           "expiry": "2027-01-15", "has_sweep": True, "open_interest": 7913, "iv": 0.41,
           "option_chain": "NVDA270115C00210000", "price": "4.05", "strike": "210", "ticker": "NVDA",
           "total_ask_side_prem": str(ask * prem), "total_bid_side_prem": str(bid * prem),
           "total_premium": str(prem), "total_size": 461, "trade_count": 32, "type": "call",
           "underlying_price": "200", "volume": 24420, "volume_oi_ratio": "3.086"}
    row.update(k)
    return {k: v for k, v in row.items() if v is not ...}


VOLUME = [{"date": "2026-12-24", "call_volume": 100_000, "put_volume": 50_000,
           "call_premium": "20000000", "put_premium": "5000000", "bullish_premium": "1", "bearish_premium": "2",
           "avg_30_day_call_volume": "60000.5", "avg_30_day_put_volume": "39999.5"}]


def iv_rows(last, n=250):
    """/api/stock/{ticker}/iv-rank, oldest first; IV ran from 0.20 to 0.60."""
    vols = [0.20 + 0.40 * (i % 50) / 49 for i in range(n)] + [last]
    return [{"date": (date(2026, 1, 2) + timedelta(days=i)).isoformat(), "close": "200", "volatility": str(v),
             "iv_rank_1y": "0.65"} for i, v in enumerate(vols)]


class UW:
    """What the client returns; None is what it gives for a failed call."""

    def __init__(self, **k):
        self.a, self.asked = {"alerts": [], "volume": VOLUME, "iv": iv_rows(0.40), **k}, []

    def flow_alerts(self, ticker, **k):
        self.asked.append(k)
        return self.a["alerts"]

    def market_flow_alerts(self, **k):
        self.asked.append(k)
        return self.a["alerts"]

    def ticker_options_volume(self, t): return self.a["volume"]
    def iv_rank(self, t): return self.a["iv"]
    def stock_state(self, t): return {"close": "200", "volume": 1}
    def rate_snapshot(self): return {}


class Row(unittest.TestCase):
    def test_the_side_comes_from_the_premium_at_each_side(self):
        n = od._normalize_flow_trade(alert(ask=0.8, bid=0.1))
        self.assertAlmostEqual(n["ask_side_pct"], 0.8)
        self.assertEqual((n["side_label"], n["sentiment"]), ("ask", "bullish"))
        n = od._normalize_flow_trade(alert(ask=0.05, bid=0.9))
        self.assertEqual((n["side_label"], n["sentiment"]), ("bid", "bearish"))
        n = od._normalize_flow_trade(alert(ask=0.0, bid=1.0, type="put"))
        self.assertEqual((n["ask_side_pct"], n["side_label"], n["sentiment"]), (0.0, "bid", "bullish"))
        n = od._normalize_flow_trade(alert(ask=0.1, bid=0.2))      # most of it printed in between
        self.assertEqual((n["side_label"], n["sentiment"]), ("mid", "neutral"))

    def test_a_side_uw_did_not_give_is_not_called_fifty_fifty(self):
        n = od._normalize_flow_trade(alert(total_ask_side_prem=None, total_bid_side_prem=...))
        self.assertIsNone(n["ask_side_pct"])
        self.assertEqual((n["side_label"], n["sentiment"]), ("n/a", "n/a"))

    def test_size_is_the_alert_and_volume_is_the_contracts_day(self):
        n = od._normalize_flow_trade(alert())
        self.assertEqual((n["size"], n["volume"], n["iv"], n["strike"]), (461, 24420, 0.41, 210.0))
        self.assertAlmostEqual(n["vol_oi_ratio"], 24420 / 7913)
        self.assertIsNone(od._normalize_flow_trade(alert(open_interest=None))["vol_oi_ratio"])
        self.assertIsNone(od._normalize_flow_trade(alert(total_size=...))["size"])


class Score(unittest.TestCase):
    def test_aggressive_calls_above_the_price_say_do_not_sell_calls(self):
        s = od._compute_flow_score(UW(alerts=[alert(ask=0.95)] * 20), "NVDA", 200.0)
        self.assertEqual(s["verdict"], "Avoid selling calls")
        self.assertAlmostEqual(s["stats"]["ask_side_call_premium"], 19_000_000)

    def test_calls_sold_at_the_bid_do_not(self):
        s = od._compute_flow_score(UW(alerts=[alert(ask=0.0, bid=1.0, has_sweep=False)] * 20), "NVDA", 200.0)
        self.assertEqual((s["bullish"], s["cc_risk"], s["stats"]["ask_side_call_premium"]), (0, 0, 0.0))

    def test_a_missing_price_is_read_from_the_alert(self):
        a, b = (od._compute_flow_score(UW(alerts=[alert(ask=0.95)] * 20), "NVDA", p) for p in (0.0, 200.0))
        self.assertEqual(a["cc_risk"], b["cc_risk"])

    def test_a_failed_call_is_unavailable_and_an_empty_one_is_quiet(self):
        down = od._compute_flow_score(UW(alerts=None), "NVDA", 200.0)
        self.assertTrue(down["unavailable"])
        self.assertFalse(down["data_available"])
        self.assertIsNone(down["overall"])
        self.assertIn("unavailable", down["reason"])
        self.assertNotIn("quiet", down["reason"])
        self.assertNotIn("error", down)          # the card hides itself on `error`
        quiet = od._compute_flow_score(UW(alerts=[]), "NVDA", 200.0)
        self.assertFalse(quiet.get("unavailable"))
        self.assertEqual((quiet["overall"], quiet["verdict"]), (50, "No unusual flow"))

    def test_alerts_with_no_side_at_all_give_no_score(self):
        s = od._compute_flow_score(UW(alerts=[alert(total_ask_side_prem=None)] * 5), "NVDA", 200.0)
        self.assertFalse(s["data_available"])
        self.assertTrue(s["unavailable"])

    def test_todays_flow_is_asked_for_by_the_session(self):
        for now, day in ((datetime(2026, 12, 26, 11, 0), "2026-12-24"),     # Saturday after Christmas
                         (datetime(2026, 12, 28, 9, 0), "2026-12-24"),      # Monday before the bell
                         (datetime(2026, 12, 28, 9, 45), "2026-12-28"),
                         (datetime(2026, 12, 28, 21, 0), "2026-12-28")):
            uw = UW()

            class Clock(datetime):
                @classmethod
                def now(cls, tz=None): return now.replace(tzinfo=tz)
            with mock.patch.object(od, "datetime", Clock):
                s = od._compute_flow_score(uw, "NVDA", 200.0)
            self.assertEqual((uw.asked[0]["newer_than"], s["session"]), (day, day), now)
            self.assertEqual("Today" in s["reason"], day == str(now.date()), s["reason"])

    def test_momentum_does_not_blame_the_flow_it_could_not_read(self):
        bars = [{"open": 100.0, "close": 100.0, "volume": 10}] * 24 + [{"open": 108.0, "close": 116.0, "volume": 40}]
        with mock.patch.object(od, "_schwab", lambda: None), mock.patch.object(od, "load_daily", lambda *a, **k: bars):
            m = od._compute_momentum_score(UW(alerts=None), "NVDA")
        self.assertIsNone(m["stats"]["flow_overall"])
        self.assertNotIn("Flow not yet confirming", m["reason"])


class Richness(unittest.TestCase):
    def rich(self, **k):
        return od._compute_premium_richness(UW(**k), "NVDA")

    def test_the_inputs_uw_really_sends(self):
        s = self.rich(iv=iv_rows(0.60))
        self.assertTrue(s["data_available"])
        self.assertEqual({k: s["stats"][k] for k in ("total_volume", "avg_volume", "total_premium", "put_call_ratio", "iv_rank")},
                         {"total_volume": 150_000, "avg_volume": 100_000, "total_premium": 25_000_000.0,
                          "put_call_ratio": 0.5, "iv_rank": 100.0})
        self.assertIn("rich", s["verdict"])

    def test_no_volatility_history_means_no_verdict(self):
        for iv in (None, [], iv_rows(0.4, n=5), iv_rows("x")):
            s = self.rich(iv=iv)
            self.assertFalse(s["data_available"])
            self.assertEqual(s["verdict"], "Insufficient data")
            self.assertTrue(s["reason"])

    def test_a_busy_day_does_not_make_cheap_options_rich(self):
        busy = [{**VOLUME[0], "call_volume": 900_000, "put_volume": 100_000}]
        s = self.rich(iv=iv_rows(0.24), volume=busy)
        self.assertAlmostEqual(s["stats"]["iv_rank"], 10.0)
        self.assertLess(s["score"], 60)
        self.assertNotIn("rich", s["verdict"])

    def test_the_morning_does_not_make_rich_options_thin(self):
        early = [{**VOLUME[0], "call_volume": 6_000, "put_volume": 4_000}]     # a tenth of a day so far
        self.assertGreaterEqual(self.rich(iv=iv_rows(0.60), volume=early)["score"], 75)

    def test_volume_that_failed_leaves_the_volatility_read(self):
        s = self.rich(iv=iv_rows(0.60), volume=None)
        self.assertEqual((s["score"], s["stats"]["total_volume"], s["stats"]["put_call_ratio"]), (100, None, None))


class Routes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), od.DashboardHandler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def get(self, path, **k):
        client = mock.Mock(get_client=lambda: UW(**k))
        with mock.patch.object(od, "_UW_AVAILABLE", True), mock.patch.object(od, "_uw_client", client), \
             mock.patch.object(od, "_schwab", lambda: None), mock.patch.object(od, "_ANALYST_AVAILABLE", False), \
             mock.patch.object(od, "check_earnings", lambda s: (False, None)), \
             mock.patch.object(od.DashboardHandler, "log_message", lambda *a: None):
            c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=30)
            c.request("GET", path)
            r = c.getresponse()
            out = r.status, json.loads(r.read())
            c.close()
        return out

    def test_a_failed_call_is_not_an_empty_list(self):
        for path in ("/api/uw/flow_alerts?symbol=NVDA", "/api/uw/flow_trades?symbol=NVDA",
                     "/api/uw/strike_flow?symbol=NVDA", "/api/uw/market_scan_candidates"):
            with self.subTest(path):
                status, d = self.get(path, alerts=None)
                self.assertEqual(status, 502)
                self.assertIn("Unusual Whales did not answer", d["error"])
                self.assertEqual(self.get(path, alerts=[])[0], 200)

    def test_strike_flow_adds_up_the_alerts_not_the_contracts_day(self):
        rows = self.get("/api/uw/strike_flow?symbol=NVDA",
                        alerts=[alert(ask=0.0, bid=1.0), alert(ask=1.0, bid=0.0), alert(total_ask_side_prem=None)])[1]["data"]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["volume"], rows[0]["trade_count"], rows[0]["premium"]), (3 * 461, 3, 3_000_000))
        self.assertAlmostEqual(rows[0]["ask_premium"], 1_000_000)

    def test_scan_candidates_carry_the_real_ask_premium(self):
        d = self.get("/api/uw/market_scan_candidates", alerts=[alert(ask=0.9), alert(ask=0.3, type="put")])[1]
        c, = d["candidates"]
        self.assertAlmostEqual(c["ask_premium"], 1_200_000)
        self.assertEqual((c["call_premium"], c["put_premium"]), (1_000_000, 1_000_000))

    def test_scan_score_reads_the_day_and_the_iv_rank(self):
        d = self.get("/api/uw/market_scan_score?symbol=NVDA", alerts=[alert()])[1]
        self.assertEqual((d["total_volume_today"], d["total_premium_today"], d["net_premium_today"], d["avg_volume_30d"]),
                         (150_000, 25_000_000, 15_000_000, 100_000))
        self.assertAlmostEqual(d["put_call_ratio"], 0.5)      # contracts, like the call and put counts beside it
        self.assertAlmostEqual(d["iv_rank"], 50.0)
        d = self.get("/api/uw/market_scan_score?symbol=NVDA", alerts=[alert()], volume=None, iv=None)[1]
        self.assertEqual((d["total_volume_today"], d["net_premium_today"], d["put_call_ratio"], d["iv_rank"]), (None,) * 4)

    def test_the_earnings_card_gets_the_days_options_volume(self):
        client = mock.Mock(get_client=lambda: UW())
        with mock.patch.object(od, "_UW_AVAILABLE", True), mock.patch.object(od, "_uw_client", client), \
             mock.patch.object(od, "build_weekly_range", return_value=None), \
             mock.patch.object(od, "build_earnings_ladder", return_value=None):
            fn = getattr(od.build_earnings_extra, "__wrapped__", od.build_earnings_extra)
            self.assertEqual(fn("NVDA")["options_volume"], 150_000)


class Client(unittest.TestCase):
    def setUp(self):
        self.c = uwc.UWClient("k")
        self.urls = []

        def urlopen(req, timeout=0):
            self.urls.append(req.full_url)
            r = mock.MagicMock(status=200, headers={})
            r.__enter__.return_value = r
            r.read.return_value = b'{"data": []}'
            return r
        p = mock.patch("urllib.request.urlopen", urlopen)
        p.start()
        self.addCleanup(p.stop)

    def test_the_session_and_the_iv_rank_reach_uw(self):
        self.c.flow_alerts("nvda", limit=200, newer_than="2026-12-24")
        self.c.market_flow_alerts(limit=300, newer_than="2026-12-24")
        self.c.iv_rank("nvda")
        self.assertIn("newer_than=2026-12-24", self.urls[0])
        self.assertIn("newer_than=2026-12-24", self.urls[1])
        self.assertIn("/api/stock/NVDA/iv-rank", self.urls[2])

    def test_the_cache_drops_what_has_expired_and_stays_small(self):
        # analyst polls carry a new time every call: each one stayed for good.
        now = [1_000_000.0]
        with mock.patch.object(uwc.time, "time", lambda: now[0]):
            for i in range(self.c._CACHE_MAX + 50):
                self.c.analyst_ratings(newer_than=str(i))
            self.assertLessEqual(len(self.c._cache), self.c._CACHE_MAX)
            now[0] += 3600
            for i in range(60):
                self.c.analyst_ratings(newer_than=f"b{i}")
            self.assertLessEqual(len(self.c._cache), self.c._CACHE_MAX)
            n = len(self.urls)
            self.c.analyst_ratings(newer_than="b59")
        self.assertEqual(len(self.urls), n)             # the newest is still there


if __name__ == "__main__":
    unittest.main()
