"""test_bt_options.py (B1) — the options lifecycle engine on deterministic
synthetic fixtures. Every structure, every management path, assignment,
dividends, expiry settlement, buying power, and the no-look-ahead fill.
No network, no randomness.  Run:  python3 -m unittest test_bt_options
"""
import unittest
from datetime import date, datetime, timedelta

from metrics import _bs_price, year_fraction
import bt_options as bo


def mk_bars(start="2026-01-02", closes=None, oh=0.0, ol=0.0):
    """Daily bars on consecutive calendar days. oh/ol pad high/low around
    the close so intra-bar checks have room; open = previous close."""
    d0 = date.fromisoformat(start)
    out = []
    prev = closes[0]
    for i, c in enumerate(closes):
        out.append({"date": (d0 + timedelta(days=i)).isoformat(),
                    "open": prev, "high": max(prev, c) + oh,
                    "low": min(prev, c) - ol, "close": c})
        prev = c
    return out


def flat_bars(n, px=100.0, **kw):
    return mk_bars(closes=[px] * n, **kw)


IV = 0.25
MGMT_NONE = {"hold_to_expiry": True}


class TestBuilders(unittest.TestCase):
    def test_strike_by_delta_sides(self):
        kp = bo.strike_by_delta(100, IV, 45, 0.30, "put")
        kc = bo.strike_by_delta(100, IV, 45, 0.30, "call")
        self.assertLess(kp, 100)
        self.assertGreater(kc, 100)
        # returned strike's delta really is ~0.30 (within snap increment)
        from metrics import _bs_delta
        self.assertAlmostEqual(abs(_bs_delta(100, kp, year_fraction(45), IV, "put")),
                               0.30, delta=0.06)

    def test_structures_shape(self):
        s = bo.build_structure("short_put", 100, IV, 45, {})
        self.assertEqual(len(s["legs"]), 1)
        self.assertEqual(s["legs"][0]["qty"], -1)
        self.assertFalse(s["defined_risk"])

        st = bo.build_structure("short_strangle", 100, IV, 45, {})
        rights = sorted(L["right"] for L in st["legs"])
        self.assertEqual(rights, ["call", "put"])
        self.assertTrue(all(L["qty"] == -1 for L in st["legs"]))

        ic = bo.build_structure("iron_condor", 100, IV, 45, {})
        self.assertEqual(len(ic["legs"]), 4)
        self.assertTrue(ic["defined_risk"])
        self.assertGreater(ic["width"], 0)

        ps = bo.build_structure("put_credit_spread", 100, IV, 45, {})
        ks = sorted(L["strike"] for L in ps["legs"])
        short = next(L for L in ps["legs"] if L["qty"] == -1)
        self.assertEqual(short["strike"], ks[1])          # short the higher put

        cc = bo.build_structure("covered_call", 100, IV, 45, {})
        self.assertEqual(cc["stock"], 100)

        fly = bo.build_structure("iron_fly", 100, IV, 45, {})
        shorts = [L for L in fly["legs"] if L["qty"] == -1]
        self.assertEqual(shorts[0]["strike"], shorts[1]["strike"])  # ATM body

    def test_bp_formulas(self):
        legs = [{"right": "put", "strike": 95, "qty": -1}]
        self.assertEqual(bo.bp_requirement("short_put", legs, 100, 1.5, None), 9500)
        legs2 = [{"right": "put", "strike": 95, "qty": -1},
                 {"right": "put", "strike": 90, "qty": 1}]
        self.assertEqual(bo.bp_requirement("put_credit_spread", legs2, 100, 1.2, 5.0),
                         (5.0 - 1.2) * 100)

    def test_spread_model_monotonic(self):
        # near-dated wider than far-dated; floor respected; capped at 50%.
        self.assertGreater(bo.option_spread(1.0, 100, 100, 1),
                           bo.option_spread(1.0, 100, 100, 45))
        self.assertEqual(bo.option_spread(0.03, 100, 100, 45), 0.02)
        self.assertLessEqual(bo.option_spread(10.0, 100, 60, 0.5), 5.0)


