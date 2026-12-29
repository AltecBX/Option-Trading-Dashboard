"""test_page_truth.py (v5.51) — what the page says is what the server said.

An audit of the whole frontend found places where a card showed a number that
was not there: a made-up price when a load failed, one company's figures under
another's name, a target on the wrong side of the price, a position that took
the page down. Each check here puts the page in that situation and reads the
screen.

The server and the browser come from test_frame_render.py (its class is
borrowed, not inherited, so its own tests do not run again here). What a check
needs the server to answer goes in through `api`: the page's fetch is wrapped
before the app loads, and any path not named falls through to that harness.
"""
from __future__ import annotations

import json
import os
import unittest
from datetime import date, datetime, timedelta, timezone

os.environ.setdefault("JERRY_NO_NET", "1")

import test_frame_render as tfr  # noqa: E402  (modules, so their tests are not collected here)
import test_pattern_levels as pattern_levels  # noqa: E402
from market_calendar import expiry_friday, weekly_expiry  # noqa: E402

SETTINGS = "weeklyOptionsTimer.settings.v1"
POSITIONS = "weeklyOptionsTimer.positions.v1"

# Answers come from window.__api, keyed by the whole URL, by path?symbol=X, or by
# path, tried in that order, with an optional "PUT " in front. An answer is
# {status, body, delay, fail}; a list is served in order, the last one from
# then on. A test can change the table while the page runs, and window.__calls
# holds every /api/ request the page made.
_STUB = """
(() => {
  window.__api = %(api)s;
  window.__calls = [];
  const real = window.fetch.bind(window);
  window.fetch = (input, opts = {}) => {
    const url = new URL(typeof input === "string" ? input : input.url, location.href);
    if (!url.pathname.startsWith("/api/")) return real(input, opts);
    const method = (opts.method || "GET").toUpperCase();
    const sym = url.searchParams.get("symbol") || url.searchParams.get("ticker") || "";
    __calls.push({ method, path: url.pathname, sym, url: url.pathname + url.search, body: opts.body || null });
    const pre = method === "GET" ? "" : method + " ";
    let key = [pre + url.pathname + url.search, `${pre}${url.pathname}?symbol=${sym}`, pre + url.pathname].find(k => k in __api);
    if (!key) return real(input, opts);
    let a = __api[key];
    if (Array.isArray(a)) a = a.length > 1 ? a.shift() : a[0];
    return new Promise((ok, no) => {
      const done = () => a.fail ? no(new TypeError("Failed to fetch"))
        : ok(new Response(JSON.stringify(a.body), { status: a.status || 200,
                                                    headers: { "Content-Type": "application/json" } }));
      const t = setTimeout(done, a.delay || 0);
      if (opts.signal) opts.signal.addEventListener("abort",
        () => { clearTimeout(t); no(new DOMException("aborted", "AbortError")); });
    });
  };
  // Once per tab, so a reload finds what the page itself saved.
  if (!sessionStorage.__seeded) {
    sessionStorage.__seeded = "1";
    for (const [k, v] of Object.entries(%(ls)s)) localStorage.setItem(k, v);
  }
  const now = %(now)s;
  if (now != null) {
    const Real = Date;
    let off;
    (window.__setClock = (ms) => { off = ms - Real.now(); })(now);
    window.Date = class extends Real {
      constructor(...a) { if (a.length) super(...a); else super(Real.now() + off); }
      static now() { return Real.now() + off; }
    };
  }
})();
"""


def ans(body=None, status=200, delay=0, fail=False):
    return {"body": {} if body is None else body, "status": status, "delay": delay, "fail": fail}


class Page:
    """One open page, with the few things these checks do to it."""

    def __init__(self, page, errors):
        self.p, self.errors = page, errors

    def text(self, sel="body"):
        t = self.p.evaluate("s => [...document.querySelectorAll(s)].map(e => e.innerText).join('\\n')", sel)
        return " ".join(t.split())

    def wait(self, ms):
        self.p.wait_for_timeout(ms)

    def api(self, key, answer):
        self.p.evaluate("([k, a]) => { window.__api[k] = a; }", [key, answer])

    def calls(self, path, method="GET"):
        return self.p.evaluate("([p, m]) => window.__calls.filter(c => c.path === p && c.method === m)",
                               [path, method])

    def tab(self, tab, wait=500):
        """Click a tool in the navigation bar, opening its group first."""
        groups = self.p.locator(".tab-grp")
        for i in range(groups.count() + 1):
            button = self.p.locator(f".tab-btn[data-tab='{tab}']")
            if button.count():
                button.first.click()
                return self.wait(wait)
            groups.nth(i).click()
        raise AssertionError(f"no {tab} tool in the navigation")

    def click(self, sel, last=False, wait=250):
        loc = self.p.locator(sel)
        (loc.last if last else loc.first).click()
        self.wait(wait)

    def press(self, sel, text="", wait=50):
        """A click without the waiting for the element to hold still: for a
        check that has to leave the symbol while the answer is on its way."""
        self.p.evaluate("""([s, t]) => [...document.querySelectorAll(s)]
            .find(e => e.innerText.toLowerCase().includes(t.toLowerCase()))?.click()""", [sel, text])
        self.wait(wait)

    def visible(self, yes):
        """What the page is told when its tab is hidden or shown again."""
        self.p.evaluate("""yes => { const set = (k, v) => Object.defineProperty(document, k, { value: v, configurable: true });
            set('visibilityState', yes ? 'visible' : 'hidden'); set('hidden', !yes);
            document.dispatchEvent(new Event('visibilitychange')); }""", yes)

    def symbol(self, sym, wait=900):
        """Type a symbol in the sidebar and press Enter."""
        self.p.evaluate("""s => { const i = document.querySelector('.sidebar input');
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(i, s);
            i.dispatchEvent(new Event('input', { bubbles: true })); }""", sym)
        self.wait(60)
        self.p.evaluate("""() => document.querySelector('.sidebar input')
            .dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))""")
        self.wait(wait)


