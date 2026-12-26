"""test_market_clock.py (v5.51) — the server keeps New York time.

The hosting runs on UTC, so from 7 or 8 PM Eastern every `date.today()` in the
app was already tomorrow: a Thursday evening looked like expiry Friday, and
Sunday evening like Monday. The code asks for the local date in some 150
places; the process now has the market's own clock instead.
Run:  python3 -m unittest test_market_clock
"""
import os
import subprocess
import sys
import unittest

PROBE = """
import datetime as d, time, runpy, sys
sys.argv = ["options_dashboard.py", "--help"]
try:
    runpy.run_path("options_dashboard.py", run_name="__main__")
except SystemExit:
    pass
f = lambda *a: d.datetime.fromtimestamp(d.datetime(*a, tzinfo=d.timezone.utc).timestamp())
print("PROBE", f(2027, 1, 15, 1, 0), f(2027, 7, 16, 1, 0), f(2027, 3, 14, 6, 59), f(2027, 3, 14, 7, 0),
      f(2027, 11, 7, 5, 59), f(2027, 11, 7, 6, 0), sep="|")
"""


class TheMarketsClock(unittest.TestCase):
    def ask(self, **env):
        e = {k: v for k, v in os.environ.items() if k != "TZ"}
        out = subprocess.run([sys.executable, "-c", PROBE], env=dict(e, JERRY_NO_NET="1", **env),
                             capture_output=True, text=True, timeout=120)
        line = [x for x in out.stdout.splitlines() if x.startswith("PROBE")]
        self.assertTrue(line, out.stderr[-800:])
        return line[0].split("|")[1:]

    def test_a_utc_server_keeps_new_york_time_summer_and_winter(self):
        self.assertEqual(["2027-01-14 20:00:00", "2027-07-15 21:00:00",
                          "2027-03-14 01:59:00", "2027-03-14 03:00:00",
                          "2027-11-07 01:59:00", "2027-11-07 01:00:00"], self.ask(TZ="UTC"))
        self.assertEqual("2027-01-14 20:00:00", self.ask()[0], "and when nothing is set")

    def test_importing_the_module_changes_nothing(self):
        out = subprocess.run([sys.executable, "-c", "import os, options_dashboard; print('TZ', os.environ.get('TZ'))"],
                             env=dict(os.environ, TZ="UTC", JERRY_NO_NET="1"), capture_output=True, text=True, timeout=120)
        self.assertIn("TZ UTC", out.stdout)


if __name__ == "__main__":
    unittest.main()
