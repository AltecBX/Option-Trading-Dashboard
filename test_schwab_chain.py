"""test_schwab_chain.py (v5.51) — Schwab writes -999 where it cannot compute
a volatility or a greek. That is a missing number, not an IV of -999%: the
Expected Move card read it as "vol is priced cheap — favors buying options".

Run:  python3 test_schwab_chain.py
"""

import http.client
import json
import os
import random
import tempfile
import threading
import unittest
from datetime import date, timedelta
from http.server import ThreadingHTTPServer
from unittest import mock

os.environ.setdefault("JERRY_NO_NET", "1")
os.environ.setdefault("JERRY_DATA_DIR", tempfile.mkdtemp(prefix="jerry_chain_"))
os.environ.pop("API_KEY", None)
os.environ.pop("ORIGIN_SECRET", None)

import market_calendar as mc  # noqa: E402
import options_dashboard as od  # noqa: E402
from schwab_client import SchwabClient  # noqa: E402


def setUpModule():      # when the tests run, not when the file loads: test_time_travel moves the clock between
    global TODAY, EXP
    TODAY = date.today()
    EXP = (TODAY + timedelta(days=6)).isoformat()


GREEKS = ("delta", "theta", "gamma", "vega")


def raw_chain(call_vol=30.0, call_greek=0.5, put_vol=30.0):
    def leg(vol, g):
        return [{"bid": 1.5, "ask": 1.7, "last": 1.6, "totalVolume": 10, "openInterest": 500,
                 "volatility": vol, "delta": g, "theta": g, "gamma": g, "vega": g, "symbol": "X"}]
    return {"symbol": "XYZ", "status": "SUCCESS", "underlying": {"last": 100.0},
            "callExpDateMap": {EXP + ":6": {"100.0": leg(call_vol, call_greek)}},
            "putExpDateMap": {EXP + ":6": {"100.0": leg(put_vol, -0.5)}}}


def call_row(**k):
    return SchwabClient._normalize_chain(raw_chain(**k))["chains"][EXP]["calls"][0]


class NoVolatilityNoDelta(unittest.TestCase):
    """Without an IV the delta was filled in as 0.50, whatever the strike."""

    def test_the_backfill(self):
        k = dict(r=0.04, q=0.0)
        for iv in (0.0, None):
            self.assertIsNone(od._delta_from_iv(100.0, 160.0, 0.02, iv, "call", **k))
        self.assertAlmostEqual(0.5, od._delta_from_iv(100.0, 100.0, 0.02, 0.30, "call", **k), delta=0.03)
        self.assertLess(od._delta_from_iv(100.0, 160.0, 0.02, 0.30, "call", **k), 0.01)

    def test_the_page_chain_says_missing(self):
        exp = mc.weekly_expiry(mc.expiry_friday(TODAY + timedelta(days=7))).isoformat()
        raw = json.loads(json.dumps(raw_chain(call_vol=-999.0, call_greek=-999.0)).replace(EXP, exp))
        sc = mock.Mock(); sc.get_option_chain.return_value = SchwabClient._normalize_chain(raw)
        with mock.patch.object(od, "_schwab", return_value=sc):
            calls = od.load_option_chain("XYZ", TODAY, exp)[0]
        self.assertEqual(100.0, calls[0]["strike"])
        self.assertIsNone(calls[0]["delta"])


