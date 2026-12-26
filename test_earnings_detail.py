"""test_earnings_detail.py (v5.51) — the earnings card compares one quarter
with itself.

For days after a report Yahoo's newest income statement is still the quarter
before, and its analyst calendar has already moved to the next report. The
card subtracted one from the other: Nike "beat" by 11% with August's revenue
against March's estimate.
Run:  python3 -m unittest test_earnings_detail
"""
import os
import unittest
from datetime import date
from unittest import mock

os.environ.setdefault("JERRY_NO_NET", "1")

import pandas as pd

import options_dashboard as od


class Yahoo:
    """Nike as Yahoo gave it on 2026-12-26: reported December 17."""
    quarters = {"2026-08-31": 11.213e9, "2026-05-31": 10.972e9}
    calendar = {"Earnings Date": [date(2027, 3, 30)], "Revenue Average": 10.10e9, "Earnings Average": 0.24}
    events = [("2027-03-30 16:00", 0.24, None, None), ("2026-12-17 16:00", 0.37, 0.41, 10.8),
              ("2026-10-01 16:00", 0.27, 0.49, 81.0)]
    down = False

    def __init__(self, _sym):
        pass

    def get_earnings_dates(self, limit=16):
        if type(self).down:
            raise RuntimeError("Too Many Requests")
        e = self.events
        return pd.DataFrame({"EPS Estimate": [x[1] for x in e], "Reported EPS": [x[2] for x in e],
                             "Surprise(%)": [x[3] for x in e]},
                            index=pd.DatetimeIndex([x[0] for x in e]).tz_localize("America/New_York"))

    @property
    def quarterly_income_stmt(self):
        return pd.DataFrame({pd.Timestamp(d): [v] for d, v in self.quarters.items()}, index=["Total Revenue"])


def detail(when, **attrs):
    with mock.patch.object(od.yf, "Ticker", type("Tk", (Yahoo,), attrs)):
        return od._earnings_detail.__wrapped__("NKE", when)


class OneQuarterAgainstItself(unittest.TestCase):
    def test_just_reported_and_yahoo_is_behind(self):
        d = detail("2026-12-17")
        self.assertEqual((0.41, 0.37), (d["eps_actual"], d["eps_estimate"]))
        self.assertIsNone(d["revenue_actual"], "August's revenue is the report before")
        self.assertIsNone(d["revenue_estimate"], "March's estimate is the report after")
        self.assertIsNone(d["revenue_surprise"])

    def test_the_new_quarter_is_in_but_the_estimate_has_moved_on(self):
        d = detail("2026-12-17", quarters={"2026-11-30": 12.4e9, "2026-08-31": 11.213e9})
        self.assertEqual(12.4e9, d["revenue_actual"])
        self.assertIsNone(d["revenue_surprise"], "no miss against next quarter's estimate")

    def test_both_belong_to_this_report(self):
        d = detail("2026-12-17", quarters={"2026-11-30": 12.4e9, "2026-08-31": 11.213e9},
                   calendar={"Earnings Date": [date(2026, 12, 17)], "Revenue Average": 12.0e9})
        self.assertEqual((12.4e9, 12.0e9, 3.33), (d["revenue_actual"], d["revenue_estimate"], d["revenue_surprise"]))

    def test_an_upcoming_report_keeps_its_estimates(self):
        d = detail("2027-03-30")
        self.assertEqual((10.10e9, 0.24, None), (d["revenue_estimate"], d["eps_estimate"], d["revenue_actual"]))

    def test_a_date_yahoo_does_not_list_gets_no_other_quarters_eps(self):
        d = detail("2027-02-10", events=Yahoo.events[1:])
        self.assertIsNone(d["eps_actual"]); self.assertIsNone(d["eps_estimate"])


class AFailureIsNotKept(unittest.TestCase):
    def test_it_is_asked_again(self):
        tk = type("Tk", (Yahoo,), {"down": True})
        with mock.patch.object(od.yf, "Ticker", tk):
            self.assertIsNone(od._earnings_detail("NKE", "2026-12-17")["eps_actual"])
            tk.down = False
            self.assertEqual(0.41, od._earnings_detail("NKE", "2026-12-17")["eps_actual"],
                             "blank for six hours after one refusal")


if __name__ == "__main__":
    unittest.main()
