"""test_earnings_crush.py (v5.51) — the Earnings vol crush card's builder.

The card never appeared: a hidden import made every symbol fail. Mended, it
showed Delta at -121%, because it compared price swings before the report
with swings after it, the earnings jump included. It now reads what option
prices say: the expiry that spans the report against a later one.
"""
import math
import os
import unittest
from datetime import date, timedelta
from unittest import mock

os.environ.setdefault("JERRY_NO_NET", "1")

import options_dashboard as od

TODAY = date(2026, 12, 28)
EARN = date(2027, 1, 7)


def chain(base=0.30, jump=0.06, exps=("2026-12-31", "2027-01-08", "2027-01-15", "2027-02-05", "2027-02-19"), **bad):
    """Fair quotes for a stock with `base` vol plus one jump on EARN's report."""
    chains = {}
    for e in exps:
        t = max((date.fromisoformat(e) - TODAY).days, 1) / 365.0
        iv = math.sqrt(base ** 2 + (jump ** 2 / t if date.fromisoformat(e) > EARN else 0.0))
        leg = {"strike": 100.0, "bid": 3.0, "ask": 3.1, "mid": 3.05, "last": 3.05, "iv": bad.get(e, iv),
               "delta": 0.5, "volume": 500, "openInterest": 5000}
        chains[e] = {"calls": [leg], "puts": [dict(leg, delta=-0.5)]}
    return {"underlying": {"last": 100.0}, "expirations": list(exps), "chains": chains}


class FromOptionPrices(unittest.TestCase):
    def test_it_recovers_the_volatility_left_after_the_report(self):
        r = od._crush_from_chain(chain(), EARN, TODAY)
        self.assertEqual("2027-01-08", r["expiry"], "the first expiry that spans the report")
        self.assertAlmostEqual(30.0, r["iv_after_pct"], delta=0.5)
        self.assertAlmostEqual(100 * math.sqrt(0.09 + 0.0036 * 365 / 11), r["iv_now_pct"], delta=0.2)
        self.assertAlmostEqual(100 * (1 - r["iv_after_pct"] / r["iv_now_pct"]), r["crush_pct"], delta=0.2)
        self.assertAlmostEqual(6.0 * math.sqrt(2 / math.pi), r["priced_move_pct"], delta=0.1)

    def test_no_event_priced_is_zero_not_negative(self):
        r = od._crush_from_chain(chain(jump=0.0), EARN, TODAY)
        self.assertEqual((0.0, 0.0), (r["crush_pct"], r["priced_move_pct"]))

    def test_an_expiry_on_the_report_day_does_not_count_as_spanning_it(self):
        exps = ("2027-01-07", "2027-01-15", "2027-02-19")
        self.assertEqual("2027-01-15", od._crush_from_chain(chain(exps=exps), EARN, TODAY)["expiry"])

    def test_quotes_that_cannot_answer_give_no_answer(self):
        self.assertIsNone(od._crush_from_chain(chain(exps=("2027-01-08",)), EARN, TODAY), "one expiry")
        self.assertIsNone(od._crush_from_chain(chain(exps=("2027-01-08", "2027-01-15")), EARN, TODAY), "too close together")
        self.assertIsNone(od._crush_from_chain(chain(**{"2027-02-05": 0.12, "2027-02-19": 0.12}), EARN, TODAY),
                          "impossible prices")
        self.assertEqual(30.0, od._crush_from_chain(chain(**{"2027-02-05": None}), EARN, TODAY)["iv_after_pct"],
                         "one bad quote: the next later expiry is used")
        self.assertIsNone(od._crush_from_chain({}, EARN, TODAY))


class TheList(unittest.TestCase):
    def rows(self, board, sc):
        with mock.patch.object(od._wltable, "get_board", return_value={"rows": board}), \
                mock.patch.object(od, "_schwab", return_value=sc), \
                mock.patch.object(od, "_et_today", return_value=TODAY):
            return od._earnings_crush_rows(14)

    def sc(self, fail=()):
        sc = mock.Mock()
        sc.get_option_chain.side_effect = lambda s, *a, **k: None if s in fail else chain()
        return sc

    def test_the_reporters_soonest_first(self):
        board = [{"symbol": "LATER", "days_to_earnings": 12, "next_earnings": "2027-01-09"},
                 {"symbol": "AAA", "days_to_earnings": 10, "next_earnings": "2027-01-07"},
                 {"symbol": "FAR", "days_to_earnings": 40, "next_earnings": "2027-02-06"},
                 {"symbol": "BAD", "days_to_earnings": 3, "next_earnings": "2026-12-31"},
                 {"symbol": "NONE", "days_to_earnings": None}]
        sc = self.sc(fail=("BAD",))
        rows = self.rows(board, sc)
        self.assertEqual(["AAA", "LATER"], [r["symbol"] for r in rows], "one that fails does not take the rest down")
        self.assertEqual(("2027-01-07", 10), (rows[0]["next_earnings"], rows[0]["days_to_earnings"]))
        self.assertGreater(rows[0]["crush_pct"], 30)
        self.assertNotIn("FAR", [c.args[0] for c in sc.get_option_chain.call_args_list])

    def test_a_long_watchlist_does_not_flood_the_broker(self):
        sc = self.sc()
        self.rows([{"symbol": f"S{i}", "days_to_earnings": i % 14, "next_earnings": str(TODAY + timedelta(days=i % 14))}
                   for i in range(400)], sc)
        self.assertLessEqual(sc.get_option_chain.call_count, od._CRUSH_MAX)

    def test_a_refresh_that_got_nothing_keeps_the_reports_still_ahead(self):
        import threading
        old = {**od._CRUSH, "key": 14, "ts": 0.0, "running": False,
               "rows": [{"symbol": "PAST", "next_earnings": "2026-12-01"}, {"symbol": "AHEAD", "next_earnings": "2027-01-07"}]}

        class Now(threading.Thread):
            def start(self):
                self.run()
        with mock.patch.object(od, "_CRUSH", old), mock.patch.dict(od.os.environ), \
                mock.patch.object(od, "_et_today", return_value=TODAY), \
                mock.patch.object(od, "_earnings_crush_rows", return_value=[]), \
                mock.patch.object(od.threading, "Thread", Now):
            od.os.environ.pop("JERRY_NO_NET", None)
            od._earnings_crush(14)
            self.assertEqual(["AHEAD"], [r["symbol"] for r in old["rows"]])

    def test_without_the_broker_there_is_no_guess(self):
        self.assertEqual([], self.rows([{"symbol": "AAA", "days_to_earnings": 10, "next_earnings": "2027-01-07"}], None))


if __name__ == "__main__":
    unittest.main()
