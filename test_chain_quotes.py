"""The option chain loader never invents a bid (v5.51).

A zero bid was filled in from the last trade (last x 0.97) even when the feed
sent a live ask, so a put nobody would buy showed a 0.58 bid beside a 0.05 ask.
A quote is built from the last trade only when both sides are missing, and is
marked so the strike engine can tell."""
import os
import unittest
from datetime import date
from unittest import mock

os.environ.setdefault("JERRY_NO_NET", "1")

import pandas as pd  # noqa: E402

import options_dashboard as od  # noqa: E402

EXP = "2026-12-31"
#        strike  bid   ask   last
QUOTES = ((88.0, 0.00, 0.05, 0.60),      # no bid
          (90.0, 0.00, 0.00, 0.80),      # no quote, only a trade
          (92.0, 1.00, 1.10, 1.02),      # a real market
          (94.0, 0.00, 0.00, 0.00))      # nothing at all


class NoInventedBid(unittest.TestCase):
    def check(self, rows):
        r = {o["strike"]: o for o in rows}
        self.assertEqual((0.0, 0.05), (r[88.0]["bid"], r[88.0]["ask"]))
        self.assertFalse(r[88.0]["quote_est"])
        self.assertAlmostEqual(0.80 * 0.97, r[90.0]["bid"])
        self.assertAlmostEqual(0.80 * 1.03, r[90.0]["ask"])
        self.assertTrue(r[90.0]["quote_est"])
        self.assertEqual((1.00, 1.10, 1.02), (r[92.0]["bid"], r[92.0]["ask"], r[92.0]["last"]))
        self.assertFalse(r[92.0]["quote_est"])
        self.assertEqual((0, 0), (r[94.0]["bid"], r[94.0]["ask"]))
        self.assertFalse(r[94.0]["quote_est"])

    def test_schwab(self):
        legs = [{"strike": k, "bid": b, "ask": a, "last": t, "iv": 0.4, "volume": 5, "openInterest": 9,
                 "delta": -0.2, "theta": -0.1, "gamma": 0.02, "vega": 0.1} for k, b, a, t in QUOTES]
        sc = mock.Mock()
        sc.get_option_chain.return_value = {"expirations": [EXP], "underlying": {"last": 100.0},
                                            "chains": {EXP: {"calls": legs, "puts": legs}}}
        with mock.patch.object(od, "_schwab", return_value=sc), \
                mock.patch.object(od, "_greek_inputs", return_value=(0.04, 0.0)):
            calls, puts, _, _ = od.load_option_chain("AAPL", date(2027, 1, 1))
        self.check(calls)
        self.check(puts)

    def test_yahoo(self):
        side = pd.DataFrame([{"strike": k, "bid": b, "ask": a, "lastPrice": t, "impliedVolatility": 0.4,
                              "volume": 5, "openInterest": 9} for k, b, a, t in QUOTES])
        tk = mock.Mock(options=(EXP,))
        tk.option_chain.return_value = mock.Mock(calls=side, puts=side)
        tk.history.return_value = pd.DataFrame({"Close": [100.0]})
        with mock.patch.object(od, "_schwab", return_value=None), \
                mock.patch.object(od, "_greek_inputs", return_value=(0.04, 0.0)), \
                mock.patch.object(od.yf, "Ticker", return_value=tk):
            calls, puts, _, _ = od.load_option_chain("AAPL", date(2027, 1, 1))
        self.check(calls)
        self.check(puts)


if __name__ == "__main__":
    unittest.main()
