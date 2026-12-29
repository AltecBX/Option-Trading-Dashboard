"""test_pattern_levels.py (v5.51) — a live setup's price levels are on the
right side of the price.

For a setup that expects a FALL, the target was drawn at the stop's distance,
the stop at the target's, and the invalidation below the price, where the
trade would be winning. The levels are read here from patterns.discover() on
made-up bars that end in the setup it finds.
"""
import datetime as dt
import os
import random
import unittest

os.environ.setdefault("JERRY_NO_NET", "1")

import patterns as P  # noqa: E402


def bars(seed, spike=0.0):
    """Eight years of daily bars. With `spike`, every 37th day and the last
    one move that much and the next three days give it back and more."""
    rnd = random.Random(seed)
    px, out, queue, n, d, end = 100.0, [], [], 0, dt.date(2019, 1, 2), dt.date(2026, 12, 24)
    back = -1 if spike > 0 else 1
    while d <= end:
        if d.weekday() < 5:
            if queue:
                r = queue.pop(0)
            else:
                r = rnd.gauss(0.0006, 0.009)
                if spike and (n % 37 == 20 or d == end):
                    r, queue = spike, [back * x for x in (0.02, 0.018, 0.015, -0.002, -0.001)]
            o, c = px * (1 + rnd.gauss(0, 0.001)), px * (1 + r)
            out.append({"date": d.isoformat() + "T00:00:00", "open": round(o, 2),
                        "high": round(max(o, c) * (1 + abs(rnd.gauss(0, 0.004))), 2),
                        "low": round(min(o, c) * (1 - abs(rnd.gauss(0, 0.004))), 2),
                        "close": round(c, 2), "volume": 8_000_000})
            px, n = c, n + 1
        d += dt.timedelta(days=1)
    return out


def discover(spike):
    """patterns.discover() on those bars, no network."""
    made = {"TEST": bars(2, spike)}

    class Client:
        def get_price_history(self, sym, days=0):
            return made.setdefault(sym, bars(len(made) + 10))

    was = P._schwab_getter, P._sector_of
    P._schwab_getter, P._sector_of = (lambda: Client()), (lambda s: (None, None, None))
    try:
        return P.discover("TEST")
    finally:
        P._schwab_getter, P._sector_of = was


class LiveSetupLevels(unittest.TestCase):
    def check(self, spike, want):
        found = discover(spike)
        last, by_id = found["last_close"], {p["id"]: p for p in found["patterns"]}
        active = [(a, by_id[a["id"]]) for a in found["current_setup"]["active"] if a["expected"]["dir"] == want]
        self.assertTrue(active, f"the made-up bars no longer end in a setup that expects {want}")
        s = 1 if want == "up" else -1
        for a, p in active:
            lv, ft = a["levels"], p["first_touch"]
            against = p["mae_avg"] if want == "up" else p["mfe_avg"]
            with self.subTest(a["sentence"][:70]):
                self.assertAlmostEqual(lv["target_px"], last * (1 + s * ft["target_pct"] / 100), delta=0.011)
                self.assertAlmostEqual(lv["stop_px"], last * (1 - s * ft["stop_pct"] / 100), delta=0.011)
                self.assertAlmostEqual(lv["invalidation_px"], last * (1 + against * 1.25 / 100), delta=0.011)
                self.assertGreater(s * (lv["target_px"] - last), 0)
                self.assertGreater(s * (last - lv["stop_px"]), 0)
                self.assertGreater(s * (last - lv["invalidation_px"]), 0)

    def test_a_setup_that_expects_a_fall(self):
        self.check(0.055, "down")

    def test_what_to_expect_is_mostly_the_ordinary_day(self):
        """v5.53. Patterns kept about a fifth of their edge once found."""
        for p in discover(-0.055)["patterns"]:
            usual, seen = p["baseline_rate"], p["hit_rate"]
            self.assertAlmostEqual(p["expect_rate"], usual + P.EDGE_KEPT * (seen - usual), delta=0.2)
            self.assertIn(f"about {round(p['expect_rate'])}% of the time. Any day", p["sentence"])
            self.assertLess(abs(p["move"]["expect"]), max(abs(p["move"]["median"]), 0.3))

    def test_a_setup_that_expects_a_rise(self):
        self.check(-0.055, "up")


if __name__ == "__main__":
    unittest.main(verbosity=2)
