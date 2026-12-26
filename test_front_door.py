"""test_front_door.py (v5.51) — the app watches its own front door.

2026-12-26: the site was down with Error 526 and nothing said so. The
GitHub watchman had never been configured, reported green anyway, and ran
every three to seven hours, not every ten minutes. In both outages the app
itself was alive on Railway; only the road to it was broken. So the app now
asks for its own public address and pushes to the phone.
Run:  python3 -m unittest test_front_door
"""
import os
import unittest
from unittest import mock

os.environ.setdefault("JERRY_NO_NET", "1")

import front_door as FD
import monitor_uptime as M

OK = (True, "OK", "Reached the app.")
CERT = (False, "ORIGIN CERTIFICATE", "526")
UNSET = (None, "NOT SET UP", "needs the Cloudflare exception")
SHUT = (True, "GUARDED", "sent to the login")
OPEN = (False, "WIDE OPEN", "no login")


class TheOpenProbe(unittest.TestCase):
    """/healthz with no password: what each answer means."""

    def test_the_apps_ok_is_health(self):
        self.assertEqual((True, "OK"), M.classify_open_health(200, "ok", None)[:2])

    def test_a_login_redirect_says_nothing_about_the_app(self):
        # Access answers before Cloudflare contacts Railway. Neither healthy
        # nor broken: the check cannot see, and must not claim to.
        for status in (302, 303, 403):
            ok, code, msg = M.classify_open_health(status, "<html>login", None)
            self.assertIsNone(ok)
            self.assertEqual("NOT SET UP", code)
            self.assertIn("/healthz", msg)

    def test_the_526_is_named_with_the_fix(self):
        ok, code, msg = M.classify_open_health(526, "", None)
        self.assertEqual((False, "ORIGIN CERTIFICATE"), (ok, code))
        self.assertIn("Full", msg)

    def test_another_page_with_a_200_is_not_health(self):
        self.assertFalse(M.classify_open_health(200, "<html>parked domain", None)[0])

    def test_the_apps_own_refusal_is_named(self):
        self.assertEqual("ORIGIN SECRET", M.classify_open_health(403, "forbidden: origin check failed\n", None)[1])


class TheWatchmanWithoutSecrets(unittest.TestCase):
    ENV = {k: "" for k in ("CF_ACCESS_CLIENT_ID", "CF_ACCESS_CLIENT_SECRET", "JT_API_KEY",
                           "RAILWAY_ORIGIN_HOST", "GITHUB_TOKEN", "NTFY_TOPIC", "PUSHOVER_APP_TOKEN")}

    def run_main(self, health, guard, base="https://site.example"):
        out = []
        with mock.patch.dict(os.environ, dict(self.ENV, JT_BASE=base)), \
                mock.patch.object(M, "probe_open_health", side_effect=lambda b: health + (0,)), \
                mock.patch.object(M, "probe_guard", side_effect=lambda b: guard + (0,)), \
                mock.patch.object(M.time, "sleep"), \
                mock.patch("builtins.print", side_effect=lambda *a, **k: out.append(" ".join(map(str, a)))):
            return M.main(), "\n".join(out)

    def test_it_works_with_no_secrets_at_all(self):
        rc, out = self.run_main(OK, SHUT)
        self.assertEqual(0, rc)
        self.assertIn("PASS", out)
        self.assertNotIn("::warning", out)

    def test_an_outage_fails_the_run(self):
        self.assertEqual(1, self.run_main(CERT, SHUT)[0])

    def test_half_on_is_said_out_loud_not_passed(self):
        rc, out = self.run_main(UNSET, SHUT)
        self.assertEqual(0, rc, "a missing setup step is not an outage: no email every few hours")
        self.assertIn("::warning", out)
        self.assertNotIn("health  PASS", out)

    def test_an_open_door_fails_even_when_half_on(self):
        self.assertEqual(1, self.run_main(UNSET, OPEN)[0])

    def test_a_blip_during_a_deploy_is_asked_again(self):
        answers = [CERT, OK]
        with mock.patch.dict(os.environ, dict(self.ENV, JT_BASE="https://site.example")), \
                mock.patch.object(M, "probe_open_health", side_effect=lambda b: answers.pop(0) + (0,)), \
                mock.patch.object(M, "probe_guard", side_effect=lambda b: SHUT + (0,)), \
                mock.patch.object(M.time, "sleep") as nap, mock.patch("builtins.print"):
            self.assertEqual(0, M.main())
        nap.assert_called_once()

    def test_a_fork_stays_quiet(self):
        rc, out = self.run_main(OK, SHUT, base="")
        self.assertEqual(0, rc)
        self.assertIn("NOT CONFIGURED", out)


