"""Tests for monitor_uptime — the decisions, not the network.

The monitor exists because of one outage, and it would be worthless if it
repeated the mistake that outage taught. So the first test here is the one
that pins it: a 302 from Cloudflare Access is NOT health. Anybody who later
"simplifies" this monitor into `if status < 400: ok` has to delete a test
that says, in words, why that is wrong.
"""
import contextlib
import datetime as dt
import io
import os
import unittest
from unittest import mock

os.environ.setdefault("JERRY_NO_NET", "1")

import monitor_uptime as M


class TheLessonFromTheOutage(unittest.TestCase):
    def test_an_access_redirect_is_not_health(self):
        # Cloudflare Access answers BEFORE Cloudflare talks to Railway. On
        # 2026-09-15 the origin certificate was expired for hours while this
        # exact response was being returned to anyone without a token.
        ok, code, msg = M.classify_health(302, "", None)
        self.assertFalse(ok, "a 302 to the Access login was read as healthy")
        self.assertEqual("BLOCKED BY ACCESS", code)
        self.assertIn("service token", msg)

    def test_a_526_names_the_certificate_and_the_runbook(self):
        ok, code, msg = M.classify_health(526, "", None)
        self.assertFalse(ok)
        self.assertEqual("ORIGIN CERTIFICATE", code)
        self.assertIn("OPERATIONS.md", msg)

    def test_an_expired_certificate_seen_directly_is_named(self):
        ok, code, msg = M.classify_health(
            None, "", Exception("SSL certificate problem: certificate has expired"))
        self.assertFalse(ok)
        self.assertEqual("ORIGIN CERTIFICATE", code)

    def test_two_hundred_with_the_apps_json_is_health(self):
        ok, code, _ = M.classify_health(200, '{"version": 1, "tab_order": []}', None)
        self.assertTrue(ok)
        self.assertEqual("OK", code)

    def test_two_hundred_from_an_error_page_is_not_health(self):
        # A proxy or a parked page can answer 200 with HTML. Insist on JSON.
        ok, code, _ = M.classify_health(200, "<html>it works</html>", None)
        self.assertFalse(ok)
        self.assertEqual("WRONG BODY", code)

    def test_cloudflare_cannot_reach_railway(self):
        for status in (521, 522, 523):
            ok, code, msg = M.classify_health(status, "", None)
            self.assertFalse(ok)
            self.assertEqual("ORIGIN DOWN", code)
            self.assertIn("credit", msg)

    def test_the_apps_own_origin_refusal_is_named(self):
        # v5.49: with ORIGIN_SECRET set on Railway, a request that reaches
        # the app without Cloudflare's X-Origin-Secret header is refused by
        # the app itself. That is a broken Transform Rule or a mismatched
        # variable, not Access rejecting the service token.
        ok, code, msg = M.classify_health(403, "forbidden: origin check failed\n", None)
        self.assertFalse(ok)
        self.assertEqual("ORIGIN SECRET", code)
        self.assertIn("X-Origin-Secret", msg)
        self.assertIn("ORIGIN_SECRET", msg)
        ok, code, _ = M.classify_health(403, "<html>Access denied</html>", None)
        self.assertEqual("FORBIDDEN", code, "Access's own 403 is still Access's")


class TheFrontDoorStaysShut(unittest.TestCase):
    """Step 7 of the runbook puts the orange cloud back. Steps get skipped."""

    def test_being_turned_away_is_the_pass(self):
        for status in (302, 403):
            ok, code, _ = M.classify_guard(status, None)
            self.assertTrue(ok, f"{status} from a stranger should be a pass")
            self.assertEqual("GUARDED", code)

    def test_a_stranger_reaching_the_app_is_the_loudest_failure(self):
        ok, code, msg = M.classify_guard(200, None)
        self.assertFalse(ok, "the dashboard answered a stranger and that passed")
        self.assertEqual("WIDE OPEN", code)
        self.assertIn("grey cloud", msg)

    def test_an_unreachable_site_does_not_double_report(self):
        # The health probe already said the site is down; saying it twice
        # buries the one line that matters.
        ok, code, _ = M.classify_guard(None, Exception("timed out"))
        self.assertTrue(ok)
        self.assertEqual("UNKNOWN", code)