class TestShortPutLifecycle(unittest.TestCase):
    def test_expires_worthless_flat_market(self):
        bars = flat_bars(60)
        t = bo.simulate_position(bars, 0, "short_put", [IV] * 60,
                                 MGMT_NONE, params={"dte": 45})
        self.assertIsNotNone(t)
        self.assertEqual(t["reason"], "expired")
        self.assertTrue(t["is_credit"])
        # Full credit kept minus open costs (no closing legs at expiry).
        want = t["credit"] * 100 - bo.leg_costs(1, 1)
        self.assertAlmostEqual(t["pnl"], want, places=2)
        self.assertEqual(t["priced"], "modeled")

    def test_no_lookahead_fill(self):
        # Entry price must come from bars[i+1].open, not bar i.
        closes = [100.0] * 5 + [130.0] * 55        # jump AFTER signal bar 4
        bars = mk_bars(closes=closes)
        t = bo.simulate_position(bars, 4, "short_put", [IV] * 60,
                                 MGMT_NONE, params={"dte": 45})
        # Fill bar open = close of bar 4 = 100 → strikes near 100, far OTM
        # of the 130 market forever → expires worthless.
        self.assertEqual(t["entry_date"], bars[5]["date"])
        self.assertLess(t["legs"][0]["strike"], 101)

    def test_profit_take_50(self):
        # Rally away from the put → cost-to-close collapses → PT triggers.
        closes = [100.0, 100.0] + [112.0] * 58
        bars = mk_bars(closes=closes)
        t = bo.simulate_position(bars, 0, "short_put", [IV] * 60,
                                 {"profit_take_pct": 50}, params={"dte": 45})
        self.assertEqual(t["reason"], "target")
        # P/L ≈ 50% of credit minus exit spread & fees — must be positive
        # and below the full-credit amount.
        self.assertGreater(t["pnl"], 0)
        self.assertLess(t["pnl"], t["credit"] * 100)
        self.assertTrue(any(e["type"] == "profit_take" for e in t["events"]))

    def test_stop_2x_credit(self):
        # Crash through the strike → buy-back at 2× credit.
        closes = [100.0, 100.0, 100.0] + [80.0] * 57
        bars = mk_bars(closes=closes)
        t = bo.simulate_position(bars, 0, "short_put", [IV] * 60,
                                 {"stop_x_credit": 2.0}, params={"dte": 45})
        self.assertEqual(t["reason"], "stop")
        # Loss ≈ 1× credit (paid 2×, received 1×) plus spread & fees.
        approx = -(t["credit"] * 100)
        self.assertLess(t["pnl"], approx * 0.5)          # a real loss
        self.assertGreater(t["pnl"], approx * 2.5)       # bounded, not runaway

    def test_dte_exit(self):
        bars = flat_bars(60)
        t = bo.simulate_position(bars, 0, "short_put", [IV] * 60,
                                 {"exit_dte": 21}, params={"dte": 45})
        self.assertEqual(t["reason"], "dte_exit")
        d_exit = date.fromisoformat(t["exit_date"])
        d_exp = date.fromisoformat(t["expiry"])
        self.assertLessEqual((d_exp - d_exit).days, 21)
        self.assertGreater(t["pnl"], 0)   # theta collected in a flat market

    def test_deep_itm_assignment(self):
        # Collapse far through the strike → extrinsic dies → assigned.
        closes = [100.0, 100.0, 100.0] + [60.0] * 57
        bars = mk_bars(closes=closes)
        t = bo.simulate_position(bars, 0, "short_put", [IV] * 60,
                                 MGMT_NONE, params={"dte": 45})
        self.assertEqual(t["reason"], "assigned_shares")
        self.assertIn("assigned_leg", t)
        self.assertLess(t["pnl"], 0)      # bought stock at strike, worth 60
        self.assertTrue(any(e["type"] == "assigned" for e in t["events"]))

    def test_expiry_itm_settlement(self):
        # Ends modestly ITM without dying extrinsic → settles at intrinsic.
        closes = [100.0] * 40 + [93.0] * 20
        bars = mk_bars(closes=closes)
        t = bo.simulate_position(bars, 0, "short_put", [IV] * 60,
                                 MGMT_NONE, params={"dte": 45})
        if t["reason"] == "expired":
            k = t["legs"][0]["strike"]
            intrinsic = max(0.0, k - 93.0)
            want = (t["credit"] - intrinsic) * 100 - bo.leg_costs(1, 1)
            self.assertAlmostEqual(t["pnl"], want, places=2)
        else:
            self.assertEqual(t["reason"], "assigned_shares")


