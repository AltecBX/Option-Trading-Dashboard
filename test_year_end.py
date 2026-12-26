"""test_year_end.py (v5.51) — holiday-week expiries, official report dates,
the US-only economic calendar, and the import that switched features off.

Found on Saturday 2026-12-26: Friday 2027-01-01 is a market holiday, so next
week's options expire Thursday 2026-12-31. The app only accepted Fridays and
showed January 8 as the nearest expiry.
Run:  python3 -m unittest test_year_end
"""
import ast
import os
import unittest
from datetime import date, datetime
from unittest import mock

os.environ.setdefault("JERRY_NO_NET", "1")

import pandas as pd

import market_calendar as mc
import options_dashboard as od
import timing_engine as te
import treasury

EXPS = ["2026-12-28", "2026-12-30", "2026-12-31", "2027-01-04", "2027-01-08", "2027-01-15", "2027-01-22"]


class HolidayWeekExpiries(unittest.TestCase):
    def test_a_weekly_expires_thursday_when_friday_is_a_holiday(self):
        for thu in (date(2026, 12, 31), date(2027, 3, 25), date(2026, 4, 2), date(2026, 7, 2),
                    date(2027, 6, 17), date(2027, 12, 23)):
            self.assertTrue(mc.is_weekly_expiry(thu), thu)
            self.assertFalse(mc.is_weekly_expiry(thu.fromordinal(thu.toordinal() + 1)), thu)
        self.assertTrue(mc.is_weekly_expiry(date(2027, 1, 8)))
        for other in (date(2027, 1, 7), date(2026, 12, 30), date(2027, 1, 4), date(2027, 1, 9)):
            self.assertFalse(mc.is_weekly_expiry(other), other)

    def test_the_week_an_expiry_closes(self):
        self.assertEqual(date(2027, 1, 1), mc.expiry_friday(date(2026, 12, 31)))
        self.assertEqual(date(2027, 1, 8), mc.expiry_friday(date(2027, 1, 8)))
        self.assertEqual(date(2026, 12, 31), mc.weekly_expiry(date(2027, 1, 1)))
        self.assertEqual(date(2027, 1, 8), mc.weekly_expiry(date(2027, 1, 8)))

    def _chain(self):
        leg = {"strike": 345.0, "bid": 2.0, "ask": 2.1, "last": 2.05, "iv": 0.25, "volume": 5,
               "openInterest": 9, "delta": 0.5, "theta": -0.2, "gamma": 0.03, "vega": 0.2}
        return {"expirations": EXPS, "underlying": {"last": 345.67},
                "chains": {e: {"calls": [leg], "puts": [dict(leg, delta=-0.5)]} for e in EXPS}}

    def test_the_schwab_chain_offers_new_years_eve(self):
        sc = mock.Mock(); sc.get_option_chain.return_value = self._chain()
        with mock.patch.object(od, "_schwab", return_value=sc), \
                mock.patch.object(od, "_greek_inputs", return_value=(0.04, 0.0)):
            _, _, exp, exps = od.load_option_chain("AAPL", date(2027, 1, 1))
            self.assertEqual("2026-12-31", exp)
            self.assertEqual(["2026-12-31", "2027-01-08", "2027-01-15", "2027-01-22"], exps)
            self.assertEqual("2027-01-08", od.load_option_chain("AAPL", date(2027, 1, 1), "2027-01-08")[2])

    def test_the_yahoo_chain_offers_it_too(self):
        side = pd.DataFrame([{"strike": 345.0, "bid": 2.0, "ask": 2.1, "lastPrice": 2.05,
                              "impliedVolatility": 0.25, "volume": 5, "openInterest": 9}])
        tk = mock.Mock(options=tuple(EXPS)); tk.option_chain.return_value = mock.Mock(calls=side, puts=side)
        tk.history.return_value = pd.DataFrame({"Close": [345.0]})
        with mock.patch.object(od, "_schwab", return_value=None), \
                mock.patch.object(od, "_greek_inputs", return_value=(0.04, 0.0)), \
                mock.patch.object(od.yf, "Ticker", return_value=tk):
            self.assertEqual("2026-12-31", od.load_option_chain("AAPL", date(2027, 1, 1))[2])


