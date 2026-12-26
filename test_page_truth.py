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

os.environ.setdefault("JERRY_NO_NET", "1")

import test_frame_render as tfr  # noqa: E402  (a module, so its tests are not collected here)

_H = tfr.TheFrameStaysOnScreen
SETTINGS = "weeklyOptionsTimer.settings.v1"
POSITIONS = "weeklyOptionsTimer.positions.v1"

# Answers come from window.__api, keyed by path, or by path?symbol=X when the
# answer depends on the symbol, with an optional "PUT " in front. An answer is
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
    let key = [`${pre}${url.pathname}?symbol=${sym}`, `${pre}${url.pathname}`].find(k => k in __api);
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
