"""test_stock_free_tabs.py (v5.51) — a stock that does not load takes down only
the tabs built from it. One gate hid every tab at once: with AAPL's quote
failing there was no Hedge Funds, no Scanners, no Market Calendar, and the
watchlist manager and the strategy guide would not open either.

Run:  python3 test_stock_free_tabs.py
"""

import unittest

import test_page_truth as tpt

FAILS = {"/api/ticker?symbol=TSLA": tpt.ans({"error": "Yahoo and Schwab both failed"}, 500)}
NO_DATA = "No data for TSLA"


@unittest.skipIf(tpt.tfr._why_skip(), tpt.tfr._why_skip() or "")
class OneStockFailing(unittest.TestCase):
    _P = tpt.ThePageTellsTheTruth       # borrowed, so its own tests do not run again here
    setUpClass = classmethod(_P.setUpClass.__func__)
    tearDownClass = classmethod(_P.tearDownClass.__func__)
    _measure, open, shows, hides = _P._measure, _P.open, _P.shows, _P.hides

    def test_only_the_tabs_built_from_it_are_empty(self):
        page = self.open("TSLA", api=FAILS)
        for tab, theirs in (("trade", True), ("analyze", True), ("flow", True), ("manage", True),
                            ("hedge", False), ("scanners", False), ("calendar", False), ("watchlist", False),
                            ("edge", False), ("backtest", False), ("treasuries", False), ("friday", False),
                            ("news", False), ("finviz", False)):
            with self.subTest(tab):
                page.tab(tab, wait=700)
                self.assertEqual(theirs, page.p.locator(".sym-pending .card-error-btn").count() == 1,
                                 page.text(".sym-pending"))
                drawn = page.p.evaluate("""t => [...document.querySelectorAll(`.tab-panel[data-tab='${t}']`)]
                    .some(e => e.offsetHeight > 20)""", tab)
                # Manage keeps the Schwab sign-in, the way out of an expired one.
                self.assertEqual(not theirs or tab == "manage", drawn)
        page.tab("manage")
        self.shows(page.text(".tab-panel[data-tab='manage']"), "Schwab connection")
        self.hides(page.text(".tab-panel[data-tab='manage']"), "My positions")
        page.tab("friday")
        self.shows(page.text(".tab-panel[data-tab='friday']"), NO_DATA + " Yahoo and Schwab both failed")
        self.assertFalse([e for e in page.errors if "pageerror" in e], page.errors[:3])

    def test_a_scan_outlives_a_look_at_another_stock(self):
        """The tab was taken down and rebuilt on every new symbol, and what
        was typed or scanned in it went too."""
        page = self.open("TSLA", api={**FAILS, "/api/ticker?symbol=MSFT": tpt.ans(delay=60000)}, tab="hedge")
        page.p.evaluate("() => { document.querySelector(\".tab-panel[data-tab='hedge']\").dataset.mark = '1'; }")
        page.symbol("MSFT")
        self.assertEqual(1, page.p.locator("[data-mark='1']").count())

    def flow_tab(self, **health):
        page = self.open("AAPL", tab="flow", api={"/api/uw/health": tpt.ans({"connected": False, **health})})
        return page.text(".tab-panel[data-tab='flow']")

    def test_the_flow_tab_says_unusual_whales_is_not_connected(self):
        """Every card on it hides without Unusual Whales: a blank page."""
        self.shows(self.flow_tab(configured=False), "which is not connected")

    def test_the_flow_tab_says_unusual_whales_is_down(self):
        self.shows(self.flow_tab(configured=True, error="HTTP 503"), "there is no flow to show: HTTP 503")

    def test_the_watchlist_manager_still_opens(self):
        page = self.open("TSLA", api=FAILS)
        page.p.get_by_text("Manage (", exact=False).first.click()
        page.wait(300)
        self.assertEqual(1, page.p.locator(".wlm-card").count())


if __name__ == "__main__":
    unittest.main()