class MonthliesAndBacktests(unittest.TestCase):
    def test_the_june_2027_monthly_is_a_thursday(self):
        self.assertTrue(od._third_friday(date(2027, 6, 17)))
        self.assertTrue(od._third_friday(date(2027, 1, 15)))
        for d in (date(2027, 6, 18), date(2027, 1, 14), date(2027, 1, 8), date(2027, 1, 22)):
            self.assertFalse(od._third_friday(d), d)

    def test_the_weekly_backtest_keeps_holiday_weeks(self):
        # Good Friday 2026-04-03: that week's options expired Thursday April 2.
        idx = [d for d in pd.bdate_range("2026-01-02", "2026-05-29") if mc.is_session(d.date())]
        px = [100.0 + (i % 5) for i in range(len(idx))]
        hist = pd.DataFrame({"Close": px, "Open": px, "High": px, "Low": px}, index=pd.DatetimeIndex(idx))
        with mock.patch.object(od.yf, "Ticker", return_value=mock.Mock(history=mock.Mock(return_value=hist))), \
                mock.patch.object(od, "_greek_inputs", return_value=(0.04, 0.0)), \
                mock.patch.object(od, "_schwab", return_value=None):
            out = od.backtest_strategy("AAPL", "cash_secured_put", 26, 0.2)
        weeks = {t["monday"]: t["friday"] for t in out["trades"]}
        self.assertEqual("2026-04-02", weeks.get("2026-03-30"))
        self.assertEqual("2026-04-10", weeks.get("2026-04-06"))


class WhichWeekIsNext(unittest.TestCase):
    def at(self, *a):
        from zoneinfo import ZoneInfo
        now = datetime(*a, tzinfo=ZoneInfo("America/New_York"))

        class D(datetime):
            @classmethod
            def now(cls, tz=None):
                return now.astimezone(tz) if tz else now.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
        return mock.patch.object(od, "datetime", D)

    def test_eastern_evenings_are_still_today(self):
        # The server's clock is UTC: from 7 PM Eastern on Thursday it was
        # already Friday, and the app skipped to the week after.
        with self.at(2027, 1, 14, 20, 0):
            self.assertEqual(date(2027, 1, 15), od.next_friday())
        with self.at(2027, 1, 15, 9, 0):
            self.assertEqual(date(2027, 1, 22), od.next_friday(), "on expiry day the picker opens on next week, as before")

    def test_expiry_day_in_a_holiday_week_is_thursday(self):
        with self.at(2026, 12, 28, 9, 0):
            self.assertEqual(date(2027, 1, 1), od.next_friday())
        with self.at(2026, 12, 31, 9, 0):
            self.assertEqual(date(2027, 1, 8), od.next_friday())
        with self.at(2027, 1, 1, 9, 0):
            self.assertEqual(date(2027, 1, 8), od.next_friday())

    def test_an_expiry_asked_for_by_name_is_the_one_served(self):
        h = HolidayWeekExpiries()
        sc = mock.Mock(); sc.get_option_chain.return_value = h._chain()
        with mock.patch.object(od, "_schwab", return_value=sc), \
                mock.patch.object(od, "_greek_inputs", return_value=(0.04, 0.0)):
            self.assertEqual("2026-12-30", od.load_option_chain("SPY", date(2027, 1, 1), "2026-12-30")[2],
                             "a listed daily expiry, not another date")

    def test_the_walls_ask_for_the_real_expiry(self):
        import money_map
        self.assertEqual(date(2026, 12, 31), money_map.next_friday(date(2026, 12, 28)))
        self.assertEqual(date(2026, 12, 31), money_map.next_friday(date(2026, 12, 31)))
        self.assertEqual(date(2027, 1, 8), money_map.next_friday(date(2027, 1, 1)))

    def test_the_page_and_the_server_agree_on_every_week_to_2036(self):
        import json, re, shutil, subprocess
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        src = open("app-lib.js").read()
        fns = [re.search(r"function %s\(.*?\n}\n" % n, src, re.S).group(0) for n in ("fridayIsHoliday", "etNextFridayISO")]
        js = "".join(fns) + """
          const out = {}; for (let t = Date.UTC(2024, 0, 1, 17); t < Date.UTC(2036, 0, 1); t += 864e5)
            out[new Date(t).toISOString().slice(0, 10)] = etNextFridayISO(new Date(t));
          process.stdout.write(JSON.stringify(out));"""
        got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=60).stdout)
        wrong = []
        for d, iso in got.items():
            d0 = date.fromisoformat(d)
            want = mc.weekly_expiry(mc.expiry_friday(d0))
            if want < d0:
                want = mc.weekly_expiry(mc.expiry_friday(date.fromordinal(d0.toordinal() + 7)))
            if iso != want.isoformat():
                wrong.append((d, iso, want.isoformat()))
        self.assertEqual([], wrong[:5])


