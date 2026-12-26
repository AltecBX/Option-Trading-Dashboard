"""test_invest_event.py (v5.51) — the Investment tab's "structural filing"
check: a restatement, reverse split or late filing in the last year. No
network. Run:  python3 -m unittest test_invest_event
"""
import os
import unittest
from datetime import timedelta

os.environ.setdefault("JERRY_NO_NET", "1")

import invest_scan
import options_dashboard as OD


def filed(days_ago, form="8-K", items="", acc="0001"):
    day = (OD._et_today() - timedelta(days=days_ago)).isoformat()
    return {"form": form, "date": day, "accepted": f"{day}T17:00:00", "items": items,
            "accession": acc, "url": "https://example.invalid/x"}


class TestStructuralFilings(unittest.TestCase):
    def setUp(self):
        self.saved = (OD._sec_filings.filings, OD._SEC_AVAILABLE, invest_scan._EVENTS_FN)
        self.rows = []
        OD._sec_filings.filings = lambda s: self.rows
        OD._SEC_AVAILABLE = True
        invest_scan._EVENTS_FN = OD._invest_event

    def tearDown(self):
        OD._sec_filings.filings, OD._SEC_AVAILABLE, invest_scan._EVENTS_FN = self.saved

    def check(self):
        return invest_scan._structural_change("TEST")

    def test_a_restatement_is_found(self):
        # The window was the pair (0, 365) where a set of days belongs, so no
        # filing ever fell in it: "No structural filing in the last year."
        self.rows = [filed(40, items="4.02,9.01")]
        got = self.check()
        self.assertTrue(got["active"])
        self.assertIn("no longer be relied on", got["detail"])

    def test_a_buyout_does_not_hide_it(self):
        self.rows = [filed(5, form="SC TO-T", acc="1"), filed(40, items="4.02", acc="2")]
        self.assertTrue(self.check()["active"])

    def test_a_late_report_is_found(self):
        self.rows = [filed(100, form="NT 10-K")]
        self.assertTrue(self.check()["active"])

    def test_last_years_do_not_count(self):
        self.rows = [filed(400, items="4.02")]
        got = self.check()
        self.assertFalse(got["active"])
        self.assertIn("No structural filing", got["detail"])

    def test_ordinary_news_is_not_structural(self):
        self.rows = [filed(5, form="SC TO-T"), filed(9, items="5.02")]
        self.assertFalse(self.check()["active"])

    def test_no_list_is_not_a_clean_record(self):
        self.rows = []
        self.assertIsNone(self.check(), "not known, rather than nothing found")


if __name__ == "__main__":
    unittest.main()
