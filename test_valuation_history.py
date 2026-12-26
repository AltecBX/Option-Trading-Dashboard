"""test_valuation_history.py (v5.49) — Priced for Perfection's trailing
EV/sales history: each day's market cap on one split basis, and each day's
net debt from the balance sheet it had. Stubbed Yahoo and SEC; no network.
Run:  python3 -m unittest test_valuation_history
"""
import os
import unittest

os.environ.setdefault("JERRY_NO_NET", "1")

import pandas as pd

import fundamentals
import perfection_data as pdm
import share_history

N = 750                        # three years of trading days
IDX = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=N)
SPLIT = IDX[-120]              # a ten-for-one split six months ago
DAY = lambda ts: ts.strftime("%Y-%m-%d")


def closes():
    """Split-adjusted closes, as Yahoo's auto_adjust=False gives them: 100,
    with a wiggle."""
    return [100.0 * (1 + 0.01 * ((-1) ** i)) for i in range(N)]


def income():
    """Twelve quarters of revenue 25B and net income 5B: TTM 100B and 20B."""
    cols = pd.date_range(end=IDX[-1], periods=13, freq="QE")[:-1]
    return pd.DataFrame([[25e9] * 12, [5e9] * 12], index=["Total Revenue", "Net Income"], columns=cols)


class Ticker:
    def __init__(self, shares, splits):
        self._shares, self.splits = shares, splits
        self.quarterly_income_stmt = income()

    def history(self, **k):
        return pd.DataFrame({"Close": closes()}, index=IDX)

    def get_shares_full(self, **k):
        return self._shares


AS_REPORTED = pd.Series([1e9, 10e9], index=[IDX[0], SPLIT])     # a tenth before the split
ADJUSTED = pd.Series([10e9] * 3, index=[IDX[0], SPLIT, IDX[-90]])  # already on today's basis
SPLITS = pd.Series([10.0], index=[SPLIT])


class _Base(unittest.TestCase):
    def setUp(self):
        pdm._CACHE.clear()
        self.saved = (pdm._yft, share_history.get, fundamentals.company_facts)
        self.tk = Ticker(AS_REPORTED, SPLITS)
        pdm._yft = lambda sym: self.tk
        self.hist = {"ok": True, "status": "unsupported", "reason": "test"}
        share_history.get = lambda sym, wait=3.0: self.hist
        self.facts = None
        fundamentals.company_facts = lambda sym, *a, **k: self.facts

    def tearDown(self):
        pdm._yft, share_history.get, fundamentals.company_facts = self.saved
        pdm._CACHE.clear()

    def run_it(self, fund=None):
        issues = []
        out = pdm._valuation_history("TEST", fund or {"net_debt": 0.0}, issues)
        self.assertEqual([], issues)
        return out


class TestOneSplitBasis(_Base):
    def test_yahoos_counts_are_put_on_todays_split_basis(self):
        # Before the fix: split-adjusted prices times as-reported counts put
        # the market cap ten times too low before the split (Nvidia, June 2024).
        out = self.run_it()
        self.assertAlmostEqual(10.0, out["evs_current_trailing"], delta=0.2)
        self.assertLess(abs(out["evs_expansion_180d_pct"]), 5, "no step at the split")
        self.assertIn("today's split basis", out["note"])

    def test_a_count_on_the_new_basis_dated_just_before_the_split(self):
        # Nvidia: Yahoo has 24.6B on 2024-06-08, two days before the split
        # of 2024-06-10, and 2.56B on 2024-05-31.
        self.tk = Ticker(pd.Series([1e9, 10e9, 10e9], index=[IDX[0], SPLIT - pd.Timedelta(days=2), SPLIT]), SPLITS)
        out = self.run_it()
        self.assertLess(abs(out["evs_expansion_180d_pct"]), 5, "no step at the split")
        self.assertAlmostEqual(10.0, out["evs_current_trailing"], delta=0.2)

    def test_counts_already_on_todays_basis_are_left_alone(self):
        self.tk = Ticker(ADJUSTED, SPLITS)
        out = self.run_it()
        self.assertLess(abs(out["evs_expansion_180d_pct"]), 5, "not multiplied a second time")
        self.assertAlmostEqual(10.0, out["evs_current_trailing"], delta=0.2)

    def test_the_filed_counts_come_first(self):
        self.tk = Ticker(pd.Series([1.0], index=[IDX[0]]), SPLITS)     # nonsense if used
        one = {"as_of": DAY(IDX[0]), "shares": 10e9, "form": "10-K"}
        self.hist = {"ok": True, "status": "ok", "max_age_days": 10000, "points": [one], "latest": one,
                     "price_check": {"closes": [[DAY(IDX[i]), c] for i, c in enumerate(closes()) if i % 21 == 0]}}
        out = self.run_it()
        self.assertAlmostEqual(10.0, out["evs_current_trailing"], delta=0.2)
        self.assertIn("filed", out["note"])

    def test_a_share_history_still_being_read_is_not_kept_a_day(self):
        self.hist = {"ok": True, "status": "building", "reason": "Reading."}
        self.run_it()
        self.assertLessEqual(pdm._CACHE["shares:TEST"][2], 900, "asked again once the filed counts are in")


