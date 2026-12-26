"""test_range_scan.py (v5.51) — Range Scanner: the running week stays this
week until its last session is over.

Whenever the newest daily bar was yesterday's (every morning before the open)
the week in progress was filed as a finished one: its own low became the
"worst low", and this week's move was measured from yesterday's close.
Run:  python3 -m unittest test_range_scan
"""
import os
import unittest
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

os.environ.setdefault("JERRY_NO_NET", "1")

import numpy as np
import pandas as pd

import market_calendar as mc
import range_scan as rs

ET = ZoneInfo("America/New_York")


def frame(end):
    """Weeks that range from -2% to +2%, then a week that falls 9%."""
    idx = pd.DatetimeIndex([d for d in pd.bdate_range("2026-07-06", end) if mc.is_session(d.date())])
    last = idx[-1] - pd.Timedelta(days=idx[-1].weekday())
    rows = []
    for d in idx:
        if d < last:
            rows.append((100.0, 102.0, 98.0, 100.0))
        else:
            rows.append((100.0, 100.0, 90.0, 91.0))
    return pd.DataFrame(rows, columns=["Open", "High", "Low", "Close"], index=idx).assign(Volume=1e6)


class TheRunningWeek(unittest.TestCase):
    def at(self, end, *now):
        with mock.patch.object(rs, "_et_now", lambda: datetime(*now, tzinfo=ET)):
            return rs._symbol_row(frame(end), "DOWN", 16, False, rs._et_dow())

    def test_it_is_this_week_before_todays_bar_exists_too(self):
        same = None
        for end, now in (("2026-12-08", (2026, 12, 8, 15, 0)),       # Tuesday with today's bar
                         ("2026-12-08", (2026, 12, 9, 8, 30)),       # Wednesday before the open
                         ("2026-12-10", (2026, 12, 11, 8, 30)),      # Friday before the open
                         ("2026-12-11", (2026, 12, 11, 20, 0))):     # Friday evening
            r = self.at(end, *now)
            got = {k: r[k] for k in ("curr_return", "worst_low", "baseline", "side", "outside")}
            same = same or got
            self.assertEqual(same, got, now)
        self.assertEqual({"curr_return": -9.0, "worst_low": -2.0, "baseline": 100.0, "side": "put",
                          "outside": "below"}, same)

    def test_it_is_over_once_its_last_session_is(self):
        for end, now in (("2026-12-11", (2026, 12, 12, 10, 0)),      # Saturday
                         ("2026-12-11", (2026, 12, 14, 8, 0)),       # Monday before the open
                         ("2026-11-27", (2026, 11, 28, 10, 0)),      # the Thanksgiving week
                         ("2026-12-24", (2026, 12, 25, 11, 0))):     # Friday is Christmas
            r = self.at(end, *now)
            self.assertEqual((-10.0, 0.0), (r["worst_low"], r["curr_return"]), now)


if __name__ == "__main__":
    unittest.main()