class TheCertificateWarnsBeforeItBreaks(unittest.TestCase):
    def test_plenty_of_time_is_quiet(self):
        ok, code, _ = M.classify_cert(60)
        self.assertTrue(ok)
        self.assertEqual("OK", code)

    def test_the_two_week_warning_says_do_it_on_a_quiet_evening(self):
        ok, code, msg = M.classify_cert(M.CERT_WARN_DAYS)
        self.assertFalse(ok)
        self.assertEqual("CERTIFICATE EXPIRING", code)
        self.assertIn("market hours", msg)

    def test_the_day_before_the_window_is_still_quiet(self):
        self.assertTrue(M.classify_cert(M.CERT_WARN_DAYS + 1)[0])

    def test_expired_and_wrong_domain_are_different_sentences(self):
        self.assertEqual("CERTIFICATE EXPIRED", M.classify_cert(-1)[1])
        self.assertEqual("CERTIFICATE WRONG DOMAIN", M.classify_cert(-2)[1])
        self.assertNotIn("days ago", M.classify_cert(-1)[2])

    def test_no_origin_host_is_skipped_not_passed(self):
        ok, code, msg = M.classify_cert(None)
        self.assertTrue(ok, "a skipped check must not fail the run")
        self.assertEqual("SKIPPED", code)
        self.assertIn("not checked", msg)


class TheAlertingIsLoudOnceNotForever(unittest.TestCase):
    def test_a_new_outage_always_alerts(self):
        self.assertTrue(M.should_alert(1))

    def test_it_does_not_alert_every_ten_minutes_for_hours(self):
        self.assertFalse(M.should_alert(2))
        self.assertFalse(M.should_alert(5))

    def test_it_speaks_up_again_every_sixth_run(self):
        self.assertTrue(M.should_alert(M.REALERT_EVERY))
        self.assertTrue(M.should_alert(M.REALERT_EVERY * 2))

    def test_a_healthy_run_never_alerts(self):
        self.assertFalse(M.should_alert(0))

    def test_counting_stops_at_the_last_success(self):
        self.assertEqual(3, M.consecutive_failures(
            ["failure", "failure", "failure", "success", "failure"]))

    def test_a_cancelled_run_is_not_evidence_either_way(self):
        self.assertEqual(2, M.consecutive_failures(
            ["failure", "cancelled", "failure", "success"]))

    def test_no_history_reads_as_a_new_failure_so_it_still_alerts(self):
        # Losing the history must make it noisier, never quieter.
        self.assertTrue(M.should_alert(M.consecutive_failures(["failure"])))


UP = (True, "OK", "up", 200)
DOWN = (False, "ORIGIN CERTIFICATE", "526", 526)
NOT_SET_UP = (None, "NOT SET UP", "login", 302)


