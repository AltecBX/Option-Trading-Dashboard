"""test_http_keepalive.py (v5.51) — requests that share a connection stay
apart: a reply sent before the body was read left that body on the line, and
the next request was read out of the middle of it. And server.log times the
request, not the quiet before it.

Run:  python3 test_http_keepalive.py
"""

import json
import os
import socket
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

os.environ.setdefault("JERRY_NO_NET", "1")
os.environ.setdefault("JERRY_DATA_DIR", tempfile.mkdtemp(prefix="jerry_keep_"))

import options_dashboard as od  # noqa: E402

BODY = json.dumps({"ticker": "NVDA", "note": "GET /api/nope HTTP/1.1"}).encode()


def request(line, body=b"", key="testkey", length=None, extra=""):
    n = len(body) if length is None else length
    return (f"{line} HTTP/1.1\r\nHost: x\r\nX-API-Key: {key}\r\nContent-Length: {n}\r\n{extra}\r\n").encode() + body


NEXT = request("GET /api/prefs")


class KeepAlive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), od.DashboardHandler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        for p in (mock.patch.dict(os.environ, {"API_KEY": "testkey", "ORIGIN_SECRET": ""}),
                  mock.patch.object(od.DashboardHandler, "log_message", lambda *a: None)):
            p.start()
            self.addCleanup(p.stop)

    def talk(self, *chunks, quiet=0.0):
        """Send on one connection; the replies as (status, headers, body)."""
        s = socket.create_connection(("127.0.0.1", self.srv.server_address[1]), timeout=5)
        self.addCleanup(s.close)
        f, out = s.makefile("rb"), []
        for i, c in enumerate(chunks):
            if i:
                time.sleep(quiet)
            try:
                s.sendall(c)
            except OSError:
                break
        while len(out) < len(chunks):
            try:
                line = f.readline()
            except OSError:
                break
            if not line:
                break
            head = {}
            while (h := f.readline().strip()):
                k, _, v = h.decode().partition(":")
                head[k.lower()] = v.strip()
            self.assertIn("content-length", head, line)
            out.append((int(line.split()[1]), head, f.read(int(head["content-length"]))))
        return out

    def test_the_next_request_survives_a_reply_that_ignored_the_body(self):
        for name, first, status in (
                ("wrong key", request("POST /api/push/roll_flag", BODY, key="old"), 401),
                ("wrong key, PUT", request("PUT /api/prefs", BODY, key="old"), 401),
                ("no such route", request("POST /api/nope", BODY), 404),
                ("no such route, PUT", request("PUT /api/nope", BODY), 404),
                ("body over the route's limit", request("POST /api/push/roll_flag", b"x" * 1_200_000), 400),
                ("a GET with a body", request("GET /api/prefs", BODY), 200)):
            with self.subTest(name):
                got = self.talk(first, NEXT)
                self.assertEqual([g[0] for g in got], [status, 200])
                json.loads(got[1][2])

    def test_a_body_too_big_to_skip_closes_the_connection(self):
        for first in (request("POST /api/push/roll_flag", BODY, key="old", length=500_000_000),
                      request("POST /api/push/roll_flag", b"", key="old", extra="Transfer-Encoding: chunked\r\n")):
            (status, head, _), = self.talk(first)
            self.assertEqual((status, head.get("connection")), (401, "close"))

    def test_an_ordinary_reply_keeps_the_connection(self):
        got = self.talk(NEXT, NEXT, NEXT)
        self.assertEqual([(g[0], g[1].get("connection")) for g in got], [(200, None)] * 3)

    def test_the_go_ahead_before_a_body_is_left_alone(self):
        s = socket.create_connection(("127.0.0.1", self.srv.server_address[1]), timeout=5)
        self.addCleanup(s.close)
        s.sendall(request("PUT /api/prefs", b"", length=len(BODY), extra="Expect: 100-continue\r\n"))
        f = s.makefile("rb")
        self.assertIn(b"100", f.readline())
        self.assertNotIn(b"close", f.readline() + f.readline())
        s.sendall(BODY)
        self.assertRegex(f.readline(), rb"HTTP/1.1 (200|400) ")

    def test_the_log_times_the_request_not_the_wait_before_it(self):
        lines = []
        def log(method, path, status, ms):
            if path == "/api/timed":        # not a late one from another test
                lines.append(ms)
        with mock.patch.object(od, "_request_log", log):
            self.talk(request("GET /api/timed"), request("GET /api/timed"), quiet=1.0)
            time.sleep(0.1)
        self.assertEqual(len(lines), 2)
        self.assertLess(max(lines), 700)


if __name__ == "__main__":
    unittest.main()