class TestCoveredCall(unittest.TestCase):
    def test_called_away_above_strike(self):
        closes = [100.0] * 30 + [120.0] * 30
        bars = mk_bars(closes=closes)
        t = bo.simulate_position(bars, 0, "covered_call", [IV] * 60,
                                 MGMT_NONE, params={"dte": 45})
        self.assertIn(t["reason"], ("called_away",))
        k = t["legs"][0]["strike"]
        # Stock gain capped at the strike + full credit kept.
        self.assertGreater(t["pnl"], 0)
        self.assertLessEqual(t["pnl"],
                             ((k - 100.0) + t["credit"]) * 100)

    def test_expires_otm_shares_retained(self):
        bars = flat_bars(60, px=100.0)
        t = bo.simulate_position(bars, 0, "covered_call", [IV] * 60,
                                 MGMT_NONE, params={"dte": 45})
        self.assertEqual(t["reason"], "expired")
        self.assertTrue(t.get("stock_retained"))
        want = t["credit"] * 100 - bo.leg_costs(1, 1)   # flat stock: option P/L only
        self.assertAlmostEqual(t["pnl"], want, places=2)

    def test_exdiv_early_assignment(self):
        # Deep ITM short call + ex-div where dividend > extrinsic → assigned
        # BEFORE expiry.
        closes = [100.0, 100.0, 100.0] + [118.0] * 57
        bars = mk_bars(closes=closes)
        exdiv = bars[10]["date"]
        t = bo.simulate_position(bars, 0, "covered_call", [IV] * 60,
                                 MGMT_NONE, params={"dte": 45, "target_delta": 0.45},
                                 dividends=[(exdiv, 2.50)])
        self.assertEqual(t["reason"], "called_away")
        self.assertLessEqual(t["exit_date"], exdiv)
        self.assertTrue(any("ex-div" in e.get("detail", "") for e in t["events"]
                            if e["type"] == "assigned"))


    def _exit(self, after, mgmt):
        """100 for five days, then `after`: the trade, and its closing price."""
        bars = mk_bars(closes=[100.0] * 5 + [after] * 60)
        t = bo.simulate_position(bars, 0, "covered_call", [IV] * 65, mgmt, params={"dte": 45})
        return t, next(b["close"] for b in bars if b["date"] == t["exit_date"])

    def test_every_exit_counts_the_shares(self):
        """v5.51: a call closed early booked the option alone. A stock that
        fell 20% showed as a win at "50% of max profit"."""
        for after, mgmt, reason in ((80.0, {"profit_take_pct": 50}, "target"),
                                    (80.0, {"exit_dte": 21}, "dte_exit"),
                                    (80.0, {"roll_dte": 21}, "roll"),
                                    (112.0, {"stop_x_credit": 2.0}, "stop")):
            t, close = self._exit(after, mgmt)
            self.assertEqual(reason, t["reason"])
            shares = (close - 100.0) * 100
            option = t["pnl"] - shares
            # What is left is the option's own result: between losing three
            # credits and keeping one.
            self.assertLess(option, t["credit"] * 100, reason)
            self.assertGreater(option, -t["credit"] * 300, reason)
            self.assertEqual(after < 100, t["pnl"] < 0, reason)
            self.assertEqual(reason != "roll", f"shares sold at ${after:.2f}" in t["events"][-1]["detail"])

    def test_the_daily_curve_counts_them_too(self):
        bars = mk_bars(closes=[100.0] * 5 + [80.0] * 60)
        res = bo.run_portfolio([(bars[0]["date"], "S", 0)], {"S": bars}, {"S": [IV] * 65}, "covered_call",
                               MGMT_NONE, params={"dte": 45}, start_equity=50_000)
        t = res["trades"][0]
        day = next(p for p in res["equity_curve"] if p["date"] == bars[10]["date"])
        self.assertAlmostEqual(50_000 - 2000 + t["credit"] * 100, day["equity"], delta=20)
        self.assertAlmostEqual(50_000 + t["pnl"], res["equity_curve"][-1]["equity"], places=2)