class TheAppsOwnWatch(unittest.TestCase):
    def walk(self, answers, every=600.0):
        """Feed (health, guard) pairs through; returns the pushes and waits."""
        st, now, pushes, waits = FD.fresh(), 0.0, [], []
        for health, guard in answers:
            push, wait = FD.step(st, health, guard, now)
            if push:
                pushes.append((now, push[0]))
                FD.pushed(st, now, True)
            waits.append(wait)
            now += wait
        return pushes, waits, st

    def test_healthy_is_silent(self):
        self.assertEqual([], self.walk([(OK, SHUT)] * 20)[0])

    def test_one_bad_answer_is_checked_again_in_a_minute_first(self):
        pushes, waits, _ = self.walk([(CERT, SHUT), (OK, SHUT)])
        self.assertEqual([], pushes, "a restart during a deploy is not an outage")
        self.assertEqual(FD.CONFIRM_SEC, waits[0])

    def test_an_outage_pushes_within_two_minutes_then_hourly(self):
        pushes, _, _ = self.walk([(CERT, SHUT)] * 16)
        self.assertLessEqual(pushes[0][0], 120)
        self.assertIn("ORIGIN CERTIFICATE", pushes[0][1])
        gaps = [b[0] - a[0] for a, b in zip(pushes, pushes[1:])]
        self.assertTrue(gaps and all(3600 <= g <= 4300 for g in gaps), gaps)

    def test_it_says_when_the_site_is_back(self):
        pushes, _, _ = self.walk([(CERT, SHUT)] * 3 + [(OK, SHUT)] * 3)
        self.assertEqual(2, len(pushes))
        self.assertIn("back", pushes[1][1].lower())

    def test_a_push_that_failed_is_tried_again(self):
        st = FD.fresh()
        FD.step(st, CERT, SHUT, 0)
        self.assertIsNotNone(FD.step(st, CERT, SHUT, 60)[0])
        FD.pushed(st, 60, False)
        self.assertIsNotNone(FD.step(st, CERT, SHUT, 660)[0])

    def test_the_open_door_is_pushed_even_while_the_site_works(self):
        pushes, _, _ = self.walk([(OK, OPEN)] * 3)
        self.assertIn("WIDE OPEN", pushes[0][1])

    def test_the_card_can_say_what_state_it_is_in(self):
        for answers, push, want in (([(OK, SHUT)], True, "on"), ([(UNSET, SHUT)], True, "needs_setup"),
                                    ([(OK, SHUT)], False, "no_push"), ([(CERT, SHUT)] * 2, True, "problem")):
            _, _, st = self.walk(answers)
            self.assertEqual(want, FD.describe(st, push)["state"])
        self.assertEqual("starting", FD.describe(FD.fresh(), True)["state"])

    def test_it_only_watches_on_railway(self):
        clean = {k: "" for k in ("SITE_URL", "RAILWAY_PROJECT_ID", "RAILWAY_ENVIRONMENT")}
        with mock.patch.dict(os.environ, clean):
            self.assertIsNone(FD.base_url())
        with mock.patch.dict(os.environ, dict(clean, RAILWAY_PROJECT_ID="x")):
            self.assertEqual("https://dashboard.jerrytrade.com", FD.base_url())
        with mock.patch.dict(os.environ, dict(clean, SITE_URL="https://other.example/")):
            self.assertEqual("https://other.example", FD.base_url())


if __name__ == "__main__":
    unittest.main()
