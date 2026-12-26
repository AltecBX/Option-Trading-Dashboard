"""test_spike_scan.py — the board that sells into today's runs.

The guards here are the ones that keep a fast board honest:

  * the ruler is sigma, so a 3.6% day on a wild name does not outrank a
    16% day on a quiet one;
  * only same-day expiries, and only strikes ABOVE where the stock is;
  * the ranking is credit minus the measured settlement, and that number
    improves as the session runs out — the whole basis of the trade;
  * a takeover headline is refused outright, not ranked;
  * nothing is listed without a real bid, and every refusal keeps its reason;
  * the worker does not run when the market is shut or nobody is looking.
"""
import math
import os
import time
import unittest
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import spike_scan as sk
import spike_evidence as sev


def _walk(n=400, start=100.0, step=0.03, seed=5):
    import random
    rng = random.Random(seed)
    out, px = [], start
    d = date(2024, 1, 1)
    for _ in range(n):
        while d.weekday() > 4:
            d += timedelta(days=1)
        r = rng.gauss(0, step)
        o = px
        px = px * math.exp(r)
        out.append({"date": d.isoformat(), "open": o, "close": px,
                    "high": max(o, px) * 1.004, "low": min(o, px) * 0.996, "volume": 5e6})
        d += timedelta(days=1)
    return out


BARS = {"RUN": _walk(step=0.03, seed=5), "CALM": _walk(step=0.005, seed=6),
        "WILD": _walk(step=0.06, seed=7)}
TODAY = date.fromisoformat(BARS["RUN"][-1]["date"])