class TestDefinedRisk(unittest.TestCase):
    def test_condor_max_loss_bounded_by_width(self):
        # Violent crash: condor loss can never exceed (width − credit).
        closes = [100.0, 100.0, 100.0] + [50.0] * 57
        bars = mk_bars(closes=closes)
        t = bo.simulate_position(bars, 0, "iron_condor", [IV] * 60,
                                 MGMT_NONE, params={"dte": 45})
        self.assertIsNotNone(t)
        max_loss = (t["bp"])          # defined risk: BP = width − credit
        self.assertGreaterEqual(t["pnl"], -max_loss - bo.leg_costs(4, 1) * 2 - 50)

    def test_condor_profit_take(self):
        bars = flat_bars(60)
        t = bo.simulate_position(bars, 0, "iron_condor", [IV] * 60,
                                 {"profit_take_pct": 50}, params={"dte": 45})
        self.assertEqual(t["reason"], "target")
        self.assertGreater(t["pnl"], 0)

    def test_long_call_profit_take(self):
        closes = [100.0, 100.0] + [111.0] * 58
        bars = mk_bars(closes=closes)
        t = bo.simulate_position(bars, 0, "long_call", [IV] * 60,
                                 {"profit_take_pct": 100},
                                 params={"dte": 45, "strike": {"mode": "atm"}})
        self.assertEqual(t["reason"], "target")
        self.assertFalse(t["is_credit"])
        self.assertGreater(t["pnl"], 0)


class TestRoll(unittest.TestCase):
    def test_roll_signal(self):
        bars = flat_bars(60)
        t = bo.simulate_position(bars, 0, "short_put", [IV] * 60,
                                 {"roll_dte": 21}, params={"dte": 45})
        self.assertEqual(t["reason"], "roll")
        self.assertIn("roll_signal_i", t)
        self.assertGreater(t["roll_signal_i"], 0)
        # Rolled with time left, having collected some theta.
        self.assertGreater(t["pnl"], 0)


class TestAudit(unittest.TestCase):
    def test_events_and_marks_present(self):
        bars = flat_bars(60)
        t = bo.simulate_position(bars, 0, "short_strangle", [IV] * 60,
                                 {"profit_take_pct": 50}, params={"dte": 45})
        self.assertEqual(t["events"][0]["type"], "open")
        self.assertGreater(len(t["marks"]), 3)          # daily audit trail
        self.assertIsNotNone(t["pnl_on_bp"])
        self.assertEqual(t["dte"], 45)