class TestCountsAroundTheSplitDay(unittest.TestCase):
    """v5.51, from PR #429, which measured 17 tickers. Yahoo's counts within a
    few days of a split carry either basis: Walmart, Chipotle, Interactive
    Brokers and Amphenol still list the OLD count ON the split day, and the
    v5.49 rule read that as "no step, already adjusted" and left every
    earlier market cap short by the ratio."""

    BEFORE = [("2026-05-04", 1.00e9), ("2026-06-01", 1.01e9), ("2026-07-01", 1.00e9)]
    AFTER = [("2026-07-20", 10.0e9), ("2026-08-10", 10.1e9)]
    SPLIT = [("2026-07-15", 10.0)]

    def counts(self, near, splits=None):
        return dict(pdm._split_adjusted(self.BEFORE + near + self.AFTER, splits or self.SPLIT))

    def assertLevel(self, got, level=10.0e9):
        for d, v in got.items():
            self.assertAlmostEqual(1.0, v / level, delta=0.05, msg=f"{d}: {v:,.0f}")

    def test_the_old_count_on_the_split_day(self):
        got = self.counts([("2026-07-15", 1.00e9)])
        self.assertLevel(got)
        self.assertEqual(6, len(got))

    def test_the_new_count_two_days_early(self):
        self.assertLevel(self.counts([("2026-07-13", 10.0e9), ("2026-07-15", 10.0e9)]))

    def test_both_kinds_of_noise_at_once(self):
        self.assertLevel(self.counts([("2026-07-13", 10.0e9), ("2026-07-14", 1.0e9),
                                      ("2026-07-15", 1.0e9), ("2026-07-16", 10.0e9)]))

    def test_a_count_on_neither_basis_is_dropped(self):
        # Interactive Brokers, 2025-06-19: 749M against 1.69B either side.
        got = self.counts([("2026-07-16", 4.4e9)])
        self.assertNotIn("2026-07-16", got)
        self.assertLevel(got)

    def test_a_reverse_split(self):
        pts = [("2026-05-04", 5.0e9), ("2026-07-01", 5.0e9), ("2026-07-15", 5.0e9),
               ("2026-07-28", 0.5e9), ("2026-08-20", 0.5e9)]
        self.assertLevel(dict(pdm._split_adjusted(pts, [("2026-07-15", 0.1)])), 0.5e9)

    def test_a_split_this_week_with_no_new_count_yet(self):
        pts = self.BEFORE + [("2026-07-15", 1.0e9)]
        self.assertLevel(dict(pdm._split_adjusted(pts, self.SPLIT)))

    def test_a_feed_already_adjusted_is_left_alone(self):
        pts = [(d, v * 10) for d, v in self.BEFORE] + [("2026-07-15", 10.0e9)] + self.AFTER
        self.assertLevel(dict(pdm._split_adjusted(pts, self.SPLIT)))


