"""test_schwab_token.py (v5.51) — the Schwab sign-in: which saved token a
restart keeps, how many days the sign-in really has left, and what a 401
does. Every token here is made up; no network.

Run:  python3 test_schwab_token.py
"""

import contextlib
import importlib.util
import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

os.environ.setdefault("JERRY_NO_NET", "1")
HERE = Path(__file__).resolve().parent
DAY = 86400


class Resp(io.BytesIO):
    status = 200
    headers: dict = {}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="jerry_token_")
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.log = io.StringIO()

    def boot(self, env_token=None):
        """Start the client module afresh, as a restart does."""
        env = {"JERRY_DATA_DIR": str(self.dir), "SCHWAB_APP_KEY": "k", "SCHWAB_APP_SECRET": "s"}
        if env_token is not None:
            env["SCHWAB_TOKEN_JSON"] = json.dumps(env_token)
        with mock.patch.dict(os.environ, env):
            if env_token is None:
                os.environ.pop("SCHWAB_TOKEN_JSON", None)
            spec = importlib.util.spec_from_file_location("schwab_client_boot", HERE / "schwab_client.py")
            m = importlib.util.module_from_spec(spec)
            with contextlib.redirect_stderr(self.log):
                spec.loader.exec_module(m)
                self.client = m.SchwabClient()
        return m

    def disk(self):
        return json.loads((self.dir / "schwab_token.json").read_text())

    def reconnect(self, refresh):
        """The in-app sign-in."""
        body = json.dumps({"access_token": "A-" + refresh, "refresh_token": refresh, "expires_in": 1800}).encode()
        with mock.patch("urllib.request.urlopen", return_value=Resp(body)):
            self.assertEqual(self.client.exchange_code("https://127.0.0.1:8182/?code=c"), (True, None))


def tok(refresh, age=0.0, **k):
    return {"access_token": "A-" + refresh, "refresh_token": refresh, "expires_in": 1800,
            "obtained_at": int(time.time() - age), **k}


class Seeding(Base):
    def test_first_boot_takes_the_environment_token(self):
        self.boot(tok("ENV1"))
        self.assertEqual(self.client.token_data["refresh_token"], "ENV1")
        self.assertEqual(self.disk()["refresh_token"], "ENV1")

    def test_a_restart_keeps_the_sign_in_made_in_the_app(self):
        self.boot(tok("ENV1", age=10 * DAY))
        self.reconnect("APP2")
        for _ in range(3):
            self.boot(tok("ENV1", age=10 * DAY))
            self.assertEqual(self.client.token_data["refresh_token"], "APP2")
        self.assertEqual(self.disk()["refresh_token"], "APP2")

    def test_a_new_environment_value_is_used_once(self):
        self.boot(tok("ENV1"))
        self.reconnect("APP2")
        self.boot(tok("ENV3"))
        self.assertEqual(self.client.token_data["refresh_token"], "ENV3")
        self.reconnect("APP4")
        self.boot(tok("ENV3"))
        self.assertEqual(self.client.token_data["refresh_token"], "APP4")

    def test_the_first_boot_of_this_version_keeps_the_newer_sign_in(self):
        # No record yet of what the variable held. The saved token has been in
        # use since the variable was set, so it is the later sign-in.
        (self.dir / "schwab_token.json").write_text(json.dumps(tok("APP2", age=600)))
        self.boot(tok("ENV1", age=5 * DAY))
        self.assertEqual(self.client.token_data["refresh_token"], "APP2")

    def test_the_first_boot_of_this_version_still_takes_a_fresh_sign_in(self):
        (self.dir / "schwab_token.json").write_text(json.dumps(tok("OLD", age=2 * DAY)))
        self.boot(tok("ENV2", age=600))
        self.assertEqual(self.client.token_data["refresh_token"], "ENV2")

    def test_a_lost_or_damaged_token_file_is_seeded_again(self):
        self.boot(tok("ENV1"))
        for damage in (lambda p: p.unlink(), lambda p: p.write_text('{"refresh_tok')):
            damage(self.dir / "schwab_token.json")
            self.boot(tok("ENV1"))
            self.assertEqual(self.client.token_data["refresh_token"], "ENV1")

    def test_neither_the_token_nor_its_hash_is_shown(self):
        import hashlib
        self.boot(tok("ENV1", age=9 * DAY))
        self.reconnect("APP2")
        self.boot(tok("ENV1", age=9 * DAY))
        self.boot(tok("ENV3"))
        self.assertTrue(self.log.getvalue())
        for secret in ("ENV1", "ENV3", "APP2"):
            self.assertNotIn(secret, self.log.getvalue())
            self.assertNotIn(hashlib.sha256(secret.encode()).hexdigest()[:12], self.log.getvalue())
        for p in self.dir.iterdir():
            if p.name != "schwab_token.json":
                for secret in ("ENV1", "ENV3", "APP2"):
                    self.assertNotIn(secret, p.read_text(), p.name)
                self.assertEqual(p.stat().st_mode & 0o077, 0, p.name)


