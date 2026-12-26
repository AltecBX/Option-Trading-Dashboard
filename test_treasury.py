"""test_treasury.py (v5.51) — the Treasuries tab's own arithmetic: CPI by
calendar month, the yield curve when this year's file cannot be read, and how
long a failure is kept. No network. Run:  python3 -m unittest test_treasury
"""
import os
import time
import unittest
from datetime import date, datetime, timedelta, timezone

os.environ.setdefault("JERRY_NO_NET", "1")

import treasury as T


class _Base(unittest.TestCase):
    def setUp(self):
        self.saved = {k: getattr(T, k, None) for k in
                      ("_et_now", "_fred_series", "_curve_year", "_cpi_reactions", "_CURVE_GOOD", "_YF_OK")}
        T._CACHE.clear()
        T._CURVE_GOOD = []

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(T, k, v)
        T._CACHE.clear()

    def today(self, day):
        T._et_now = lambda: datetime.fromisoformat(day + "T12:00:00").replace(tzinfo=timezone.utc)

    def left(self, key):
        return T._CACHE[key][0] - time.time()


def cpi(skip=("2025-10",), last="2026-10", step=1.002):
    """An index growing 0.2% a month since 2018, FRED's way: a month that was
    never published is not in the list."""
    out, y, m, v = [], 2018, 1, 100.0
    while f"{y}-{m:02d}" <= last:
        if f"{y}-{m:02d}" not in skip:
            out.append((f"{y}-{m:02d}-01", v))
        v *= step
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


class TestCpiByCalendarMonth(_Base):
    """BLS never published October 2025. Counting twelve readings back made
    every year-over-year from November 2025 to October 2026 thirteen months."""
    YEAR = round((1.002 ** 12 - 1) * 100, 2)

    def rows(self, **k):
        T._fred_series = lambda sid, *a, **kw: cpi(**k)
        T._cpi_reactions = lambda *a: {}
        out = T.get_inflation()
        return {r["key"]: r for r in out["rows"]}, out["charts"]

    def test_a_year_is_twelve_months(self):
        rows, charts = self.rows(last="2026-09")
        self.assertEqual(self.YEAR, rows["core"]["yoy"])
        self.assertEqual({self.YEAR}, {p["v"] for p in charts["headline_yoy"]})

    def test_a_month_with_no_year_ago_reading_has_no_yoy(self):
        rows, charts = self.rows(last="2026-10")
        self.assertIsNone(rows["core"]["yoy"])
        self.assertEqual(self.YEAR, rows["core"]["yoy_prev"])
        self.assertEqual(0.2, rows["core"]["mom"])
        self.assertNotIn("2026-10", [p["d"] for p in charts["core_yoy"]])

    def test_the_month_after_the_gap_has_no_mom(self):
        rows, charts = self.rows(last="2025-11")
        self.assertIsNone(rows["headline"]["mom"], "it is a two-month change")
        self.assertEqual(self.YEAR, rows["headline"]["yoy"])
        self.assertAlmostEqual((1.002 ** 12 - 1) * 100, rows["core"]["ann3m"], places=2)
        self.assertEqual({0.2}, {p["v"] for p in charts["core_mom"]})

    def test_no_reaction_day_without_a_release(self):
        self.assertNotIn("2025-11-13", T.CPI_SCHEDULE["2025"])
        self.assertIn("2025-12-18", T.CPI_SCHEDULE["2025"])

    def test_the_reaction_table_does_not_call_two_months_one(self):
        self.today("2026-01-05")
        T._fred_series = lambda sid, *a, **kw: cpi(last="2025-11") if sid.startswith("CP") else []
        T._YF_OK = False
        rows = {r["date"]: r for r in T._cpi_reactions()["rows"]}
        self.assertIsNone(rows["2025-12-18"]["core_mom"])
        self.assertIsNone(rows["2025-12-18"]["class"])
        self.assertEqual(0.2, rows["2025-10-24"]["core_mom"])


class TestTheCurve(_Base):
    def files(self, **years):
        """{year: last day of its file, or None when it cannot be read}"""
        def read(y):
            last = years.get(f"y{y}")
            if not last:
                return None
            d = date.fromisoformat(last)
            return [{"date": (d - timedelta(days=i)).isoformat(), "10Y": 4.0, "3M": 3.5} for i in (2, 1, 0)]
        T._curve_year = read

    def again(self):
        T._CACHE.clear()
        return T._curve_history()

    def test_this_years_file_missing_is_not_last_december(self):
        self.today("2026-06-15")
        self.files(y2024="2024-12-31", y2025="2025-12-31")
        self.assertEqual([], T._curve_history())
        self.assertIsNone(T.ten_year())
        self.assertLessEqual(self.left("curve_hist"), 121, "asked again soon")

    def test_the_last_good_curve_stands_in(self):
        self.today("2026-06-15")
        self.files(y2024="2024-12-31", y2025="2025-12-31", y2026="2026-06-12")
        self.assertEqual("2026-06-12", self.again()[-1]["date"])
        self.files(y2024="2024-12-31", y2025="2025-12-31")
        self.assertEqual("2026-06-12", self.again()[-1]["date"])
        self.today("2026-06-25")
        self.assertEqual([], self.again(), "until it is a week old")

    def test_the_first_days_of_january(self):
        self.today("2027-01-04")
        self.files(y2025="2025-12-31", y2026="2026-12-31")
        self.assertEqual("2026-12-31", T._curve_history()[-1]["date"])


class TestFailuresAreAskedAgain(_Base):
    def test_a_payload_that_says_it_failed(self):
        T._cached("a", 43200, lambda: {"ok": False, "rows": []})
        self.assertLessEqual(self.left("a"), 121)

    def test_a_payload_with_a_part_missing(self):
        T._cached("a", 43200, lambda: {"ok": True, "rows": [{"ok": True}, {"ok": False}]})
        self.assertLessEqual(self.left("a"), 901)

    def test_an_answer_stands(self):
        T._cached("a", 43200, lambda: {"ok": True, "rows": [{"ok": True}]})
        self.assertGreater(self.left("a"), 43000)


if __name__ == "__main__":
    unittest.main()
