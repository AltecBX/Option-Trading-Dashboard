"""test_market_context.py (v5.51) — the context bar's economic events. A calendar
that could not be read came out as an empty list, and the bar said "No major
catalysts today". No network. Run:  python3 -m unittest test_market_context
"""
import http.client
import json
import os
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

os.environ.setdefault("JERRY_NO_NET", "1")

import options_dashboard as OD


class TestMacroEvents(unittest.TestCase):
    def macro(self, calendar):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), OD.DashboardHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with mock.patch.object(OD, "_CTX_CACHE", None), mock.patch.object(OD, "_spy_gamma_regime", lambda: None), \
                mock.patch.object(OD, "build_economic_calendar", lambda days: calendar):
            con = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=20)
            con.request("GET", "/api/market_context")
            body = json.loads(con.getresponse().read())
            con.close()
        return body["macro"]

    def test_a_calendar_that_failed_is_not_a_quiet_day(self):
        self.assertIsNone(self.macro({"events": [], "days": 3, "error": "HTTP 429"}))

    def test_a_quiet_day_is_an_empty_list(self):
        self.assertEqual([], self.macro({"events": [], "days": 3, "count": 0}))

    def test_todays_big_event_is_named(self):
        today = OD._et_today().isoformat()
        got = self.macro({"events": [{"event": "CPI", "date": today, "time": "8:30 AM", "importance": "high"},
                                     {"event": "Baker Hughes", "date": today, "importance": "low"}]})
        self.assertEqual([("CPI", True)], [(e["event"], e["today"]) for e in got])


if __name__ == "__main__":
    unittest.main()