class NobodyIsBidding(unittest.TestCase):
    """The reprice panel gave a strike without a bid 97% of an old trade."""

    def test_the_quote_rule(self):
        self.assertEqual({"bid": 0, "ask": 0.05, "quote_est": False, "last": 1.2}, od._leg_quote(0, 0.05, 1.2))
        est = od._leg_quote(0, 0, 2.0)
        self.assertEqual((1.94, 2.06, True), (est["bid"], est["ask"], est["quote_est"]))
        self.assertEqual({"bid": 1.0, "ask": 1.2, "quote_est": False, "last": 1.1}, od._leg_quote(1.0, 1.2, 0))

    def test_the_reprice_panel_and_the_single_quote(self):
        raw = raw_chain()
        leg = raw["callExpDateMap"][EXP + ":6"]["100.0"][0]
        leg.update(bid=0, ask=0.10, last=3.0)
        sc = mock.Mock(); sc.get_option_chain.return_value = SchwabClient._normalize_chain(raw)
        with mock.patch.object(od, "_schwab", return_value=sc), mock.patch.object(od, "_greek_inputs", return_value=(0.04, 0.0)):
            row = od._reprice_week_chains("XYZ")["chains"][EXP]["calls"][0]
        self.assertEqual((0, 0.10), (row["bid"], row["ask"]))
        with mock.patch.object(od, "load_option_chain", return_value=([row], [], EXP, [EXP])):
            self.assertEqual(0.05, od._live_contract_mid("XYZ", 100.0, "call", EXP)["mid"])


class Normalize(unittest.TestCase):
    def test_a_marker_is_a_missing_number(self):
        for bad in (-999.0, -999, "-999.0", "NaN", float("nan"), float("inf"), None, "", 0):
            with self.subTest(bad):
                row = call_row(call_vol=bad, call_greek=-999.0)
                self.assertIsNone(row["iv"])
                for g in GREEKS:
                    self.assertIsNone(row[g], g)
                self.assertEqual((row["bid"], row["ask"], row["openInterest"]), (1.5, 1.7, 500))

    def test_real_numbers_pass_through(self):
        row = call_row(call_vol=142.5, call_greek=0.0)
        self.assertAlmostEqual(row["iv"], 1.425)
        self.assertEqual([row[g] for g in GREEKS], [0.0] * 4)
        self.assertEqual(call_row(call_vol="30.0", call_greek=-0.5)["delta"], -0.5)
        self.assertAlmostEqual(call_row(call_vol="30.0")["iv"], 0.30)


class OnThePage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), od.DashboardHandler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def get(self, path, raw):
        rng, px, bars = random.Random(1), 100.0, []
        for i in range(300):
            px *= 1 + rng.gauss(0, 0.018)
            bars.append({"date": (TODAY - timedelta(days=300 - i)).isoformat(), "open": px,
                         "high": px * 1.01, "low": px * 0.99, "close": px, "volume": 1})

        class Schwab:
            def is_configured(self): return True
            def get_quote(self, s): return {"last": 100.0, "high": 101, "low": 99, "close_prev": 100.0}
            def get_option_chain(self, s, **k): return SchwabClient._normalize_chain(raw)
            def get_price_history(self, s, days=0): return bars
        with mock.patch.object(od, "_get_schwab_client", lambda: Schwab()), \
             mock.patch.object(od, "_em_history_prev_and_save", return_value=None), \
             mock.patch.object(od.DashboardHandler, "log_message", lambda *a: None):
            c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=30)
            c.request("GET", path)
            r = c.getresponse()
            out = json.loads(r.read())
            c.close()
        return out

    def test_expected_move_reads_the_side_schwab_could_price(self):
        want = self.get(f"/api/expected_move?symbol=XYZ&expiry={EXP}", raw_chain())
        # A second symbol, so no cached answer can stand in.
        got = self.get(f"/api/expected_move?symbol=XYZ2&expiry={EXP}", raw_chain(call_vol=-999.0, call_greek=-999.0))
        self.assertAlmostEqual(got["em"]["iv"], 0.30)
        self.assertEqual(got["summary"]["vol_state"], want["summary"]["vol_state"])
        self.assertNotIn("cheap", got["summary"]["headline"])

    def test_option_quote_has_no_marker_and_carries_the_open_interest(self):
        path = f"/api/option_quote?symbol=XYZ&exp={EXP}&strike=100&type=call"
        got = self.get(path, raw_chain(call_vol=-999.0, call_greek=-999.0))
        self.assertTrue(got["found"])
        self.assertEqual((got["delta"], got["theta"], got["iv"], got["mid"]), (None, None, None, 1.6))
        self.assertEqual(got["open_interest"], 500)


if __name__ == "__main__":
    unittest.main()