class OfficialReportDates(unittest.TestCase):
    """BLS publishes the dates; "first Friday" is wrong twice in 2027."""

    def test_the_jobs_report_dates_are_the_official_ones(self):
        jobs = treasury.MACRO_SCHEDULE["jobs"]
        for d in ("2027-01-08", "2027-02-05", "2027-10-08", "2027-12-03"):
            self.assertIn(d, jobs)
        for wrong in ("2027-01-01", "2027-10-01"):
            self.assertNotIn(wrong, jobs)

    def test_every_consumer_uses_them(self):
        with mock.patch.object(treasury, "_et_now", return_value=datetime(2026, 12, 26, 12, 0)):
            self.assertEqual("2027-01-08", treasury._events()["next_jobs"]["date"])
        kinds = lambda d: [e["kind"] for e in te._todays_events(datetime(d.year, d.month, d.day, 8, 0), {})]
        self.assertIn("jobs", kinds(date(2027, 1, 8)))
        self.assertNotIn("jobs", kinds(date(2027, 1, 1)))

    def test_cpi_runs_through_2027(self):
        self.assertEqual("2027-01-13", treasury.MACRO_SCHEDULE["cpi"]["2027"][0])


class TheEconomicCalendarIsAmerican(unittest.TestCase):
    """Yahoo returns the LATEST 100 events worldwide first: three weeks asked
    for, one day given, and China's CPI listed as "CPI YY"."""

    class Cal:
        asked = []

        def _get_startdatetime_operators(self, a, b):
            from yfinance.calendars import CalendarQuery
            return CalendarQuery("and", [CalendarQuery("gte", ["startdatetime", a]),
                                         CalendarQuery("lte", ["startdatetime", b])])

        def _get_data(self, calendar_type, query, limit=12, offset=0, force=False):
            q = query.to_dict(); type(self).asked.append(q)
            lo = [o["operands"][1] for o in q["operands"] if o["operator"] == "GTE"][0]
            hi = [o["operands"][1] for o in q["operands"] if o["operator"] == "LTE"][0]
            us = any(o["operands"] == ["country_code", "US"] for o in q["operands"] if o["operator"] == "EQ")
            rows = []
            for i in range(21):
                d = pd.Timestamp("2026-12-28", tz="UTC") + pd.Timedelta(days=i)
                if not (lo <= d.strftime("%Y-%m-%d") <= hi):
                    continue
                for j in range(9):
                    rows.append((f"EIA Weekly {j}", "US", d + pd.Timedelta(hours=15)))
                rows.append(("Retail Sales MM", "US", d + pd.Timedelta(hours=13)))
                if not us:
                    rows += [("CPI YY *", "CN", d + pd.Timedelta(hours=1))] * 30
            rows.sort(key=lambda r: r[2], reverse=True)
            df = pd.DataFrame(rows[offset:offset + min(limit, 100)], columns=["Event", "Region", "Event Time"])
            return df.set_index("Event")

        def get_economic_events_calendar(self, start=None, end=None, limit=12, offset=0, force=False):
            return self._get_data("economic_event", self._get_startdatetime_operators(start, end), limit, offset)

    def test_every_us_event_in_the_window_and_nobody_elses(self):
        with mock.patch.object(od.yf, "Calendars", self.Cal), \
                mock.patch.object(od, "_et_today", return_value=date(2026, 12, 28)):
            out = od.build_economic_calendar.__wrapped__(20)
        self.assertEqual({"US"}, {e["country"] for e in out["events"]})
        self.assertEqual("2026-12-28", out["events"][0]["date"], "it starts today, not three weeks out")
        self.assertEqual(21, sum(e["event"] == "Retail Sales MM" for e in out["events"]))

    def test_paging_by_day_covers_the_whole_window_or_says_it_failed(self):
        """It stopped after eight days, and called that three weeks."""
        class Changed(self.Cal):
            bad_day = None

            def _get_data(self, calendar_type, query, limit=12, offset=0, force=False):
                if "country_code" in str(query.to_dict()):
                    raise AttributeError("yfinance changed under it")
                if self.bad_day and self.bad_day in str(query.to_dict()):
                    raise RuntimeError("Too Many Requests")
                return super()._get_data(calendar_type, query, limit, offset, force)

        with mock.patch.object(od.yf, "Calendars", Changed), \
                mock.patch.object(od, "_et_today", return_value=date(2026, 12, 28)):
            out = od.build_economic_calendar.__wrapped__(20)
            self.assertEqual({"US"}, {e["country"] for e in out["events"]})
            self.assertEqual(21, sum(e["event"] == "Retail Sales MM" for e in out["events"]))
            with mock.patch.object(Changed, "bad_day", "2027-01-08"):
                out = od.build_economic_calendar.__wrapped__(20)
            self.assertEqual([], out["events"])
            self.assertIn("Too Many Requests", out["error"])