@unittest.skipIf(tfr._why_skip(), tfr._why_skip() or "")
class ThePageTellsTheTruth(unittest.TestCase):
    _H = tfr.TheFrameStaysOnScreen      # inside the class: at the top of the file its tests would run again
    setUpClass = classmethod(_H.setUpClass.__func__)
    tearDownClass = classmethod(_H.tearDownClass.__func__)
    _measure = _H._measure

    def open(self, ticker="AAPL", tab="trade", api=None, ls=None, phone=False, now=None, **kw):
        store = {SETTINGS: {"ticker": ticker, "weeks": 32, "baseline": "friday"}, **(ls or {})}
        init = _STUB % {"api": json.dumps(api or {}), "now": json.dumps(now),
                        "ls": json.dumps({k: v if isinstance(v, str) else json.dumps(v)
                                          for k, v in store.items()})}
        size = (390, 844) if phone else (1500, 950)
        _geo, errors, (pw, browser, page) = self._measure(*size, tab=tab, init=init, **kw)
        self.addCleanup(pw.stop)
        self.addCleanup(browser.close)
        return Page(page, errors)

    # Letter case is the stylesheet's (many labels are upper-cased there).
    def shows(self, text, *needles):
        for n in needles:
            self.assertTrue(n.lower() in text.lower(), f"{n!r} is not there: {text[:400]!r}")

    def hides(self, text, *needles):
        for n in needles:
            at = text.lower().find(n.lower())
            self.assertTrue(at < 0, f"{n!r} is there: {text[max(0, at - 80):at + 80]!r}")

    # ── 1. no made-up prices ──────────────────────────────────────────────
    def test_a_symbol_that_did_not_load_has_no_numbers(self):
        """data.js carried invented quotes for six symbols, TSLA $318.92 among
        them, and drew them when the real load failed: a trade ticket with a
        strike and a premium, on numbers nobody ever quoted."""
        page = self.open("TSLA", api={
            "/api/ticker?symbol=TSLA": ans({"error": "Yahoo and Schwab both failed"}, 500),
            "/api/ticker?symbol=NVDA": ans(fail=True),
            "/api/ticker?symbol=MSFT": ans(delay=60000)})
        for sym, says, invented in [
                ("TSLA", "No data for TSLA Yahoo and Schwab both failed", ("318.92", "310.05", "Tesla, Inc.")),
                ("NVDA", "No data for NVDA The dashboard's server did not answer", ("142.71", "138.04", "NVIDIA Corp.")),
                ("MSFT", "Loading MSFT", ("432.10", "428.55", "Microsoft Corp."))]:
            with self.subTest(sym):
                if sym != "TSLA":
                    page.symbol(sym)
                text = page.text()
                self.shows(text, says)
                self.hides(text, "SELL CALL", *invented)
        self.assertEqual({}, page.p.evaluate("window.MockData.PRESETS"),
                         "no symbol may have data before the server answered")
        self.assertFalse(page.errors, page.errors[:2])

    # ── 3. saved positions, whichever screen saved them ───────────────────
    # A real weekly expiry, two to three weeks out.
    EXP = weekly_expiry(expiry_friday(date.today() + timedelta(days=14))).isoformat()

    def quotes(self, *rows, start=EXP):
        """/api/option_quote answers: (weeks after `start`, strike, mid)."""
        out = {"/api/option_quote": ans({"found": False})}
        for weeks, strike, mid in rows:
            friday = expiry_friday(date.fromisoformat(start)) + timedelta(weeks=weeks)
            exp = weekly_expiry(friday).isoformat()
            out[f"/api/option_quote?symbol=AAPL&exp={exp}&strike={strike}&type=call"] = ans(
                {"found": True, "strike": strike, "exp": exp, "type": "call", "bid": mid, "ask": mid,
                 "mid": mid, "delta": 0.3})
        return out

    def test_every_saved_position_reads_and_a_bad_one_harms_nothing(self):
        """Three screens saved positions in three shapes and in two units, and
        the page threw on two of them: an imported or a built short call left
        a blank page on every reload until its storage was cleared by hand."""
        form = {"id": "f1", "ticker": "AAPL", "type": "call", "qty": -200, "strike": 105, "entryPremium": 2.5,
                "expiration": self.EXP, "closed": False, "entryDate": "2026-12-01"}
        schwab = {"id": "schwab_x", "ticker": "AAPL", "type": "call", "strike": 110, "expiration": self.EXP,
                  "qty": -3, "contracts": 3, "entryPrice": 1.2, "entryPremium": 1.2, "closed": False,
                  "status": "open", "source": "schwab", "openedAt": "2026-12-01T15:00:00Z"}
        built = {"id": "pos_1", "ticker": "AAPL", "legs": [{"type": "call", "strike": 101, "qty": -100, "premium": 3}],
                 "openedAt": "2026-12-01T15:00:00Z", "entryPrice": 99.5, "expDate": self.EXP, "contracts": 1,
                 "status": "open", "notes": ""}
        junk = [None, "x", {}, {"ticker": "AAPL", "status": "open"}, {**form, "id": "j1", "strike": "abc"},
                {**built, "id": "j2", "legs": [None]}, {**built, "id": "j3", "legs": None}]
        page = self.open(api={
            **self.quotes((0, 105, 1.5), (1, 105, 1.9), (4, 105, 3.1), (0, 101, 4.0)),
            "/api/broker/accounts": ans({"configured": True, "accounts": [{"hash": "h", "masked": "1"}]}),
            "/api/broker/positions": ans({"positions": [
                {"ticker": "AAPL", "type": "call", "strike": 115.0, "expiration": self.EXP, "qty": -2,
                 "contracts": 2, "entryPrice": 0.8, "schwab_id": "new"}]})},
            ls={POSITIONS: [form, schwab, built, *junk]})
        page.wait(800)
        self.assertFalse(page.errors, page.errors[:2])
        roll = page.text(".roll-manager")
        # 2 contracts sold at 2.50, now 1.50: +$200 whatever way it is shown.
        self.shows(roll, "2x $105.00 call", "3x $110.00 call", "1x $101.00 call",
                   "Roll Same strike", "+$80 credit", "Close now +$200", "−$300 cost to close",
                   "Roll +4 weeks +$320", "Close now −$100")
        self.shows(page.text(".assign-banner"), "1 position flagged", "−C$101.00")

        page.tab("manage")
        mine = page.text(".pos-list")
        self.shows(mine, "$105.00", "2× ctr", "$110.00", "3× ctr", "−C $101.00 @ $3.00")
        self.hides(page.text(".tab-panel[data-tab=manage]"), "NaN", "Invalid Date")
        self.assertEqual(5, page.text(".tab-panel[data-tab=manage]").count("can't be read"))
        page.click('.tab-panel[data-tab=manage] >> text="Details"', last=True)
        page.click('button[title="Add this position to the local tracker."]')
        page.wait(400)
        self.shows(page.text(".pos-list"), "$115.00", "2× ctr")
        page.p.reload()
        page.p.wait_for_selector(".shell", timeout=30000)
        page.tab("trade")
        page.wait(1500)
        self.shows(page.text(".roll-manager"), "2x $115.00 call", "2x $105.00 call")
        self.assertFalse(page.errors, page.errors[:2])

    # ── 2. a pattern that expects a fall ──────────────────────────────────
    def test_a_bearish_pattern_is_invalid_above_the_price(self):
        """The card always said "invalid <", and gave the average rise as the
        good excursion of a pattern that expects a fall."""
        found = pattern_levels.discover(0.055)
        found["symbol"] = "AAPL"
        fall = next(a for a in found["current_setup"]["top3"] if a["expected"]["dir"] == "down")
        pat = next(p for p in found["patterns"] if p["id"] == fall["id"])
        page = self.open(tab="patterns", api={"/api/patterns": ans(found),
                                              "/api/patterns/watches": ans({"watches": []})})
        page.wait(500)
        rows = page.p.locator(".pd-cs-row").all_inner_texts()
        row = " ".join(next(r for r in rows if fall["sentence"][:60] in r).split())
        self.shows(row, "invalid > $%.2f" % fall["levels"]["invalidation_px"])
        self.hides(row, "invalid <")
        page.click(f'.pd-head:has-text("{fall["sentence"][:60]}")')
        page.click('.pd-row.open summary:has-text("Every number behind it")')     # folded since v5.53
        body = page.text(".pd-row.open details .pd-stats")
        self.shows(body, f"avg MFE {pat['mae_avg']}%", f"avg MAE {pat['mfe_avg']}%")
        self.assertFalse(page.errors, page.errors[:2])

    # ── 7. one watchlist, two devices ─────────────────────────────────────
    def test_an_open_tab_does_not_overwrite_the_phones_watchlist(self):
        """Every tab wrote its whole list back when it was hidden or closed,
        and again just after loading it, so a desktop left open undid what
        the phone had added since."""
        def server(*syms, starred=("AAPL",)):
            return ans({"version": 1, "tag_order": [], "symbols": [
                {"symbol": s, "tags": [], "notes": "", "preferred_strategy": None,
                 "starred": s in starred, "added_at": 1} for s in syms]})

        page = self.open(api={"/api/watchlist": server("AAPL", "TSLA"), "PUT /api/watchlist": ans({"ok": True})})

        def saved():
            return [{s["symbol"]: s["starred"] for s in json.loads(c["body"])["symbols"]}
                    for c in page.calls("/api/watchlist", "PUT")]

        self.assertEqual([], saved(), "a list just read from the server is not an edit")
        page.api("/api/watchlist", server("AAPL", "TSLA", "NVDA"))       # the phone adds NVDA
        page.visible(False)
        page.p.evaluate("window.dispatchEvent(new Event('pagehide'))")
        page.wait(300)
        self.assertEqual([], saved(), "a tab with no edits has nothing to write")
        page.visible(True)
        page.wait(900)
        self.shows(page.text(".sb-manage-btn"), "Manage (3)")
        self.assertEqual([], saved(), "the phone's list is not written back either")

        # An edit here is saved, with the phone's symbol still in it.
        page.click(".sb-pin-btn", wait=900)
        self.assertEqual([{"AAPL": False, "TSLA": False, "NVDA": False}], saved())
        # An edit is not lost when the page goes away before its save is due.
        page.click(".sb-pin-btn", wait=50)
        page.visible(False)
        page.wait(100)
        self.assertEqual({"AAPL": True, "TSLA": False, "NVDA": False}, saved()[-1])
        self.assertEqual(2, len(saved()))
        self.assertFalse(page.errors, page.errors[:2])

    # ── 5. one symbol's answer never under another's name ─────────────────
    # Each check starts on TSLA, asks for something whose answer is slow,
    # goes back to AAPL, and reads the card after TSLA's answer has landed.
    LATE = 900

    def leave(self, page, *cards):
        page.symbol("AAPL", wait=250)
        at_once = page.text(", ".join(cards))
        page.wait(self.LATE + 300)
        return at_once, page.text(", ".join(cards))

    def test_a_late_answer_for_the_last_symbol_is_dropped_on_the_trade_side(self):
        late = lambda body: ans(body, delay=self.LATE)
        stats = lambda med: {"n": 100, "short": {"n": 100, "median": med, "p25": 1, "p75": 2, "p90": 3, "mean": 1,
                                                 "open_eq_low_pct": 5, "thresholds": []},
                             "long": {"n": 100, "median": med, "p25": 1, "p75": 2, "p90": 3, "mean": 1,
                                      "open_eq_high_pct": 5, "thresholds": []}}
        profile = lambda med: {"samples": 100, "lookback_days": 180, "overall": stats(med), "gap_up": {"n": 0},
                               "gap_down": {"n": 0}, "strong_gap": None, "high_rvol": None}
        exp = (date.today() + timedelta(days=6)).isoformat()
        leg = lambda k: {"strike": k, "bid": 6.1, "ask": 6.3, "last": 6.2, "delta": 0.3, "iv": 0.4}
        multi = lambda k: {"rows": [{"expiration": exp, "dte": 6, "put": {"strike": k, "mid": 1, "annualized_pct": 9},
                                     "call": {"strike": k, "mid": 1.0, "annualized_pct": 9.0, "pop_pct": 80}}]}
        page = self.open(api={
            "/api/trade_builder/multi_exp?symbol=TSLA": late(multi(777)),
            "/api/trade_builder/multi_exp?symbol=AAPL": ans(multi(133)),
            "/api/reprice/chain?symbol=TSLA": ans({"expirations": [{"date": exp, "dte": 6}], "chains": {
                exp: {"calls": [leg(611), leg(612)], "puts": [leg(611), leg(612)]}}}),
            "/api/reprice/chain?symbol=AAPL": ans({"error": "no chain"}, 502, delay=500),
            "POST /api/reprice": late({"implied_vol_now": 0.4, "current_price_used": 6.2, "levels": [
                {"label": k, "price": 9.87, "delta": 0.3} for k in ("now", "flat", "ivup", "ivdn5", "ivdn10")]}),
            "/api/perfection?symbol=TSLA": ans(delay=1700, body={"header": {"symbol": "TSLA", "price": 611}, "score": 70,
                                                 "classification": "High", "components": {}}),
            "/api/perfection?symbol=AAPL": ans({"header": {"symbol": "AAPL", "price": 100}, "score": 30,
                                                "classification": "Low", "components": {}}),
            "/api/pullback_profile?symbol=TSLA": ans(profile(4.44)),
            "/api/pullback_profile?symbol=AAPL": ans(profile(1.11), delay=500),
            "/api/basing?symbol=TSLA": ans({"session_open": 611.0, "session_low": 600.0, "session_high": 620.0,
                                            "prev_close": 600.0, "last_price": 615.0, "today_dow": "Mon", "bins": [],
                                            "typical_dow": {"median": 1, "p10": 0, "p90": 2, "samples": 9}}),
            "/api/basing?symbol=AAPL": ans({"error": "no bars"}, delay=500),
            "/api/pullback_backtest?symbol=TSLA": late({"samples": 100, "qualified_days": 88, "lookback_days": 180,
                                                        "hit_rate": 86.4, "hits": 76, "misses": 12})})
        page.symbol("TSLA")
        self.shows(page.text(".level-reprice-card select"), "611.00")
        page.p.fill(".level-reprice-card input[placeholder='target price']", "650")
        page.press(".level-reprice-card .lr-run")
        page.press(".trade-multi-exp-toggle")
        self.shows(page.text(".level-reprice-card .lr-run"), "Working")
        at_once, _after = self.leave(page, ".level-reprice-card")
        with self.subTest("Level Reprice: strikes"):
            self.hides(at_once, "611.00")
        with self.subTest("Level Reprice: result"):
            self.assertEqual("", page.text(".lr-results"))
            self.shows(page.text(".level-reprice-card .lr-run"), "Reprice at target")
        with self.subTest("Trade Builder: across expirations"):
            page.press(".trade-multi-exp-toggle", wait=300)
            self.shows(page.text(".trade-multi-exp-table"), "$133")

        page.symbol("TSLA", wait=300)
        page.tab("analyze")
        page.press(".pbb-run")
        at_once, after = self.leave(page, ".pullback-card", ".basing-card")
        with self.subTest("Pullback profile: the last symbol's numbers go at once"):
            self.hides(at_once, "4.44%")
            self.shows(after, "1.11%")
        with self.subTest("Basing levels and today's open"):
            self.hides(at_once, "$611")
            self.hides(after, "$611")
        with self.subTest("Custom backtest"):
            self.hides(after, "86.4%")
        with self.subTest("Priced for Perfection"):
            self.shows(page.text(".pf-card"), "AAPL")
            self.hides(page.text(".pf-card"), "TSLA")
        self.assertFalse(page.errors, page.errors[:2])

    def test_a_late_answer_for_the_last_symbol_is_dropped_on_the_research_side(self):
        def late(body):
            return ans(body, delay=self.LATE)

        def swings(sym, px):
            return {"symbol": sym, "bars": [], "swings": [], "down_swings": [], "params": {"zigzag": {}},
                    "analysis": None, "reversal": {
                        "ok": True, "direction": "down", "summary": f"{sym} is down 10% from ${px}", "zone": None,
                        "current": {"from_date": "2026-12-01", "from_price": px, "price": px, "pct": -10,
                                    "extreme_abs_pct": 11, "extreme_date": "2026-12-20", "extreme_price": px,
                                    "days": 15, "off_extreme_pct": 1},
                        "cohort": {"n": 10, "n_direction": 20, "share_of_history_already_exceeded_pct": 50},
                        "next": {"pct_median": 12, "pct_p25": 8, "pct_p75": 15, "target_median_price": px,
                                 "target_p25_price": px, "target_p75_price": px, "target_basis": "x"},
                        "remaining": {"more_move_p75_pct": 5, "to_median_pct": -3, "to_median_dollars": -5,
                                      "reversed_within": []}, "what_if": None, "status": {}}}

        def invest(sym):
            return {"ok": True, "symbol": sym, "entity_name": f"{sym} Company", "price": 77.0, "cik": "1",
                    "entry": {"verdict": "WAIT", "reasons": []}, "verdict": {"verdict": "WAIT", "reasons": []},
                    "peers": {"status": "ok"}, "stored_days": 3}

        def gex(sym, spot):
            return {"ok": True, "symbol": sym, "spot": spot, "source": "schwab", "profile": {"flip": spot},
                    "strikes": [{"strike": spot, "net_gex": 1e6, "total_oi": 10, "call_oi": 5, "put_oi": 5}],
                    "summary": {"net_gex": 5e6, "call_gex": 1e6, "put_gex": -1e6},
                    "available_expirations": [self.EXP], "selected_expirations": [self.EXP]}

        def patterns(sym):
            return {"symbol": sym, "patterns": [], "from": "2024-12-01", "to": "2026-12-24", "bars": 500,
                    "candidates_searched": 9}

        page = self.open(tab="scanners", api={
            "/api/strategy/ema_pullback?symbol=TSLA": late({
                "symbol": "TSLA", "n_trades": 7, "win_rate_pct": 71.3, "total_R": 9, "expectancy_R": 1.2,
                "win_R_avg": 2, "loss_R_avg": -1, "profit_factor": 3, "total_return_pct": 9, "trades": []}),
            "/api/earnings_ladder?symbol=TSLA": late({
                "summary": {"n": 8, "avg_realized": 72.4, "avg_usual": 6, "inside_usual": 5},
                "events": [{"date": "2026-10-20", "spot": 611, "hv20_pct": 50, "usual_move_pct": 6,
                            "realized_move_pct": 5, "inside_usual": True}]}),
            "/api/backtest?symbol=TSLA": late({
                "summary": {"win_rate_pct": 73.5, "wins": 38, "n_cycles": 52, "total_pl": 9, "avg_pl": 1,
                            "annual_return_pct": 9}, "trades": [{}]}),
            "/api/strategy/ema_pullback_state": ans({"symbol": "AAPL", "state": "confirmed", "close": 123.45},
                                                    delay=self.LATE),
            "/api/swings?symbol=TSLA": ans(swings("TSLA", 611)),
            "/api/swings?symbol=TSLA&sens=standard&period=10y&wt=12&ws=5": late(swings("TSLA", 611)),
            "/api/swings?symbol=AAPL": ans(swings("AAPL", 100)),
            "/api/patterns?symbol=TSLA": late(patterns("TSLA")),
            "/api/patterns?symbol=AAPL": ans(patterns("AAPL")),
            "/api/news?symbol=TSLA": late({"items": [{"title": "TSLA recalls every car", "source": "x"}]}),
            "/api/news?symbol=AAPL": ans({"items": [{"title": "AAPL opens a store", "source": "x"}]}, delay=500),
            "/api/invest?symbol=TSLA": late(invest("TSLA")),
            "/api/invest?symbol=AAPL": ans(invest("AAPL"), delay=500),
            "/api/gex?symbol=TSLA": ans(gex("TSLA", 611)),
            "/api/gex?symbol=AAPL": ans(fail=True, delay=500)})

        page.symbol("TSLA")
        page.press("button[title^='Run the strategy on this ticker']")
        page.press(".research-run-btn", "Run analysis")
        page.press("button.research-run-btn:not([title])", "Run backtest")
        _, after = self.leave(page, ".tab-panel[data-tab=scanners]")
        with self.subTest("EMA backtest"):
            self.hides(after, "71.3%")
            self.shows(after, "to test the long EMA pullback strategy on AAPL")
        with self.subTest("Earnings ladder"):
            self.hides(after, "72.4%")
            self.shows(after, "how far the past 8 earnings reports moved AAPL")
        with self.subTest("Walk-forward backtest"):
            self.hides(after, "73.5%")
        with self.subTest("EMA scan, LONG then SHORT"):
            page.press(".ema-section .research-run-btn", "Scan ")
            page.press(".ema-dir-toggle button", "short", wait=self.LATE + 300)
            self.shows(page.text(".ema-section"), "currently in short setup")
            self.hides(page.text(".ema-section"), "1 confirmed")

        page.symbol("TSLA", wait=50)
        page.tab("patterns", wait=100)
        _, after = self.leave(page, ".pd-card")
        with self.subTest("Pattern Discovery"):
            self.shows(after, "AAPL — what this stock")
        page.symbol("TSLA")
        page.press(".rev-whatif button")
        _, after = self.leave(page, ".tab-panel[data-tab=patterns]")
        with self.subTest("What if I took this trade"):
            self.shows(after, "AAPL is down 10% from $100")
            self.hides(after, "TSLA is down")

        for tab, card, aapl, tsla in (("news", ".newshub", "AAPL opens a store", "TSLA recalls"),
                                      ("invest", ".inv-hero-name", "AAPL Company · AAPL", "TSLA Company")):
            page.tab(tab)
            page.symbol("TSLA", wait=300)
            at_once, after = self.leave(page, card)
            with self.subTest(tab):
                self.hides(at_once + after, tsla)
                self.shows(after, aapl)
        with self.subTest("invest: a load for each letter"):
            n = len(page.calls("/api/invest"))
            page.p.locator(".inv-sym").press_sequentially("X", delay=30)
            page.wait(100)
            self.assertEqual(n, len(page.calls("/api/invest")))

        page.tab("gex")
        page.symbol("TSLA")
        self.shows(page.text(".st-tab-gex"), "last $611.00")
        at_once, after = self.leave(page, ".st-tab-gex")
        with self.subTest("Gamma tab, AAPL's chain fails"):
            self.hides(at_once + after, "611")
        self.assertFalse(page.errors, page.errors[:2])

    # ── 4. the gamma flip and the strike labels ───────────────────────────
    def payload(self, ticker="AAPL", edit=None):
        """The harness's /api/ticker answer, changed by `edit`."""
        out = json.loads(tfr._default_payload(ticker))
        if edit:
            edit(out)
        return ans(out)

    def test_the_gamma_flip_is_where_the_sum_turns_positive(self):
        """It was the first strike of the chain whenever that strike had no
        open interest: zero counted as "not negative"."""
        def puts_below_calls_above(d):
            for side in ("calls", "puts"):
                for q in d["chain"][side]:
                    k = q["strike"]
                    q["openInterest"] = 0 if k < 91 else 1000 if (side == "calls") == (k >= 98) else 10

        def calls_only(d):
            for q in d["chain"]["puts"]:
                q["openInterest"] = 0

        # Puts at 91 to 97 pull the sum down, seven strikes of calls from 98
        # bring it back to nothing at 104, and 105 is where it is positive.
        strikes = [{"strike": k, "net_gex": 1e6, "total_oi": 10, "call_oi": 5, "put_oi": 5}
                   for k in (127.5, 130, 132.5)]
        page = self.open(api={"/api/ticker?symbol=AAPL": self.payload(edit=puts_below_calls_above),
                              "/api/ticker?symbol=TSLA": self.payload("TSLA", calls_only),
                              "/api/gex": ans({"ok": True, "spot": 130, "strikes": strikes, "summary": {},
                                               "profile": {}})})
        self.shows(page.text(".gex-grid"), "Gamma flip $105.00 Spot $100.00 is below flip")
        self.shows(page.text(".gex-disclaimer"), "dealers long calls, short puts")
        page.symbol("TSLA")
        self.shows(page.text(".gex-grid"), "Gamma flip No flip in this chain")
        page.tab("gex")
        self.assertEqual("132.50 130 127.50", page.text(".gx-strike"))

    # ── 8. a failed load says so ──────────────────────────────────────────
    def test_a_failed_load_is_not_an_empty_calendar(self):
        """A 500 with a reason in it was read as an answer with no rows, so a
        broken calendar said "no earnings", "no events" and, above every
        page, "No major catalysts today"."""
        down = ans({"error": "calendar source timed out", "entries": [], "events": [], "rows": []}, 500)
        page = self.open(api={"/api/market_calendar/earnings": down, "/api/market_calendar/economic": down,
                              "/api/market_context": down, "/api/earnings_scan": down,
                              "/api/watchlist_table": ans({"rows": [], "status": {}})}, tab="calendar")
        with self.subTest("market strip"):
            self.shows(page.text(".mctx-events"), "Today's catalysts did not load")
            self.hides(page.text(".mctx"), "No major catalysts")
        with self.subTest("market calendar"):
            text = page.text(".mc-card")
            self.shows(text, "Couldn't load earnings: calendar source timed out",
                       "Economic data unavailable: calendar source timed out")
            self.hides(text, "No watchlist earnings", "No events")
        with self.subTest("market calendar, after it comes back"):
            page.api("/api/market_calendar/earnings", ans({"entries": []}))
            page.api("/api/market_calendar/economic", ans({"events": []}))
            page.wait(4100)                                    # the page keeps an answer for 4 seconds
            for i in range(2):
                page.p.locator(".mc-refresh").nth(i).click()
            page.wait(300)
            self.shows(page.text(".mc-card"), "No watchlist earnings", "No events")
            self.hides(page.text(".mc-card"), "timed out")
        with self.subTest("earnings opportunities"):
            page.tab("earnops")
            self.shows(page.text(".tab-panel[data-tab=earnops]"), "calendar source timed out")
            self.hides(page.text(".tab-panel[data-tab=earnops]"), "No earnings candidates")
        self.assertFalse(page.errors, page.errors[:2])

    # ── 6. a refresh asks the server ──────────────────────────────────────
    def test_a_refresh_brings_new_numbers(self):
        def owned(n):
            def edit(d):
                for q in d["chain"]["calls"]:
                    q["openInterest"] = n
            return self.payload(edit=edit)

        def board(last, scanning):
            return ans({"rows": [{"symbol": "AAPL", "company": "Apple", "last": last, "open": last, "change": 0,
                                  "market_cap": 3e12}],
                        "status": {"scanning": scanning, "last_scan": "2026-12-24T14:00:00Z"}})

        # A Monday, 11 in the morning in New York.
        page = self.open(now=1798473600000, api={
            "/api/ticker?symbol=AAPL": owned(900), "/api/watchlist_table": board(100, False),
            "/api/watchlist_table/scan": ans({"started": True}), "/api/quote": ans({"results": {}})})
        # Timers set from here on run 20 times faster.
        page.p.evaluate("(real => { window.setInterval = (f, ms) => real(f, ms / 20); })(window.setInterval)")
        before = page.text(".gex-total-val")
        page.api("/api/ticker?symbol=AAPL", owned(5000))
        with self.subTest("the refresh button of the gamma card"):
            page.click(".gex-refresh-btn", wait=600)
            self.assertNotEqual(before, page.text(".gex-total-val"))
        with self.subTest("auto refresh"):
            before = page.text(".gex-total-val")
            page.api("/api/ticker?symbol=AAPL", owned(9000))
            page.p.select_option(".gex-auto-sel", "60")
            page.wait(3600)
            self.assertNotEqual(before, page.text(".gex-total-val"))
            page.p.select_option(".gex-auto-sel", "0")
        with self.subTest("Watchlist, Scan now"):
            page.tab("watchlist")
            panel = ".tab-panel[data-tab=watchlist]"
            self.shows(page.text(panel), "$100.00")
            page.api("/api/watchlist_table", board(100, True))
            page.press(f"{panel} button", "Scan now", wait=300)
            self.shows(page.text(panel), "Scanning")
            page.api("/api/watchlist_table", board(222, False))
            page.wait(500)
            self.shows(page.text(panel), "$222.00")
        self.assertFalse(page.errors, page.errors[:2])

    # ── 14. saved means the server has it ─────────────────────────────────
    def test_a_closed_position_is_one_trade_in_the_journal(self):
        """Closing a position never reached the trade journal, so the win
        rate, its chart and the CSV export stayed empty whatever was traded."""
        lot = {"ticker": "AAPL", "type": "call", "qty": -200, "strike": 105, "entryPremium": 2.5,
               "expiration": self.EXP, "closed": False, "entryDate": "2026-12-01"}
        built = {"id": "b1", "ticker": "AAPL", "legs": [{"type": "call", "strike": 101, "qty": -100, "premium": 3}],
                 "openedAt": "2026-12-01T15:00:00Z", "entryPrice": 99.5, "expDate": self.EXP, "contracts": 1,
                 "status": "open", "notes": ""}
        full = "trade not saved: the journal file could not be written"
        page = self.open(tab="manage", api={
            "/api/trade_journal": ans({"trades": [], "count": 0}),
            "POST /api/trade_journal": [ans({"ok": False, "error": full}, 500), ans({"ok": True, "count": 1}, delay=200)]},
            ls={POSITIONS: [{**lot, "id": "a"}, {**lot, "id": "b"}, {**lot, "id": "c", "entryPremium": None},
                            {**lot, "id": "s", "type": "stock", "strike": None}, built]})
        page.wait(400)
        asked = []
        page.p.on("dialog", lambda d: (asked.append(d.message), d.accept("1.10")))

        def close(n=0, clicks=1):
            page.p.evaluate("""([n, k]) => { const b = [...document.querySelectorAll('.pos-row-actions .pos-action')]
                .filter(e => e.innerText === 'Close')[n]; for (let i = 0; i < k; i++) b.click(); }""", [n, clicks])
            page.wait(100)

        def sent():
            return [json.loads(c["body"]) for c in page.calls("/api/trade_journal", "POST")]

        close(clicks=2)
        self.assertEqual(1, len(asked), "a double click asks once")
        self.assertEqual(1, len(sent()))
        first = sent()[0]
        self.assertEqual({"ticker": "AAPL", "type": "call", "strike": 105, "expiration": self.EXP, "qty": -2,
                          "entry_premium": 2.5, "closed_premium": 1.1, "entry_delta": None,
                          "opened_at": "2026-12-01", "position_id": "a"},
                         {k: v for k, v in first.items() if k != "closed_at"})
        row = page.text(".pos-list")
        self.shows(row, "✓ closed", "Not saved to the trade journal: " + full)

        # The server can write again: the same trade, sent once more.
        page.api("/api/trade_journal", ans({"trades": [first], "count": 1}))
        page.press(".pos-roll-flag button", "Save again")
        page.press(".pos-roll-flag button", "Save again", wait=500)
        self.assertEqual([first, first], sent())
        self.hides(page.text(".pos-list"), "Not saved to the trade journal")
        self.shows(page.text(".tab-panel[data-tab=manage]"), "Win rate 100")

        close()
        page.wait(300)
        self.assertEqual("b", sent()[-1]["position_id"], "an identical lot is its own trade")
        close()
        self.shows(page.text(".pos-list"), "Not saved to the trade journal: its entry price is missing")
        close()                                                   # shares: no option trade to score
        page.click(".pos-btn-close")
        self.shows(asked[-1], "not added to the trade journal")
        self.assertEqual(3, len(sent()))
        self.hides(page.text(".pos-list"), "NaN")
        page.p.reload()
        page.p.wait_for_selector(".shell", timeout=30000)
        page.wait(500)
        self.assertEqual(1, page.text(".pos-list").count("Not saved to the trade journal"))
        self.assertFalse(page.errors, page.errors[:2])

    def test_logged_and_saved_are_said_only_when_the_server_saved(self):
        """A pick said "Logged" and a fade stayed silent whatever the server
        answered, and a radar short was saved without its direction."""
        full = ans({"ok": False, "error": "the disk is full"}, 500)
        mover = {"symbol": "NVDA", "company": "NVIDIA", "last": 100, "sector": "Tech", "market_cap": 1e9,
                 "flow_available": True, "call_prem": 9e6, "put_prem": 1e5, "net_prem": 8.9e6, "ask_call_prem": 8e6,
                 "ask_put_prem": 1e5, "call_sweeps": 9, "put_sweeps": 0, "flow_net": 60, "from_ma50": 15,
                 "flow_agree": "agrees", "flow_quality": 100, "rel_vol": 2, "flow_alerts": 15,
                 "swing_stage": "early", "swing_dir": "long", "swing_pct": 3, "swing_med_pct": 20,
                 "swing_days": 2, "swing_med_days": 10, "swing_from": 97}
        short = {"symbol": "AMD", "side": "short", "score": 82, "last": 150, "groups": {}, "spark": [], "stretch": 2.1,
                 "reasons": ["volume climax"], "ticket": {"entry": 150, "stop": 153, "t1": 146, "t2": 143}}
        old = {"id": "AMD-1", "symbol": "AMD", "kind": "radar", "side": "short", "score": 82, "price": 150, "stop": 153,
               "t1": 146, "t2": 143, "note": "Radar short 82: volume climax", "saved_at": "2026-12-24T15:00:00",
               "now_price": 147, "pct_since": -2, "pct_toward": 2}
        leg = {"strike": 105, "bid": 2, "ask": 2.2, "last": 2.1, "delta": 0.3, "iv": 0.4}
        page = self.open(api={
            "/api/watchlist_table": ans({"rows": [mover]}),
            "/api/radar": ans({"long": [], "short": [short], "market_open": True, "universe": 9, "regime": {}}),
            "/api/reprice/chain": ans({"expirations": [{"date": self.EXP, "dte": 20}],
                                       "chains": {self.EXP: {"calls": [leg], "puts": [leg]}}}),
            "POST /api/fade": ans({"implied_vol_now": 0.4, "capture_per_contract": 55, "sell_price": 3, "cover_price": 2}),
            "POST /api/fade/save": [full, ans({"ok": True})],
            "POST /api/pick_journal": full,
            "/api/pick_journal": [ans({"error": "journal unreadable", "picks": []}, 500), ans({"picks": [old], "count": 1})],
            "POST /api/pick_journal/delete": full})
        page.wait(400)
        page.click(".pc-pick-log")
        with self.subTest("an early mover"):
            self.shows(page.text(".pc-picks"), "NVDA not saved: the disk is full")
            self.assertEqual(0, page.p.locator(".pc-pick-log.done").count())

        page.press(".level-reprice-card button", "fade")
        for title, v in (("Stock level where you sell", "105"), ("Stock level where you buy", "101")):
            page.p.fill(f".level-reprice-card input[title^='{title}']", v)
        page.press(".level-reprice-card .lr-run", wait=300)
        page.press(".lr-fade .lr-save", wait=200)
        with self.subTest("a fade"):
            self.shows(page.text(".level-reprice-card"), "AAPL fade not saved: the disk is full", "Save fade")
        page.press(".lr-fade .lr-save", wait=200)
        self.shows(page.text(".lr-fade .lr-save"), "Saved")

        page.tab("scanners")
        page.press(".rr-main", wait=150)
        page.press(".rr-btn", "Log pick", wait=200)
        with self.subTest("a radar signal"):
            self.shows(page.text(".rr-actions"), "Not saved: the disk is full", "Log pick")
        page.api("POST /api/pick_journal", ans({"ok": True}))
        page.press(".rr-btn", "Log pick", wait=200)
        self.shows(page.text(".rr-actions"), "Logged ✓")
        self.hides(page.text(".rr-actions"), "not saved")
        pick = json.loads(page.calls("/api/pick_journal", "POST")[-1]["body"])
        self.assertEqual(["short", 150], [pick.get("dir"), pick["price"]])

        page.tab("journal")
        with self.subTest("the journal itself"):
            self.shows(page.text(".pj-card"), "Your picks did not load: journal unreadable")
            self.hides(page.text(".pj-card"), "No picks logged yet")
        page.press(".pj-card .card-note-retry", wait=300)
        text = page.text(".pj-card")
        with self.subTest("a radar pick in it"):
            self.shows(text, "Radar short · stop $153.00 · T1 $146.00 · T2 $143.00", "short · score 82",
                       "volume climax", "+2%")
            self.hides(text, "?%", "did not load")
        page.press(".pj-del", wait=200)
        with self.subTest("a removal that failed"):
            self.shows(page.text(".pj-card"), "Not removed: the disk is full")
        self.assertFalse(page.errors, page.errors[:2])

    # ── 10. days to earnings are days on the calendar ─────────────────────
    def test_tomorrows_earnings_are_in_one_day(self):
        """The pill said "in 2d" on the morning before a report and "in 1d" on
        the day itself, and the badge could never say Today."""
        def reports(on):
            def edit(d):
                d["earningsHistory"]["next"] = on
            return edit

        def at(y, m, d, h):
            return int(datetime(y, m, d, h, tzinfo=timezone.utc).timestamp() * 1000)

        # 15:00 UTC is 10:00 in New York; 03:00 is still the evening before.
        cases = [("AAPL", at(2026, 12, 28, 15), "2026-12-29", "Earnings in 1d · Dec 29", "Dec 29 · 1d"),
                 ("TSLA", at(2026, 12, 29, 3), "2026-12-29", "Earnings in 1d · Dec 29", "Dec 29 · 1d"),
                 ("NVDA", at(2026, 12, 29, 15), "2026-12-29", "Earnings today · Dec 29", "Today · Dec 29"),
                 ("MSFT", at(2026, 12, 30, 15), "2027-01-05", "Earnings in 6d · Jan 5", "Jan 5 · 6d")]
        page = self.open(now=cases[0][1], api={
            f"/api/ticker?symbol={sym}": self.payload(sym, reports(on)) for sym, _now, on, _p, _b in cases})
        for sym, now, _on, pill, badge in cases:
            page.p.evaluate("ms => window.__setClock(ms)", now)
            if sym != "AAPL":
                page.symbol(sym)
            with self.subTest(sym):
                self.assertEqual(pill, page.text(".earn-pill"))
                self.shows(page.text(".earn-badge"), badge)
        self.assertFalse(page.errors, page.errors[:2])

    # ── what the page helper saw last ─────────────────────────────────────
    def test_monday_is_four_days_before_friday(self):
        """The clock was rounded up to 4pm on Friday: five days, so every
        yearly yield was a fifth too small, and the server said four."""
        exp = "2027-01-08"

        def edit(d):
            d.update(expiration=exp, expirations=[exp])
            d["current"]["earningsDate"] = None
            for side in ("calls", "puts"):        # no strike 10% out
                d["chain"][side] = [q for q in d["chain"][side] if 95 <= q["strike"] <= 105]
        page = self.open(now=1799074800000, api={"/api/ticker?symbol=AAPL": self.payload(edit=edit)},   # Mon Jan 4, 10:00
                         ls={SETTINGS: {"ticker": "AAPL", "weeks": 32, "baseline": "friday", "strikeMode": "buffer", "bufferPct": 10}})
        page.wait(500)
        side = page.text(".sidebar")
        self.shows(side, "Fri, Jan 8 4d", "No strike listed that far out. Using the call $105.00, short of $")
        trade = page.text(".tab-panel[data-tab=trade]")
        self.shows(trade, "No earnings date on file")
        # A year's implied move, in calendar days, is one sigma.
        self.assertAlmostEqual(1.2214, page.p.evaluate("() => coneBand(1, 0.2, 365, 1)[1]"), places=4)
        self.assertFalse(page.errors, page.errors[:2])

    def test_the_expiry_is_the_same_day_on_a_pacific_computer(self):
        """4 PM there is midnight in UTC: Friday's option was read as
        Saturday's, and a position added by hand was saved that way."""
        self.friday_in("America/Los_Angeles")

    def test_the_expiry_is_the_same_day_in_new_zealand(self):
        """And noon there is still the day before in UTC."""
        self.friday_in("Pacific/Auckland")

    def friday_in(self, zone):
        exp = "2027-01-08"

        def edit(d):
            d.update(expiration=exp, expirations=[exp])
        page = self.open(now=1799074800000, timezone=zone,
                         api={"/api/ticker?symbol=AAPL": self.payload(edit=edit)})
        page.wait(500)
        self.shows(page.text(".tab-panel[data-tab=trade]"), "Jan 8 (4d)")
        page.tab("manage")
        page.press(".tab-panel[data-tab=manage] button", "add position", wait=300)
        self.assertIn(exp, page.p.evaluate("() => [...document.querySelectorAll('.tab-panel[data-tab=manage] input, .tab-panel[data-tab=manage] select')].map(e => e.value)"))
        self.assertFalse(page.errors, page.errors[:2])

    def test_a_job_the_server_lost_is_given_up(self):
        """Jobs live in the server's memory. After a restart the backtest was
        asked for for ever, under a spinner."""
        page = self.open()
        run = """answers => new Promise(done => { const ref = { current: null }, seen = []; let i = 0;
            const say = a => a === null ? Promise.reject(new Error("down")) : Promise.resolve({ json: async () => a });
            pollJob(ref, () => say(answers[Math.min(i++, answers.length - 1)]), 10,
              (e, r) => { seen.push([e, r || null]); setTimeout(() => done({ seen, asked: i, ref: ref.current }), 150); }); })"""
        going = {"status": "running", "progress": {"done": 1}}
        for answers, error, result in (
                ([going, {"error": "unknown job"}], "The app restarted and this run was lost. Start it again.", None),
                ([going, None], "The app stopped answering. Start it again.", None),
                ([going, {"status": "error", "result": {"error": "no bars"}}], "no bars", {"error": "no bars"}),
                ([going, None, going, {"status": "done", "result": {"n": 3}}], None, {"n": 3})):
            with self.subTest(error):
                got = page.p.evaluate(run, answers)
                self.assertEqual([[error, result]], got["seen"], "told once")
                self.assertIsNone(got["ref"], "and not asked again")

    # ── 11. the timing card's shared shock ────────────────────────────────
    def test_the_shock_table_counts_open_contracts(self):
        """One short call went out as 100 contracts, so the weekly budget read
        a hundred times too full, and a trade closed by hand stayed in it."""
        lot = {"id": "a", "ticker": "AAPL", "type": "call", "qty": -100, "strike": 105, "entryPremium": 2.5,
               "expiration": self.EXP, "closed": False, "entryDate": "2026-12-01"}
        spread = {"id": "b", "ticker": "AAPL", "contracts": 1, "status": "open", "expDate": self.EXP, "legs": [
            {"type": "call", "strike": 101, "qty": -100, "premium": 3}, {"type": "call", "strike": 110, "qty": 100, "premium": 1}]}
        page = self.open(tab="friday", api={"POST /api/timing/portfolio": ans({
            "legs": [{}], "total_credit_today": 250, "shock_table": {"-2": {"all_in": -99, "option_only": 1}},
            "risk_budget_used_pct": 2, "risk_budget_usd": 5000, "sector_proxy": "SMH"})},
            ls={POSITIONS: [lot, {**lot, "id": "c", "closed": True, "closedPremium": 1}, spread]})
        page.wait(600)
        sent = json.loads(page.calls("/api/timing/portfolio", "POST")[-1]["body"])["legs"]
        self.assertEqual([{"symbol": "AAPL", "strike": 105, "kind": "call", "expiry": self.EXP, "credit": 2.5,
                           "contracts": 1}], sent)
        self.shows(page.text(".tm-port"), "risk budget 2%", "1 position not counted")
        self.assertFalse(page.errors, page.errors[:2])

    # ── 9. one key, one thing ─────────────────────────────────────────────
    def test_a_key_does_one_thing(self):
        """Two listeners answered the same keys: "]" went to the next tab and
        moved the option expiration, "f" typed an F into the ticker box, and
        "?" opened two help sheets, one on top of the other."""
        def two(d):
            d["expirations"].append((date.fromisoformat(d["expiration"]) + timedelta(days=7)).isoformat())

        answer = self.payload(edit=two)
        dates = answer["body"]["expirations"]
        page = self.open(api={"/api/ticker?symbol=AAPL": answer})
        page.p.evaluate("document.activeElement && document.activeElement.blur()")

        def state():
            return page.p.evaluate("""() => [localStorage.getItem('jerry_active_tab_v1'),
                [...document.querySelectorAll('.sidebar select')].map(s => s.value).find(v => v.startsWith('20')),
                document.querySelector('.sidebar input').value]""")

        def key(k):
            page.p.keyboard.press(k)
            page.wait(300)
            return state()

        tab, first, _ = state()
        self.assertEqual(dates[0], first)
        with self.subTest("]"):
            after = key("]")
            self.assertNotEqual(tab, after[0])
            self.assertEqual(first, after[1])
            self.assertEqual([tab, first, "AAPL"], key("["))
        with self.subTest("Shift+]"):
            self.assertEqual([tab, dates[1], "AAPL"], key("}"))
            self.assertEqual([tab, first, "AAPL"], key("{"))
        with self.subTest("f"):
            self.assertEqual("AAPL", key("f")[2])
            key("f")
        with self.subTest("?"):
            key("?")
            self.assertEqual(1, page.p.locator(".cp-help").count())
            self.assertEqual(0, page.p.locator(".hk-overlay").count())
            self.shows(page.text(".cp-help"), "Previous / next expiration", "Start typing a ticker")
            key("Escape")
            self.assertEqual(0, page.p.locator(".cp-help").count())
        with self.subTest("/"):
            key("/")
            self.assertTrue(page.p.evaluate("!!document.activeElement.closest('.cp-modal')"))
            key("Escape")
        with self.subTest("a letter"):
            self.assertEqual("N", key("n")[2])
        self.assertFalse(page.errors, page.errors[:2])

    # ── 12. the phone's own lists ─────────────────────────────────────────
    def test_the_phones_lists_are_live_and_keep_apart(self):
        """The watchlist card put the change of the last scan beside the live
        price, and Daily Low went on listing the names of Daily High until
        its own answer came, or for good when it never did."""
        row = {"symbol": "AAPL", "company": "Apple", "sector": "Tech", "last": 250, "open": 250, "change": 1.2,
               "flow_available": False, "market_cap": 5e10}
        page = self.open(tab="watchlist", phone=True, ls={"jerry_highlow_tab_v1": "dailyHigh"}, api={
            "/api/watchlist_table": ans({"rows": [row], "status": {"scanning": False}}),
            "/api/quote": ans({"results": {"AAPL": {"last": 225, "open": 250, "change_pct": -10.0}}}),
            "/api/daily_highs": ans({"rows": [{"symbol": "NVDA", "last": 180, "change": 5.0, "from_high": 0,
                                               "day_high": 180, "hit_ts": 1}]}),
            "/api/daily_lows": ans({"error": "quotes are down", "rows": []}, 500, delay=400)})
        page.wait(600)
        with self.subTest("the card's change"):
            self.assertEqual(["$225.00", "-10.00%"], [page.text(".wl-card-px"), page.text(".wl-card-chg")])
            self.assertEqual(1, page.p.locator(".wl-card-chg.down").count())
        page.tab("trade")
        page.press("details summary", "Market", wait=600)
        self.shows(page.text(".hlc-body"), "NVDA", "+5.00%")
        page.press(".hlc-tab", "Daily Low", wait=100)
        with self.subTest("another list's names"):
            self.hides(page.text(".hlc-body"), "NVDA")
            self.shows(page.text(".hlc-body"), "Loading this list")
        page.wait(700)
        with self.subTest("a list that did not load"):
            self.assertEqual("This list did not load. Trying again shortly.", page.text(".hlc-body"))
        self.assertFalse(page.errors, page.errors[:2])

    # ── 13. the legend's colours are the lines' ───────────────────────────
    def test_the_legend_names_the_line_it_colours(self):
        self.legend_matches_lines(1798300800000, live=False)      # Saturday December 26

    def test_the_legend_names_them_while_the_market_is_open(self):
        """Today's price is then the last bar in every average. The clock used
        to be the machine's, so this failed from 9:30 to 4:00 in New York."""
        self.legend_matches_lines(1798473600000, live=True)       # Monday December 28, 11:00

    def legend_matches_lines(self, now, live):
        """Blue was "EMA 21" in the legend and the 200-day on the chart, and
        the green the legend gave the MA 200 was no line at all."""
        page = self.open(now=now, ls={SETTINGS: {"ticker": "AAPL", "weeks": 32, "baseline": "friday",
                                                 "showEMA21": True, "showMA50": True, "showMA200": True}})
        # Watch the chart library, then draw the daily chart again.
        page.p.evaluate("""() => { window.__lines = []; const real = window.LightweightCharts;
            window.LightweightCharts = { ...real, createChart: (...a) => { const c = real.createChart(...a);
                const add = c.addLineSeries.bind(c); c.addLineSeries = (o) => { const s = add(o); const set = s.setData.bind(s);
                    s.setData = (d) => { __lines.push([o.color, d.length ? d[d.length - 1].value : null]); return set(d); };
                    return s; }; return c; } }; }""")
        page.press(".toolbar .seg button", "1-Min", wait=300)
        page.press(".toolbar .seg button", "Daily", wait=600)
        rgb = """c => { const e = document.createElement('i'); e.style.color = c; document.body.append(e);
                 const v = getComputedStyle(e).color; e.remove(); return v; }"""
        drawn = {round(v, 2): page.p.evaluate(rgb, c) for c, v in page.p.evaluate("window.__lines") if v}
        legend = dict(page.p.evaluate("""() => [...document.querySelectorAll('.legend .item')]
            .map(e => [e.innerText.trim(), getComputedStyle(e.querySelector('.swatch')).backgroundColor])"""))
        buttons = dict(page.p.evaluate("""() => [...document.querySelectorAll('.ma-toggles button.active')]
            .map(e => [e.innerText, getComputedStyle(e).color])"""))
        closes = [b["close"] for b in self.payload()["body"]["daily"]]
        if live:
            closes.append(tfr.DEFAULT_SPOT)
        for name, button, value in (("MA 50", "MA50", sum(closes[-50:]) / 50), ("MA 200", "MA200", sum(closes[-200:]) / 200)):
            with self.subTest(name):
                line = drawn.get(round(value, 2))
                self.assertIsNotNone(line, f"no line ends at {value:.2f}: {drawn}")
                self.assertEqual([line, line], [legend[name], buttons[button]])
        with self.subTest("EMA 21"):
            self.assertIn(legend["EMA 21"], drawn.values())
            self.assertEqual(3, len({legend[k] for k in ("EMA 21", "MA 50", "MA 200")}))
            self.assertEqual(legend["EMA 21"], buttons["EMA21"])
        self.assertFalse(page.errors, page.errors[:2])

    # ── the server's own words when something failed ──────────────────────
    def test_a_broker_that_did_not_answer_is_said(self):
        """The card said "Initializing…" for good when the account list
        failed, with nothing to press."""
        down = "Schwab did not answer when asked for your account list."
        accounts = {"configured": True, "accounts": [{"hash": "h1", "masked": "****1"}, {"hash": "h2", "masked": "****2"}]}
        held = {"ticker": "NVDA", "type": "call", "strike": 200.0, "expiration": self.EXP, "qty": -1, "contracts": 1,
                "schwab_id": "n"}
        page = self.open(tab="manage", api={
            "/api/broker/accounts": ans({"error": down}, 502),
            "/api/broker/positions?account_hash=h1": ans({"configured": True, "positions": [held]}),
            "/api/broker/positions?account_hash=h2": ans({"error": "Schwab did not answer for this account."}, 502)})
        page.click('.broker-import-card >> text="Details"')
        card = page.text(".broker-import-card")
        self.shows(card, down, "Refresh")
        self.hides(card, "Initializing", "Loading accounts")
        page.api("/api/broker/accounts", ans(accounts))
        page.click('.broker-import-card button:text("Refresh")', wait=500)
        page.p.select_option(".bi-account-select", "h1")
        page.wait(400)
        with self.subTest("a position without an entry price"):
            self.shows(page.text(".broker-import-card"), "NVDA")
            self.hides(page.text(".broker-import-card"), "$0.00", "NaN")
        page.p.select_option(".bi-account-select", "h2")
        page.wait(400)
        with self.subTest("the other account's positions"):
            card = page.text(".broker-import-card")
            self.shows(card, "Schwab did not answer for this account.")
            self.hides(card, "NVDA")
        self.assertFalse(page.errors, page.errors[:2])

    def test_a_roll_lands_on_a_real_expiry(self):
        """Seven days after Thursday December 31 is a Thursday with no
        options: every roll said "quote unavailable"."""
        exp = "2026-12-31"

        def new_year(d):
            d.update(expiration=exp, expirations=[exp])
        held = {"id": "f", "ticker": "AAPL", "type": "call", "qty": -100, "strike": 105, "entryPremium": 2.5,
                "expiration": exp, "closed": False, "entryDate": "2026-12-01"}
        page = self.open(now=1798473600000, ls={POSITIONS: [held]}, api={       # Monday December 28, 11:00 in New York
            "/api/ticker?symbol=AAPL": self.payload(edit=new_year),
            **self.quotes((0, 105, 1.5), (1, 105, 1.9), (4, 105, 3.1), start=exp)})
        page.wait(800)
        asked = {c["url"] for c in page.calls("/api/option_quote")}
        self.assertTrue(any("exp=2027-01-08" in q for q in asked), asked)
        self.assertFalse([q for q in asked if "exp=2027-01-07" in q or "exp=2027-01-28" in q])
        self.shows(page.text(".roll-manager"), "2026-12-31 3d", "Same strike → Jan 8", "+$40 credit", "Jan 29", "+$160")
        self.shows(page.text(".tab-panel[data-tab=trade]"), "Roll to Fri, Jan 8 (11d)")
        with self.subTest("the server's calendar"):
            fridays = [date(2026, 1, 2) + timedelta(weeks=w) for w in range(154)]
            days = [weekly_expiry(f).isoformat() for f in fridays]
            self.assertEqual(days[1:], page.p.evaluate("d => d.map(x => weeklyExpiryAfter(x, 1))", days[:-1]))
            self.assertEqual(days[4:], page.p.evaluate("d => d.map(x => weeklyExpiryAfter(x, 4))", days[:-4]))
        self.assertFalse(page.errors, page.errors[:2])

    UW = {"/api/uw/health": ans({"configured": True, "connected": True})}

    def test_flow_that_failed_is_not_a_quiet_tape(self):
        """A failed trades call read "No trades returned", and a failed score
        took the card away."""
        down = "Unusual Whales did not answer, so today's options flow is unavailable."
        score = {"symbol": "AAPL", "overall": 61, "bullish": 60, "bearish": 20, "quality": 50, "cc_risk": 40,
                 "verdict": "Flow neutral", "verdict_class": "verdict-wait", "reason": "r", "data_available": True,
                 "session": "2026-12-24", "stats": {"alert_count": 3, "total_call_premium": 1e6, "total_put_premium": 1e5,
                                                    "call_above_strike_premium": 1e5, "call_sweeps": 1, "put_sweeps": 0}}
        trade = {"ts": None, "side": "call", "strike": 110.0, "expiry": self.EXP, "size": None, "premium": 5e4, "iv": None,
                 "side_label": "n/a", "sentiment": "n/a", "is_sweep": False, "ask_side_pct": None}
        page = self.open(tab="flow", api={**self.UW,        # Saturday December 26
                                          "/api/uw/flow_score": ans({"error": down}, 502),
                                          "/api/uw/flow_trades": ans({"symbol": "AAPL", "error": down}, 502)},
                         now=1798300800000)
        page.wait(500)
        self.shows(page.text(".flow-score-card"), "The flow of AAPL did not load", down)
        page.api("/api/uw/flow_score", ans(score))
        page.symbol("NVDA")
        page.wait(400)
        self.shows(page.text(".flow-score-card"), "3 alerts on 12-24-2026")
        page.press(".flow-trades-toggle", wait=400)
        card = page.text(".flow-score-card")
        self.shows(card, "The trades did not load", down)
        self.hides(card, "No trades returned", "No unusual trades")
        page.api("/api/uw/flow_trades", ans({"symbol": "NVDA", "data": [trade]}))
        page.wait(4100)     # past the page's own four-second cache
        page.press(".flow-trades-list button", "Try again", wait=400)
        self.shows(page.text(".flow-trade-row"), "CALL $110.00", "n/a")
        self.hides(page.text(".flow-trades-list"), "did not load")
        self.assertFalse(page.errors, page.errors[:2])

    def test_the_market_scan_keeps_a_row_whose_flow_is_unavailable(self):
        """Such rows went missing without a word, and so did failed ones."""
        def cand(sym):
            return {"symbol": sym, "total_premium": 2e6, "alert_count": 4}

        def scored(verdict, **kw):
            fs = {"overall": 72, "bullish": 80, "bearish": 10, "verdict": verdict, "data_available": True, **kw}
            return ans({"flow_score": fs, "last_price": 50.0, "change_pct": 1.0, "total_premium_today": 4e6})
        page = self.open(tab="scanners", api={**self.UW,
            "/api/uw/market_scan_candidates": ans({"candidates": [cand(s) for s in ("GOOD", "DOWN", "FAIL", "NOIS")]}),
            "/api/uw/market_scan_score?symbol=GOOD": scored("Sell now"),
            "/api/uw/market_scan_score?symbol=DOWN": scored("Flow unavailable", overall=None, bullish=0, bearish=0,
                                                            data_available=False, reason="Unusual Whales did not answer."),
            "/api/uw/market_scan_score?symbol=FAIL": ans({"error": "it broke"}, 500),
            "/api/uw/market_scan_score?symbol=NOIS": scored("Noisy flow")})
        page.press("button", "Scan market", wait=900)
        rows = {r.split()[0]: " ".join(r.split()) for r in page.p.locator(".market-scan-row").all_inner_texts()}
        self.assertEqual({"GOOD", "DOWN", "FAIL"}, set(rows))
        self.shows(rows["GOOD"], "GOOD 72 BULL Sell now")
        self.shows(rows["DOWN"], "DOWN N/A N/A Flow unavailable", "$50.00")
        self.shows(rows["FAIL"], "FAIL N/A N/A Flow unavailable")
        self.assertEqual(2, page.p.locator('.market-scan-row [title="it broke"], '
                                           '.market-scan-row .richness-verdict[title="Unusual Whales did not answer."]')
                         .evaluate_all("es => new Set(es.map(e => e.title)).size"))
        self.shows(page.text(".market-scan-table"), "1 ticker hidden as noisy flow")
        self.assertFalse(page.errors, page.errors[:2])


if __name__ == "__main__":
    unittest.main(verbosity=2)