class TestThreeYearsMeansThreeYears(_Base):
    """v5.51: Yahoo has five or six quarters, so two or three twelve-month
    totals: a percentile "of its own 3y history" was of the last six months."""

    def quarters(self, revenue=25e9, income=5e9):
        """Four years of SEC quarters, each filed 35 days after it ends."""
        ends = pd.date_range(end=IDX[-1] - pd.Timedelta(days=40), periods=18, freq="QE")
        def rows(v):
            return {"units": {"USD": [
                {"start": DAY(a + pd.Timedelta(days=1)), "end": DAY(b), "val": v, "form": "10-Q",
                 "filed": DAY(b + pd.Timedelta(days=35))} for a, b in zip(ends, ends[1:])]}}
        return ends[1:], {"facts": {"us-gaap": {"Revenues": rows(revenue), "NetIncomeLoss": rows(income)}}}

    def six(self, ends, revenue=25e9, income=5e9):
        self.tk.quarterly_income_stmt = pd.DataFrame(
            [[revenue] * 6, [income] * 6], index=["Total Revenue", "Net Income"], columns=ends[-6:])

    def test_the_filings_fill_the_three_years(self):
        ends, self.facts = self.quarters()
        self.six(ends)
        out = self.run_it()
        self.assertEqual(N, out["evs_series_n"])
        self.assertEqual(3.0, out["evs_hist_years"])
        self.assertIsNotNone(out["evs_hist_pctile"])
        self.assertIsNotNone(out["pe_hist_pctile"])

    def test_yahoo_alone_is_too_short_for_a_percentile(self):
        ends, _ = self.quarters()
        self.six(ends)
        out = self.run_it()
        self.assertLess(out["evs_series_n"], 250)
        self.assertIsNone(out["evs_hist_pctile"])
        self.assertIsNone(out["pe_hist_pctile"])
        self.assertAlmostEqual(10.0, out["evs_current_trailing"], delta=0.2)

    def test_filings_that_measure_something_else_are_not_mixed_in(self):
        ends, self.facts = self.quarters(revenue=15e9)
        self.six(ends)
        self.assertLess(self.run_it()["evs_series_n"], 250)

    def test_a_loss_today_has_no_pe_percentile(self):
        ends, self.facts = self.quarters()
        self.six(ends)
        rows = self.facts["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"]
        rows[-1]["val"] = -40e9
        self.tk.quarterly_income_stmt.loc["Net Income", ends[-1]] = -40e9
        out = self.run_it()
        self.assertIsNone(out.get("pe_hist_pctile"), "the last P/E was before the loss")
        self.assertIsNotNone(out["evs_hist_pctile"])

    def test_a_failed_read_is_asked_again_soon(self):
        self.tk.history = lambda **k: None
        self.assertEqual({}, pdm._valuation_history("TEST", {"net_debt": 0.0}, []))
        self.assertLessEqual(pdm._CACHE["shares:TEST"][2], 900, "was kept for a day")


class TestAForeignFiler(_Base):
    """v5.51: Taiwan Semiconductor reports in Taiwan dollars, 32 to the US
    dollar; its shares and market value are in US dollars."""
    INFO = {"marketCap": 1e12, "enterpriseValue": 11.5e12, "currency": "USD", "financialCurrency": "TWD",
            "totalDebt": 1.6e12, "totalCash": 4.8e12, "enterpriseToRevenue": 2.3, "ebitda": 1.6e12}

    def setUp(self):
        super().setUp()
        self.rates = pd.DataFrame({"Close": [1 / 32.0] * N}, index=IDX)
        self.tk.info = dict(self.INFO)
        cols = self.tk.quarterly_income_stmt.columns
        self.tk.quarterly_income_stmt = pd.DataFrame(
            [[25e9 * 32] * 12, [5e9 * 32] * 12], index=["Total Revenue", "Net Income"], columns=cols)
        self.tk.quarterly_cashflow = pd.DataFrame(
            [[7e9 * 32] * 12, [-2e9 * 32] * 12], index=["Operating Cash Flow", "Capital Expenditure"], columns=cols)
        self.tk.quarterly_balance_sheet = self.tk.income_stmt = self.tk.cashflow = pd.DataFrame()
        self.tk.recommendations = self.tk.upgrades_downgrades = None
        fx = type("FX", (), {"history": lambda _s, **k: self.rates})()
        pdm._yft = lambda sym: fx if sym == "TWDUSD=X" else self.tk

    def fund(self):
        return pdm._fundamentals("TEST", [])

    def test_its_statements_are_put_in_dollars(self):
        f = self.fund()
        self.assertAlmostEqual(100e9, f["revenue_ttm"], delta=1)
        self.assertAlmostEqual(20e9, f["fcf_ttm"], delta=1)
        self.assertAlmostEqual(-100e9, f["net_debt"], delta=1)
        self.assertAlmostEqual(0.9e12, f["enterprise_value"], delta=1)
        self.assertAlmostEqual(9.0, f["ev_to_revenue"])
        self.assertAlmostEqual(18.0, f["ev_to_ebitda"])
        self.assertAlmostEqual(0.20, f["fcf_margin_ttm"])

    def test_its_history_is_in_dollars(self):
        out = self.run_it(self.fund())
        self.assertAlmostEqual(9.0, out["evs_current_trailing"], delta=0.2)

    def test_without_a_rate_nothing_is_mixed(self):
        self.rates = None
        f = self.fund()
        for k in ("revenue_ttm", "fcf_ttm", "net_debt", "enterprise_value", "ev_to_revenue", "ev_to_ebitda"):
            self.assertIsNone(f[k], k)
        self.assertIsNone(pdm._valuation_history("TEST", f, []).get("evs_current_trailing"))

    def test_a_us_filer_is_untouched(self):
        self.tk.info["financialCurrency"] = "USD"
        f = self.fund()
        self.assertEqual(11.5e12, f["enterprise_value"])
        self.assertEqual(100e9 * 32, f["revenue_ttm"])


