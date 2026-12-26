"""Tests for the headline-derived catalysts.

Every headline in here is real — pulled from the app's own news feed while
this was written. This is the weakest evidence the Gap Scan accepts, so the
rules that keep it from lying are the whole point:

  * a named short-selling firm or an explicit "short-seller report", never
    the word "short" on its own
  * the headline has to be ABOUT the company whose feed it arrived in
  * two days old at most
"""

import os
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone

os.environ.setdefault("JERRY_NO_NET", "1")

import news  # noqa: E402
import news_catalyst as nc  # noqa: E402

NOW = datetime(2026, 8, 17, 13, 0, tzinfo=timezone.utc)


def item(title, hours_ago=2, source="Reuters", url="https://example.test/x"):
    return {"title": title, "source": source, "url": url,
            "published": (NOW - timedelta(hours=hours_ago)).isoformat()}


def feed(*items):
    return {"items": list(items)}


class TestHeadlineRules(unittest.TestCase):
    def test_named_short_sellers_count(self):
        for t in ("FTK Clocks Worst Day In Over 6 Years After Wolfpack "
                  "Research Flags Canceled Deal, Shorts Stock",
                  "Hindenburg Research takes aim at ACME Corp",
                  "Short Seller Hunterbrook Attacked Bloom Energy's Supply-Chain Claims",
                  "Muddy Waters says ACME stonewalled 11 questions"):
            kind, why = nc.classify_headline(t)
            self.assertEqual(kind, "SHORT REPORT", t[:40])
            self.assertTrue(why)

    def test_an_explicit_short_seller_report_counts_without_a_firm_name(self):
        self.assertEqual(
            nc.classify_headline("ACME stock plummets on short seller report")[0],
            "SHORT REPORT")

    def test_short_interest_is_not_a_short_report(self):
        # the trap: "short" appears in half of all market commentary
        for t in ("SoFi Stock Short Interest Builds",
                  "ACME shares are heavily shorted into earnings",
                  "Three short-term trades for a choppy tape",
                  "Defiance Launches MUZ: The First 2X Short ETF for Micron"):
            self.assertIsNone(nc.classify_headline(t)[0], t[:40])

    def test_index_adds_and_drops_are_told_apart(self):
        self.assertEqual(nc.classify_headline("Reddit Will Be Added to the S&P 500")[0],
                         "INDEX ADD")
        self.assertEqual(nc.classify_headline(
            "Elicio Therapeutics Added to Russell 2000 and Russell 3000 Indexes")[0],
            "INDEX ADD")
        self.assertEqual(nc.classify_headline(
            "ACME to be removed from the S&P MidCap 400")[0], "INDEX DROP")

    def test_ordinary_market_chatter_is_not_a_catalyst(self):
        for t in ("ACME Corp announces quarterly dividend",
                  "Why ACME stock is up 4% today",
                  "ACME unveils its next-generation widget"):
            self.assertIsNone(nc.classify_headline(t)[0], t[:40])


