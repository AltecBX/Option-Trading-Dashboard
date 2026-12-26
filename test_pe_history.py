"""test_pe_history.py (v5.51) — the valuation card's five-year P/E history.
Stubbed Yahoo; no network. Run:  python3 -m unittest test_pe_history
"""
import os
import unittest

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


if __name__ == "__main__":
    unittest.main()
