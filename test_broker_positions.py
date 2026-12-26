"""test_broker_positions.py (v5.51) — reading the Schwab account: every option
and fund comes through as Schwab really describes them, and a call that
failed is an error, never an empty account.

Run:  python3 test_broker_positions.py
"""

import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

os.environ.setdefault("JERRY_NO_NET", "1")
os.environ.setdefault("JERRY_DATA_DIR", tempfile.mkdtemp(prefix="jerry_broker_"))
os.environ.pop("API_KEY", None)
os.environ.pop("ORIGIN_SECRET", None)

import options_dashboard as od  # noqa: E402
from schwab_client import SchwabClient  # noqa: E402


def pos(qty, **inst):
    return {"longQuantity": max(qty, 0), "shortQuantity": max(-qty, 0), "averagePrice": 2.5, "instrument": inst}


def option(symbol, qty=-1, **k):
    """The Trader API's option instrument: the strike and the expiry are only
    in the symbol."""
    return pos(qty, assetType="OPTION", symbol=symbol, type="VANILLA", **k)


def read(*positions):
    return SchwabClient.normalize_positions({"securitiesAccount": {"positions": list(positions)}})


class Parsing(unittest.TestCase):
    def test_options_are_read_from_the_occ_symbol(self):
        for sym, want in (
                ("NVDA  270115C00200000", ("NVDA", "call", 200.0, "2027-01-15")),
                ("F     270115P00012500", ("F", "put", 12.5, "2027-01-15")),
                ("GOOGL 261231C00180000", ("GOOGL", "call", 180.0, "2026-12-31")),
                ("SPXW  270104P05900000", ("SPXW", "put", 5900.0, "2027-01-04")),
                ("AAPL1 270115C00200000", ("AAPL1", "call", 200.0, "2027-01-15")),
                ("BRK/B 270115C00450000", ("BRK/B", "call", 450.0, "2027-01-15")),
                ("SIRI  270115C00002125", ("SIRI", "call", 2.125, "2027-01-15")),
                ("ABCDEF270115C00010000", ("ABCDEF", "call", 10.0, "2027-01-15")),
                ("NVDA270115C00200000", ("NVDA", "call", 200.0, "2027-01-15"))):
            with self.subTest(sym):
                p, = read(option(sym))
                self.assertEqual((p["ticker"], p["type"], p["strike"], p["expiration"]), want)
                self.assertEqual((p["qty"], p["contracts"], p["entryPrice"]), (-1, 1, 2.5))

    def test_schwabs_own_fields_still_win(self):
        p, = read(option("SPXW  270104P05900000", putCall="PUT", underlyingSymbol="$SPX",
                         strikePrice=5900.0, expirationDate="2027-01-04T00:00:00.000Z"))
        self.assertEqual((p["ticker"], p["strike"], p["expiration"]), ("$SPX", 5900.0, "2027-01-04"))

    def test_a_symbol_that_is_not_an_option_is_left_out(self):
        for sym in ("NVDA", "", None, "NVDA  271315C00200000", "NVDA  270115X00200000", "NVDA  270115C0020000"):
            self.assertEqual(read(option(sym, putCall="CALL", underlyingSymbol="NVDA")), [], sym)

    def test_an_etf_is_a_stock_position(self):
        p, = read(pos(200, assetType="COLLECTIVE_INVESTMENT", symbol="SMH", type="EXCHANGE_TRADED_FUND"))
        self.assertEqual((p["ticker"], p["type"], p["qty"]), ("SMH", "stock", 200))
        self.assertEqual(read(pos(5, assetType="MUTUAL_FUND", symbol="SWPPX")), [])


class Routes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), od.DashboardHandler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        test = self
        self.accounts = [{"accountNumber": "00001111", "hashValue": "H1"},
                         {"accountNumber": "00002222", "hashValue": "H2"}]
        held = {"H1": [pos(100, assetType="EQUITY", symbol="AMD")], "H2": [option("NVDA  270115C00200000")]}
        self.held = {h: {"securitiesAccount": {"positions": p}} for h, p in held.items()}

        class Schwab:
            def is_configured(self): return True
            def get_account_numbers(self): return test.accounts
            def get_account_positions(self, h): return test.held[h]
        for p in (mock.patch.object(od, "_get_schwab_client", lambda: Schwab()),
                  mock.patch.object(od, "_OWNED_CACHE", None),
                  mock.patch.object(od.DashboardHandler, "log_message", lambda *a: None)):
            p.start()
            self.addCleanup(p.stop)

    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=30)
        c.request("GET", path)
        r = c.getresponse()
        out = r.status, json.loads(r.read())
        c.close()
        return out

    def assertFailed(self, path, absent):
        status, d = self.get(path)
        self.assertEqual(status, 502, d)
        self.assertIn("Schwab did not answer", d["error"])
        self.assertNotIn(absent, d)

    def test_an_answered_call(self):
        self.assertEqual(self.get("/api/broker/accounts")[1]["count"], 2)
        self.assertEqual(self.get("/api/broker/positions?account_hash=H2")[1]["count"], 1)
        self.assertEqual(self.get("/api/broker/owned"), (200, {"configured": True, "symbols": ["AMD", "NVDA"]}))

    def test_an_account_with_nothing_in_it_is_not_an_error(self):
        self.held["H1"] = {"securitiesAccount": {"type": "MARGIN"}}
        self.assertEqual(self.get("/api/broker/positions?account_hash=H1"),
                         (200, {"configured": True, "positions": [], "count": 0}))

    def test_a_failed_account_list_is_an_error(self):
        self.accounts = None
        self.assertFailed("/api/broker/accounts", "accounts")
        self.assertFailed("/api/broker/owned", "symbols")

    def test_failed_positions_are_an_error(self):
        self.held["H2"] = None
        self.assertFailed("/api/broker/positions?account_hash=H2", "positions")

    def test_one_account_that_fails_does_not_unmark_what_it_holds(self):
        self.held["H2"], kept = None, self.held["H2"]
        # Half an answer would drop NVDA from the highlights for five minutes.
        self.assertFailed("/api/broker/owned", "symbols")
        self.held["H2"] = kept
        self.assertEqual(self.get("/api/broker/owned")[1]["symbols"], ["AMD", "NVDA"])


if __name__ == "__main__":
    unittest.main()