class TestChains(unittest.TestCase):
    def test_roll_chain_links(self):
        bars = flat_bars(140)
        chain = bo.simulate_chain(bars, 0, "short_put", [IV] * 140,
                                  {"roll_dte": 21}, params={"dte": 45})
        self.assertGreaterEqual(len(chain), 2)          # rolled at least once
        self.assertTrue(all(t["chain_id"] == chain[0]["chain_id"] for t in chain))
        self.assertEqual([t["chain_seq"] for t in chain], list(range(len(chain))))
        # links are chronological and non-overlapping
        for a, b in zip(chain, chain[1:]):
            self.assertLessEqual(a["exit_date"], b["entry_date"])

    def test_wheel_assign_then_covered_calls(self):
        # Crash → put assigned; flat after → covered calls until expiry.
        closes = [100.0] * 3 + [70.0] * 137
        bars = mk_bars(closes=closes)
        chain = bo.simulate_chain(bars, 0, "wheel", [IV] * 140,
                                  MGMT_NONE, params={"dte": 30})
        self.assertGreaterEqual(len(chain), 2)
        self.assertEqual(chain[0]["structure"], "short_put")
        self.assertEqual(chain[0]["reason"], "assigned_shares")
        self.assertEqual(chain[1]["structure"], "covered_call")
        self.assertGreater(chain[0]["legs"][0]["strike"], 90)

    def test_the_shares_fall_only_once(self):
        """v5.51: the assigned put booked the fall from its strike to the
        close, and then every covered call booked it again from the strike."""
        for after, mgmt in ((70.0, MGMT_NONE), (70.0, {"roll_dte": 10}), (85.0, MGMT_NONE)):
            bars = mk_bars(closes=[100.0] * 3 + [after] * 137)
            chain = bo.simulate_chain(bars, 0, "wheel", [IV] * 140, mgmt, params={"dte": 30})
            self.assertEqual("assigned_shares", chain[0]["reason"])
            self.assertGreaterEqual(len(chain), 3)
            put = chain[0]
            shares = (after - put["legs"][0]["strike"]) * 100
            self.assertAlmostEqual(put["credit"] * 100 + shares - bo.leg_costs(1, 1), put["pnl"], places=2)
            for t in chain[1:]:
                self.assertGreater(t["pnl"], -5, "a flat stock costs a covered call nothing")
                self.assertLessEqual(t["pnl"], t["credit"] * 100)

    def test_a_rolled_covered_call_keeps_the_shares_it_has(self):
        """The night between two calls belongs to the shares."""
        closes = [100.0 - 0.5 * i for i in range(70)]
        bars = mk_bars(closes=closes)
        for b in bars[1:]:
            b["open"] = b["open"] - 0.3                # part of every fall is a gap
        chain = bo.simulate_chain(bars, 0, "covered_call", [IV] * 70, {"roll_dte": 21}, params={"dte": 45})
        self.assertGreaterEqual(len(chain), 2)
        by_day = {b["date"]: b for b in bars}
        fell = (by_day[chain[-1]["exit_date"]]["close"] - bars[1]["open"]) * 100
        options = sum(t["pnl"] for t in chain) - fell
        credits = sum(t["credit"] for t in chain) * 100
        self.assertGreater(options, 0)
        self.assertLess(options, credits)


class TestPortfolio(unittest.TestCase):
    def _mk(self, n_syms=3, n=90):
        bars_by = {}
        iv_by = {}
        for s in range(n_syms):
            bars_by[f"S{s}"] = flat_bars(n, px=100.0 + s)
            iv_by[f"S{s}"] = [IV] * n
        return bars_by, iv_by

    def test_bp_gating(self):
        bars_by, iv_by = self._mk(n_syms=6)
        sigs = [(bars_by[f"S{s}"][0]["date"], f"S{s}", 0) for s in range(6)]
        # Equity only fits ~2 cash-secured puts (~$9.5k BP each).
        res = bo.run_portfolio(sigs, bars_by, iv_by, "short_put", MGMT_NONE,
                               params={"dte": 45}, start_equity=20_000,
                               budget_per_trade=10_000, max_positions=10)
        opened = {t["symbol"] for t in res["trades"]}
        self.assertLessEqual(len(opened), 2)
        self.assertGreater(res["skipped_bp"], 0)

    def test_max_positions_gating(self):
        bars_by, iv_by = self._mk(n_syms=5)
        sigs = [(bars_by[f"S{s}"][0]["date"], f"S{s}", 0) for s in range(5)]
        res = bo.run_portfolio(sigs, bars_by, iv_by, "short_put", MGMT_NONE,
                               params={"dte": 45}, start_equity=1_000_000,
                               budget_per_trade=10_000, max_positions=2)
        self.assertLessEqual(len({t["symbol"] for t in res["trades"]}), 2)
        self.assertGreater(res["skipped_max_positions"], 0)

    def test_equity_curve_marks_open_positions(self):
        bars_by, iv_by = self._mk(n_syms=1)
        sigs = [(bars_by["S0"][0]["date"], "S0", 0)]
        res = bo.run_portfolio(sigs, bars_by, iv_by, "short_put", MGMT_NONE,
                               params={"dte": 45}, start_equity=50_000)
        curve = res["equity_curve"]
        self.assertGreater(len(curve), 10)              # daily marks, not just exits
        # Flat market short put: equity grinds UP with theta and ends at
        # start + realized.
        self.assertGreaterEqual(curve[-1]["equity"], curve[0]["equity"])
        final = 50_000 + sum(t["pnl"] for t in res["trades"])
        self.assertAlmostEqual(curve[-1]["equity"], final, places=2)