def _n(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _chain(spot, expiry=None, rich=1.0, bid_ok=True, oi=800):
    """A same-day call ladder. `rich` scales the credit so a test can make a
    strike worth selling or not."""
    exp = (expiry or TODAY).isoformat()
    t = 3.0 / 6.5 / 252
    iv = 1.4
    calls = []
    step = max(0.5, round(spot * 0.01, 2))
    k = math.floor(spot / step) * step
    while k <= spot * 1.4:
        d1 = (math.log(spot / k) + 0.5 * iv * iv * t) / (iv * math.sqrt(t))
        px = (spot * _n(d1) - k * _n(d1 - iv * math.sqrt(t))) * rich
        if px >= 0.02:
            calls.append({"strike": round(k, 2),
                          "bid": round(px * 0.95, 2) if bid_ok else 0.0,
                          "ask": round(px * 1.05, 2), "iv": iv, "delta": 0.3,
                          "openInterest": oi, "volume": 200})
        k += step
    return {"underlying": {"last": spot}, "chains": {exp: {"calls": calls, "puts": []}}}


def _board(rows):
    return {"rows": rows}


def _wire(rows, now_hour=14, catalyst=None, bars_fn=None):
    # configure() ASSIGNS every global, so calling it twice to change one knob
    # silently wipes the others (the board getter included, which leaves
    # stage1 with nothing to scan). Everything a test needs goes in one call.
    sk._TABLES.clear()
    sk._SIGMAS.clear()
    sk.configure(
        board_getter=lambda: _board(rows),
        # A test passes False to mean "no provider at all"; None means
        # "use the default fixture".
        bars_fn=(None if bars_fn is False else
                 bars_fn if bars_fn is not None else (lambda s: BARS.get(s))),
        market_open_fn=lambda: True, catalyst_fn=catalyst,
        now_fn=lambda: datetime(TODAY.year, TODAY.month, TODAY.day, now_hour, 0).astimezone())


class Stage1(unittest.TestCase):
    def test_the_ruler_is_sigma_not_percent(self):
        # WILD moves 12% — three times CALM's 4% — but on its own volatility
        # that is the SMALLER event, and the board must say so.
        _wire([{"symbol": "CALM", "last": 104.0, "change": 4.0, "avg_volume": 5e6},
               {"symbol": "WILD", "last": 112.0, "change": 12.0, "avg_volume": 5e6}])
        cands, universe = sk.stage1()
        self.assertEqual(universe, 2)
        self.assertEqual(len(cands), 2)
        self.assertEqual(cands[0]["symbol"], "CALM",
                         "the smaller percentage was the bigger event for that stock")
        self.assertGreater(cands[0]["move_sigma"], cands[1]["move_sigma"])
        self.assertLess(cands[0]["change_pct"], cands[1]["change_pct"],
                        "and it got there on a smaller percentage move")

    def test_a_small_move_in_its_own_terms_is_not_a_candidate(self):
        _wire([{"symbol": "WILD", "last": 101.0, "change": 1.0, "avg_volume": 5e6}])
        self.assertEqual(sk.stage1()[0], [])

    def test_down_days_are_not_on_a_call_selling_board(self):
        _wire([{"symbol": "CALM", "last": 96.0, "change": -4.0, "avg_volume": 5e6}])
        self.assertEqual(sk.stage1()[0], [])

    def test_penny_names_are_skipped(self):
        _wire([{"symbol": "CALM", "last": 2.0, "change": 25.0, "avg_volume": 5e6}])
        self.assertEqual(sk.stage1()[0], [])

    def test_a_name_without_history_cannot_be_measured_so_is_not_offered(self):
        _wire([{"symbol": "NOPE", "last": 50.0, "change": 20.0, "avg_volume": 5e6}])
        self.assertEqual(sk.stage1()[0], [])


class TheQuotesAreLive(unittest.TestCase):
    # Jerry, after the same finding on At the line: "Also fix Sold into
    # strength so it uses live quotes too." The board is rebuilt at 9 AM and
    # 6 PM; a run that started at 10 was invisible here until the evening.
    def test_a_live_quote_overrides_a_flat_board(self):
        _wire([{"symbol": "CALM", "last": 100.0, "change": 0.0, "avg_volume": 5e6}])
        sk._QUOTES_FN = lambda syms: {"CALM": {"last": 104.0, "change_pct": 4.0}}
        try:
            cands, _n = sk.stage1()
        finally:
            sk._QUOTES_FN = None
        self.assertEqual([c["symbol"] for c in cands], ["CALM"], "the board said flat; the quote says it ran")
        self.assertAlmostEqual(cands[0]["last"], 104.0)

    def test_the_board_answers_when_the_feed_cannot(self):
        _wire([{"symbol": "CALM", "last": 104.0, "change": 4.0, "avg_volume": 5e6}])
        sk._QUOTES_FN = lambda syms: (_ for _ in ()).throw(RuntimeError("feed down"))
        try:
            cands, _n = sk.stage1()
        finally:
            sk._QUOTES_FN = None
        self.assertEqual([c["symbol"] for c in cands], ["CALM"])
        self.assertEqual(sk.snapshot()["quotes_live"], 0)


class Budget(unittest.TestCase):
    """A 1,289-name watchlist must not cost a daily-bar fetch per green name.
    The first version did, which is hundreds of broker calls on a shared
    110-a-minute budget every morning — it would have worked and starved
    everything else in the app while doing it."""

    def _big_board(self, n=700):
        return [{"symbol": f"S{i:04d}", "last": 100.0, "change": 0.5 + (i % 40) * 0.5,
                 "avg_volume": 5e6} for i in range(n)]

    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp(prefix="spikebudget_")
        self.fetches = {"n": 0}
        sk._SIGMAS.clear(); sk._TABLES.clear()

        def bars_fn(sym):
            self.fetches["n"] += 1
            return BARS["RUN"]
        self.bars_fn = bars_fn
        sk.configure(board_getter=lambda: {"rows": self._big_board()}, bars_fn=bars_fn,
                     market_open_fn=lambda: True, data_dir=self.tmp,
                     now_fn=lambda: datetime(TODAY.year, TODAY.month, TODAY.day, 14, 0).astimezone())

    def test_a_cold_pass_is_bounded_not_a_full_sweep(self):
        cfg = sk.config()
        budget = int(cfg["scan"]["cold_fetches_per_pass"])
        sk.stage1(cfg)
        self.assertLessEqual(self.fetches["n"], budget,
                             "stage 1 swept the whole board for bars")
        self.assertGreater(sk._STATE["warming"], 0,
                           "the names it could not judge yet must be counted")

    def test_the_biggest_movers_are_warmed_first(self):
        seen = []

        def bars_fn(sym):
            seen.append(sym)
            return BARS["RUN"]
        sk.configure(board_getter=lambda: {"rows": self._big_board()}, bars_fn=bars_fn,
                     market_open_fn=lambda: True, data_dir=self.tmp,
                     now_fn=lambda: datetime(TODAY.year, TODAY.month, TODAY.day, 14, 0).astimezone())
        board = {r["symbol"]: r["change"] for r in self._big_board()}
        sk.stage1()
        moves = [board[s] for s in seen]
        self.assertEqual(moves, sorted(moves, reverse=True),
                         "the cache should warm on the biggest movers first")

    def test_a_warm_cache_costs_nothing(self):
        sk.stage1()
        before = self.fetches["n"]
        sk._STATE["warming"] = 0
        # every symbol already measured is answered for free on the next pass
        warmed = set(sk._SIGMAS)
        sk.configure(board_getter=lambda: {"rows": [r for r in self._big_board()
                                                    if r["symbol"] in warmed]},
                     bars_fn=self.bars_fn, market_open_fn=lambda: True, data_dir=self.tmp,
                     now_fn=lambda: datetime(TODAY.year, TODAY.month, TODAY.day, 14, 0).astimezone())
        sk.stage1()
        self.assertEqual(self.fetches["n"], before, "a known name was re-fetched")

    def test_the_cache_survives_a_restart(self):
        sk.stage1()
        n = len(sk._SIGMAS)
        self.assertGreater(n, 0)
        sk._SIGMAS.clear()
        sk._load_sigmas()
        self.assertEqual(len(sk._SIGMAS), n, "the volatility cache did not persist")

    def test_a_stale_sigma_is_not_trusted_forever(self):
        old = (datetime.now() - timedelta(days=90)).date().isoformat()
        sk._SIGMAS["ZZZZ"] = (old, 0.03)
        self.assertIsNone(sk._cached_sigma("ZZZZ"))
        fresh = sk._now().date().isoformat()
        sk._SIGMAS["ZZZZ"] = (fresh, 0.03)
        self.assertAlmostEqual(sk._cached_sigma("ZZZZ"), 0.03)


class Clock(unittest.TestCase):
    def test_the_session_fraction_tracks_the_bell(self):
        d = datetime(2026, 9, 4, 9, 30).astimezone()
        self.assertEqual(sk.elapsed_fraction(d), 0.0)
        self.assertAlmostEqual(sk.elapsed_fraction(d.replace(hour=12, minute=45)), 0.5, places=2)
        self.assertEqual(sk.elapsed_fraction(d.replace(hour=16, minute=0)), 1.0)
        self.assertEqual(sk.elapsed_fraction(d.replace(hour=8, minute=0)), 0.0)
        self.assertEqual(sk.elapsed_fraction(d.replace(hour=19, minute=0)), 1.0)


class Pricing(unittest.TestCase):
    def setUp(self):
        _wire([{"symbol": "RUN", "last": 118.0, "change": 18.0, "avg_volume": 5e6}])
        self.cfg = sk.config()
        self.cand = sk.stage1(self.cfg)[0][0]

    def test_only_strikes_above_the_current_price_are_offered(self):
        res = sk.analyze(self.cand, _chain(118.0), BARS["RUN"], self.cfg)
        self.assertTrue(res["rows"])
        for r in res["rows"]:
            self.assertGreater(r["strike"], res["spot"])

    def test_only_same_day_expiries(self):
        far = _chain(118.0, expiry=TODAY + timedelta(days=7))
        self.assertIsNone(sk.analyze(self.cand, far, BARS["RUN"], self.cfg))

    def test_the_edge_is_the_credit_less_the_measured_settlement(self):
        res = sk.analyze(self.cand, _chain(118.0), BARS["RUN"], self.cfg)
        for r in res["rows"]:
            self.assertAlmostEqual(r["edge_per_share"], r["credit"] - r["settles"], places=9)
            self.assertAlmostEqual(r["edge_per_contract"], r["edge_per_share"] * 100, places=6)

    def test_the_same_strike_improves_as_the_session_runs_out(self):
        def edge_at(hour):
            _wire([{"symbol": "RUN", "last": 118.0, "change": 18.0, "avg_volume": 5e6}], now_hour=hour)
            cfg = sk.config()
            c = sk.stage1(cfg)[0][0]
            res = sk.analyze(c, _chain(118.0), BARS["RUN"], cfg)
            row = sorted(res["rows"], key=lambda r: r["strike"])[0]
            return row["edge_per_contract"], row["strike"]
        early, k1 = edge_at(10)
        late, k2 = edge_at(15)
        self.assertEqual(k1, k2)
        self.assertLess(early, late)

    def test_a_further_strike_settles_for_less(self):
        res = sk.analyze(self.cand, _chain(118.0), BARS["RUN"], self.cfg)
        by_k = sorted(res["rows"], key=lambda r: r["strike"])
        for a, b in zip(by_k, by_k[1:]):
            self.assertLessEqual(b["settles"], a["settles"] + 1e-9)
            self.assertLessEqual(b["p_close_above"], a["p_close_above"] + 1e-9)

    def test_every_row_carries_its_evidence_and_its_provenance(self):
        res = sk.analyze(self.cand, _chain(118.0), BARS["RUN"], self.cfg)
        for r in res["rows"]:
            for f in ("p_close_above", "p_touch", "p_finishes_at_high", "grade",
                      "n_own", "weight_own", "session_basis", "move_sigma",
                      "beyond_sigma", "sigma_annual", "settles_full_session"):
                self.assertIn(f, r)
            self.assertGreaterEqual(r["p_touch"], r["p_close_above"] - 1e-9)


class Refusals(unittest.TestCase):
    def setUp(self):
        _wire([{"symbol": "RUN", "last": 118.0, "change": 18.0, "avg_volume": 5e6}])
        self.cfg = sk.config()
        self.cand = sk.stage1(self.cfg)[0][0]

    def test_no_bid_is_no_trade(self):
        res = sk.analyze(self.cand, _chain(118.0, bid_ok=False), BARS["RUN"], self.cfg)
        if res:
            keep, refused = sk.qualify(res["rows"], self.cfg)
            self.assertEqual(keep, [])
            self.assertTrue(any("bid" in " ".join(r["why"]) for r in refused))

    def test_thin_open_interest_is_refused_with_the_reason(self):
        res = sk.analyze(self.cand, _chain(118.0, oi=1), BARS["RUN"], self.cfg)
        keep, refused = sk.qualify(res["rows"], self.cfg)
        self.assertEqual(keep, [])
        self.assertTrue(any("open interest" in " ".join(r["why"]) for r in refused))

    def test_a_fairly_priced_chain_leaves_no_edge_and_says_so(self):
        res = sk.analyze(self.cand, _chain(118.0, rich=0.25), BARS["RUN"], self.cfg)
        keep, refused = sk.qualify(res["rows"], self.cfg)
        self.assertEqual(keep, [])
        self.assertTrue(any("settlement" in " ".join(r["why"]) for r in refused))

    def test_a_rich_chain_does_qualify(self):
        res = sk.analyze(self.cand, _chain(118.0, rich=4.0), BARS["RUN"], self.cfg)
        keep, _ref = sk.qualify(res["rows"], self.cfg)
        self.assertTrue(keep, "a chain paying four times fair value must produce a trade")
        for r in keep:
            self.assertGreater(r["edge_per_contract"], 0)

    def test_a_takeover_spike_is_never_listed(self):
        cfg = sk.config()
        for kind in cfg["events"]["refuse_kinds"]:
            _wire([{"symbol": "RUN", "last": 118.0, "change": 18.0, "avg_volume": 5e6}],
                  catalyst=lambda s, k=kind: {"kind": k})
            self.assertIsNotNone(sk._catalyst_refusal("RUN", sk.config()))
        _wire([{"symbol": "RUN", "last": 118.0, "change": 18.0, "avg_volume": 5e6}],
              catalyst=lambda s: {"kind": "EARNINGS"})
        self.assertIsNone(sk._catalyst_refusal("RUN", sk.config()))

    def test_a_thin_underlying_is_refused(self):
        _wire([{"symbol": "RUN", "last": 118.0, "change": 18.0, "avg_volume": 100}])
        cfg = sk.config()
        cand = sk.stage1(cfg)[0][0]
        res = sk.analyze(cand, _chain(118.0, rich=4.0), BARS["RUN"], cfg)
        keep, refused = sk.qualify(res["rows"], cfg)
        self.assertEqual(keep, [])
        self.assertTrue(any("thin" in " ".join(r["why"]) for r in refused))


class WhyItCouldNotLook(unittest.TestCase):
    """The refusal used to say "no chain or no bars" for four different
    things — two of them ordinary and two of them faults — and the headline
    said "no same-day call clears the floors" whatever had happened. A reader
    could not tell a quiet Tuesday from a broken feed."""

    class FakeBroker:
        def __init__(self, result):
            self.result = result

        def get_option_chain(self, sym, **kw):
            if isinstance(self.result, Exception):
                raise self.result
            return self.result

    def _run(self, chain_result, bars_fn=None):
        _wire([{"symbol": "RUN", "last": 118.0, "change": 18.0, "avg_volume": 5e6}])
        if bars_fn is not None:
            # stage1 needs bars to compute a sigma, so a name with no bars at
            # all never becomes a candidate and never reaches the refusal.
            # The case that DOES reach it is the real one: the sigma is
            # already cached (it has a four-day life) and the bars provider
            # has since started failing. Warm the cache, then break only the
            # provider — configure() would reset every other global.
            sk.stage1(sk.config())
            sk._BARS_FN = bars_fn                          # noqa: SLF001
        sk._scan(self.FakeBroker(chain_result))            # noqa: SLF001
        return list(sk._STATE["refused"])                  # noqa: SLF001

    def test_a_stock_with_no_option_expiring_today_says_exactly_that(self):
        # The common case on any day but Friday, and NOT a fault.
        ref = self._run({"underlying": {"last": 118.0}, "expirations": [], "chains": {}})
        self.assertEqual([r["gate"] for r in ref], ["expiry"])
        why = " ".join(ref[0]["why"])
        self.assertIn("no options on this name expire", why)
        self.assertNotIn("no chain", why)
        # Dates are spelled out, never ISO.
        self.assertRegex(why, r"[A-Z][a-z]+ \d{1,2}, \d{4}")
        self.assertNotRegex(why, r"\d{4}-\d{2}-\d{2}")

    def test_a_feed_that_did_not_answer_is_called_a_fault(self):
        ref = self._run(None)
        self.assertEqual([r["gate"] for r in ref], ["data"])
        self.assertIn("did not answer", " ".join(ref[0]["why"]))

    def test_a_feed_that_raised_names_the_error(self):
        ref = self._run(RuntimeError("connection reset"))
        self.assertEqual([r["gate"] for r in ref], ["data"])
        self.assertIn("connection reset", " ".join(ref[0]["why"]))

    def test_missing_price_history_is_not_confused_with_a_missing_chain(self):
        ref = self._run(_chain(118.0), bars_fn=lambda s: None)
        self.assertEqual([r["gate"] for r in ref], ["data"])
        why = " ".join(ref[0]["why"])
        self.assertIn("price history", why)
        self.assertNotIn("options", why)

    def test_price_history_that_is_not_wired_up_says_so(self):
        _wire([], bars_fn=False)                # False -> configure gets None
        bars, why = sk._bars_with_reason("RUN")            # noqa: SLF001
        self.assertIsNone(bars)
        self.assertIn("not wired up", why)

    def test_price_history_that_raised_is_not_reported_as_absent(self):
        def boom(_sym):
            raise RuntimeError("boom")
        _wire([], bars_fn=boom)
        bars, why = sk._bars_with_reason("RUN")            # noqa: SLF001
        self.assertIsNone(bars)
        self.assertIn("boom", why)

    def test_an_expiry_exists_but_no_call_clears_reads_differently(self):
        # Not a data problem at all: the chain is there and was priced.
        ref = self._run(_chain(118.0, rich=0.25))
        self.assertFalse([r for r in ref if r.get("gate") == "data"],
                         "a priced chain was reported as missing data")

    def test_both_chain_shapes_count_as_having_an_expiry(self):
        # The Schwab normalizer fills `expirations`; a fixture fills `chains`.
        self.assertEqual(sk._chain_expiries({"expirations": ["2026-09-09"]}),   # noqa: SLF001
                         ["2026-09-09"])
        self.assertEqual(sk._chain_expiries({"chains": {"2026-09-09": {}}}),    # noqa: SLF001
                         ["2026-09-09"])
        self.assertEqual(sk._chain_expiries({"expirations": [], "chains": {}}), [])  # noqa: SLF001
        self.assertEqual(sk._chain_expiries(None), [])                          # noqa: SLF001


class TheHeadlineNamesTheRightReason(unittest.TestCase):
    W = "on September 9, 2026"

    def setUp(self):
        self.cands = [{"symbol": s} for s in ("AAA", "BBB", "CCC")]

    def test_nothing_ran_is_its_own_answer(self):
        out = sk._why_nothing([], [], self.W)              # noqa: SLF001
        self.assertIn("Nothing has run far enough", out)

    def test_every_name_lacking_an_expiry_blames_the_calendar(self):
        out = sk._why_nothing(self.cands, [{"gate": "expiry"}] * 3, self.W)   # noqa: SLF001
        self.assertIn("no options expiring", out)
        self.assertIn("calendar, not the scanner", out)
        self.assertNotIn("clears the floors", out)

    def test_a_single_data_fault_leads_the_headline(self):
        # One fault among ordinary refusals must not be buried: it is the only
        # one that means something is actually wrong.
        out = sk._why_nothing(self.cands,                                      # noqa: SLF001
                              [{"gate": "expiry"}, {"gate": "expiry"},
                               {"gate": "data"}], self.W)
        self.assertIn("could not be checked at all", out)
        self.assertIn("fault rather than a quiet market", out)

    def test_floors_are_still_floors_when_the_data_was_all_there(self):
        out = sk._why_nothing(self.cands, [{"gate": "select"}] * 3, self.W)   # noqa: SLF001
        self.assertIn("no call cleared the floors", out)
        self.assertNotIn("fault", out)

    def test_the_window_phrase_is_spelled_out_and_follows_max_dte(self):
        sk.configure(now_fn=lambda: datetime(2026, 9, 9, 14, 0).astimezone())
        one_day = sk._expiry_window_words({"select": {"max_dte": 0}})          # noqa: SLF001
        self.assertEqual(one_day, "on September 9, 2026")
        spread = sk._expiry_window_words({"select": {"max_dte": 3}})           # noqa: SLF001
        self.assertIn("between September 9, 2026 and September 12, 2026", spread)
        for words in (one_day, spread):
            self.assertNotRegex(words, r"\d{4}-\d{2}-\d{2}")


class Board(unittest.TestCase):
    def test_a_closed_market_starts_no_worker_and_says_why(self):
        # "Closed" has three wordings on the clock (holiday, pre-market, after
        # the bell), so a test about the closed one has to say WHEN it is:
        # noon on a Saturday. Left to the real clock this passed on weekends
        # and read "Pre-market" on a Monday morning — including the Monday
        # the time-travel run landed on.
        sk.configure(board_getter=lambda: _board([]), bars_fn=lambda s: BARS.get(s),
                     market_open_fn=lambda: False,
                     now_fn=lambda: datetime(2026, 9, 12, 12, 0).astimezone())
        with sk._LOCK:
            sk._STATE["rows"] = []
        out = sk.snapshot()
        self.assertTrue(out["no_trade"])
        self.assertIn("closed", out["no_trade_reason"])
        self.assertFalse(out["scanning"])

    def test_the_payload_carries_what_the_card_needs(self):
        sk.configure(board_getter=lambda: _board([]), bars_fn=lambda s: BARS.get(s),
                     market_open_fn=lambda: False)
        out = sk.snapshot()
        for f in ("version", "evidence_version", "rows", "candidates", "refused",
                  "elapsed", "session_profile", "prior", "universe", "scanned"):
            self.assertIn(f, out)
        self.assertGreater(out["prior"]["n_sessions"], 100000)

    def test_detail_for_a_name_not_on_the_board_is_an_error_not_a_crash(self):
        d = sk.detail("NOPE")
        self.assertFalse(d["ok"])
        self.assertIn("error", d)

    def test_the_session_profile_falls_back_rather_than_inventing_one(self):
        sk.configure(board_getter=lambda: _board([]), bars_fn=lambda s: BARS.get(s),
                     market_open_fn=lambda: False, minute_day_fn=None)
        with sk._LOCK:
            sk._STATE["profile"] = None
            sk._STATE["profile_day"] = None
        self.assertIsNone(sk.session_profile())
        self.assertIn("MODELED", sk.snapshot()["session_profile"])


class TheProfileReadsTheExchangeClock(unittest.TestCase):
    """v5.51. The minute bars were placed by the server's own clock, which is
    UTC: only the first ninety minutes of each session counted, filed under
    the afternoon, so at 2 PM the card believed the whole day was ahead."""

    def setUp(self):
        self.tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

    def tearDown(self):
        os.environ.pop("TZ", None) if self.tz is None else os.environ.__setitem__("TZ", self.tz)
        time.tzset()
        with sk._LOCK:
            sk._STATE["profile"] = sk._STATE["profile_day"] = None

    def test_an_even_day_is_half_spent_at_lunch(self):
        et = ZoneInfo("America/New_York")

        def minute_day(_sym, iso):
            t0 = datetime.fromisoformat(iso).replace(hour=9, minute=30, tzinfo=et).timestamp()
            return [{"ts": (t0 + 60 * i) * 1000, "close": 100.0 + (i % 2) * 0.1} for i in range(390)]
        for day in (date(2026, 12, 21), date(2026, 8, 14)):          # winter and summer time
            sk.configure(minute_day_fn=minute_day,
                         now_fn=lambda: datetime(day.year, day.month, day.day, 14, 0, tzinfo=et))
            prof = dict((round(f, 3), v) for f, v in sk.session_profile(refresh=True))
            self.assertAlmostEqual(0.5, prof[0.5], 2, day)
            self.assertAlmostEqual(0.25, (prof[round(19 / 26, 3)] + prof[round(20 / 26, 3)]) / 2, 2, day)


class TheCalendar(unittest.TestCase):
    """The session clock has to follow the market's calendar, not a constant.

    This board is priced almost entirely on how much of the day is left, so
    a 4:00 PM assumption on a 1:00 PM day is not a cosmetic bug — it triples
    the risk the card believes is still ahead."""

    HALF = date(2026, 11, 27)        # the Friday after Thanksgiving, 1:00 PM bell
    FULL = date(2026, 11, 30)        # the Monday after, a normal session
    SHUT = date(2026, 9, 7)          # Labor Day

    def _at(self, d, hour, minute=0):
        sk.configure(now_fn=lambda: datetime(d.year, d.month, d.day, hour, minute).astimezone())

    def test_a_half_day_is_mostly_gone_by_half_past_noon(self):
        self._at(self.HALF, 12, 30)
        self.assertAlmostEqual(sk.elapsed_fraction(), 3.0 / 3.5, places=3)

    def test_the_same_clock_time_on_a_normal_day_is_not(self):
        self._at(self.FULL, 12, 30)
        self.assertAlmostEqual(sk.elapsed_fraction(), 3.0 / 6.5, places=3)

    def test_the_half_day_bell_ends_the_session(self):
        self._at(self.HALF, 13, 30)
        self.assertEqual(sk.elapsed_fraction(), 1.0)
        self._at(self.FULL, 13, 30)
        self.assertLess(sk.elapsed_fraction(), 1.0)

    def test_a_closed_day_says_which_holiday_and_when_it_reopens(self):
        self._at(self.SHUT, 11, 0)
        reason = sk._closed_reason()                              # noqa: SLF001
        self.assertIn("Labor Day", reason)
        self.assertIn("September 8, 2026", reason)

    def test_before_the_bell_the_day_has_not_happened_yet(self):
        """At 7:26 AM the app bar said "Pre-market" and this board said the
        market was closed FOR THE DAY — the app contradicting itself, and this
        was the half that was wrong. Morning and evening are not the same news:
        one says wait, the other says today paid nothing."""
        self._at(self.FULL, 7, 26)
        reason = sk._closed_reason()                              # noqa: SLF001
        self.assertIn("Pre-market", reason)
        self.assertNotIn("closed for the day", reason)
        self.assertEqual("pre", sk.market_phase())

    def test_after_the_bell_it_has(self):
        self._at(self.FULL, 17, 0)
        reason = sk._closed_reason()                              # noqa: SLF001
        self.assertIn("closed for the day", reason)
        self.assertNotIn("Pre-market", reason)
        self.assertEqual("post", sk.market_phase())

    def test_the_phase_follows_the_same_bell_the_elapsed_clock_does(self):
        """Two clocks in one module is how the first contradiction happened.
        market_phase and elapsed_fraction must agree at every boundary,
        including the early close on a half day."""
        for day in (self.FULL, self.HALF):
            for hour, minute in ((7, 26), (9, 29), (9, 31), (12, 30),
                                 (13, 30), (15, 59), (16, 1), (20, 0)):
                self._at(day, hour, minute)
                phase, frac = sk.market_phase(), sk.elapsed_fraction()
                where = f"{day} {hour:02d}:{minute:02d}"
                if phase == "pre":
                    self.assertEqual(0.0, frac, where)
                elif phase == "post":
                    self.assertEqual(1.0, frac, where)
                else:
                    self.assertTrue(0.0 < frac < 1.0, f"{where}: {frac}")

    def test_a_holiday_is_neither_morning_nor_evening(self):
        self._at(self.SHUT, 7, 26)
        self.assertEqual("holiday", sk.market_phase())
        self.assertIn("Labor Day", sk._closed_reason())           # noqa: SLF001

    def test_the_calendar_note_never_shows_an_iso_date(self):
        self._at(self.SHUT, 11, 0)
        note = sk._calendar_note()                                # noqa: SLF001
        self.assertEqual(note["date"], "September 7, 2026")
        self.assertFalse(note["is_session"])
        self.assertEqual(note["next_session"], "September 8, 2026")

    def test_a_half_day_is_flagged_with_its_real_bell(self):
        self._at(self.HALF, 11, 0)
        note = sk._calendar_note()                                # noqa: SLF001
        self.assertTrue(note["is_session"])
        self.assertTrue(note["early_close"])
        self.assertEqual(note["closes_at"], "1:00 PM Eastern")

    def test_the_variance_profile_refuses_holidays_and_half_days(self):
        """Building the shape of a normal session out of a 3.5-hour day would
        claim the afternoon is dead; asking the broker for bars on a holiday
        just wastes a call."""
        asked = []

        def minute_day(sym, d):
            asked.append(d)
            return None

        sk.configure(now_fn=lambda: datetime(2026, 12, 1, 11, 0).astimezone(),
                     minute_day_fn=minute_day, market_open_fn=lambda: True)
        with sk._LOCK:
            sk._STATE["profile"] = None
            sk._STATE["profile_day"] = None
        sk.session_profile(refresh=True)
        self.assertNotIn("2026-11-26", asked, "Thanksgiving is not a session")
        self.assertNotIn("2026-11-27", asked, "the day after is a half day")
        self.assertIn("2026-11-30", asked, "the Monday after is a full session")


class Config(unittest.TestCase):
    def test_every_floor_is_published_in_thresholds(self):
        import json
        from pathlib import Path
        t = json.loads((Path(__file__).resolve().parent / "thresholds.json").read_text())
        self.assertIn("spike", t)
        for section in ("select", "liquidity", "edge", "events", "scan"):
            self.assertIn(section, t["spike"])

    def test_config_merges_over_the_defaults(self):
        cfg = sk.config()
        self.assertGreaterEqual(cfg["select"]["min_move_sigma"], 0.5)
        self.assertEqual(cfg["select"]["max_dte"], 0, "this board is same-day only")


if __name__ == "__main__":
    unittest.main()