class AWholeRun(unittest.TestCase):
    """main() with the probes answered for it (v5.51)."""

    def _run(self, health=UP, days=None, history=(), number=1, now=None):
        now = now or dt.datetime(2026, 12, 26, 23, 0, tzinfo=dt.timezone.utc)
        runs = [{"conclusion": c, "run_started_at": (now - dt.timedelta(hours=5 * (i + 1))).strftime(
            "%Y-%m-%dT%H:%M:%SZ")} for i, c in enumerate(history)]
        self.pushed = []
        env = {"JT_BASE": "https://x.test", "RAILWAY_ORIGIN_HOST": "o.test", "GITHUB_RUN_NUMBER": str(number)}

        def expiry(*_a):
            if isinstance(days, Exception):
                raise days
            return days
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()) as out, \
                mock.patch.multiple(
                    M, probe_open_health=lambda b: health, probe_guard=lambda b: (True, "GUARDED", "", 302),
                    cert_days_left=expiry, recent_runs=lambda *a, **k: runs[:M.HISTORY], CONFIRM_WAIT=0,
                    _utc_now=lambda: now,
                    notify=lambda title, msg, priority=1: self.pushed.append((title, priority))):
            code = M.main()
        self.out = out.getvalue()
        return code

    def test_a_long_outage_keeps_reminding(self):
        # Only so many runs are read back, so the count stopped at 13 and
        # nothing was said again however long the site stayed down.
        reminders = 0
        for n in range(1, 61):
            self._run(DOWN, history=["failure"] * (n - 1), number=1000 + n)
            reminders += bool(self.pushed)
        self.assertGreaterEqual(reminders, 60 // M.REALERT_EVERY)
        self.assertLessEqual(reminders, 60 // M.REALERT_EVERY + 2)

    def test_a_certificate_running_out_is_not_a_red_run(self):
        # It was, for two weeks; and an outage in those weeks was "already
        # alerted", so the one alert that matters stayed silent.
        self.assertEqual(self._run(days=9), 0)
        self.assertEqual(self.pushed, [("Dashboard: CERTIFICATE EXPIRING", 0)])
        self.assertIn("::warning title=CERTIFICATE EXPIRING::", self.out)
        self.assertEqual(self._run(DOWN, days=9, history=["success"] * 12), 1)
        self.assertEqual(self.pushed, [("Dashboard: ORIGIN CERTIFICATE", 1)])

    def test_the_warning_comes_once_a_day_in_the_evening(self):
        start, said = dt.datetime(2026, 12, 20, 1, 0, tzinfo=dt.timezone.utc), []
        for i in range(24):                      # five days, a run every five hours
            now = start + dt.timedelta(hours=5 * i)
            self._run(days=9, history=["success"] * min(i, M.HISTORY), now=now)
            said += [now] if self.pushed else []
        self.assertIn(len(said), (5, 6))
        self.assertTrue(all(t.hour >= 22 or t.hour < 4 for t in said[1:]), said)

    def test_the_last_days_are_louder(self):
        self._run(days=M.CERT_CRITICAL_DAYS)
        self.assertEqual(self.pushed, [("Dashboard: CERTIFICATE EXPIRING", 1)])

    def test_a_site_that_answers_is_up_whatever_its_certificate_says(self):
        # On Cloudflare's "Full" an expired certificate stops nobody.
        for days in (-1, -2, OSError("no answer")):
            self.assertEqual(self._run(days=days), 0, days)
            self.assertEqual(len(self.pushed), 1)

    def test_with_nothing_else_to_go_on_an_expired_certificate_is_an_outage(self):
        self.assertEqual(self._run(NOT_SET_UP, days=-1), 1)
        self.assertEqual(self.pushed, [("Dashboard: CERTIFICATE EXPIRED", 1)])


class TheAlertItselfMustNotGoMissing(unittest.TestCase):
    """GitHub Actions exports every env key the workflow lists, so a secret
    that was never set arrives as "" rather than absent — and "" beats
    os.environ.get(key, default). The URL became "/topic", urlopen refused
    it, the error was caught and logged, and the alert saying the site was
    down was quietly dropped. A monitor may fail any way but silently."""

    def test_an_empty_server_variable_still_means_the_default(self):
        self.assertEqual(M.NTFY_DEFAULT, M.ntfy_base(""))
        self.assertEqual(M.NTFY_DEFAULT, M.ntfy_base("   "))

    def test_an_absent_server_variable_still_means_the_default(self):
        self.assertEqual(M.NTFY_DEFAULT, M.ntfy_base(None))

    def test_a_real_server_is_honoured_and_trimmed(self):
        self.assertEqual("https://ntfy.example.com",
                         M.ntfy_base("  https://ntfy.example.com/  "))

    def test_the_result_is_never_a_relative_url(self):
        for raw in ("", "   ", None, "/", "https://ntfy.sh/"):
            self.assertTrue(M.ntfy_base(raw).startswith("http"),
                            f"{raw!r} produced a URL urlopen cannot post to")


class TheCertificateMath(unittest.TestCase):
    def test_days_left_is_counted_from_now(self):
        now = dt.datetime(2026, 9, 15, tzinfo=dt.timezone.utc)
        stamp = "Oct 15 13:25:47 2026 GMT"
        expires = dt.datetime.strptime(stamp, "%b %d %H:%M:%S %Y %Z").replace(
            tzinfo=dt.timezone.utc)
        self.assertEqual(30, (expires - now).days)


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