class TestEndToEnd(unittest.TestCase):
    """Grammar → rules → run_backtest → lifecycle portfolio, on a stubbed
    data client. The full v2 path with zero network."""

    # The bars are fixed-date fixtures (400 days from 2026-01-02) and "last
    # 1 year" is measured back from now, so the window held less and less of
    # them as the real date moved on (CI's 400-days-ahead run found it).
    # The backtest's clock is pinned to the day after the last bar.
    AS_OF = datetime(2027, 2, 6, 16, 0)

    def setUp(self):
        import backtest as bt
        as_of = self.AS_OF

        class Pinned(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(as_of.year, as_of.month, as_of.day, as_of.hour, as_of.minute)
        orig = bt.datetime
        bt.datetime = Pinned
        self.addCleanup(setattr, bt, "datetime", orig)

    def _run(self, text, closes=None, n=400):
        import backtest as bt
        closes = closes or [100.0 + 0.01 * i for i in range(n)]
        bars = mk_bars(closes=closes)
        for b in bars:
            b["volume"] = 1_000_000
        class Stub:
            def get_price_history(self, sym, days=365):
                return bars
        bt.configure(lambda: Stub(), lambda s, d: None,
                     lambda: {"starred": ["TEST"], "all": ["TEST"]}, None,
                     earnings_fn=lambda sym: ["2026-03-15"])
        parsed = bt.parse_strategy(text)
        return bt.run_backtest(parsed["rules"])

    def test_csp_managed_end_to_end(self):
        res = self._run("sell a 30 delta put 45 dte on TEST, take profit at "
                        "50% of credit, stop at 2x credit, exit at 21 dte, last 1 year")
        self.assertNotIn("error", res)
        self.assertEqual(res["structure"], "short_put")
        self.assertGreater(res["n_trades"], 3)
        m = res["metrics"]
        self.assertEqual(m["equity_curve_kind"], "daily_mark_to_model")
        self.assertIn("assignments", m)
        self.assertTrue(res["modeled"]["option_premiums"])
        # Continuous entry in a gently rising market with a 50% PT: every
        # trade should be a winner or a dte-exit, none held past expiry+1.
        for t in res["trades"]:
            self.assertIn(t["reason"], ("target", "dte_exit", "expired", "stop",
                                        "assigned_shares", "roll", "called_away"))
            self.assertEqual(t["symbol"], "TEST")

    def test_strangle_end_to_end(self):
        res = self._run("sell strangles on TEST at 20 delta, 45 dte, "
                        "take profit at 50%, last 1 year")
        self.assertNotIn("error", res)
        self.assertEqual(res["structure"], "short_strangle")
        self.assertGreater(res["n_trades"], 2)

    def test_earnings_skip_filter_applies(self):
        import backtest as bt
        base = self._run("sell a 30 delta put 45 dte on TEST, last 1 year")
        # Same run with skip-earnings: signals near 2026-03-15 must vanish.
        filt = self._run("sell a 30 delta put 45 dte on TEST, skip earnings week, last 1 year")
        self.assertNotIn("error", filt)
        from datetime import date as _d
        for t in filt["trades"]:
            d = _d.fromisoformat(t["entry_date"])
            # entry fills are signal+1: signals within ±5d of 3/15 were dropped
            self.assertGreater(abs((d - _d(2026, 3, 15)).days), 4)

    def test_legacy_long_option_path_still_works(self):
        res = self._run("buy calls 30 dte at the money on TEST when rsi is below 40, "
                        "50% profit target, hold for 10 days, last 1 year")
        self.assertNotIn("error", res)
        self.assertNotIn("structure", res)      # legacy engine path


if __name__ == "__main__":
    unittest.main()
