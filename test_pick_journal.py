"""test_pick_journal.py (v5.51) — which way a logged pick had to move to be right.

A radar signal was saved with its direction in `side`, and the score reads
`dir`: a short that fell counted as a miss, and one that rose as a hit.

Run:  python3 test_pick_journal.py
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
os.environ.setdefault("JERRY_DATA_DIR", tempfile.mkdtemp(prefix="jerry_picks_"))
os.environ.pop("API_KEY", None)
os.environ.pop("ORIGIN_SECRET", None)

import options_dashboard as od  # noqa: E402


class PickDirection(unittest.TestCase):
    def test_a_short_that_fell_is_a_hit_however_it_was_saved(self):
        saved = [{"id": "old", "symbol": "NVDA", "kind": "radar", "side": "short", "price": 100.0},
                 {"id": "new", "symbol": "NVDA", "kind": "radar", "side": "short", "dir": "short", "price": 100.0},
                 {"id": "posture", "symbol": "NVDA", "dir": "short", "price": 100.0},
                 {"id": "long", "symbol": "NVDA", "kind": "radar", "side": "long", "price": 100.0},
                 {"id": "early", "symbol": "NVDA", "dir": "long", "price": 100.0}]
        schwab = mock.Mock()
        schwab.get_quotes.return_value = {"NVDA": {"last": 95.0}}
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), od.DashboardHandler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        with mock.patch.object(od, "_load_pick_journal", lambda *a, **k: [dict(e) for e in saved]), \
                mock.patch.object(od, "_schwab", lambda *a, **k: schwab):
            conn = http.client.HTTPConnection(*httpd.server_address, timeout=20)
            self.addCleanup(conn.close)
            conn.request("GET", "/api/pick_journal")
            picks = json.loads(conn.getresponse().read())["picks"]
        self.assertEqual({"old": 5.0, "new": 5.0, "posture": 5.0, "long": -5.0, "early": -5.0},
                         {p["id"]: p["pct_toward"] for p in picks})


if __name__ == "__main__":
    unittest.main()
