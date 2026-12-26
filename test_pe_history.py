"""test_pe_history.py (v5.51) — the valuation card's five-year P/E history.
Stubbed Yahoo; no network. Run:  python3 -m unittest test_pe_history
"""
import http.client
import os
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

os.environ.setdefault("JERRY_NO_NET", "1")

import pandas as pd

import options_dashboard as OD

YEARS = [pd.Timestamp(f"{y}-12-31") for y in (2025, 2024, 2023)]


class Ticker:
    def __init__(self, info, eps):
        self.info = info
        self.income_stmt = pd.DataFrame([eps], index=["Diluted EPS"], columns=YEARS)

    def history(self, **k):
        idx = pd.bdate_range("2022-12-01", "2026-06-30", tz="America/New_York")
        return pd.DataFrame({"Close": [200.0] * len(idx)}, index=idx)


class TestCurrency(unittest.TestCase):
    def years(self, info, eps):
        saved, OD.yf = OD.yf, type("YF", (), {"Ticker": staticmethod(lambda s: Ticker(info, eps))})
        try:
            return OD._valuation_history("TEST")
        finally:
            OD.yf = saved

    def test_a_us_filer(self):
        got = self.years({"currency": "USD", "financialCurrency": "USD"}, [10.0, 8.0, 5.0])
        self.assertEqual([(2023, 40.0), (2024, 25.0), (2025, 20.0)], [(y["year"], y["pe"]) for y in got])

    def test_earnings_in_another_currency_give_no_history(self):
        # Taiwan Semiconductor on Yahoo: 327.35 Taiwan dollars a share for
        # 2025, against a price in US dollars.
        self.assertEqual([], self.years({"currency": "USD", "financialCurrency": "TWD"}, [327.35, 223.35, 164.25]))

    def test_an_unknown_currency_gives_no_history(self):
        self.assertEqual([], self.years({}, [10.0, 8.0, 5.0]))


class TestAFailedReadIsAskedAgain(unittest.TestCase):
    def test_in_ten_minutes_and_a_good_one_is_kept_six_hours(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), OD.DashboardHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        asked = []

        def ask(at, years):
            def read(sym):
                asked.append(at)
                return years
            with mock.patch.object(OD, "_valuation_history", read), mock.patch.object(OD.yf, "Ticker", lambda s: Ticker({}, [])), \
                    mock.patch.object(OD.time, "time", return_value=1_800_000_000.0 + at):
                con = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=20)
                con.request("GET", "/api/valuation?symbol=ZZPE")
                self.assertEqual(200, con.getresponse().status)
                con.close()
        ask(0, [])
        ask(300, [])
        ask(700, [{"year": 2025, "pe": 20.0}])
        ask(4000, [])
        self.assertEqual([0, 700], asked)


if __name__ == "__main__":
    unittest.main()