class TestSurprises(_Base):
    def test_a_small_surprise_is_already_a_percentage(self):
        # Taiwan Semiconductor, January 2025: 2.24 against 2.22, Yahoo says 0.68.
        self.tk.get_earnings_dates = lambda limit=0: pd.DataFrame(
            {"EPS Estimate": [2.22], "Reported EPS": [2.24], "Surprise(%)": [0.68]},
            index=pd.to_datetime(["2025-01-16 05:00"]).tz_localize("America/New_York"))
        self.assertEqual(0.68, pdm._estimates("TEST", [])["events"][0]["surprise_pct"])


class TestNetDebtEachDay(_Base):
    def _sec(self, rows):
        def tag(value):
            return {"units": {"USD": [{"end": d, "val": value(v), "filed": d, "form": "10-Q"} for d, v in rows]}}
        return {"facts": {"us-gaap": {"LongTermDebtNoncurrent": tag(lambda v: v),
                                      "CashAndCashEquivalentsAtCarryingValue": tag(lambda v: 0.0)}}}

    def test_each_day_has_the_debt_it_had(self):
        # The company borrows as much as it is worth four months ago: its EV
        # doubled then. Held at the latest value, the history never moved.
        borrowed = IDX[-85]
        quarters = [IDX[i] for i in range(0, N, 63)] + [borrowed]
        self.facts = self._sec(sorted((DAY(q), 1000e9 if q >= borrowed else 0.0) for q in quarters))
        out = self.run_it({"net_debt": 1000e9})
        self.assertGreater(out["evs_expansion_180d_pct"], 80, "EV doubled when the debt came")
        self.assertIn("SEC balance sheet", out["note"])

    def test_a_stale_sec_history_holds_yahoos_latest(self):
        self.facts = self._sec([(DAY(IDX[0]), 5e9), (DAY(IDX[300]), 5e9)])
        out = self.run_it({"net_debt": 1000e9})
        self.assertLess(abs(out["evs_expansion_180d_pct"]), 5)
        self.assertIn("held at Yahoo's latest", out["note"])

    def test_debt_dropped_from_the_standard_fields_long_ago_is_not_net_cash(self):
        # Deere: long-term debt last tagged in 2022, cash on every sheet.
        self.facts = self._sec([(DAY(q), 0.0) for q in IDX[::63]])
        gaap = self.facts["facts"]["us-gaap"]
        gaap["LongTermDebtNoncurrent"] = {"units": {"USD": [
            {"end": "2020-06-30", "val": 900e9, "filed": "2020-08-01", "form": "10-Q"}]}}
        self.assertIn("held at Yahoo's latest", self.run_it({"net_debt": 1000e9})["note"])


if __name__ == "__main__":
    unittest.main()