class TestFeedSelection(unittest.TestCase):
    def test_the_freshest_qualifying_headline_wins(self):
        got = nc.catalyst_from_news("ACME", feed(
            item("ACME Corp names new CFO"),
            item("Hindenburg Research publishes report on ACME Corp", hours_ago=3),
        ), "ACME Corp", now=NOW)
        self.assertEqual(got["kind"], "SHORT REPORT")
        self.assertIn("Hindenburg", got["quote"])
        self.assertEqual(got["evidence"], "headline")
        self.assertEqual(got["source"], "Reuters")
        self.assertTrue(got["url"])

    def test_a_story_about_another_company_is_ignored(self):
        # per-symbol feeds carry adjacent stories constantly
        got = nc.catalyst_from_news("MU", feed(
            item("Muddy Waters publishes short report on Techtronic"),
        ), "Micron Technology", now=NOW)
        self.assertIsNone(got)

    def test_the_ticker_alone_is_enough_to_claim_the_story(self):
        got = nc.catalyst_from_news("FTK", feed(
            item("FTK slides after Wolfpack Research report"),
        ), None, now=NOW)
        self.assertEqual(got["kind"], "SHORT REPORT")

    def test_last_week_is_not_this_morning(self):
        got = nc.catalyst_from_news("RDDT", feed(
            item("Reddit Will Be Added to the S&P 500", hours_ago=72),
        ), "Reddit Inc", now=NOW)
        self.assertIsNone(got, "a three-day-old story must not tag today's gap")
        stretched = nc.catalyst_from_news("RDDT", feed(
            item("Reddit Will Be Added to the S&P 500", hours_ago=72),
        ), "Reddit Inc", now=NOW, max_age_hours=96)
        self.assertEqual(stretched["kind"], "INDEX ADD")

    def test_the_company_being_replaced_is_leaving_the_index(self):
        # Both sides stand in one headline. The one on its way out was tagged
        # INDEX ADD, the opposite trade (v5.51).
        t = ("Palantir, Dell and Erie Indemnity set to join S&P 500, replacing "
             "American Airlines, Etsy and Bio-Rad")
        for sym, name, kind in (("PLTR", "Palantir Technologies Inc.", "INDEX ADD"),
                                ("ERIE", "Erie Indemnity Company", "INDEX ADD"),
                                ("AAL", "American Airlines Group Inc.", "INDEX DROP"),
                                ("ETSY", "Etsy, Inc.", "INDEX DROP")):
            self.assertEqual(nc.catalyst_from_news(sym, feed(item(t)), name, now=NOW)["kind"], kind, sym)
        t = "Intel to be removed from Dow Jones, replaced by Nvidia"
        for sym, name, kind in (("INTC", "Intel Corporation", "INDEX DROP"),
                                ("NVDA", "NVIDIA Corporation", "INDEX ADD")):
            self.assertEqual(nc.catalyst_from_news(sym, feed(item(t)), name, now=NOW)["kind"], kind, sym)

    def test_each_company_gets_the_verb_that_follows_it(self):
        t = "Etsy removed from S&P 500 as Palantir joins S&P 500"
        for sym, name, kind in (("PLTR", "Palantir Technologies Inc.", "INDEX ADD"),
                                ("ETSY", "Etsy, Inc.", "INDEX DROP")):
            self.assertEqual(nc.catalyst_from_news(sym, feed(item(t)), name, now=NOW)["kind"], kind, sym)

    def test_an_ordinary_word_is_not_a_ticker(self):
        for sym, name, title in (
                ("ON", "ON Semiconductor Corporation", "Robinhood set to join S&P 500 on September 22"),
                ("NOW", "ServiceNow, Inc.", "Why Super Micro is falling now: Hindenburg short report"),
                ("AI", "C3.ai, Inc.", "AI darling Palantir set to join S&P 500"),
                ("S", "SentinelOne, Inc.", "Robinhood set to join S&P 500"),
                ("AAL", "American Airlines Group Inc.", "American Express set to join S&P 500"),
                ("INTC", "Intel Corporation", "Intelligence firm Palantir set to join S&P 500")):
            self.assertIsNone(nc.catalyst_from_news(sym, feed(item(title)), name, now=NOW), sym)

    def test_and_the_ticker_itself_still_is(self):
        for sym, title in (("ON", "ON set to join Nasdaq 100"), ("F", "Ford (F) set to join Dow Jones"),
                           ("T", "AT&T (NYSE: T) set to join Dow Jones"), ("AI", "C3.ai $AI added to Russell 1000")):
            self.assertIsNotNone(nc.catalyst_from_news(sym, feed(item(title)), None, now=NOW), sym)
        self.assertIsNotNone(nc.catalyst_from_news("BA", feed(
            item("Boeing removed from Dow Jones")), "The Boeing Company", now=NOW))

    def test_undated_and_future_stories_are_dropped(self):
        self.assertIsNone(nc.catalyst_from_news("ACME", feed(
            {"title": "Hindenburg Research publishes report on ACME Corp",
             "published": None}), "ACME Corp", now=NOW))
        self.assertIsNone(nc.catalyst_from_news("ACME", feed(
            item("Hindenburg Research publishes report on ACME Corp",
                 hours_ago=-48)), "ACME Corp", now=NOW))

    def test_an_empty_or_broken_feed_is_silent(self):
        for f in ({}, {"items": []}, {"items": [{"title": ""}]}, None):
            self.assertIsNone(nc.catalyst_from_news("ACME", f, "ACME Corp", now=NOW))


class TestTheTickerFeed(unittest.TestCase):
    """The Google News half of a ticker's feed asked whether the headline
    CONTAINS the ticker: "t" is in nearly every one (v5.51)."""
    TITLES = ("Best dividend stock to buy this week", "Why Ford shares jumped", "Tesla deliveries beat",
              "Gold hits record", "AT&T raises its outlook", "Boeing wins a new order")

    def _kept(self, symbol, name):
        rows = [{"title": t, "source": "Some Blog"} for t in self.TITLES]
        with mock.patch.object(news, "_gnews_fetch", lambda q: [dict(r) for r in rows]):
            return {r["title"] for r in news._google_news(symbol, name)}  # noqa: SLF001

    def test_only_stories_about_the_company_stay(self):
        self.assertEqual(self._kept("T", "AT&T Inc."), {"AT&T raises its outlook"})
        self.assertEqual(self._kept("F", "Ford Motor Company"), {"Why Ford shares jumped"})
        self.assertEqual(self._kept("BA", "The Boeing Company"), {"Boeing wins a new order"})
        self.assertEqual(self._kept("C", "Citigroup Inc."), set())
        self.assertEqual(self._kept("BBY", "Best Buy Co., Inc."), set())


if __name__ == "__main__":
    unittest.main()