class TheCoveredCallStandIn(unittest.TestCase):
    def test_it_never_names_a_day_the_market_is_shut(self):
        import covered_call
        self.assertEqual("2026-12-31", covered_call.pick_expiry("2026-12-24", 7))
        self.assertEqual("2027-03-25", covered_call.pick_expiry("2027-03-01", 21), "Good Friday")
        self.assertEqual("2027-01-15", covered_call.pick_expiry("2027-01-04", 7))


class NoImportHidesAModule(unittest.TestCase):
    """`import yfinance as yf` inside one route made `yf` a local name for the
    whole 3,800-line dispatcher: the earnings vol crush card, the backup
    quotes and the forward P/E fallback all failed, quietly."""

    def test_no_function_reimports_a_module_level_name(self):
        src = open(od.__file__).read(); tree = ast.parse(src)
        top = {a.asname or a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
               and n.col_offset <= 4 for a in n.names}
        bad = []
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef):
                continue
            for imp in ast.walk(fn):
                if isinstance(imp, (ast.Import, ast.ImportFrom)):
                    for a in imp.names:
                        name = a.asname or a.name.split(".")[0]
                        used = [u.lineno for u in ast.walk(fn) if isinstance(u, ast.Name) and u.id == name]
                        nested = imp.col_offset > fn.col_offset + 4     # not at the function's top
                        if name in top and any(u < imp.lineno or (nested and u > imp.lineno + 60) for u in used):
                            bad.append(f"{fn.name}: {name} at line {imp.lineno}")
        self.assertEqual([], bad)


if __name__ == "__main__":
    unittest.main()