class SevenDays(Base):
    def refresh(self, at):
        body = json.dumps({"access_token": "A", "refresh_token": "APP2", "expires_in": 1800}).encode()
        with mock.patch("time.time", return_value=at), \
             mock.patch("urllib.request.urlopen", return_value=Resp(body)):
            self.assertTrue(self.client._refresh_access_token())

    def test_the_clock_runs_from_the_sign_in_not_the_last_refresh(self):
        self.boot()
        t0 = time.time()
        self.reconnect("APP2")
        for day, left, soon in ((1, 6, False), (3, 4, False), (6.5, 0.5, True), (7.1, 0, True)):
            now = t0 + day * DAY
            self.refresh(now)
            with mock.patch("time.time", return_value=now):
                st = self.client.status()
            self.assertAlmostEqual(st["refresh_remaining_days"], left, delta=0.02)
            self.assertEqual(st["needs_refresh_soon"], soon, day)

    def test_the_clock_survives_a_restart(self):
        self.boot()
        t0 = time.time()
        self.reconnect("APP2")
        self.refresh(t0 + 5 * DAY)
        self.boot()
        with mock.patch("time.time", return_value=t0 + 5 * DAY):
            self.assertAlmostEqual(self.client.status()["refresh_remaining_days"], 2, delta=0.02)

    def test_a_token_with_no_sign_in_time_says_unknown(self):
        (self.dir / "schwab_token.json").write_text(json.dumps(tok("OLD")))
        self.boot()
        st = self.client.status()
        self.assertTrue(st["configured"])
        self.assertIsNone(st["refresh_remaining_days"])
        self.assertFalse(st["needs_refresh_soon"])
        self.refresh(time.time() + 3600)
        self.assertIsNone(self.client.status()["refresh_remaining_days"])

    def test_the_terminal_sign_in_records_its_time_and_the_variable_carries_it(self):
        spec = importlib.util.spec_from_file_location("schwab_auth_t", HERE / "schwab_auth.py")
        a = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(a)
        body = json.dumps({"access_token": "A", "refresh_token": "TERM", "expires_in": 1800}).encode()
        out = self.dir / "from_terminal.json"
        with mock.patch.object(a, "TOKEN_PATH", out), mock.patch.object(a.webbrowser, "open"), \
             mock.patch.object(a, "load_env", return_value={"SCHWAB_APP_KEY": "k", "SCHWAB_APP_SECRET": "s"}), \
             mock.patch("builtins.input", return_value="https://127.0.0.1:8182/?code=c"), \
             mock.patch("urllib.request.urlopen", return_value=Resp(body)), \
             contextlib.redirect_stdout(io.StringIO()):
            a.main()
        self.boot(json.loads(out.read_text()))
        self.assertAlmostEqual(self.client.status()["refresh_remaining_days"], 7, delta=0.02)


class Rejected(Base):
    """A 401 on a token this app still thinks is good."""

    def serve(self, good):
        self.calls, self.minted = [], 0

        def urlopen(req, timeout=0):
            if req.full_url.endswith("/oauth/token"):
                self.minted += 1
                self.calls.append("refresh")
                return Resp(json.dumps({"access_token": f"NEW{self.minted}", "expires_in": 1800}).encode())
            got = req.get_header("Authorization")
            self.calls.append(got)
            if got in good:
                return Resp(b'{"ok": 1}')
            raise urllib.error.HTTPError(req.full_url, 401, "no", {}, io.BytesIO(b""))
        return mock.patch("urllib.request.urlopen", urlopen)

    def get(self):
        with contextlib.redirect_stderr(io.StringIO()):
            return self.client._get("https://api.schwabapi.com/x", {})

    def start(self):
        (self.dir / "schwab_token.json").write_text(json.dumps(tok("R")))
        self.boot()

    def test_a_rejected_token_is_replaced_and_the_call_retried(self):
        self.start()
        with self.serve({"Bearer NEW1"}):
            self.assertEqual(self.get(), {"ok": 1})
            self.assertEqual(self.calls, ["Bearer A-R", "refresh", "Bearer NEW1"])
            self.assertEqual(self.get(), {"ok": 1})
        self.assertEqual(self.minted, 1)

    def test_a_token_another_request_already_replaced_is_not_refreshed_again(self):
        self.start()
        with self.serve({"Bearer NEW1"}):
            self.assertTrue(self.client._refresh_access_token(rejected="A-R"))
            self.assertTrue(self.client._refresh_access_token(rejected="A-R"))
        self.assertEqual(self.minted, 1)

    def test_an_endpoint_that_always_says_401_does_not_hammer_the_sign_in(self):
        self.start()
        with self.serve(set()):
            for _ in range(10):
                self.assertIsNone(self.get())
        self.assertEqual(self.minted, 1)


if __name__ == "__main__":
    unittest.main()
