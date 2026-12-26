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
from datetime import date, timedelta

os.environ.setdefault("JERRY_NO_NET", "1")

import test_frame_render as tfr  # noqa: E402  (modules, so their tests are not collected here)
import test_pattern_levels as pattern_levels  # noqa: E402

_H = tfr.TheFrameStaysOnScreen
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
    const Real = Date, off = now - Real.now();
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
    EXP = (date.today() + timedelta(days=20)).isoformat()

    def quotes(self, *rows):
        """/api/option_quote answers: (days after EXP, strike, mid)."""
        out = {"/api/option_quote": ans({"found": False})}
        for days, strike, mid in rows:
            exp = (date.fromisoformat(self.EXP) + timedelta(days=days)).isoformat()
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
            **self.quotes((0, 105, 1.5), (7, 105, 1.9), (28, 105, 3.1), (0, 101, 4.0)),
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
        body = page.text(".pd-row.open .pd-stats")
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
