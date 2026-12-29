"""test_frame_render.py (v4.92) — the frame stays on screen, with real data.

This file exists because of one defect that shipped.

The permanent frame put the shell on a single grid track. A `1fr` track does
not cap its item: it grows to the item's MIN-CONTENT width. The bottom feeds
are one unbroken line of headlines, so on the live deployment — with sixty
real headlines and forty ticker quotes — `.frame-bottom` measured 83,838
pixels wide, the shell's column grew with it, and `.frame-top` and
`.frame-body`, which centre themselves inside that column, ended up at
x = 41,119. Everything except the fixed rails and the tapes was off screen.

Every check that existed passed. The static CSS guards passed, the free
variable lint passed, the load harness passed, and thirty destinations were
walked in a real browser at two viewports. They all passed because the news
feed CANNOT REACH ITS SOURCE in the sandbox, so the tape had no width to
inflate the track with. The app was tested where the data was empty and
shipped where the data is not.

So these checks feed the tape the shape of payload production actually
returns, and then assert the only thing that matters: every part of the frame
is still inside the viewport. A layout bug that needs real data to appear
needs real-sized data in the test.
"""
from __future__ import annotations

import json
import re
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
VENDOR = HERE / "fixtures" / "vendor"
# The page's typefaces, served from disk (see fixtures/vendor/fonts/README.md):
# text has to be measured in the fonts Jerry sees, and fetching them from
# Google made every run depend on the network.
FONTS = VENDOR / "fonts"
CDN = {"react@18.3.1/umd/react.production.min.js": "react.js",
       "react-dom@18.3.1/umd/react-dom.production.min.js": "react-dom.js",
       "lightweight-charts@4.2.3/dist/lightweight-charts.standalone.production.js": "lwc.js"}
CHROMIUM = os.environ.get("PLAYWRIGHT_CHROMIUM", "/opt/pw-browsers/chromium")

# What the live feed looks like: sixty headlines, each a full sentence, each
# tagged with a ticker. Shorter than production, never longer — a guard that
# under-feeds the tape is the guard that missed this.
HEADLINES = [{
    "title": ("GURUFOCUS.COM  The Lovesac Co (LOVE) (Q2 2027) Earnings Call "
              "Highlights: Record Non-Q4 Sales and Tariff Headwinds %d" % i),
    "ticker": ["LOVE", "FLWS", "META", "AAPL", "NVDA",
               "TSLA", "MSFT", "AMD", "SPY", "QQQ"][i % 10],
    "url": "https://example.invalid/%d" % i,
    "source": "GuruFocus",
    "ts": 1781056495,
} for i in range(60)]

# And what a populated watchlist looks like to the market-context bar: eleven
# sectors, three names each, every one carrying flow. The rotation ribbon draws
# a chip per sector with at least three names, so this is the payload that made
# it spill onto a third row on the live app. Same lesson as HEADLINES above —
# the frame's height depends on the DATA, so a test with no data cannot see it.
_SECTORS = ["Technology", "Financial", "Healthcare", "Energy", "Industrials",
            "Consumer Cyclical", "Consumer Defensive", "Basic Materials",
            "Real Estate", "Utilities", "Communication Services"]
ROTATION_ROWS = [{
    "symbol": f"{s[:2].upper()}{i}",
    "sector": s,
    "flow_available": True,
    "call_prem": 900000 + 10000 * i, "put_prem": 300000 + 5000 * i,
    "ask_call_prem": 500000, "ask_put_prem": 120000,
    "call_sweeps": 8 + i, "put_sweeps": 2,
    "net_prem": 600000, "market_cap": 5.0e10,
    "flow_net": 30, "flow_quality": 70, "flow_alerts": 6, "rel_vol": 1.6,
    "from_ma50": 4.0, "flow_agree": "agrees",
    "last": 100.0 + i, "change_pct": 1.0,
} for s in _SECTORS for i in range(3)]

# And what /api/market_context returns on a CPI morning: four macro events and
# a handful of watchlist names reporting. This is the payload that kept the
# strip at 82px on the live app while the empty sandbox showed 44 — the third
# element in this frame whose height comes from data the sandbox does not have.
MARKET_CONTEXT = {
    "gamma": {"regime": "short", "net_gex": "-2.4"},
    # Eight, not the four a quiet day brings: this row has to be WIDER than the
    # column or it cannot wrap, and a payload that fits is a payload that
    # proves nothing. The first version of this used four and passed with the
    # bug reverted.
    "macro": [
        {"event": "CPI YY", "today": True, "time": "2:00 AM"},
        {"event": "EndYear CPI Fcst/Cb Svy", "today": True, "time": "3:00 AM"},
        {"event": "Core CPI YY, NSA", "today": True, "time": "8:30 AM"},
        {"event": "CPI MM, SA", "today": True, "time": "8:30 AM"},
        {"event": "Initial Jobless Claims", "today": True, "time": "8:30 AM"},
        {"event": "Fed Funds Target Upper", "today": True, "time": "2:00 PM"},
        {"event": "U Mich Sentiment Prelim", "today": False, "time": ""},
        {"event": "Retail Sales Ex-Autos MM", "today": False, "time": ""},
    ],
    "earnings_soon": [{"sym": s, "days": d} for s, d in
                      [("ORCL", 0), ("ADBE", 0), ("CPRT", 0), ("DSGX", 0), ("M", 0)]],
}

# A populated watchlist, so the mobile board renders its real header: the
# scan note, the market-flow read and the filter row. With an empty board
# there are no stock cards to be pushed below the fold, and the check below
# would pass on a page that has the defect.
WATCHLIST_ROWS = [{
    "symbol": s, "company": f"{s} Holdings Incorporated", "sector": "Technology",
    "industry": "Semiconductors", "last": 100.0 + i, "change_pct": 1.5,
    "flow_available": True, "call_prem": 900000, "put_prem": 300000,
    "ask_call_prem": 500000, "ask_put_prem": 120000, "call_sweeps": 8,
    "put_sweeps": 2, "net_prem": 600000, "market_cap": 5.0e10, "flow_net": 30,
    "flow_quality": 70, "flow_alerts": 6, "rel_vol": 1.6, "from_ma50": 4.0,
    "flow_agree": "agrees", "volume": 5_000_000, "avg_volume": 3_000_000,
} for i, s in enumerate(
    "AAPL MSFT NVDA AMD META GOOGL AMZN TSLA NFLX CRM ORCL ADBE".split())]


def _with_debt(rows):
    """v5.39: each row's Debt & rates fields, from the REAL debt_risk on
    profiles shaped like Yahoo's: ORCL heavily borrowed and burning cash,
    the rest covered."""
    import debt_risk as _dr
    heavy = {"totalDebt": 169e9, "totalCash": 37e9, "ebitda": 34e9, "freeCashflow": -46e9,
             "marketCap": 396e9, "sharesShort": 52e6, "sharesShortPriorMonth": 45e6,
             "shortPercentOfFloat": 0.026}
    light = {"totalDebt": 8e9, "totalCash": 20e9, "ebitda": 40e9, "freeCashflow": 30e9,
             "marketCap": 1e12, "sharesShort": 10e6, "sharesShortPriorMonth": 12e6,
             "shortPercentOfFloat": 0.01}
    out = []
    for r in rows:
        f = _dr.row_fields(heavy if r["symbol"] == "ORCL" else light, None, None)
        f["rate_move"] = -2.3 if r["symbol"] == "ORCL" else -0.8
        out.append(dict(r, **f))
    return out


WATCHLIST_ROWS = _with_debt(WATCHLIST_ROWS)


def short_trend_store():
    """v5.40: six FINRA reports, shaped like FINRA's, in which ORCL's short
    interest rises three reports running and jumps 14% in the newest."""
    import short_trend as _st
    setts = ["2026-07-15", "2026-07-31", "2026-08-14", "2026-08-31", "2026-09-15", "2026-09-30"]
    orcl = [40e6, 39e6, 38e6, 40e6, 42e6, 48e6]
    store = {"settlements": {}, "alerts": [], "notified": []}
    for i, st in enumerate(setts):
        store["settlements"][st] = _st.compact({
            r["symbol"]: {"short": (orcl[i] if r["symbol"] == "ORCL" else 20e6), "days_to_cover": 1.5}
            for r in WATCHLIST_ROWS})
    return store


def _with_short_trend(rows):
    import short_trend as _st
    store = short_trend_store()
    return [dict(r, **_st.row_fields(store, r["symbol"])) for r in rows]


def short_trend_answer(symbol=None):
    """The /api/short_trend answer from the REAL short_trend on that store."""
    import short_trend as _st
    store = short_trend_store()
    rows = [dict(r, float_shares=1.8e9) for r in WATCHLIST_ROWS]
    alerts = _st.alerts_for(rows, store)
    out = {"settlement": "2026-09-30", "public_on": "2026-10-12", "reports": sorted(store["settlements"]),
           "alerts": alerts, "recent": alerts, "rules": {}}
    if symbol:
        out.update(symbol=symbol, trend=_st.trend(_st.series(store, symbol)),
                   symbol_alerts=[a for a in alerts if a["symbol"] == symbol])
    return out


WATCHLIST_ROWS = _with_short_trend(WATCHLIST_ROWS)

# A board with rows on it, because that is what the live one has on any
# ordinary morning. Nine is a normal day's worth; the defect this guards
# against needs only that the board be non-empty.
ANALYST_ACTIONS = [{
    "symbol": s, "company": f"{s} Holdings Incorporated",
    "firm": "Morgan Stanley", "action_type": "upgrade",
    "action_date": "2026-09-11", "rating_from": "Equal-Weight",
    "rating_to": "Overweight", "prev_target": 180.0, "new_target": 240.0,
    "current_price": 200.0, "upside_pct": 20.0, "impact_score": 78,
    "direction": "up", "fresh_today": True, "source": "unusual whales",
    # v5.00: a fast-lane row carries the minute it printed and the analyst.
    "time_et": "09:31", "analyst": "Keith Weiss",
} for s in "AAPL MSFT NVDA AMD META GOOGL AMZN TSLA NFLX".split()]
# The fast lane's stamp, as /api/watchlist_analyst reports it.
FAST_LANE = {"source": "unusual whales", "last": "2026-09-11T13:32:00Z",
             "added": 1, "error": None, "every_sec": 120}

_SKIP: list = []


def _why_skip() -> str | None:
    if _SKIP:
        return _SKIP[0]
    why = None
    try:
        from playwright.sync_api import sync_playwright
    except Exception:  # noqa: BLE001
        why = "playwright is not installed"
    if why is None and (not VENDOR.is_dir()
                        or not all((VENDOR / f).exists() for f in CDN.values())):
        why = "fixtures/vendor is missing the pinned browser bundles"
    if why is None and not Path(CHROMIUM).exists():
        try:
            with sync_playwright() as pw:
                if not Path(pw.chromium.executable_path).exists():
                    raise FileNotFoundError(pw.chromium.executable_path)
        except Exception:  # noqa: BLE001
            why = "no chromium build (python3 -m playwright install chromium)"
    _SKIP.append(why)
    return why


def week_answer(symbol, base, now, moves, price, reports=()):
    """week_extremes.build's own answer for a stock that closed last week at
    `base` and has moved `moves` (open, high, low, close as multiples of it)
    each day since."""
    import test_week_extremes as T
    import week_extremes
    hist = T.history()
    k = base / hist[-1]["close"]
    bars = [{**b, **{f: b[f] * k for f in ("open", "high", "low", "close")}} for b in hist]
    bars += [T.day(T.MON + timedelta(days=i), *(base * v for v in m)) for i, m in enumerate(moves)]
    return week_extremes.build(symbol, bars, price, now, reports)


def sell_payload(symbol="DELL", strikes=range(82, 119), last_only=False):
    """A whole /api/ticker payload whose sell plan is built by the REAL
    engine, not hand-written.

    A stub plan would let the panel pass with the engine broken, and a
    hand-set zone would let it pass with the arithmetic wrong. This walks a
    synthetic price path with a real stock's jumpiness, hands the daily bars
    and a quoted chain to weekly_sell.build_plan, and ships whatever comes
    back — so the render test fails if either the engine or the panel does.
    """
    import math
    import random
    from statistics import NormalDist

    import market_calendar
    import weekly_sell

    rnd = random.Random(5)
    closes, px = [], 100.0
    for i in range(420):
        px *= 1 + rnd.gauss(0, 0.019) + (0.06 if i % 53 == 0 else 0)
        closes.append(px)
    closes = [c * DEFAULT_SPOT / closes[-1] for c in closes]

    d, bars = date(2024, 6, 3), []
    for c in closes:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        bars.append({"date": d.isoformat() + "T12:00:00-04:00",
                     "open": c, "high": c * 1.009, "low": c * 0.991, "close": c,
                     "volume": 1000000})
        d += timedelta(days=1)
    last = date.fromisoformat(bars[-1]["date"][:10])
    expiry = last + timedelta(days=(4 - last.weekday()) % 7 or 7)

    # Weekly rows, the shape load_weekly_data returns.
    rows, wk = [], last - timedelta(days=last.weekday())
    for i in range(32):
        mon = wk - timedelta(days=7 * (i + 1))
        base = closes[-(i + 1) * 5] if (i + 1) * 5 < len(closes) else closes[0]
        rows.append({
            "week_start": mon.isoformat(), "baseline": base,
            "monday_open": base, "friday_close": base * 1.004,
            "week_high": base * 1.03, "week_low": base * 0.97,
            "high_return": 3.0 + i * 0.4, "low_return": -3.0 - i * 0.45,
            "close_return": 0.4, "open_return": 0.0,
            "high_day": i % 5, "low_day": (i + 2) % 5,
            "high_day_name": ["Mon", "Tue", "Wed", "Thu", "Fri"][i % 5],
            "low_day_name": ["Mon", "Tue", "Wed", "Thu", "Fri"][(i + 2) % 5],
            "day_breakdown": {},
        })

    spot = DEFAULT_SPOT
    # A chain priced by Black-Scholes at one implied vol, not by eye. Hand
    # numbers made far-OTM weeklies worth dollars, which handed the engine a
    # fake edge and would have let a broken ranking pass this test.
    # An option's volatility runs on calendar time (v5.51).
    at = datetime.combine(last, datetime.min.time()) + timedelta(hours=8 if last_only else 13)
    T = market_calendar.calendar_years(at, expiry)
    vol, rate = 0.30, 0.04
    nd = NormalDist()

    def quote(strike, side):
        d1 = ((math.log(spot / strike) + (rate + vol * vol / 2) * T)
              / (vol * math.sqrt(T)))
        d2 = d1 - vol * math.sqrt(T)
        disc = math.exp(-rate * T)
        if side == "call":
            mid = spot * nd.cdf(d1) - strike * disc * nd.cdf(d2)
            delta = nd.cdf(d1)
        else:
            mid = strike * disc * nd.cdf(-d2) - spot * nd.cdf(-d1)
            delta = nd.cdf(d1) - 1
        mid = max(0.01, round(mid, 2))
        half = max(0.01, round(mid * 0.02, 2))
        return {"strike": float(strike), "bid": round(mid - half, 2),
                "ask": round(mid + half, 2), "last": mid,
                "volume": 120, "openInterest": 900, "iv": vol,
                "delta": round(delta, 4), "theta": -0.05, "gamma": 0.01,
                "vega": 0.1, "delta_est": False, "theta_est": False}

    def leg(side):
        return [quote(k, side) for k in strikes]

    calls, puts = leg("call"), leg("put")
    if last_only:        # v5.51: a weekend feed with no quotes, as the loader sends it
        for o in calls + puts:
            o.update(bid=o["last"] * 0.97, ask=o["last"] * 1.03, quote_est=True)

    plan = weekly_sell.build_plan(
        spot=spot, bars=bars, calls=calls, puts=puts, expiration=expiry.isoformat(),
        now=at)
    # v5.37: When to sell, from the real decision on the same bars and chain
    # and Jerry's committed regime table (DELL is in it).
    import when_to_sell
    when = when_to_sell.build(symbol, spot=spot, bars=bars, calls=calls, puts=puts,
                              today=at, data_dir=None)

    return {
        "ticker": symbol, "fetchedAt": "2026-09-11 13:31",
        "expiration": expiry.isoformat(), "expirations": [expiry.isoformat()],
        "baselineMode": "friday", "rows": rows, "daily": bars,
        "current": {"current": spot, "baseline": rows[0]["baseline"],
                    "monday_open": spot, "name": symbol, "sector": "Technology",
                    # v5.19: Jerry's PLTR numbers, the ones that wrapped.
                    "dividend_yield": None, "pe": 153.1, "forward_pe": 76.5,
                    "ytd_base": round(spot * 0.8, 2),
                    "earnings": False, "earningsDate": None, "next_earnings": None,
                    "days_to_earnings": None, "week_start": wk.isoformat()},
        "chain": {"calls": calls, "puts": puts, "atm": spot},
        "sellPlan": plan,
        "whenToSell": when,
        "volRank": None, "volPct": None, "volRankN": None,
        "volRankKind": "hv_proxy", "hvCurrent": None,
        # A past earnings week inside the window, so the chart draws its
        # amber shading and the legend carries BOTH colours — which is what
        # makes "this week is not an earnings week" a checkable claim.
        "earningsHistory": {"past": [bars[len(bars) // 2]["date"][:10]], "next": None},
    }


def board_payload():
    """A Worth-selling-today payload built by the REAL setup_board from
    scan rows shaped the way edge_scan writes them: one of each side the
    premium-only scan can pick. GOOGL is Jerry's row from his screenshot —
    305/290 put spread, $1.66 credit, 12.4% on the $13.34 at risk."""
    import setup_board as SB

    def scan(sym, kind, spot, strike, long_strike, credit, max_loss, delta, **legs):
        return {"symbol": sym, "spot": spot, "data_ok": True,
                "vrp_ratio": 1.46, "vrp_points": 6.1, "vrp_percentile": None,
                "hist_n": 3, "iv30": 0.33, "erv30": 0.27,
                "best_expiry": "2026-10-30", "best_dte": 36.0,
                "best_strike": strike, "best_long_strike": long_strike,
                "best_credit": credit, "best_max_loss": max_loss,
                "best_roc_pct": round(credit / max_loss * 100, 1),
                "best_delta": delta, "best_ev": 0.3, "best_kind": kind,
                "liquidity_ok": True, "earnings_inside": False, "danger": "LOW",
                "earnings_date": None, "premium_class": "rich",
                **{f"best_{k}": v for k, v in legs.items()}}

    rows = [scan("GOOGL", "put_credit_spread", 322.0, 305.0, 290.0, 1.66, 13.34, -0.17),
            scan("MSFT", "call_credit_spread", 500.0, 530.0, 555.0, 2.10, 22.90, 0.18),
            scan("AMD", "iron_condor", 160.0, None, None, 3.05, 4.95, None,
                 short_put=150.0, long_put=142.0, short_call=172.0, long_call=180.0)]
    out = SB.build(rows, limit=12)
    # v5.34: Unusual Whales' second opinion, one of each verdict, run
    # through the real reorder: MSFT (UW rich) leads, AMD (thin) trails.
    out["rows"] = SB.second_opinion(out["rows"], {
        "MSFT": {"state": "rich", "text": "Options price a 33% move; the stock has moved 25%."},
        "GOOGL": {"state": "fair", "text": "fair"},
        "AMD": {"state": "thin", "text": "thin"}})
    # v5.36: MSFT's call spread sits over a heavily shorted stock.
    out["rows"] = SB.attach_risks(out["rows"], {"MSFT": {"fda": [], "squeeze": {
        "level": "elevated", "text": "Squeeze risk elevated: 12.0% of the float is sold short, 4.2 days to cover (FINRA, 2026-09-15). Worth remembering before selling calls."}}})
    out.update({"ok": True, "as_of": datetime.now().astimezone().isoformat(),
                "measured": len(rows), "universe": None, "uw_checked": True})
    return out


def live_payload():
    """The Live Scanner's answers, produced by the REAL engine: live_scan
    walked through a morning of fake quotes — a gap up that holds, a new
    high of day, a name breaking down — with the grading and the rankings
    it computes on the way. The screen is drawn from what the engine says,
    not from a hand-written snapshot."""
    import tempfile as _tf
    from zoneinfo import ZoneInfo as _Z
    import live_scan as LS
    et = _Z("America/New_York")
    day = datetime(2026, 9, 24, tzinfo=et)
    clock = {"t": day.replace(hour=9, minute=50)}
    quotes = {}
    # Two names share Jerry's own tag, one has only a sector, one has
    # neither: the lists' Group column has all three cases to draw (v5.32).
    groups = {"NVDA": ("AI", "Technology"), "META": ("AI", "Communication Services"),
              "MOS": ("", "Basic Materials"), "BBWI": ("", "Consumer Cyclical"), "XE": ("", None)}
    rows = [{"symbol": s, "avg_volume": 8_000_000, "market_cap": 9e10,
             "high_52w": 400.0, "low_52w": 20.0, "tag": groups[s][0], "sector": groups[s][1]}
            for s in ("NVDA", "MOS", "BBWI", "XE", "META")]
    tmp = _tf.mkdtemp()
    # v5.38: When to sell triggers for four of them, one (SNDK) not on the
    # board and not quoted: NVDA taps its trigger, META comes within 2%.
    trig = {"NVDA": (200.0, 0.0525, 1), "META": (570.0, 0.045, 5), "MOS": (24.27, 0.12, 3),
            "SNDK": (300.0, 0.2633, None)}

    def sell_fn(sym, d):
        anchor, pct, q5 = trig[sym]
        return {"ok": True, "symbol": sym, "week": "2026-09-21", "anchor": anchor,
                "trigger_pct": round(pct, 4), "trigger_price": round(anchor * (1 + pct), 2),
                "regime": {"on": q5 is not None, "quintile": q5, "prior_week_pct": 6.5 if q5 else None,
                           "why": "regime" if q5 else "no_last_week", "unconditional": 0.1}}
    LS.configure(quotes_fn=lambda syms: {x: quotes[x] for x in syms if x in quotes},
                 universe_fn=lambda: rows, now_fn=lambda: clock["t"], data_dir=tmp,
                 sell_fn=sell_fn, sell_symbols_fn=lambda: sorted(trig))
    LS.refresh_sell(clock["t"])

    def q(last, prev, opn, high, low, vol):
        return {"regular_last": last, "last": last, "close_prev": prev, "open": opn,
                "high": high, "low": low, "volume": vol, "name": "x"}

    def step(minute, second=0, **kw):
        clock["t"] = day.replace(hour=10 if minute < 60 else 11, minute=minute % 60, second=second) \
            if minute >= 0 else day.replace(hour=9, minute=50)
        quotes.update(kw)
        LS.sweep(clock["t"])

    step(-1, NVDA=q(210.0, 213.05, 212.0, 212.5, 209.8, 9e6), MOS=q(24.9, 24.27, 24.9, 25.1, 24.6, 4e6),
         BBWI=q(18.3, 17.6, 18.2, 18.4, 18.0, 6e6), XE=q(19.2, 19.1, 19.2, 19.4, 19.0, 3e6),
         META=q(590.0, 570.0, 588.0, 591.0, 585.0, 5e6))
    step(0, NVDA=q(209.5, 213.05, 212.0, 212.5, 209.5, 9.5e6), MOS=q(25.2, 24.27, 24.9, 25.2, 24.6, 4.4e6),
         BBWI=q(18.5, 17.6, 18.2, 18.5, 18.0, 6.6e6), XE=q(19.0, 19.1, 19.2, 19.4, 19.0, 3.2e6),
         META=q(592.0, 570.0, 588.0, 592.0, 585.0, 5.4e6))
    step(40, NVDA=q(210.8, 213.05, 212.0, 212.5, 209.5, 1.2e7), MOS=q(25.5, 24.27, 24.9, 25.5, 24.6, 5e6),
         BBWI=q(18.4, 17.6, 18.2, 18.5, 18.0, 7e6), XE=q(18.8, 19.1, 19.2, 19.4, 18.8, 3.6e6),
         META=q(593.0, 570.0, 588.0, 593.0, 585.0, 5.8e6))
    snap = LS.snapshot()
    snap["last_sweep"] = datetime.now().astimezone().isoformat()
    # v5.41: the shorted high-debt list, from the REAL short_trend on six
    # FINRA-shaped reports: XE's shorts jump 14% (an alert), META is 12%
    # short, NVDA carries no debt worth rating.
    import short_trend as ST
    setts = ["2026-07-15", "2026-07-31", "2026-08-14", "2026-08-31", "2026-09-15", "2026-09-30"]
    shorts = {"XE": [20e6] * 5 + [22.8e6], "META": [30e6] * 6, "MOS": [18e6] * 6, "NVDA": [9e6] * 6}
    store = {"settlements": {st: ST.compact({k: {"short": v[i], "days_to_cover": 2.4} for k, v in shorts.items()})
                             for i, st in enumerate(setts)}, "alerts": [], "notified": []}
    debt = {"XE": ("High", 150e6), "META": ("Elevated", 250e6), "MOS": ("High", 300e6), "NVDA": ("Low", 2e9)}
    board = [dict(r, debt_risk=debt[r["symbol"]][0], float_shares=debt[r["symbol"]][1],
                  debt_reasons=["Net debt is 5.1x a year of operating profit (EBITDA)."])
             for r in rows if r["symbol"] in debt]
    store["alerts"] = ST.alerts_for(board, store)
    snap["short_debt"] = ST.shorted_debt(board, LS.prices(), store=store)
    return {"snapshot": snap, "setups": {"setups": LS.setups(), "meta": LS.meta()},
            "check": LS.check("NVDA", clock["t"])}


def money_map_payload(spot=100.0):
    """The Big Money Map's answer, built by the REAL money_map module
    from payloads shaped like UW's published examples (test_money_map's
    FakeUW), scaled around the default $100 spot the page shows."""
    from datetime import date as _d
    import money_map as MM
    from test_money_map import FakeUW
    k = 100.0 / 568.0
    uw = FakeUW()
    g = dict(uw.data["gex_levels"])
    for f in ("call_wall", "put_wall", "gamma_flip", "gamma_magnet"):
        g[f] = str(round(float(g[f]) * k, 2))
    uw.data["gex_levels"] = g
    uw.data["max_pain"] = [dict(r, max_pain=str(round(float(r["max_pain"]) * k, 2))) for r in uw.data["max_pain"]]
    uw.data["darkpool_levels"] = [dict(r, price=str(round(float(r["price"]) * k, 2))) for r in uw.data["darkpool_levels"]]
    # v5.36 sections, from the same UW-shaped rows the unit tests use.
    from test_money_map import FDA, SI, EARN, OIPS, SEAS
    uw.data.update({"fda_calendar": [dict(r, ticker="AAPL") for r in FDA], "short_interest": SI,
                    "earnings_history": EARN, "oi_per_strike": OIPS, "seasonality_monthly": SEAS,
                    # This Friday's contracts, for the Friday walls (v5.36).
                    "option_contracts": [{"option_symbol": "AAPL261002C00104000", "open_interest": 90000},
                                         {"option_symbol": "AAPL261002P00097000", "open_interest": 70000}]})
    out = MM.build(uw, "AAPL", spot=spot, today=_d(2026, 9, 25))
    # The Friday after, 2 October, with its own max pain.
    uw.data["max_pain"] = uw.data["max_pain"] + [{"expiry": "2026-10-02", "max_pain": "100.5"}]
    out["_friday"] = MM.friday_walls(uw, "AAPL", spot=spot, today=_d(2026, 9, 28))
    return out


def report_card_payload():
    """The report card, graded by the REAL report_card module from picks
    and contract histories shaped like UW's (test_report_card)."""
    import tempfile as _tf
    from datetime import date as _d
    import report_card as RC
    from test_report_card import put_spread, day
    tmp = _tf.mkdtemp()
    RC.record(tmp, [put_spread(), put_spread(sym="MSFT", short=480.0, long_=470.0, credit=2.0)], _d(2026, 9, 1))
    hist = {"GOOGL260918P00305000": [day("2026-09-18", 0.0, 0.02)], "GOOGL260918P00290000": [day("2026-09-18", 0.0, 0.01)],
            "MSFT260918P00480000": [day("2026-09-18", 9.0, 9.2)], "MSFT260918P00470000": [day("2026-09-18", 0.5, 0.6)]}
    return RC.report(tmp, hist.get, _d(2026, 9, 25))


def hotlist_payload():
    """The Options Hotlist, built by the REAL hotlist module (test_hotlist)."""
    import hotlist as HLM
    from test_hotlist import FakeUW as _F
    return HLM.build(_F(), watchlist=["AAPL"])


def buyers_payload():
    """Insider & Congress buying, built by the REAL smart_buyers module
    from rows shaped like UW's spec examples (test_smart_buyers)."""
    from datetime import date as _d
    import smart_buyers as SBY
    from test_smart_buyers import FakeUW as _F, INSIDERS, CONGRESS
    return SBY.build(_F(INSIDERS, CONGRESS), watchlist=["BIGCO"], today=_d(2026, 9, 25))


_DEFAULT_PAYLOADS: dict[str, str] = {}
DEFAULT_SPOT = 100.0   # the spot sell_payload() builds its chain around


def daily_history_answer(years: int) -> dict:
    """/api/daily_history: weekday bars for the last `years` years, the row
    shape load_daily gives, a gentle zigzag so candles have bodies."""
    end = date.today()
    d = end - timedelta(days=int(years * 365.25))
    rows, px, i = [], 50.0, 0
    while d <= end:
        if d.weekday() < 5:
            i += 1
            o = px
            px = max(5.0, px * (1.0 + (0.012 if (i // 7) % 2 == 0 else -0.009)))
            rows.append({"date": f"{d.isoformat()}T12:00:00-04:00", "open": round(o, 2),
                         "high": round(max(o, px) * 1.01, 2), "low": round(min(o, px) * 0.99, 2),
                         "close": round(px, 2), "volume": 1_000_000 + 1000 * (i % 50)})
        d += timedelta(days=1)
    return {"ok": True, "symbol": "AAPL", "years": years, "daily": rows, "first": rows[0]["date"][:10]}


# A 1x1 PNG: the Earnings Whispers card's picture, served by the dashboard.
EW_PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                       "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


def ew_answer(kind):
    """/api/ewhispers/weekly as the server answers it (v5.50): this week's
    calendar from StockTwits, or a six-week-old one in place of this week's."""
    if kind == "stocktwits":
        post = {"post_id": "668405930", "post_url": "https://x.com/eWhispers",
                "stocktwits_url": "https://stocktwits.com/eWhispers/message/668405930",
                "text": "#earnings for the week of November 9, 2026 $NU $NBIS $RKLB $CRWV $TTWO",
                "published_at": "2026-11-06T14:09:55", "week_start": "2026-11-09", "week_end": "2026-11-13",
                "image_url": "https://media.stocktwits-cdn.com/api/3/media/15478213/large.webp",
                "image_url_full": "https://media.stocktwits-cdn.com/api/3/media/15478213/original.png",
                "image_width": 3840, "image_height": 2160, "images": [],
                "tickers": ["NU", "NBIS", "RKLB", "CRWV", "TTWO"], "source": "stocktwits",
                "image_proxy": "/api/ewhispers/image?id=668405930&size=large",
                "image_proxy_full": "/api/ewhispers/image?id=668405930&size=full"}
        return {"available": True, "post": post, "week_start": "2026-11-09", "week_end": "2026-11-13",
                "week_label": "Week of November 9, 2026", "current_week": "2026-11-09",
                "requested_week": "2026-11-09", "is_current_week": True, "showing": "current",
                "weeks_old": 0, "post_source": "stocktwits", "week_assumed": False,
                "weeks": ["2026-11-02", "2026-11-09"], "prev_week": "2026-11-02", "next_week": None,
                "last_checked": None, "last_status": "ok", "checking": False, "credentials": False,
                "manual_url": None, "attribution": "Calendar and post © Earnings Whispers (@eWhispers) on X",
                "note": None}
    post = {"post_id": "2081000000000000001", "post_url": "https://x.com/eWhispers/status/2081000000000000001",
            "text": "#earnings for the week of September 28, 2026 $NKE $MU", "published_at": "2026-09-25T12:00:00",
            "week_start": "2026-09-28", "week_end": "2026-10-02",
            "image_url": "https://pbs.twimg.com/media/old?format=jpg&name=large", "images": [],
            "tickers": ["NKE", "MU"], "source": "manual",
            "image_proxy": "/api/ewhispers/image?id=2081000000000000001&size=large",
            "image_proxy_full": "/api/ewhispers/image?id=2081000000000000001&size=full"}
    return {"available": True, "post": post, "week_start": "2026-09-28", "week_end": "2026-10-02",
            "week_label": "Week of September 28, 2026", "current_week": "2026-11-09",
            "requested_week": "2026-11-09", "is_current_week": False, "showing": "previous",
            "weeks_old": 6, "post_source": "manual", "week_assumed": False,
            "weeks": ["2026-09-28"], "prev_week": None, "next_week": None,
            "last_checked": None, "last_status": "no_credentials (X http_429; stocktwits http_403)",
            "checking": False, "credentials": False, "manual_url": None,
            "attribution": "Calendar and post © Earnings Whispers (@eWhispers) on X",
            "note": "This week's calendar hasn't been detected yet — showing Week of September 28, 2026, 6 weeks old."}


def share_history_answer(first_after_days: int = 200, bars=None) -> dict:
    """/api/share_history for AAPL, against daily_history_answer(10) (or
    `bars`): a 10-Q count each quarter from about seven months in (a
    buyback: 20.0B down to about 15B), and the first close of each month of
    those same bars, the way the server sends them for the price check."""
    bars = bars or daily_history_answer(10)["daily"]
    first, end = date.fromisoformat(bars[0]["date"][:10]), date.today()
    pts, d, n = [], first + timedelta(days=first_after_days), 0
    while d < end - timedelta(days=20):
        pts.append({"as_of": d.isoformat(), "shares": round(20e9 - n * 0.13e9), "form": "10-Q",
                    "filed": (d + timedelta(days=14)).isoformat()})
        d += timedelta(days=91)
        n += 1
    months: dict = {}
    for b in bars:
        months.setdefault(b["date"][:7], [b["date"][:10], b["close"]])
    last = pts[-1]
    return {"ok": True, "status": "ok", "symbol": "AAPL", "schema": 2, "max_age_days": 200,
            "points": pts, "coverage": {"from": pts[0]["as_of"], "to": last["as_of"]},
            "latest": {"as_of": last["as_of"], "shares": last["shares"], "form": "10-Q"},
            "warnings": ["Yahoo's market cap today implies 15.10B shares, 0.4% more than the filing."],
            "price_check": {"closes": [months[k] for k in sorted(months)],
                            "source": "Yahoo daily closes, one a month: split-adjusted, not dividend-adjusted"},
            "source": "SEC filings: the shares-outstanding count on each 10-Q and 10-K cover page"}


def swing_rows(years: int = 10) -> list:
    """Daily bars that swing: about 25% up and down every four months on a
    slow climb, the row shape load_daily gives."""
    import math
    end = date.today()
    d = end - timedelta(days=int(years * 365.25))
    rows, i = [], 0
    while d <= end:
        if d.weekday() < 5:
            px = 60.0 * (1.0 + i / 2600.0) * (1.0 + 0.14 * math.sin(2 * math.pi * i / 84))
            o = px * (1.0 - 0.004 * math.cos(i))
            rows.append({"date": f"{d.isoformat()}T12:00:00-04:00", "open": round(o, 2),
                         "high": round(max(o, px) * 1.008, 2), "low": round(min(o, px) * 0.992, 2),
                         "close": round(px, 2), "volume": 2_000_000 + 1000 * (i % 37)})
            i += 1
        d += timedelta(days=1)
    return rows


def swings_answer(rows=None) -> dict:
    """/api/swings, built by the real swings engine from `rows`."""
    import swings as _sw
    return _sw.analyze("AAPL", period="10y", bars=rows or swing_rows())


def intraday_answer(day=None) -> dict:
    """/api/intraday: a session of 1-minute bars on `day` (today), VWAP with
    its bands, and the level map, in the shape the Trade chart draws."""
    from zoneinfo import ZoneInfo
    day = day or date.today()
    start = datetime(day.year, day.month, day.day, 9, 30, tzinfo=ZoneInfo("America/New_York"))
    bars, ts, vw, px = [], [], [], 220.0
    for m in range(120):
        t = int((start + timedelta(minutes=m)).timestamp() * 1000)
        o = px
        px = round(px + (0.05 if (m // 10) % 2 == 0 else -0.04), 2)
        bars.append({"ts": t, "open": o, "high": max(o, px) + 0.03, "low": min(o, px) - 0.03, "close": px,
                     "volume": 50_000, "pm": False})
        ts.append(t)
        vw.append(round(220.0 + m * 0.004, 4))
    return {"symbol": "AAPL", "bars": bars,
            "vwap": {"ts": ts, "vwap": vw, "upper1": [v + 0.5 for v in vw], "lower1": [v - 0.5 for v in vw],
                     "upper2": [v + 1.0 for v in vw], "lower2": [v - 1.0 for v in vw], "last": vw[-1], "stretch": 0.4},
            "levels": [{"price": 218.5, "label": "PDL", "kind": "pdl"}, {"price": 223.25, "label": "PDH", "kind": "pdh"}],
            "signals": []}


def _default_payload(symbol: str) -> str:
    """sell_payload() for `symbol`, serialized once per symbol per run —
    the plan is built by the real engine, which is not free."""
    if symbol not in _DEFAULT_PAYLOADS:
        _DEFAULT_PAYLOADS[symbol] = json.dumps(sell_payload(symbol))
    return _DEFAULT_PAYLOADS[symbol]


def _dt_key(label: str):
    """'Jul 6' -> a sortable date. The strip labels its bars this way."""
    return datetime.strptime(label + " 2026", "%b %d %Y")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipIf(_why_skip(), _why_skip() or "")
class TheFrameStaysOnScreen(unittest.TestCase):
    server = None
    tmp = None
    base = ""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        port = _free_port()
        cls.base = f"http://127.0.0.1:{port}"
        env = dict(os.environ, JERRY_NO_NET="1", JERRY_DATA_DIR=cls.tmp.name,
                   PORT=str(port))
        env.pop("API_KEY", None)
        env.pop("ORIGIN_SECRET", None)     # v5.49: the harness talks to it directly
        cls.log = tempfile.NamedTemporaryFile(suffix=".log", delete=False)
        cls.server = subprocess.Popen(
            [sys.executable, "options_dashboard.py", "--serve", "--port", str(port)],
            cwd=str(HERE), env=env, stdout=cls.log, stderr=subprocess.STDOUT)
        up = False
        for _ in range(90):
            try:
                urllib.request.urlopen(f"{cls.base}/api/prefs", timeout=2)
                up = True
                break
            except Exception:  # noqa: BLE001
                if cls.server.poll() is not None:
                    break
                time.sleep(1)
        log = Path(cls.log.name).read_text(errors="replace")
        if not up:
            cls.tearDownClass()
            raise AssertionError("the server never came up:\n" + log[-2000:])
        # The server under test must have sealed itself. Before it did,
        # /api/ticker fetched from Yahoo, and when Yahoo rate-limited the
        # machine a "slow down" banner moved every card 100px down and
        # layout tests failed on untouched code.
        if "outbound network refused" not in log:
            cls.tearDownClass()
            raise AssertionError("the server started without its JERRY_NO_NET guard; "
                                 "the suite would depend on the network:\n" + log[-1500:])

    @classmethod
    def tearDownClass(cls):
        if cls.server and cls.server.poll() is None:
            cls.server.terminate()
            try:
                cls.server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                cls.server.kill()
        if getattr(cls, "log", None):
            try:
                cls.log.close()
                os.unlink(cls.log.name)
            except Exception:  # noqa: BLE001
                pass
        if cls.tmp:
            cls.tmp.cleanup()

    def _measure(self, width, height, tab="trade", init="", ticker_payload=None,
                 timezone=None, safe_area=None, starred=None, ytd_bases=None,
                 quotes=None, tab_order=None, setup_board=None, live=None, uw=None,
                 buyers=None, report_card=None, hotlist=None, debt=None, daily_history=None,
                 share_history=None, swings=None, intraday=None, credit_risk=None,
                 ewhispers=None, push=None, crush=None, week_x=None):
        """Open the app with a production-sized news feed and measure the
        frame. Returns (geometry, page errors)."""
        from playwright.sync_api import sync_playwright
        self._tab = tab
        self._ticker_payload = ticker_payload
        # v5.20: the sidebar's watchlist chips and what they read. Both are
        # off unless a test asks, so no other test's geometry moves.
        self._starred = starred
        self._ytd_bases = ytd_bases
        # v5.24: per-symbol stub prices. A flat price for every symbol made
        # the chips test depend on whether the market happened to be open
        # while it ran — see the note on that test.
        self._quotes = quotes
        # v5.24: a saved tab order, to stand in for a user who has dragged
        # their tabs at some point — which is when the order comes from
        # /api/prefs rather than from TABS.
        self._tab_order = tab_order
        # v5.27: a Worth-selling-today board. Off unless a test asks.
        self._setup_board = setup_board
        # v5.29: the Live Scanner's three answers. Off unless a test asks.
        self._live = live
        # v5.33: Unusual Whales connected, and the Big Money Map's answer.
        self._uw = uw
        # v5.34: the Insider & Congress page's answer (implies UW connected).
        self._buyers = buyers
        # v5.36: the board's report card.
        self._report_card = report_card
        self._hotlist = hotlist
        # v5.39: the Debt & rates card's answer.
        self._debt = debt
        # v5.44: the Trade chart's 2Y/5Y/10Y history ("error" for a failed load).
        self._daily_history = daily_history
        self.daily_history_calls = []
        # v5.46: the market-cap chart's share counts. A list is answered in
        # order, the last one from then on ("building", then the history).
        self._share_history = list(share_history) if isinstance(share_history, list) else share_history
        self.share_history_calls = []
        # v5.47: the Patterns swing chart's and the 1-minute chart's data.
        self._swings = swings
        self._intraday = intraday
        # v5.48: the Credit Risk card's answers, in order (the last repeats).
        self._credit_risk = list(credit_risk) if credit_risk is not None else None
        self.credit_risk_calls = 0
        # v5.50: the Earnings Whispers card's weekly answer, and the URLs it
        # asked for (the calendar picture comes through the dashboard).
        self._ewhispers = ewhispers
        self._push = push
        self._crush = crush
        self._week_x = week_x           # v5.52: this week's high and low
        self.ewhispers_urls = []
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)        # left open by a failure, it fails every test after it (v5.51)
        kw = {"executable_path": CHROMIUM} if Path(CHROMIUM).exists() else {}
        browser = pw.chromium.launch(**kw)
        ctx = browser.new_context(viewport={"width": width, "height": height},
                                  is_mobile=width <= 900, has_touch=width <= 900,
                                  **({"timezone_id": timezone} if timezone else {}))
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))

        def route(r):
            url = r.request.url
            for frag, local in CDN.items():
                if frag in url:
                    r.fulfill(path=str(VENDOR / local))
                    return
            host = urllib.parse.urlsplit(url).hostname or ""
            if host == "fonts.googleapis.com":
                r.fulfill(path=str(FONTS / "fonts.css"), content_type="text/css")
                return
            if host == "fonts.gstatic.com":
                f = FONTS / urllib.parse.urlsplit(url).path.lstrip("/").replace("/", "_")
                if f.exists():
                    r.fulfill(path=str(f), content_type="font/woff2")
                else:
                    r.abort()
                return
            # Nothing else leaves the machine. Company logos, the TradingView
            # widget and the like fail here exactly as they do on a phone
            # with no signal, and the page's own fallbacks draw instead. What
            # was refused is kept, so a test can see it.
            if host not in ("127.0.0.1", "localhost", "::1", "[::1]"):
                self.offsite.append(host)
                r.abort()
                return
            if self._crush is not None and "/api/earnings_iv_crush" in url:
                r.fulfill(status=200, content_type="application/json", body=json.dumps(self._crush))
                return
            if self._week_x is not None and "/api/week_extremes" in url:
                r.fulfill(status=200, content_type="application/json", body=json.dumps(self._week_x))
                return
            if self._push is not None and "/api/push/status" in url:
                r.fulfill(status=200, content_type="application/json", body=json.dumps(self._push))
                return
            # THE POINT OF THIS FILE: a tape with real headlines in it.
            if "/api/finviz_news" in url:
                r.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"items": HEADLINES}))
                return
            # A POPULATED rotation ribbon. Without this the sandbox draws
            # "rotation pending scan…" — one short line that can never wrap,
            # so a check on the frame's height would pass with the bug in it.
            if "/api/market_context" in url:
                r.fulfill(status=200, content_type="application/json",
                          body=json.dumps(MARKET_CONTEXT))
                return
            if "/api/watchlist_table" in url:
                rows = WATCHLIST_ROWS if self._tab == "watchlist" else ROTATION_ROWS
                # `status` matters as much as `rows`. Without a `last_scan`
                # the board draws "No scan yet …" and never draws the scan
                # line or the "N unscanned" hint — and the hint is what made
                # the live status block 55px tall, because the Scan button
                # inside it is a 38px tap target sitting in an 11.5px
                # sentence. A stub with no status is a stub that cannot see
                # the tallest thing on the real screen.
                r.fulfill(status=200, content_type="application/json",
                          body=json.dumps({
                              "rows": rows,
                              "status": {"last_scan": "2026-09-11T13:31:00Z",
                                         "universe_size": len(rows),
                                         "scanning": False}}))
                return
            # The analyst board sits above the stocks, and it had TWO ways to
            # be tall. Whether it was SCANNING decided whether it collapsed,
            # so which load you got was a coin flip: 329px on one run, 668px
            # on the next with identical code. And an empty stub hid the case
            # that actually matters — the live board usually HAS rows, and
            # measured on the deployment it was 629px of thirteen-column
            # table with the first stock 957px down a 415px workspace. A stub
            # gentler than production is a stub that passes a broken page, so
            # this one is a populated board mid-scan: both at once.
            if "/api/watchlist_analyst" in url:
                r.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"actions": ANALYST_ACTIONS,
                                           "scanning": True,
                                           "fast_lane": FAST_LANE,
                                           "detected_at": "2026-09-11T09:31:00Z"}))
                return
            # The symbol payload, when a test needs the panels that live on
            # real bars and a real chain rather than the empty-state copy.
            if "/api/ticker" in url and self._ticker_payload is not None:
                r.fulfill(status=200, content_type="application/json",
                          body=json.dumps(self._ticker_payload))
                return
            # Every other symbol load gets the same synthetic payload, keyed
            # to the symbol asked for. The server is sealed (JERRY_NO_NET),
            # so unanswered it would say "No data for AAPL" and draw a banner
            # over the page — and before it was sealed, the answer was
            # whatever Yahoo said that minute: live bars on a good run, a
            # 100px rate-limit banner on a bad one. The layout tests were
            # written against a populated page; this is one, every time.
            if urllib.parse.urlsplit(url).path == "/api/ticker":
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
                sym = (q.get("symbol") or ["AAPL"])[0].upper()
                r.fulfill(status=200, content_type="application/json",
                          body=_default_payload(sym))
                return
            if self._starred is not None and url.rstrip("/").endswith("/api/watchlist"):
                r.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"version": 1, "tag_order": [],
                                           "symbols": [{"symbol": sym, "starred": True, "tags": []}
                                                       for sym in self._starred]}))
                return
            if self._tab_order is not None and url.rstrip("/").endswith("/api/prefs"):
                r.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"tab_order": self._tab_order, "presets": []}))
                return
            if self._live is not None and "/api/live" in url:
                path = urllib.parse.urlsplit(url).path
                key = {"/api/live": "snapshot", "/api/live/setups": "setups",
                       "/api/live/check": "check"}.get(path)
                if key:
                    r.fulfill(status=200, content_type="application/json",
                              body=json.dumps(self._live[key]))
                    return
            if urllib.parse.urlsplit(url).path == "/api/short_trend":
                sym = (urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("symbol") or [None])[0]
                r.fulfill(status=200, content_type="application/json",
                          body=json.dumps(short_trend_answer("ORCL" if sym else None)))
                return
            if self._daily_history is not None and urllib.parse.urlsplit(url).path == "/api/daily_history":
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
                yrs = int((q.get("years") or ["0"])[0])
                self.daily_history_calls.append(yrs)
                body = ({"ok": False, "error": "No daily history for AAPL.", "daily": []}
                        if self._daily_history == "error" else daily_history_answer(yrs))
                r.fulfill(status=200, content_type="application/json", body=json.dumps(body))
                return
            if self._ewhispers is not None and urllib.parse.urlsplit(url).path.startswith("/api/ewhispers/"):
                self.ewhispers_urls.append(url)
                path = urllib.parse.urlsplit(url).path
                if path == "/api/ewhispers/image":
                    r.fulfill(status=200, content_type="image/png", body=EW_PNG)
                else:
                    r.fulfill(status=200, content_type="application/json", body=json.dumps(self._ewhispers))
                return
            if self._credit_risk is not None and urllib.parse.urlsplit(url).path == "/api/credit_risk":
                self.credit_risk_calls += 1
                a = self._credit_risk.pop(0) if len(self._credit_risk) > 1 else self._credit_risk[0]
                r.fulfill(status=200, content_type="application/json", body=json.dumps(a))
                return
            if self._swings is not None and urllib.parse.urlsplit(url).path == "/api/swings":
                r.fulfill(status=200, content_type="application/json", body=json.dumps(self._swings))
                return
            if self._intraday is not None and urllib.parse.urlsplit(url).path == "/api/intraday":
                r.fulfill(status=200, content_type="application/json", body=json.dumps(self._intraday))
                return
            if self._share_history is not None and urllib.parse.urlsplit(url).path == "/api/share_history":
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
                self.share_history_calls.append((q.get("symbol") or [""])[0])
                a = self._share_history
                if isinstance(a, list):
                    a = a.pop(0) if len(a) > 1 else a[0]
                r.fulfill(status=200, content_type="application/json", body=json.dumps(a))
                return
            if self._debt is not None and urllib.parse.urlsplit(url).path == "/api/debt":
                r.fulfill(status=200, content_type="application/json", body=json.dumps(self._debt))
                return
            if self._hotlist is not None and urllib.parse.urlsplit(url).path == "/api/uw/hotlist":
                r.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"data": self._hotlist, "configured": True}))
                return
            if self._report_card is not None and urllib.parse.urlsplit(url).path == "/api/uw/report_card":
                r.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"data": self._report_card, "configured": True}))
                return
            if self._buyers is not None and urllib.parse.urlsplit(url).path == "/api/uw/buyers":
                r.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"data": self._buyers, "configured": True}))
                return
            if self._uw is not None and "/api/uw/" in url:
                path = urllib.parse.urlsplit(url).path
                if path == "/api/uw/friday_walls":
                    r.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"data": self._uw.get("_friday"), "configured": True}))
                    return
                if path == "/api/uw/health":
                    body = {"configured": True, "connected": True, "rate": {}}
                elif path == "/api/uw/money_map":
                    body = {"symbol": self._uw["symbol"], "data": self._uw, "configured": True}
                else:
                    body = {"configured": True, "data": None}
                r.fulfill(status=200, content_type="application/json", body=json.dumps(body))
                return
            if self._setup_board is not None and "/api/setup_board" in url:
                r.fulfill(status=200, content_type="application/json",
                          body=json.dumps(self._setup_board))
                return
            if "/api/ytd_base" in url:
                r.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"results": self._ytd_bases or {}}))
                return
            if "/api/quote" in url:
                syms = []
                if "tickers=" in url:
                    syms = url.split("tickers=")[-1].split("&")[0].replace("%2C", ",").split(",")
                px = self._quotes or {}
                # With the default payload on screen, a quote has to agree
                # with it: that payload's chain is built around a $100 spot,
                # and a live 123.45 against it put the skew chart's "spot"
                # label off the end of its own strike axis. A test that
                # passes its own payload keeps 123.45 — the YTD test is
                # built on that number.
                dflt = 123.45 if self._ticker_payload is not None else DEFAULT_SPOT
                r.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"results": {
                              s: {"last": px.get(s, dflt), "change_pct": 1.23}
                              for s in syms if s}}))
                return
            r.continue_()

        self.offsite = []
        page.route("**/*", route)
        page.add_init_script(
            "try{localStorage.setItem('jerry_active_tab_v1','" + tab + "');"
            "localStorage.setItem('weeklyOptionsTimer.tweaks.v1',"
            "JSON.stringify({theme:'dark'}))}catch(e){}")
        # A payload is keyed by ITS symbol. Without opening the app on that
        # symbol the live cache never matches, every panel silently falls
        # back to mock data, and a test meant to measure the real thing
        # measures a fixture of the app's own invention instead.
        if self._ticker_payload is not None:
            page.add_init_script(
                "try{localStorage.setItem('weeklyOptionsTimer.settings.v1',"
                + json.dumps(json.dumps({
                    "ticker": self._ticker_payload.get("ticker", "DELL"),
                    "weeks": 32, "baseline": "friday"}))
                + ")}catch(e){}")
        if init:
            page.add_init_script(init)
        # v5.18: an iPhone in home-screen mode reports its notch and home
        # indicator as safe-area insets, and the stylesheet lays the page out
        # around them with env(). Chromium can emulate exactly those numbers,
        # so a phone test can measure the geometry Jerry's screenshots show
        # instead of guessing at it.
        if safe_area:
            if len(safe_area) == 2:       # upright: (top, bottom)
                top, bottom = safe_area
                left = right = 0
            else:                          # on its side: (top, right, bottom, left)
                top, right, bottom, left = safe_area
            cdp = ctx.new_cdp_session(page)
            cdp.send("Emulation.setSafeAreaInsetsOverride",
                     {"insets": {"top": top, "left": left, "bottom": bottom, "right": right}})
        page.goto(f"{self.base}/", wait_until="domcontentloaded")
        page.wait_for_selector(".shell", timeout=30000)
        page.wait_for_timeout(6000)
        geo = page.evaluate(
            """() => {
              const box = s => { const e = document.querySelector(s); if (!e) return null;
                const r = e.getBoundingClientRect();
                return {l: Math.round(r.left), t: Math.round(r.top),
                        w: Math.round(r.width), h: Math.round(r.height)}; };
              return {
                vw: window.innerWidth, vh: window.innerHeight,
                shell: box('.shell'), top: box('.frame-top'),
                body: box('.frame-body'), bottom: box('.frame-bottom'),
                charts: box('.mko-grid'), main: box('.main'),
                appbar: box('.appbar'), secnav: box('.secnav'),
                drawer: box('.sidebar'), statusline: box('.statusline'),
                // The INNER rail on each side — Daily Low on the left, Daily
                // High on the right. The gap between these and the first card
                // is the band that has to stay small.
                railL: box('.lrail.lrail--daily:not(.rrail)'),
                railR: box('.rrail.rrail--daily'),
                tiles: document.querySelectorAll('.mko-tile').length,
                mctx: box('.mctx'), ribbon: box('.mctx-ribbon'),
                sidebar: box('.sidebar'), sidebarPos: (() => {
                  const e = document.querySelector('.sidebar');
                  return e ? getComputedStyle(e).position : null; })(),
                secnavOpen: box('.secnav-open'), secnavRow: box('.secnav-row'),
                tabbar: box('.tab-bar'), frameCol: box('.frame-col'),
                posture: box('.posture-card'),
                focus: document.body.classList.contains('focus-frame'),
                tabGroups: document.querySelectorAll('.tab-bar .tab-grp').length,
                tabBtns: document.querySelectorAll('.tab-bar .tab-btn').length,
                tabOpen: (() => { const e = document.querySelector('.tab-grp.open'); return e ? e.innerText.trim() : null; })(),
                // v5.14: the divider between the group names and the open
                // group's tools, and the size of the four words above it.
                nav: (() => {
                  const g = document.querySelector('.tab-groups');
                  const grp = document.querySelector('.tab-grp');
                  const last = [...document.querySelectorAll('.tab-grp')].pop();
                  const btn = document.querySelector('.tab-row-btns .tab-btn');
                  if (!g || !grp) return null;
                  const cs = getComputedStyle(g);
                  return {
                    dividerPx: parseFloat(cs.borderRightWidth),
                    dividerColor: cs.borderRightColor,
                    dividerH: Math.round(g.getBoundingClientRect().height),
                    grpFont: parseFloat(getComputedStyle(grp).fontSize),
                    grpH: Math.round(grp.getBoundingClientRect().height),
                    gapToTools: (last && btn)
                      ? Math.round(btn.getBoundingClientRect().left
                                   - last.getBoundingClientRect().right)
                      : null,
                  };
                })(),
                // v5.10: the strike engine's panel, and the chain-order
                // chart. `clipped` is the guard that matters — a sentence
                // that does not fit its column must wrap, never overflow.
                sell: (() => {
                  const c = document.querySelector('.wos-card');
                  if (!c) return {found: false, text: '', plain: '', clipped: []};
                  const clipped = [];
                  for (const e of c.querySelectorAll('*')) {
                    const cs = getComputedStyle(e);
                    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
                    if (cs.overflowX === 'auto' || cs.overflowX === 'scroll') continue;
                    if (e.scrollWidth > e.clientWidth + 1 && e.clientWidth > 0) {
                      // Name the child that sticks out, not just the box it
                      // sticks out of — the parent is never the culprit.
                      const pr = e.getBoundingClientRect();
                      let worst = null;
                      for (const k of e.children) {
                        const r = k.getBoundingClientRect();
                        const over = Math.round(r.right - pr.right);
                        if (over > 0 && (!worst || over > worst.over))
                          worst = {cls: String(k.getAttribute('class') || k.tagName).split(' ')[0],
                                   over: over};
                      }
                      clipped.push(String(e.getAttribute('class') || e.tagName).split(' ')[0]
                                   + ' ' + e.scrollWidth + '>' + e.clientWidth
                                   + (worst ? ' via ' + worst.cls + ' +' + worst.over : ''));
                    }
                  }
                  const pl = c.querySelector('.wos-plain');
                  return {found: true, text: (c.innerText || ''),
                          plain: pl ? pl.innerText.trim() : '',
                          clipped: clipped.slice(0, 8)};
                })(),
                // v5.37: the When to sell card, with the same overflow guard.
                wts: (() => {
                  const c = document.querySelector('.wts-card');
                  if (!c) return {found: false, text: '', clipped: [], width: 0};
                  const clipped = [];
                  for (const e of c.querySelectorAll('*')) {
                    const cs = getComputedStyle(e);
                    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
                    if (e.scrollWidth > e.clientWidth + 1 && e.clientWidth > 0)
                      clipped.push(String(e.getAttribute('class') || e.tagName).split(' ')[0]
                                   + ' ' + e.scrollWidth + '>' + e.clientWidth);
                  }
                  const v = c.querySelector('.wts-verdict b');
                  const opts = [...c.querySelectorAll('.wts-opt')].map(o => o.getBoundingClientRect());
                  return {found: true, text: c.innerText || '', verdict: v ? v.innerText.trim() : '',
                          clipped: clipped.slice(0, 8), width: c.getBoundingClientRect().width,
                          sideBySide: opts.length === 2 && Math.abs(opts[0].top - opts[1].top) < 2};
                })(),
                oi: (() => {
                  const row = document.querySelector('.oi-chart-row');
                  const hot = document.querySelector('.oi-hot');
                  const kind = el => {
                    const k = String(el.getAttribute('class') || '');
                    if (k.indexOf('oi-bar-strike') >= 0) return 'strike';
                    if (k.indexOf('call') >= 0) return 'call';
                    if (k.indexOf('put') >= 0) return 'put';
                    return k;
                  };
                  return {rowOrder: row ? [...row.children].map(kind) : [],
                          hot: hot ? hot.innerText.replace(/\\s+/g, ' ').trim() : ''};
                })(),
                // v5.11: the app bar's clock and its icon row.
                clock: (() => {
                  const c = document.querySelector('.ab-clock');
                  const mkt = c && c.querySelector('.ab-mkt');
                  const dot = c && c.querySelector('.ab-mkt-dot');
                  const when = c && c.querySelector('.ab-when');
                  if (!c) return null;
                  return {
                    order: [...c.children].map(e =>
                      String(e.getAttribute('class') || '').split(' ')[0]),
                    state: mkt ? mkt.innerText.trim() : null,
                    stateCls: mkt ? String(mkt.getAttribute('class') || '') : '',
                    stateColor: mkt ? getComputedStyle(mkt).color : null,
                    dotColor: dot ? getComputedStyle(dot).backgroundColor : null,
                    when: when ? when.innerText.trim() : null,
                    whenColor: when ? getComputedStyle(when).color : null,
                    icons: [...document.querySelectorAll('.ab-right .ab-icon')]
                             .map(b => (b.innerText || '').trim()),
                  };
                })(),
                // v5.12: the returns card, its recap, and the two chart
                // colours that must not be the same one.
                returns: (() => {
                  const cards = [...document.querySelectorAll('.card')].filter(c => {
                    const k = c.querySelector('.kicker');
                    return k && /weekly returns history/i.test(k.innerText);
                  });
                  const c = cards[0];
                  if (!c) return null;
                  const r = c.getBoundingClientRect();
                  const kids = [...c.children];
                  const last = kids.length ? kids[kids.length - 1].getBoundingClientRect() : null;
                  const sw = [...c.querySelectorAll('.legend .item')].map(it => ({
                    label: it.innerText.trim(),
                    color: (() => { const s2 = it.querySelector('.swatch');
                      return s2 ? getComputedStyle(s2).backgroundColor : null; })(),
                  }));
                  const recap = c.querySelector('.wrc');
                  return {
                    h: Math.round(r.height),
                    dead: last ? Math.round(r.bottom - last.bottom) : null,
                    swatches: sw,
                    recapTiles: c.querySelectorAll('.wrc-tile').length,
                    recapBars: c.querySelectorAll('.wrc-svg rect').length,
                    recapText: recap ? recap.innerText.replace(/\\s+/g, ' ').trim() : '',
                    // v5.15: every line drawn across this chart has to be
                    // readable. The dotted extremes were labelled from the
                    // start; the three dashed medians were not. Collect every
                    // axis-gutter label with its y, so a guard can check both
                    // that the medians are named and that no two labels sit
                    // on top of one another.
                    gutter: (() => {
                      const main = c.querySelector('svg');
                      if (!main) return [];
                      const box = main.getBoundingClientRect();
                      return [...main.querySelectorAll('text.axis-text')]
                        .filter(t => {
                          const r2 = t.getBoundingClientRect();
                          // the gutter ends at the plot's left edge (padL); a wider
                          // window here swallows the first x-axis date label
                          return r2.width > 0 && r2.right <= box.left + box.width * 0.075;
                        })
                        .map(t => ({ text: t.textContent.trim(),
                                     y: Math.round(t.getBoundingClientRect().top),
                                     median: t.classList.contains('wk-median'),
                                     weight: getComputedStyle(t).fontWeight }))
                        .sort((a, b) => a.y - b.y);
                    })(),
                    legendRows: (() => {
                      const l = c.querySelector('.legend');
                      if (!l) return null;
                      const tops = new Set([...l.querySelectorAll('.item')]
                        .map(e => Math.round(e.getBoundingClientRect().top)));
                      return {rows: tops.size,
                              h: Math.round(l.getBoundingClientRect().height)};
                    })(),
                    // Each strip bar titles its own week. First and last
                    // are what pin the strip's direction to its label.
                    // The two SVGs read as one picture, so week i must sit
                    // at the same x in both. Close ring vs range bar.
                    grid: (() => {
                      const main = c.querySelector('svg');
                      const strip = c.querySelector('.wrc-svg');
                      if (!main || !strip) return null;
                      const mid = (el) => { const r = el.getBoundingClientRect();
                        return r.left + r.width / 2; };
                      const rings = [...main.querySelectorAll('circle')]
                        .filter(x => x.getAttribute('r') === '3.6').map(mid);
                      const bars = [...strip.querySelectorAll('rect')].map(mid);
                      const n = Math.min(rings.length, bars.length);
                      let worst = 0;
                      for (let i = 0; i < n; i++)
                        worst = Math.max(worst, Math.abs(bars[i] - rings[i]));
                      return {pairs: n, rings: rings.length, bars: bars.length,
                              worst: Math.round(worst * 10) / 10};
                    })(),
                    axisWeeks: [...c.querySelectorAll('.chart-svg text')]
                      .map(t => t.textContent.trim())
                      .filter(x => /^[A-Z][a-z]{2} [0-9]{1,2}$/.test(x)),
                    recapBarWeeks: [...c.querySelectorAll('.wrc-svg rect title')]
                      .map(t => t.textContent.split(' \\u00b7')[0].trim()),
                  };
                })(),
                doc: {scrollW: document.documentElement.scrollWidth},
                // The smallest visible text in the permanent frame, and who
                // it is. A caption is only "small" if a person reads it, so
                // an element counts when it has a text node of its own.
                smallText: (() => {
                  const out = [];
                  // On a phone the market band mounts in .main and the
                  // sidebar is a drawer; the workspace is where the
                  // captions are, so it is in scope on both.
                  for (const s of ['.frame-top', '.mobile-header', '.tab-bar', '.sidebar', '.main']) {
                    const root = document.querySelector(s); if (!root) continue;
                    for (const e of root.querySelectorAll('*')) {
                      // Chart tick labels live in <svg>; they are axis
                      // annotations, not captions a person reads as text.
                      if (e.closest('svg')) continue;
                      const cs = getComputedStyle(e);
                      if (cs.display === 'none' || cs.visibility === 'hidden') continue;
                      if (![...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim())) continue;
                      const fs = parseFloat(cs.fontSize);
                      if (fs < 10) out.push({band: s, cls: String(e.getAttribute('class') || e.tagName).split(' ')[0], size: fs,
                                             txt: (e.innerText || e.textContent || '').trim().slice(0, 20)});
                    }
                  }
                  return out.slice(0, 12); })(),
                // A rail that is mounted and display:none is the exact defect
                // the frame was built to end: fetched, polling, unreachable.
                // Counting them is not enough — they were all four THERE in
                // landscape, just invisible — so this counts the ones a
                // person could actually see, and the tabbed card that is
                // supposed to replace them.
                waaLine: (() => {
                  const s = document.querySelector('.waa-quiet > summary');
                  return s ? s.innerText.replace(/\\s+/g, ' ').trim() : null; })(),
                railsMounted: document.querySelectorAll('.lrail, .rrail').length,
                railsVisible: [...document.querySelectorAll('.lrail, .rrail')]
                  .filter(e => getComputedStyle(e).display !== 'none').length,
                hiloCard: box('.hlc-card'),
                firstStock: (() => {
                  const m = document.querySelector('.main');
                  const c = document.querySelector('.wl-cards > *');
                  return (m && c) ? Math.round(c.getBoundingClientRect().top
                                               - m.getBoundingClientRect().top) : null; })(),
                stockCards: document.querySelectorAll('.wl-cards > *').length,
                mctxLine: box('.mctx-line'),
                chips: document.querySelectorAll('.mctx-chip').length,
                catalysts: document.querySelectorAll('.mctx-ev').length,
                earnSyms: document.querySelectorAll('.mctx-earn-sym').length,
                headlines: document.querySelectorAll('.nt-item, .newsticker a').length,
                bodyScrollW: Math.round(document.documentElement.scrollWidth),
                // v5.17: the phone shows the desktop's grouped bar. Which
                // tools a person can actually see and tap, and how tall the
                // bar is for it.
                tabBarPhone: (() => {
                  const bar = document.querySelector('.tab-bar');
                  if (!bar || getComputedStyle(bar).display === 'none') return null;
                  const vis = (sel) => [...bar.querySelectorAll(sel)]
                    .filter(b => b.getBoundingClientRect().width > 0).map(b => b.textContent.trim());
                  return {h: Math.round(bar.getBoundingClientRect().height),
                          groups: vis('.tab-grp'), tools: vis('.tab-btn')}; })(),
                // Where the first tool on Trade begins inside the workspace,
                // and what stands in front of it.
                firstTool: (() => {
                  const m = document.querySelector('.main');
                  // v5.35: Daily edge now leads Trade; the first tool is
                  // whichever of the two comes first in the document.
                  const c = document.querySelector('.de-card, .st-card');
                  return (m && c) ? Math.round(c.getBoundingClientRect().top
                                               - m.getBoundingClientRect().top) : null; })(),
                phoneBand: box('.phone-band'),
                // v5.20: the watchlist chips, each with whatever year-to-date
                // reading it carries. NOT `chips` — that name was taken by
                // the rotation ribbon's chip COUNT, and shadowing it turned
                // a number into a list under a test that reads it as one.
                wlChips: [...document.querySelectorAll('.sb-section .sb-preset-row .preset-pill')]
                  .filter(c => c.closest('.sb-section').textContent.includes('Watchlist'))
                  .map(c => { const y = c.querySelector('.pp-ytd'); const r = c.getBoundingClientRect();
                    return {sym: (c.childNodes[0] || {}).textContent, ytd: y ? y.textContent.trim() : null,
                            cls: y ? y.className : null, lines: Math.round(r.height),
                            clip: c.scrollWidth - c.clientWidth}; }),
                // v5.19: the P/E line and the YTD line under it. `clip` is
                // how much of the text is past the box; a wrapped line
                // shows as height instead.
                sbPe: (() => { const e = document.querySelector('.sb-pe'); if (!e) return null;
                  return {h: Math.round(e.getBoundingClientRect().height), w: Math.round(e.getBoundingClientRect().width),
                          clip: e.scrollWidth - e.clientWidth, text: e.textContent.trim()}; })(),
                sbYtd: (() => { const e = document.querySelector('.sb-ytd'); if (!e) return null;
                  return {h: Math.round(e.getBoundingClientRect().height), clip: e.scrollWidth - e.clientWidth,
                          text: e.textContent.trim(), cls: e.className}; })(),
                // v5.18: the phone's action bar and header, the body's own
                // padding, and the top inset the page actually resolved.
                bottombar: box('.mobile-bottombar'),
                // v5.21: how the frame gets its size. A fixed box measures
                // the layout viewport; viewport units do not, on iOS.
                shellPos: getComputedStyle(document.querySelector('.shell')).position,
                mobileHeader: box('.mobile-header'),
                bodyPad: [getComputedStyle(document.body).paddingTop,
                          getComputedStyle(document.body).paddingBottom],
                insetTop: (() => { const d = document.createElement('div');
                  d.style.cssText = 'position:fixed;top:0;width:1px;height:env(safe-area-inset-top,0px);pointer-events:none;';
                  document.body.appendChild(d); const h = Math.round(d.getBoundingClientRect().height);
                  d.remove(); return h; })(),
                // The harness runs with the network off, so a throttle
                // banner sits in the workspace that production does not
                // show; it is measured so the tool's position can be read
                // net of it.
                errBannerH: (() => { const e = document.querySelector('.main > .error-banner');
                  return e ? Math.round(e.getBoundingClientRect().height) : 0; })(),
                // What stands in front of the first tool, by name and height.
                mainFirst: (() => {
                  const m = document.querySelector('.main');
                  return m ? [...m.children].filter(c => c.getBoundingClientRect().height > 0).slice(0, 8).map(c => ({
                    cls: String(c.className || c.tagName).split(' ').slice(0, 3).join(' '),
                    tab: c.getAttribute('data-tab'),
                    inner: c.firstElementChild ? String(c.firstElementChild.className || '').split(' ').slice(0, 3).join(' ') : null,
                    h: Math.round(c.getBoundingClientRect().height)})) : null; })(),
                labelClip: [...document.querySelectorAll('.mko-label')]
                  .filter(e => e.scrollWidth > e.clientWidth + 1).length,
                // The phone header's quote must not paint under the buttons
                // beside it: how many pixels of it do not fit.
                identClip: (() => { const e = document.querySelector('.mh-ident');
                  return e ? Math.max(0, e.scrollWidth - e.clientWidth) : null; })(),
              };
            }""")
        # v5.24: the page rides along too. Most tests read the geometry
        # probe above and never touch it, but a cascade question ("does this
        # header align with its numbers?") is answered by asking the live
        # stylesheet, not by a snapshot taken before the question existed.
        return geo, errors, (pw, browser, page)

    def _close(self, handles):
        pw, browser = handles[0], handles[1]
        browser.close()
        pw.stop()

    def _check(self, width, height):
        geo, errors, handles = self._measure(width, height)
        try:
            self.assertFalse(errors, f"page errors at {width}x{height}: {errors[:3]}")
            # The tape actually has content — otherwise this test proves
            # nothing, which is exactly how the defect got through.
            self.assertGreater(
                geo["headlines"], 20,
                f"the tape drew {geo['headlines']} headlines at {width}x{height}; "
                "with an empty tape this check cannot see the bug it exists for")
            for part in ("top", "body", "bottom"):
                b = geo[part]
                self.assertIsNotNone(b, f".frame-{part} is missing at {width}x{height}")
                self.assertGreaterEqual(
                    b["l"], 0,
                    f".frame-{part} starts at x={b['l']} at {width}x{height} — "
                    "the grid track was inflated by the tape's content width")
                self.assertLessEqual(
                    b["l"] + b["w"], geo["vw"] + 2,
                    f".frame-{part} runs to x={b['l'] + b['w']} in a {geo['vw']}px "
                    "viewport")
            self.assertLessEqual(
                geo["bodyScrollW"], geo["vw"] + 2,
                f"the document is {geo['bodyScrollW']}px wide in a {geo['vw']}px viewport")
            self.assertEqual(10, geo["tiles"], "the ten market charts must all be there")
            c = geo["charts"]
            self.assertTrue(c and c["l"] >= 0 and c["l"] + c["w"] <= geo["vw"] + 2,
                            f"the chart grid is off screen at {width}x{height}: {c}")
        finally:
            self._close(handles)

    def test_the_frame_is_on_screen_on_a_wide_desktop(self):
        self._check(2160, 1200)

    def _check_workspace_share(self, width, height, floor):
        """The frame is permanent, which means it is also permanent OVERHEAD.
        At 1440x900 it had grown to 526 of 900 pixels — app bar, a market
        regime line, ten charts, a context strip, an opportunity ribbon and
        four navigation rows — leaving 374 for the tool you came to use, and
        an embedded partner chart got 278 of those. Keeping the charts is the
        point of the frame; letting the chrome around them outweigh the
        workspace is not. This is the rule, not any one of the paddings that
        add up to it.

        `floor` is a REGRESSION line, not a target. The first version of this
        sat eleven pixels under a locally measured value and went red on CI,
        which renders the same page twelve pixels taller — different font
        metrics, same stylesheet. The frame's height is a sum of type and
        padding, so it is renderer-dependent by a percent or two, and a floor
        that tight measures the runner rather than the layout. Each floor is
        therefore placed in the gap between what the old chrome left and what
        the new chrome leaves, with room on both sides."""
        geo, errors, handles = self._measure(width, height)
        try:
            self.assertFalse(errors, f"page errors at {width}x{height}: {errors[:3]}")
            self.assertEqual(10, geo["tiles"],
                             "the ten charts come first — this check must never be "
                             "satisfied by dropping them")
            main = geo["main"]
            self.assertIsNotNone(main, f"no workspace at {width}x{height}")
            share = main["h"] / geo["vh"]
            self.assertGreaterEqual(
                share, floor,
                f"the workspace is {main['h']}px of a {geo['vh']}px window "
                f"({share:.0%}), under the {floor:.0%} floor — the frame around "
                "it has grown back. The floor is a regression line, not a "
                "target: if this is a deliberate change, say why the frame "
                "needs the height rather than lowering the number.")
        finally:
            self._close(handles)

    def test_the_market_strips_stay_one_line_each_when_busy(self):
        """The supporting strips are the frame's most data-dependent part, and
        the frame's height comes straight off the workspace. The rotation
        ribbon draws a chip per sector with three or more names — eleven of
        them on a busy day — and it used to wrap onto a third row and quietly
        take another sixteen pixels.

        The chip count is asserted FIRST and separately. Without the populated
        payload the ribbon reads "rotation pending scan…", one short line that
        cannot wrap, and a height check on it would pass no matter what the CSS
        said. That is exactly how the grid-track defect this file exists for
        got through."""
        geo, errors, handles = self._measure(2152, 1117)
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            # Every one of these counts is asserted BEFORE the heights. Each
            # of the three payloads has to have actually arrived, or the
            # element it feeds is a short placeholder that cannot wrap and the
            # height check below means nothing.
            self.assertGreaterEqual(
                geo["chips"], 8,
                f"the rotation ribbon drew {geo['chips']} chips; with an empty "
                "ribbon this check cannot see the wrap it exists for")
            self.assertGreaterEqual(
                geo["catalysts"], 8,
                f"the catalysts row drew {geo['catalysts']} events; the row has "
                "to be wider than the column or it cannot wrap, and a payload "
                "that fits proves nothing")
            self.assertGreaterEqual(
                geo["earnSyms"], 5,
                f"the earnings list drew {geo['earnSyms']} symbols; with an "
                "empty list this check cannot see the wrap it exists for")
            # nowrap on .mctx-line only stops its DIRECT children moving to a
            # new line. .mctx-events is one child holding every catalyst and
            # the whole earnings list, and it wrapped inside itself — which is
            # why the live app measured 82px here while the sandbox showed 44.
            line = geo["mctxLine"]
            self.assertIsNotNone(line, "the catalysts row is missing")
            self.assertLessEqual(
                line["h"], 26,
                f"the catalysts row is {line['h']}px tall with "
                f"{geo['catalysts']} events and {geo['earnSyms']} earnings "
                "symbols — something inside it is wrapping")
            ribbon = geo["ribbon"]
            self.assertIsNotNone(ribbon, "the rotation ribbon is missing")
            # One row of chips is about 20px. Two rows would be ~45.
            self.assertLessEqual(
                ribbon["h"], 32,
                f"the rotation ribbon is {ribbon['h']}px tall with "
                f"{geo['chips']} chips — it has wrapped onto another row, and "
                "every row it takes comes out of the workspace")
            mctx = geo["mctx"]
            self.assertLessEqual(
                mctx["h"], 60,
                f"the market context strip is {mctx['h']}px tall; it is two "
                "lines plus padding, and a third line is the workspace's")
        finally:
            self._close(handles)

    def test_the_mobile_watchlist_opens_on_its_stocks(self):
        """The destination is called Watchlist and the first stock card began
        798 pixels down a 412-pixel workspace — two screens of explanation, a
        whole-market flow read and eight filter controls above the list. All of
        that is still on the page, folded; what stays out is the view, the
        search and the count."""
        geo, errors, handles = self._measure(440, 956, tab="watchlist")
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            # The board has to have rows, or nothing can be pushed below the
            # fold and this check passes on a page that has the defect.
            self.assertGreaterEqual(
                geo["stockCards"], 8,
                f"the board drew {geo['stockCards']} stock cards; with an empty "
                "list this check cannot see the thing it exists for")
            top = geo["firstStock"]
            self.assertIsNotNone(top, "no stock card found in the workspace")
            # "Its top edge is inside the workspace" is too weak a rule, and
            # the live deployment proved it: v4.97 measured 409px down a 415px
            # workspace — six pixels of a 120px card, a sliver under the
            # filters. That passed `top < height` and is not a stock list you
            # can read. A card is about 120px, so most of one has to be on
            # screen for the destination to have opened on its stocks.
            # "Its top edge is inside the workspace" is too weak a rule, and
            # the live deployment proved it: v4.97 measured 409px down a 415px
            # workspace — SIX pixels of a 120px card, a sliver under the
            # filters. That passed `top < height` and is not a stock list you
            # can read.
            #
            # So the check is how much of the first card you can actually see.
            # The floor is 64 — about half a card — and it is deliberately not
            # the 101px this now measures: a floor is a regression line, not a
            # target, and it belongs in the GAP between the defect (6px) and
            # the fix (101px). Twice this round a threshold set flush against
            # one measurement went red on a machine that rounded differently.
            room = geo["main"]["h"] - top
            self.assertGreaterEqual(
                room, 64,
                f"the first stock begins {top}px down a {geo['main']['h']}px "
                f"workspace, leaving {room}px of it visible — the Watchlist "
                "still opens on everything except stocks")
            # Folding the board is only half of it: the one line left behind
            # has to carry the number. The stub above is a populated board
            # mid-scan, which is what the live one looks like during the
            # morning scan, and the first draft answered "scanning…" there —
            # hiding the count at exactly the hour it is read.
            line = geo["waaLine"]
            self.assertIsNotNone(line, "the analyst board is not folded at all")
            self.assertIn(
                f"{len(ANALYST_ACTIONS)} actions", line,
                f"the folded board says {line!r} — a scan in progress has "
                "replaced the count rather than qualifying it")
            # v5.00: the board is fed every two minutes from Unusual Whales,
            # not only by the 8 AM sweep. The stub reports a fast-lane stamp,
            # so the summary line has to say "live" — "scanned 9:31 AM" alone
            # tells a reader at 11:30 that the board is two hours old.
            self.assertIn(
                "live", line,
                f"the folded board says {line!r} — the fast-lane stamp the "
                "server sent is not on the line")
        finally:
            self._close(handles)

    def test_focus_gives_the_tool_the_frames_height(self):
        """Measured at 1900×1200: 449px of permanent frame before the
        workspace began — ten charts in two rows, three context strips and a
        posture card — and 649px of window left for the tool. Focus keeps
        every one of those things on the page and gives most of that height
        back: the charts become one row of numbers, the context strip folds,
        the posture card keeps its verdict. It is opt-in and remembered, so
        the default frame is measured first and must not have moved."""
        geo0, errors0, h0 = self._measure(1900, 1200)
        try:
            self.assertFalse(errors0, f"page errors: {errors0[:3]}")
            self.assertFalse(geo0["focus"], "focus is on by default — it is opt-in")
            base = geo0["main"]["h"]
        finally:
            self._close(h0)
        geo, errors, handles = self._measure(
            1900, 1200,
            init="try{localStorage.setItem('jerry_focus_frame_v1','1')}catch(e){}")
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            self.assertTrue(geo["focus"], "the remembered switch did not take")
            self.assertEqual(10, geo["tiles"], "focus dropped charts; it folds them")
            self.assertIsNotNone(geo["posture"], "the posture card is gone in focus")
            self.assertIsNotNone(geo["charts"], "the ten instruments are gone in focus")
            self.assertLessEqual(
                geo["charts"]["h"], 60,
                f"the instruments are {geo['charts']['h']}px tall in focus — "
                "that is still two rows of charts, not one row of numbers")
            gained = geo["main"]["h"] - base
            # Measured 190px; the floor sits in the gap, not on the number.
            self.assertGreaterEqual(
                gained, 140,
                f"focus gave the workspace {gained}px ({base} → {geo['main']['h']}); "
                "the frame is still charging the tool for the charts")
        finally:
            self._close(handles)
        # A narrow desktop: the band is ~700px at 1300 wide, where ten columns
        # would be 65px tiles with the price clipped. Focus keeps five columns
        # there and gets two compact rows — still well under the 178px of
        # charts, and every figure still whole.
        geo, errors, handles = self._measure(
            1300, 1000,
            init="try{localStorage.setItem('jerry_focus_frame_v1','1')}catch(e){}")
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            self.assertTrue(geo["focus"])
            self.assertEqual(10, geo["tiles"])
            self.assertLessEqual(
                geo["charts"]["h"], 100,
                f"the instruments are {geo['charts']['h']}px tall in focus at 1300 wide")
            self.assertGreaterEqual(
                geo["charts"]["w"] / geo["tiles"] * 2, 120,
                "ten tiles in one row at this width — they cannot hold a price")
        finally:
            self._close(handles)

    def test_the_navigation_is_one_row_and_nothing_is_lost(self):
        """Four navigation rows were 100px of the workspace column on every
        destination. One row: the four group names on the left, the open
        group's tools on the right, and the open group follows the active
        tab. Every destination is still at most two clicks away."""
        geo, errors, handles = self._measure(1900, 1200)
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            bar = geo["tabbar"]
            self.assertIsNotNone(bar, "no navigation bar on the desktop")
            # Measured 32px; the floor is in the gap between that and the
            # two-row shape (~56) this must never quietly become.
            self.assertLessEqual(
                bar["h"], 44,
                f"the navigation is {bar['h']}px tall — that is more than one row")
            self.assertEqual(4, geo["tabGroups"], "the four group names are the way to every tool")
            # innerText carries the CSS text-transform, so compare case-blind.
            self.assertEqual("workspace", (geo["tabOpen"] or "").lower(),
                             "on the Trade tab the open group is not the one Trade is in")
            self.assertGreaterEqual(geo["tabBtns"], 5,
                                    "the open group's tools are not on the row")
        finally:
            self._close(handles)

    def test_the_bar_is_visibly_two_halves(self):
        """The four group names and the open group's tools are different
        kinds of thing, and the line between them said so in one pixel of
        the same hairline that edges a card — 21px of it in a 23px row. At
        arm's length the bar read as one strip. Measured after: 2px of the
        brighter line, the full height of the row, 30px of air across it,
        and the four words themselves a point larger."""
        geo, errors, handles = self._measure(1900, 1200)
        try:
            nav = geo["nav"]
            self.assertIsNotNone(nav, "no group names in the navigation")
            self.assertGreaterEqual(
                nav["dividerPx"], 2,
                f"the divider is {nav['dividerPx']}px — a hairline again")
            # --line-2 is lighter than --line; in oklch the first number is
            # the lightness, and this asserts the divider is not the card
            # edge's colour by reading it rather than by naming a variable.
            self.assertNotIn("0.3 0.012", nav["dividerColor"],
                             "the divider is back on --line, the card edge")
            # Measured: 23px of divider against 22px group buttons — it
            # crosses the row rather than floating inside it.
            self.assertGreater(
                nav["dividerH"], nav["grpH"],
                "the divider stops short of the row instead of crossing it")
            self.assertGreaterEqual(
                nav["gapToTools"], 24,
                f"only {nav['gapToTools']}px between CONNECTED and the tools")
            self.assertGreaterEqual(
                nav["grpFont"], 11.5,
                f"the group names are {nav['grpFont']}px, not the 11.5 asked for")
        finally:
            self._close(handles)

    def test_nothing_a_person_reads_in_the_frame_is_under_ten_pixels(self):
        """Measured with a probe that lists every visible text element under
        10.5px band by band: eight- and nine-pixel uppercase mono captions in
        the posture card, the context strip, the ribbon and the sidebar.
        Contrast already cleared AA; size was the strain of a screen read
        all day. On a desktop, nothing with its own text is under 10px."""
        geo, errors, handles = self._measure(1900, 1200)
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            small = geo["smallText"]
            self.assertEqual(
                [], small,
                "text under 10px in the permanent frame: "
                + "; ".join(f"{s['band']} {s['cls']} {s['size']}px {s['txt']!r}" for s in small))
        finally:
            self._close(handles)

    def test_nothing_a_person_reads_is_under_ten_pixels_on_a_phone_either(self):
        """v5.04: the same floor on a 440px phone. The probe there listed the
        desktop's classes (the market band mounts in the workspace on a
        phone) plus the tile's points-change and the "Jump to" label. The
        phone floors — first stock card visible, filter row, landscape —
        are measured by their own guards in this file with these sizes."""
        geo, errors, handles = self._measure(440, 956)
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            small = geo["smallText"]
            self.assertEqual(
                [], small,
                "text under 10px on a phone: "
                + "; ".join(f"{s['band']} {s['cls']} {s['size']}px {s['txt']!r}" for s in small))
        finally:
            self._close(handles)

    def test_empty_daily_rails_hand_their_width_to_the_tool(self):
        """On a screen wide enough for the four rails, the two DAILY rails are
        empty for the whole of pre-market — the hours this dashboard is read
        hardest — and each held 190px to say "no names yet". Empty, they are
        now a 30px label on its side, and the frame between them takes the
        380px back. The sandbox has no session data, which is exactly the
        pre-market case."""
        geo, errors, handles = self._measure(2560, 1300)
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            for side in ("railL", "railR"):
                rail = geo[side]
                self.assertIsNotNone(rail, f"{side} is not rendered at 2560px")
                self.assertLessEqual(
                    rail["w"], 34,
                    f"{side} is {rail['w']}px wide with nothing in it")
            # Full rails: 2560 − 2·(2·190 + 14) = 1772. Collapsed: ~2092.
            self.assertGreaterEqual(
                geo["body"]["w"], 2000,
                f"the frame is {geo['body']['w']}px wide between two empty rails "
                "— it did not take the width back")
        finally:
            self._close(handles)

    def test_a_phone_on_its_side_does_not_get_a_desktop_sidebar(self):
        """956 CSS pixels is past every max-width:900px rule, so rotating the
        phone handed it the full desktop frame — including a 304px fixed
        column carrying a logo, a clock and two badges. That is a third of the
        width, and the tool you rotated the phone to read got the rest."""
        geo, errors, handles = self._measure(956, 440)
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            self.assertEqual(10, geo["tiles"], "the ten charts come first")
            self.assertEqual(
                "fixed", geo["sidebarPos"],
                "the sidebar is in the layout flow in landscape — it should be "
                "an off-canvas drawer, as it is in portrait")
            side = geo["sidebar"]
            self.assertLess(
                side["l"] + side["w"], 4,
                f"the drawer is at x={side['l']} with width {side['w']} — it is "
                "on screen rather than off-canvas")
            main = geo["main"]
            self.assertGreaterEqual(
                main["w"] / geo["vw"], 0.85,
                f"the workspace is {main['w']}px of {geo['vw']} "
                f"({main['w'] / geo['vw']:.0%}); the sidebar is still taking the width")
            # Drawering the sidebar in CSS left the COMPONENTS believing this
            # was a desktop, because useIsPhone() only ever asked about width.
            # So the four high/low rails stayed mounted behind display:none
            # and the tabbed card that replaces them never rendered: all four
            # lists fetched, polling, and unreachable — which is the defect the
            # permanent frame exists to end, reintroduced by the fix for a
            # different one. Two definitions of "phone" is the bug.
            self.assertEqual(
                0, geo["railsVisible"],
                f"{geo['railsVisible']} of {geo['railsMounted']} fixed rails "
                "are visible in a 956px window; they belong in the workspace "
                "card at this size")
            self.assertEqual(
                0, geo["railsMounted"],
                f"{geo['railsMounted']} rails are mounted but hidden — they "
                "are fetching and polling where nobody can reach them")
            self.assertIsNotNone(
                geo["hiloCard"],
                "the four lists are neither rails nor a card here — rotating "
                "the phone lost them entirely")
            # And the picker, for the same reason: the CSS called this a phone
            # while SectionNav still drew the 904px chip strip it replaces.
            self.assertIsNotNone(
                geo["secnavOpen"],
                "the jump control is still the chip strip in landscape")
            self.assertIsNone(
                geo["secnavRow"], "the chip strip is rendering here too")
        finally:
            self._close(handles)

    def test_the_phone_has_the_desktops_navigation(self):
        """v5.17. Jerry, from his phone: "I can't do anything on my mobile
        phone. Please optimize it so I use it like I use it on my desktop."
        The section bar was display:none on phones from v4.92, with the
        bottom bar's Tabs picker in its place — every destination one tap
        away, and none of them visible. The phone now shows the same grouped
        bar, compact: the four groups on one line and the open group's tools
        on the next, and Trade's market band folds into one line so the
        first tool is on the first screen."""
        geo, errors, handles = self._measure(440, 956)
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            bar = geo["tabBarPhone"]
            self.assertIsNotNone(bar, "the section bar is hidden on the phone")
            self.assertEqual(["Workspace", "Scan", "Research", "Connected"], bar["groups"],
                             "the four groups are not all visible on the phone")
            for t in ("Trade", "Analyze", "Watchlist", "Manage"):
                self.assertIn(t, bar["tools"], f"{t} is not a visible tap target on the phone")
            self.assertLessEqual(bar["h"], 84, f"the bar is {bar['h']}px tall on a phone — two short lines, not more")
            # The tool is the first thing. Measured 158px behind the jump
            # control and the folded band; the floor is a regression line.
            self.assertIsNotNone(geo["firstTool"], "no tool on the Trade screen")
            ahead = geo["firstTool"] - geo["errBannerH"]
            self.assertLessEqual(ahead, 200,
                                 f"the first tool begins {ahead}px down the workspace (net of the "
                                 f"harness's {geo['errBannerH']}px offline banner) — the market band "
                                 "is standing in front of it again")
            self.assertIsNotNone(geo["phoneBand"], "the market band fold is gone from Trade")
            self.assertLessEqual(geo["phoneBand"]["h"], 80,
                                 f"the folded band is {geo['phoneBand']['h']}px — it is not folded")
            self.assertEqual(10, geo["tiles"], "the ten charts are still there")
            self.assertEqual(0, geo["identClip"], f"the header quote overflows by {geo['identClip']}px")
            # Focus is the phone's default: the charts as numbers, one tap
            # from the header to bring them back. The desktop default is
            # measured off in test_focus_gives_the_tool_the_frames_height.
            self.assertTrue(geo["focus"], "focus is off by default on a phone")
            self.assertLessEqual(geo["charts"]["h"], 150,
                                 f"the charts are {geo['charts']['h']}px on a phone by default")
        finally:
            self._close(handles)

    def test_focus_on_the_phone_shrinks_the_charts_without_clipping_them(self):
        """The desktop's Focus switch, reached from the phone header. The ten
        tiles become four columns of numbers; every label still fits."""
        geo, errors, handles = self._measure(
            440, 956, init="try{localStorage.setItem('jerry_focus_frame_v1','1')}catch(e){}")
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            self.assertTrue(geo["focus"], "the remembered switch did not take on the phone")
        finally:
            self._close(handles)
        # And the switch works the other way: a remembered "off" brings the
        # full charts back on the phone.
        geo, errors, handles = self._measure(
            440, 956, init="try{localStorage.setItem('jerry_focus_frame_v1','0')}catch(e){}")
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            self.assertFalse(geo["focus"], "a remembered 'off' did not take on the phone")
            self.assertGreaterEqual(geo["charts"]["h"], 200, "the full charts did not come back")
        finally:
            self._close(handles)
        geo, errors, handles = self._measure(
            440, 956, init="try{localStorage.setItem('jerry_focus_frame_v1','1')}catch(e){}")
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            self.assertEqual(10, geo["tiles"], "focus dropped charts on the phone")
            self.assertLessEqual(geo["charts"]["h"], 150,
                                 f"the instruments are {geo['charts']['h']}px tall in focus on a phone")
            self.assertEqual(0, geo["labelClip"], f"{geo['labelClip']} tile labels are clipped in focus")
            # Measured 476 in the render harness (518 in the sandbox); the
            # floor is a regression line, not a target.
            self.assertGreaterEqual(geo["main"]["h"], 440,
                                    f"the workspace is {geo['main']['h']}px in focus on a phone")
        finally:
            self._close(handles)
        # Codex on #404 (P2, both correct): the smallest supported phone. At
        # 320 wide, four focus columns clipped six of the ten labels and the
        # fifth header control pushed the quote under the buttons. Three
        # columns and an icon-only weather pill there.
        geo, errors, handles = self._measure(
            320, 568, init="try{localStorage.setItem('jerry_focus_frame_v1','1')}catch(e){}")
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            self.assertEqual(10, geo["tiles"])
            self.assertEqual(0, geo["labelClip"], f"{geo['labelClip']} tile labels are clipped in focus at 320px")
            self.assertEqual(0, geo["identClip"], f"the header quote overflows by {geo['identClip']}px at 320px")
            self.assertIsNotNone(geo["tabBarPhone"], "the section bar is hidden at 320px")
        finally:
            self._close(handles)

    def test_the_phones_bottom_bar_is_not_under_the_home_indicator(self):
        """v5.18. Jerry, from his iPhone, on v5.17: "But the bottom is still
        cut off." The action bar's lower half was below the screen, and had
        been in his v5.16 screenshot too. The body carried the safe-area
        insets as padding (the ≤760px notch rule) while the shell was
        100dvh tall — so on an iPhone in home-screen mode the shell began
        59px down and ran 59px past the bottom edge, where body
        overflow:hidden cut it. Measured with the insets an iPhone reports
        (59 top, 34 bottom): shell bottom 1015 on a 956px screen, bar
        933–981. The shell carries the insets itself now."""
        geo, errors, handles = self._measure(440, 956, safe_area=(59, 34))
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            self.assertEqual(59, geo["insetTop"], "the harness did not emulate the iPhone insets")
            self.assertEqual(["0px", "0px"], geo["bodyPad"],
                             f"the body is padded {geo['bodyPad']} — the insets are outside the shell again")
            shell = geo["shell"]
            self.assertLessEqual(shell["t"] + shell["h"], geo["vh"],
                                 f"the shell ends {shell['t'] + shell['h'] - geo['vh']}px below the screen")
            bar = geo["bottombar"]
            self.assertIsNotNone(bar, "no action bar on the phone")
            self.assertGreaterEqual(bar["h"], 40, f"the action bar is {bar['h']}px — not a tap target")
            self.assertLessEqual(bar["t"] + bar["h"], geo["vh"] - 34,
                                 f"the action bar ends at {bar['t'] + bar['h']}px on a {geo['vh']}px screen "
                                 "whose bottom 34px is the home indicator")
            hdr = geo["mobileHeader"]
            self.assertIsNotNone(hdr, "no phone header")
            self.assertGreaterEqual(hdr["t"], 59, f"the header begins at {hdr['t']}px — under the notch")
        finally:
            self._close(handles)

    def test_the_phone_frame_is_sized_as_a_fixed_box_not_in_viewport_units(self):
        """v5.21. Jerry, on an iPhone 16 Pro Max added to the home screen:
        "Now you have all this space empty on the bottom." Measured off his
        screenshot: 440x956, app content from 75 to 850, and the last 105
        pixels the app's own background. The top matched this sandbox to
        the pixel, so only the height was short — by about his 62px island
        inset. That is iOS in standalone: `100dvh` is the screen minus the
        status-bar inset while the page still paints from y=0.

        This sandbox cannot reproduce that (here dvh == innerHeight == 956),
        so what it can hold is the shape of the fix: the phone frame takes
        its size from a fixed box, which measures the layout viewport and
        cannot overshoot it. Reverting to a dvh-sized shell turns this red
        on the position, which is the part that matters."""
        geo, errors, handles = self._measure(440, 956, safe_area=(62, 34))
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            self.assertEqual("fixed", geo["shellPos"],
                             "the phone frame is sized in viewport units again")
            shell = geo["shell"]
            self.assertEqual(0, shell["t"], f"the frame starts at {shell['t']}px")
            self.assertEqual(geo["vh"], shell["h"],
                             f"the frame is {shell['h']}px on a {geo['vh']}px screen")
            # Nothing may hang below the screen either — the v5.18 failure.
            bar = geo["bottombar"]
            self.assertIsNotNone(bar, "no action bar on the phone")
            self.assertLessEqual(bar["t"] + bar["h"], geo["vh"] - 34,
                                 f"the action bar ends at {bar['t'] + bar['h']}px, inside the "
                                 "home indicator's 34px")
            # And the recovered height belongs to the workspace.
            main = geo["main"]
            self.assertGreaterEqual(main["h"], 300,
                                    f"the workspace is only {main['h']}px tall")
        finally:
            self._close(handles)

    # v5.49: the phone's bottom band, fixed for both readings of Jerry's
    # screenshot. These run the page as an iPhone 16 Pro Max home-screen app
    # would report itself: `navigator.standalone`, a 440x956 screen, and the
    # window the test asks for.
    _STANDALONE = ("(() => { const def = (o, k, v) => Object.defineProperty(o, k, {get: () => v, configurable: true});"
                   " def(Navigator.prototype, 'standalone', true); })()")
    _SCREEN_956 = ("(() => { const def = (o, k, v) => Object.defineProperty(o, k, {get: () => v, configurable: true});"
                   " def(Screen.prototype, 'height', 956); def(Screen.prototype, 'width', 440); })()")
    _BOTTOM = """() => {
        const fb = document.querySelector('.frame-bottom');
        let low = 0;
        for (const e of fb.querySelectorAll('*')) {
          const r = e.getBoundingClientRect();
          if (r.height > 0 && r.width > 0 && getComputedStyle(e).visibility !== 'hidden') low = Math.max(low, r.bottom);
        }
        const sl = document.querySelector('.sl-screen');
        return {reserve: parseFloat(getComputedStyle(fb).paddingBottom), low: Math.round(low),
                vh: window.innerHeight, note: sl ? sl.textContent.trim() : null};
    }"""

    def test_a_reported_bottom_inset_past_the_home_indicator_is_capped(self):
        """v5.49. One reading of Jerry's band: the phone reports a bottom
        inset near 105 rather than the home indicator's 34, and the frame
        reserved all of it: 956 - 105 = 851 is where his content stopped,
        to the pixel. The reserve is capped at 34px, the real home
        indicator on a Face ID iPhone."""
        geo, errors, handles = self._measure(440, 956, safe_area=(62, 105))
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            m = handles[2].evaluate(self._BOTTOM)
            self.assertLessEqual(m["reserve"], 34, f"{m['reserve']}px kept clear at the bottom, past the home indicator")
            self.assertGreaterEqual(m["low"], m["vh"] - 34 - 4,
                                    f"the frame ends at {m['low']}px on a {m['vh']}px screen: an empty band below it")
            self.assertLessEqual(m["low"], m["vh"] - 34, "and nothing is under the home indicator")
            self.assertRegex(m["note"] or "", r"/105\b", "the footer still shows what the phone reports")
        finally:
            self._close(handles)

    def test_a_short_home_screen_window_takes_back_the_reserve(self):
        """v5.49. The other reading: on the home screen, iOS gives the page a
        window ~894 tall on a 956 screen while painting from the top, so the
        home indicator is already below the window and the 34px kept clear
        for it inside the window is an empty band. With the island's inset
        reported (the window starts at the top of the screen), a window that
        falls short of the screen by more than 40px gives that reserve back,
        and the frame runs to the bottom of the window."""
        geo, errors, handles = self._measure(440, 894, safe_area=(62, 34),
                                             init=self._STANDALONE + ";" + self._SCREEN_956)
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            m = handles[2].evaluate(self._BOTTOM)
            self.assertEqual(0, m["reserve"], f"{m['reserve']}px kept clear for a home indicator below the window")
            self.assertGreaterEqual(m["low"], m["vh"] - 4,
                                    f"the frame ends at {m['low']}px in an {m['vh']}px window: an empty band below it")
            self.assertLessEqual(m["low"], m["vh"], "and nothing hangs below the window")
            self.assertIn("sa", (m["note"] or "").split("·"), f"the footer says it is a home-screen app: {m['note']!r}")
        finally:
            self._close(handles)

    def test_the_reserve_stays_where_the_home_indicator_may_be_inside_the_window(self):
        """v5.49, the guards. The reserve is given back only when the window
        is a home-screen app's, falls short of the screen, and starts at its
        top (the island's inset is reported). In Safari the window is short
        because of the browser's own bars; with no top inset the window may
        start lower and end at the screen's bottom edge, where the home
        indicator is. Both keep the 34px."""
        cases = [("Safari", (62, 34), self._SCREEN_956),
                 ("no top inset", (0, 34), self._STANDALONE + ";" + self._SCREEN_956),
                 ("full-height window", (62, 34), self._STANDALONE)]
        for name, insets, init in cases:
            h = 956 if name == "full-height window" else 894
            geo, errors, handles = self._measure(440, h, safe_area=insets, init=init)
            try:
                self.assertFalse(errors, f"{name}: page errors: {errors[:3]}")
                m = handles[2].evaluate(self._BOTTOM)
                self.assertEqual(34, m["reserve"], f"{name}: the home indicator's 34px is no longer kept clear")
                self.assertLessEqual(m["low"], m["vh"] - 34, f"{name}: the frame runs under the home indicator")
            finally:
                self._close(handles)
        geo, errors, handles = self._measure(1440, 900, init=self._STANDALONE)
        try:
            m = handles[2].evaluate(self._BOTTOM)
            self.assertEqual(0, m["reserve"], "the desktop frame keeps nothing at the bottom")
            self.assertGreaterEqual(m["low"], m["vh"] - 4, "and runs to the bottom of the window")
        finally:
            self._close(handles)

    def test_a_phone_on_its_side_keeps_clear_of_the_notch_and_home_indicator(self):
        """Codex on #405: the upright fix lives under max-width:900px, and a
        phone on its side is 956px wide — its own branch, where a later
        short-viewport rule also reset the footer's bottom inset. On its
        side an iPhone reports the notch on one edge, its mirror on the
        other (59px each) and a 21px home indicator below. Measured before:
        the app bar began 24px in, under the notch, and the status line sat
        inside the indicator's 21px."""
        geo, errors, handles = self._measure(956, 440, safe_area=(0, 59, 21, 59))
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            self.assertEqual(["0px", "0px"], geo["bodyPad"], f"the body is padded {geo['bodyPad']}")
            shell = geo["shell"]
            self.assertLessEqual(shell["t"] + shell["h"], geo["vh"], "the shell runs past the bottom")
            appbar = geo["appbar"]
            self.assertIsNotNone(appbar, "no app bar in landscape")
            self.assertGreaterEqual(appbar["l"], 59, f"the app bar begins {appbar['l']}px in — under the notch")
            main = geo["main"]
            self.assertLessEqual(main["l"] + main["w"], geo["vw"] - 59,
                                 f"the workspace ends at {main['l'] + main['w']}px on a {geo['vw']}px screen "
                                 "whose last 59px is the notch's mirror")
            status = geo["statusline"]
            self.assertIsNotNone(status, "no status line in landscape")
            self.assertLessEqual(status["t"] + status["h"], geo["vh"] - 21,
                                 f"the status line ends at {status['t'] + status['h']}px on a {geo['vh']}px "
                                 "screen whose bottom 21px is the home indicator")
        finally:
            self._close(handles)

    def test_the_pe_line_is_one_line_with_the_ytd_under_it(self):
        """v5.19. Jerry, from his phone, on the sidebar: "The P/E 153.1 ·
        Fwd 76.5 should always be on 1 line. Also I want to put the YTD %
        underneath this." The line lived in the price column beside the
        logo, about 120px wide in the phone drawer, and 'P/E 153.1 · Fwd
        76.5' needs ~136px — so 76.5 dropped to a second line. Both lines
        now run the width of the card under the ticker row; YTD is the
        live price against last year's final close."""
        payload = sell_payload()
        base = payload["current"]["ytd_base"]
        # The harness answers every live quote with 123.45, and YTD is the
        # LIVE price against the base — not the payload's own close — so the
        # expected figure is built from the stub, which also proves which
        # price the line reads.
        live = 123.45
        pct = (live - base) / base * 100
        expected = f"YTD {'+' if pct >= 0 else ''}{pct:.1f}%"
        for w, h in ((390, 844), (440, 956), (1440, 900)):
            geo, errors, handles = self._measure(w, h, ticker_payload=payload)
            try:
                self.assertFalse(errors, f"page errors at {w}px: {errors[:3]}")
                pe = geo["sbPe"]
                self.assertIsNotNone(pe, f"no P/E line at {w}px")
                self.assertEqual("P/E 153.1 · Fwd 76.5", pe["text"])
                self.assertLessEqual(pe["h"], 18, f"the P/E line is {pe['h']}px tall at {w}px — it wrapped")
                self.assertEqual(0, pe["clip"], f"the P/E line is cut off by {pe['clip']}px at {w}px")
                ytd = geo["sbYtd"]
                self.assertIsNotNone(ytd, f"no YTD line under the P/E at {w}px")
                self.assertEqual(expected, ytd["text"], f"YTD at {w}px is not the live price against the base")
                self.assertIn("up" if pct >= 0 else "down", ytd["cls"].split())
                self.assertLessEqual(ytd["h"], 18, f"the YTD line is {ytd['h']}px tall at {w}px")
                self.assertEqual(0, ytd["clip"], f"the YTD line is cut off at {w}px")
            finally:
                self._close(handles)

    def test_the_watchlist_chips_carry_their_year_to_date(self):
        """v5.20. Jerry, after the ticker card's YTD line: "Now make the YTD
        show on the watchlist chips too." Each chip reads the price against
        last year's final close, the same anchor the card above it uses.

        The arithmetic is checked, not just the presence of a number, and
        each chip checks a different path.

        DOUBLE and HALF are quoted at exactly their stored close, so they
        read +100.0% and -50.0% whether or not a quote was polled for them.
        That is deliberate and was learned the hard way: the first cut gave
        every symbol the same stub price and relied on those two NOT being
        polled, which is true only while the market is shut. It passed on a
        Saturday and failed on the Monday, on code that had not changed.

        LIVE is the open symbol, whose quote is fetched on every symbol
        change regardless of the hour, and its stored close is deliberately
        far away — reading +0.0% rather than +709.7% is what proves the live
        price wins. NOBASE keeps its bare symbol rather than a placeholder."""
        starred = ["LIVE", "DOUBLE", "HALF", "NOBASE"]
        geo, errors, handles = self._measure(
            1440, 900, starred=starred,
            quotes={"LIVE": 123.45, "DOUBLE": 100.0, "HALF": 100.0, "NOBASE": 50.0},
            init="try{localStorage.setItem('weeklyOptionsTimer.settings.v1',"
                 "JSON.stringify({ticker:'LIVE',weeks:32,baseline:'friday'}))}catch(e){}",
            ytd_bases={"LIVE": {"base": 123.45, "last": 999.0},
                       "DOUBLE": {"base": 50.0, "last": 100.0},
                       "HALF": {"base": 200.0, "last": 100.0}})
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            chips = {c["sym"]: c for c in geo["wlChips"]}
            self.assertEqual(set(starred), set(chips), f"the chips are {list(chips)}")
            self.assertEqual("+100.0%", chips["DOUBLE"]["ytd"])
            self.assertIn("up", chips["DOUBLE"]["cls"].split())
            self.assertEqual("-50.0%", chips["HALF"]["ytd"])
            self.assertIn("down", chips["HALF"]["cls"].split())
            self.assertEqual("+0.0%", chips["LIVE"]["ytd"],
                             "the open symbol's chip read its stored close, not the live quote")
            self.assertIsNone(chips["NOBASE"]["ytd"],
                              "a symbol with no base drew a number anyway")
            for sym, c in chips.items():
                self.assertLessEqual(c["lines"], 30, f"the {sym} chip is {c['lines']}px — it wrapped")
                self.assertEqual(0, c["clip"], f"the {sym} chip is cut off by {c['clip']}px")
        finally:
            self._close(handles)

    def test_a_numeric_header_lines_up_with_its_numbers(self):
        """v5.24. Jerry on Worth selling today: "The results are not lining
        up with the header."

        The defect was a cascade one, so this measures the cascade with the
        real stylesheet: `.scan-table th` is a class AND an element, which
        outranks the lone `.scan-num` class, so a header written with the
        CELL spelling stayed hard left above numbers hard right — half a
        card apart on a column as wide as PREMIUM OVER REALIZED. 130 header
        cells across six tab files were written that way."""
        geo, errors, handles = self._measure(1440, 900)
        page = handles[2]
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            align = page.evaluate("""(() => {
              const d = document.createElement('div');
              d.innerHTML = '<table class="scan-table"><thead><tr>'
                + '<th>Symbol</th><th class="scan-num">Premium over realized</th>'
                + '<th class="scan-th-num">Credit</th></tr></thead>'
                + '<tbody><tr><td>AMZN</td><td class="scan-num">+3.2</td>'
                + '<td class="scan-num">$1.42</td></tr></tbody></table>';
              document.body.appendChild(d);
              const cs = (s) => getComputedStyle(d.querySelector(s)).textAlign;
              const out = {plain: cs('th:not([class])'), cellSpelling: cs('th.scan-num'),
                           headerSpelling: cs('th.scan-th-num'), value: cs('td.scan-num')};
              d.remove(); return out; })()""")
            self.assertEqual("right", align["value"], "a numeric cell stopped right-aligning")
            self.assertEqual(align["value"], align["cellSpelling"],
                             "a header written `scan-num` does not line up with its numbers")
            self.assertEqual(align["value"], align["headerSpelling"],
                             "a header written `scan-th-num` does not line up with its numbers")
            self.assertEqual("left", align["plain"],
                             "a header with no numeric class was dragged right too")
        finally:
            self._close(handles)

    def test_the_board_says_which_side_and_both_legs(self):
        """v5.27. Jerry, on Worth selling today: "I don't know if is a Call
        or a Put? ... I need to see it and glance through it and understand
        it really quick." The row read "GOOGL · 46 ratio · +6.1 · 33% ·
        27% · 305.00 0.17Δ · $1.66 · 12.40% · October 30, 2026" — the
        measurements first, half the trade, and no side at all.

        Now the trade leads: which kind, both legs as orders, then what
        you collect and the most you can lose, per contract. Put and call
        wear different colours so two rows never read alike. On a phone
        each row is a block that fits the screen — nothing to scroll."""
        want = {"GOOGL": ("PUT SPREAD", "Sell 305 put · Buy 290 put", "$166", "$1,334"),
                "MSFT": ("CALL SPREAD", "Sell 530 call · Buy 555 call", "$210", "$2,290"),
                "AMD": ("IRON CONDOR", "Sell 150 put · Buy 142 put", "$305", "$495")}
        for w, h in ((1440, 900), (440, 956)):
            rc = report_card_payload()
            geo, errors, handles = self._measure(w, h, setup_board=board_payload(), report_card=rc)
            page = handles[2]
            try:
                self.assertFalse(errors, f"page errors at {w}px: {errors[:3]}")
                page.wait_for_selector(".su-brow", timeout=15000)
                rows = page.evaluate("""(() => {
                  const card = document.querySelector('.su-board');
                  const cr = card.getBoundingClientRect();
                  return [...card.querySelectorAll('.su-brow')].map(tr => {
                    const k = tr.querySelector('.su-kind');
                    const exp = tr.querySelector('.su-c-exp');
                    const cells = [...tr.querySelectorAll('td')];
                    return {
                      sym: tr.querySelector('.su-blink').innerText.trim(),
                      kind: k.innerText.trim(), color: getComputedStyle(k).color,
                      legs: [...tr.querySelectorAll('.su-legs')].map(l => l.innerText.replace(/\\s*[0-9.]+Δ$/, '').trim()),
                      money: [...tr.querySelectorAll('.su-c-money')].map(c => c.innerText.split('\\n').pop().trim()),
                      // Lines of TEXT, not the cell's height: a table cell
                      // stretches to its row, and a condor row is three tall.
                      expLines: (() => { const rg = document.createRange();
                        rg.selectNodeContents(exp);
                        return new Set([...rg.getClientRects()].map(q => Math.round(q.top))).size; })(),
                      past: Math.max(0, ...cells.map(c => c.getBoundingClientRect().right - cr.right)),
                    }; }); })()""")
                self.assertEqual(3, len(rows), f"{len(rows)} rows at {w}px")
                # v5.34: UW's verdict orders the rows and shows on each.
                self.assertEqual(["MSFT", "GOOGL", "AMD"], [r["sym"] for r in rows])
                uw = page.evaluate("[...document.querySelectorAll('.su-brow .su-uw')].map(b => b.innerText.trim())")
                self.assertEqual(["RICH", "FAIR", "THIN"], uw, f"UW check at {w}px")
                # v5.36: the report card sits under the trades, in real dollars.
                page.wait_for_selector(".su-rc", timeout=8000)
                self.assertEqual(rc["text"], page.evaluate("document.querySelector('.su-rc-text').innerText.trim()"))
                self.assertIn("1/2 won", page.evaluate("document.querySelector('.su-rc-head').innerText"))
                warns = page.evaluate("[...document.querySelectorAll('.su-brow')].map(tr => [...tr.querySelectorAll('.su-warn')].map(x => x.innerText.trim()))")
                self.assertEqual([["⚠ Squeeze risk elevated: 12.0% of the float is sold short, 4.2 days to cover"], [], []],
                                 warns, f"the squeeze warning sits on MSFT's row at {w}px")
                by = {r["sym"]: r for r in rows}
                for sym, (kind, legs, collect, lose) in want.items():
                    r = by[sym]
                    self.assertEqual(kind, r["kind"], f"{sym} at {w}px")
                    self.assertEqual(legs, r["legs"][0], f"{sym} legs at {w}px")
                    self.assertEqual([collect, lose], r["money"][:2], f"{sym} dollars at {w}px")
                self.assertEqual("Sell 172 call · Buy 180 call", by["AMD"]["legs"][1],
                                 "the condor's call side is missing")
                self.assertNotEqual(by["GOOGL"]["color"], by["MSFT"]["color"],
                                    "a put spread and a call spread wear the same colour")
                if w < 900:
                    self.assertLessEqual(max(r["past"] for r in rows), 1,
                                         "a row runs off the phone's screen")
                else:
                    self.assertTrue(all(r["expLines"] <= 1 for r in rows),
                                    "the expiry wrapped onto more than one line")
            finally:
                self._close(handles)

    def test_the_options_hotlist_reads_at_a_glance(self):
        """v5.36: the market's hottest contracts with how they printed, and
        UW's unusually expensive and cheap options, one tap apart; the
        watchlist filter; nothing runs off a phone."""
        hl = hotlist_payload()
        for w, h in ((1440, 900), (440, 956)):
            geo, errors, handles = self._measure(w, h, tab="hotlist", hotlist=hl)
            page = handles[2]
            try:
                self.assertFalse(errors, f"page errors at {w}px: {errors[:3]}")
                page.wait_for_selector(".hl-list .sb-row", timeout=15000)
                read = """(() => { const c = document.querySelector('.hl-card'), cr = c.getBoundingClientRect();
                  return {rows: [...c.querySelectorAll('.hl-list > .sb-row')].map(li => ({
                            sym: li.querySelector('.sb-sym').innerText.trim(),
                            tags: [...li.querySelectorAll('.sb-tag')].map(t => t.innerText.trim()),
                            text: li.querySelector('.sb-text').innerText.trim(),
                            past: Math.round(li.getBoundingClientRect().right - cr.right)})),
                          btns: Math.round(Math.max(...[...c.querySelectorAll('.lv-seg-btn')].map(b => b.getBoundingClientRect().right - cr.right))),
                          over: Math.max(0, document.querySelector('.main').scrollWidth - document.querySelector('.main').clientWidth)}; })()"""
                got = page.evaluate(read)
                self.assertEqual(["NVDA", "TSLA", "AAPL"], [r["sym"] for r in got["rows"]])
                self.assertEqual(["BOUGHT puts"], got["rows"][0]["tags"])
                self.assertEqual(["SOLD calls", "★ Watchlist"], got["rows"][2]["tags"])
                self.assertEqual(hl["hottest"][0]["text"], got["rows"][0]["text"])
                self.assertLessEqual(max(r["past"] for r in got["rows"]), 1, f"a row runs off at {w}px")
                self.assertLessEqual(got["btns"], 1, f"a button runs off at {w}px")
                self.assertLessEqual(got["over"], 2)
                page.click(".hl-view .lv-seg-btn:nth-child(2)")
                page.wait_for_timeout(150)
                got = page.evaluate(read)
                self.assertEqual(["PLTR", "IOVA", "BBBY"], [r["sym"] for r in got["rows"]])
                self.assertEqual(["EXPENSIVE"], got["rows"][0]["tags"])
                page.click(".hl-view .lv-seg-btn:nth-child(1)")
                page.click(".sb-bar > .lv-seg:not(.hl-view) .lv-seg-btn:nth-child(2)")
                page.wait_for_timeout(150)
                self.assertEqual(["AAPL"], [r["sym"] for r in page.evaluate(read)["rows"]], "the watchlist filter")
            finally:
                self._close(handles)

    def test_insider_and_congress_buying_reads_at_a_glance(self):
        """v5.34. Jerry: a market-wide feed of insider and Congress buying.
        Stocks on both lists come first; the insider list is ranked by how
        many different people bought, each row tagged when it is a cluster,
        when the boss bought, when it is on his watchlist; Congress is one
        tap away; the watchlist filter is one tap. Nothing runs off a phone."""
        b = buyers_payload()
        for w, h in ((1440, 900), (440, 956)):
            geo, errors, handles = self._measure(w, h, tab="buyers", buyers=b)
            page = handles[2]
            try:
                self.assertFalse(errors, f"page errors at {w}px: {errors[:3]}")
                page.wait_for_selector(".sb-insiders .sb-row", timeout=15000)
                read = """(() => {
                  const c = document.querySelector('.sb-card'), cr = c.getBoundingClientRect();
                  const rows = sel => [...c.querySelectorAll(sel + ' > .sb-row')].map(li => ({
                    sym: li.querySelector('.sb-sym').innerText.trim(),
                    tags: [...li.querySelectorAll('.sb-tag')].map(t => t.innerText.trim()),
                    text: li.querySelector('.sb-text').innerText.trim(),
                    past: Math.round(li.getBoundingClientRect().right - cr.right)}));
                  return {both: rows('.sb-both .sb-list'), ins: rows('.sb-insiders'), con: rows('.sb-congress'),
                          over: Math.max(0, document.querySelector('.main').scrollWidth - document.querySelector('.main').clientWidth)};
                })()"""
                got = page.evaluate(read)
                self.assertEqual(["ACME"], [r["sym"] for r in got["both"]])
                self.assertEqual(["ACME", "BIGCO"], [r["sym"] for r in got["ins"]])
                self.assertEqual(["3 insiders", "Boss bought"], got["ins"][0]["tags"])
                self.assertEqual(["★ Watchlist"], got["ins"][1]["tags"])
                self.assertEqual(b["insiders"][0]["text"], got["ins"][0]["text"])
                self.assertLessEqual(max(r["past"] for r in got["ins"] + got["both"]), 1, f"a row runs off at {w}px")
                self.assertLessEqual(got["over"], 2, f"the page scrolls sideways at {w}px")
                page.click(".sb-view .lv-seg-btn:nth-child(2)")
                page.wait_for_timeout(150)
                got = page.evaluate(read)
                self.assertEqual(["ACME", "MSFT"], [r["sym"] for r in got["con"]])
                page.click(".sb-bar .lv-seg-btn:nth-child(2)")
                page.wait_for_timeout(150)
                page.click(".sb-view .lv-seg-btn:nth-child(1)")
                page.wait_for_timeout(150)
                got = page.evaluate(read)
                self.assertEqual(["BIGCO"], [r["sym"] for r in got["ins"]], "the watchlist filter")
                self.assertEqual([], got["both"])
            finally:
                self._close(handles)

    def test_friday_shows_the_walls_into_expiry(self):
        """v5.36: the open-interest walls, max pain and the gamma magnet on
        the Friday screen, around the price; dark pool levels and the flip
        stay on the Big Money Map."""
        mm = money_map_payload()
        for w, h in ((1440, 900), (440, 956)):
            geo, errors, handles = self._measure(w, h, tab="friday", uw=mm)
            page = handles[2]
            try:
                self.assertFalse(errors, f"page errors at {w}px: {errors[:3]}")
                page.wait_for_selector(".fw-card .mm-ladder", timeout=15000)
                names = page.evaluate("[...document.querySelectorAll('.fw-card .mm-name')].map(e => e.innerText.trim())")
                self.assertIn("Price now", names)
                self.assertIn("Friday call OI", names[:names.index("Price now")])
                self.assertIn("Friday put OI", names[names.index("Price now"):])
                self.assertNotIn("Big call OI", names, "every-expiry OI is not a Friday wall (Codex, #423)")
                self.assertTrue(any(n.startswith("Max pain") for n in names))
                self.assertNotIn("Dark pool", names)
                self.assertNotIn("Gamma flip", names)
                past = page.evaluate("""(() => { const c = document.querySelector('.fw-card').getBoundingClientRect();
                  return Math.max(...[...document.querySelectorAll('.fw-card .mm-lv')].map(li => li.getBoundingClientRect().right - c.right)); })()""")
                self.assertLessEqual(past, 1, f"a wall runs off the card at {w}px")
            finally:
                self._close(handles)

    def test_the_big_money_map_reads_at_a_glance(self):
        """v5.33. Jerry upgraded Unusual Whales to API Basic: "figure out
        how to use my App for this features I may not have coded". The
        Big Money Map on the Flow tab shows what the plan unlocked: the
        levels around the price (highest first, the price itself in its
        place among them), what they mean to a seller, whether premium is
        rich, what opened overnight, and what insiders and Congress did.
        Drawn from the real module's answer; on a phone nothing runs off
        the card."""
        mm = money_map_payload()
        for w, h in ((1440, 900), (440, 956)):
            geo, errors, handles = self._measure(w, h, tab="flow", uw=mm)
            page = handles[2]
            try:
                self.assertFalse(errors, f"page errors at {w}px: {errors[:3]}")
                page.wait_for_selector(".mm-card .mm-ladder", timeout=15000)
                got = page.evaluate("""(() => {
                  const c = document.querySelector('.mm-card'), cr = c.getBoundingClientRect();
                  return {
                    title: c.querySelector('.card-title').innerText.trim(),
                    ladder: [...c.querySelectorAll('.mm-lv')].map(li => ({
                      px: li.querySelector('.mm-px').innerText.trim(),
                      name: li.querySelector('.mm-name').innerText.trim(),
                      past: Math.round(li.getBoundingClientRect().right - cr.right)})),
                    regime: (c.querySelector('.mm-regime') || {}).className || '',
                    seller: [...c.querySelectorAll('.mm-seller li')].map(l => l.innerText.trim()),
                    prem: [...c.querySelectorAll('.mm-verdict b')].map(b => b.innerText.trim()),
                    opened: [...c.querySelectorAll('.mm-lean')].map(b => b.innerText.trim()),
                    texts: c.innerText,
                    over: Math.max(0, document.querySelector('.main').scrollWidth - document.querySelector('.main').clientWidth),
                  }; })()""")
                self.assertEqual("Big Money Map · AAPL", got["title"])
                names = [r["name"] for r in got["ladder"]]
                want = [lv["label"] for lv in mm["levels"] if lv["price"] > mm["spot"]] + ["Price now"] + \
                       [lv["label"] for lv in mm["levels"] if lv["price"] <= mm["spot"]]
                self.assertEqual(want, names, f"the ladder at {w}px")
                self.assertIn("Call wall", names[:names.index("Price now")])
                self.assertIn("Put wall", names[names.index("Price now"):])
                self.assertIn("Big call OI", names, "v5.36: the open-interest walls are on the ladder")
                self.assertIn("mm-calm", got["regime"])
                self.assertEqual(2, len(got["seller"]))
                self.assertTrue(got["seller"][0].startswith("Selling puts"))
                self.assertEqual(["RICH", "UNDERPRICED"], got["prem"], "premium, then the earnings verdict (v5.36)")
                self.assertEqual(["▲ Bullish", "▲ Bullish"], got["opened"][:2])
                for s in (mm["insiders"]["text"], mm["congress"]["text"], mm["premium"]["text"],
                          mm["earnings"]["text"], mm["seasonality"]["text"], mm["squeeze"]["text"],
                          mm["fda"][0]["text"]):
                    self.assertIn(s, got["texts"])
                # v5.36: warnings come before everything else on the card.
                order = page.evaluate("""(() => { const c = document.querySelector('.mm-card');
                  const y = s => { const e = c.querySelector(s); return e ? e.getBoundingClientRect().top : null; };
                  return {warn: y('.mm-warn'), ladder: y('.mm-ladder')}; })()""")
                self.assertLess(order["warn"], order["ladder"], "the FDA and squeeze warnings lead the card")
                self.assertLessEqual(max(r["past"] for r in got["ladder"]), 1, f"a level runs off the card at {w}px")
                self.assertLessEqual(got["over"], 2, f"the page scrolls sideways at {w}px")
            finally:
                self._close(handles)

    def _lists_show_the_group(self, page, gainers, w):
        """v5.32. Jerry: "Since we have the empty space between Price and
        Percentage, lets put the Tag of the stock. This way if I see the
        same tag in the list, I can quickly see what sector is doing what."
        Each row names its group (his tag, else the sector); a group on the
        list more than once is coloured and counted above the table; the
        Day column that repeated the gainers' own number is gone."""
        if w <= 900:
            page.click(".lv-view .lv-seg-btn:nth-child(2)")
            page.wait_for_timeout(200)
        got = page.evaluate("""(() => ({
          head: [...document.querySelectorAll('.lv-rtable thead th')].map(t => t.innerText.trim().toLowerCase()),
          rows: [...document.querySelectorAll('.lv-rtable tbody tr')].map(tr => {
            const g = tr.querySelector('.lv-grp-col > *');
            return {sym: tr.querySelector('.lv-sym').innerText.trim(), group: g.innerText.trim(),
                    colour: (g.className.match(/lv-grp-(\\d)/) || [])[1] || null}; }),
          chips: [...document.querySelectorAll('.lv-groups .lv-grp')].map(b => b.innerText.replace(/\\s+/g, ' ').trim()),
        }))()""")
        short = {"Technology": "Tech", "Basic Materials": "Materials",
                 "Consumer Cyclical": "Consumer", "Communication Services": "Comms"}
        want = {r["symbol"]: (r.get("tag") or short.get(r.get("sector") or "", r.get("sector")) or "—")
                for r in gainers}
        self.assertEqual(["#", "symbol", "price", "group", "gainers"], got["head"],
                         f"the Group column sits after Price and the repeated Day column is gone at {w}px")
        self.assertEqual(want, {r["sym"]: r["group"] for r in got["rows"]}, f"group labels at {w}px")
        seen = [r["group"] for r in got["rows"]]
        for r in got["rows"]:
            if seen.count(r["group"]) > 1 and r["group"] != "—":
                self.assertIsNotNone(r["colour"], f"{r['sym']}'s repeated group is not coloured")
            else:
                self.assertIsNone(r["colour"], f"{r['sym']}'s one-off group is coloured like a cluster")
        ai = [r["colour"] for r in got["rows"] if r["group"] == "AI"]
        self.assertEqual(2, len(ai), got)
        self.assertEqual(1, len(set(ai)), "one group, one colour")
        self.assertEqual(["AI 2"], got["chips"])
        if w > 900:
            page.click(".lv-groups .lv-grp")
            page.wait_for_timeout(150)
            only = page.evaluate("[...document.querySelectorAll('.lv-rtable .lv-sym')].map(b => b.innerText.trim())")
            self.assertEqual(sorted(s for s, g in want.items() if g == "AI"), sorted(only), "tapping a group shows only it")
            page.click(".lv-groups .lv-grp")
            page.wait_for_timeout(150)
            self.assertEqual(len(gainers), page.evaluate("document.querySelectorAll('.lv-rtable tbody tr').length"))
        else:
            page.click(".lv-view .lv-seg-btn:nth-child(1)")
            page.wait_for_timeout(200)

    def test_when_to_sell_on_the_live_scanner(self):
        """v5.38. Jerry: "Add When to sell to the Live Scanner too." The
        week's triggers for the regime-table stocks, from the real engine:
        tapped first, then the nearest, with the price, the trigger and how
        far to go; at the top of the side column on a wide screen, a third
        view on a phone."""
        live = live_payload()
        sell = live["snapshot"]["sell"]
        self.assertEqual("NVDA", sell["rows"][0]["symbol"])
        self.assertEqual("tapped", sell["rows"][0]["status"])
        self.assertTrue(any(a["setup_id"] == "sell_trigger_tap" and a["symbol"] == "NVDA"
                            for a in live["snapshot"]["alerts"]), "the tap is an alert too")
        for w, h in ((1440, 900), (440, 956)):
            geo, errors, handles = self._measure(w, h, tab="live", live=live)
            page = handles[2]
            try:
                self.assertFalse(errors, f"page errors at {w}px: {errors[:3]}")
                page.wait_for_selector(".lv-alert", timeout=15000)
                if w <= 900:
                    self.assertFalse(page.evaluate("!!document.querySelector('.lv-sell').offsetParent"),
                                     "on a phone it waits behind its own button")
                    page.click(".lv-view .lv-seg-btn:nth-child(3)")
                    page.wait_for_timeout(200)
                got = page.evaluate("""(() => {
                  const c = document.querySelector('.lv-sell'), card = document.querySelector('.lv-card');
                  const rows = [...c.querySelectorAll('tbody tr')].map(tr => ({
                    sym: tr.querySelector('.lv-sym').innerText.trim(),
                    status: tr.querySelector('.lv-sell-st').innerText.trim(),
                    text: tr.innerText}));
                  const m = document.querySelector('.main');
                  return {rows, head: c.querySelector('.lv-sell-head').innerText,
                          visible: !!c.offsetParent,
                          feed: !!document.querySelector('.lv-feed').offsetParent,
                          lists: !!document.querySelector('.lv-ranks').offsetParent,
                          past: Math.round(c.getBoundingClientRect().right - card.getBoundingClientRect().right),
                          tableOver: Math.round(c.querySelector('table').getBoundingClientRect().right - c.getBoundingClientRect().right),
                          scroll: Math.max(0, m.scrollWidth - m.clientWidth),
                          font: getComputedStyle(c.querySelector('.lv-sell-sum')).fontFamily}; })()""")
                self.assertTrue(got["visible"])
                self.assertEqual([r["symbol"] for r in sell["rows"]], [r["sym"] for r in got["rows"]])
                self.assertTrue(got["rows"][0]["status"].startswith("Tapped"))
                self.assertIn("1 tapped", got["head"])
                meta = [r for r in sell["rows"] if r["symbol"] == "META"][0]
                self.assertIn(f"${meta['trigger_price']:.2f}", [r for r in got["rows"] if r["sym"] == "META"][0]["text"])
                self.assertIn("No trigger yet", page.evaluate("document.querySelector('.lv-sell').innerText") if sell["missing"] else "No trigger yet")
                self.assertNotIn("Mono", got["font"], "the section reads in the body font, not the side label's mono")
                self.assertLessEqual(got["past"], 1, f"the section runs off the card at {w}px")
                self.assertLessEqual(got["tableOver"], 1, f"the table runs out of its box at {w}px")
                self.assertLessEqual(got["scroll"], 2, f"the page scrolls sideways at {w}px")
                if w <= 900:
                    self.assertFalse(got["feed"], "the When to sell view replaces the feed")
                    self.assertFalse(got["lists"], "and the lists")
                else:
                    self.assertTrue(got["feed"] and got["lists"], "on a wide screen everything shows")
            finally:
                self._close(handles)

    def test_shorted_high_debt_stocks_on_the_live_scanner(self):
        """v5.41. Jerry: "Show high debt stocks being shorted on Live
        Scanner." The list from the real engine: the stock whose shorts just
        piled in first, then the most shorted, with today's live move; under
        When to sell on a wide screen, a fourth view on a phone whose four
        buttons stay on one line."""
        live = live_payload()
        sd = live["snapshot"]["short_debt"]
        self.assertEqual(["XE", "MOS", "META"], [r["symbol"] for r in sd["rows"]],
                         "alerted first, then High before Elevated")
        self.assertTrue(sd["rows"][0]["alert"])
        for w, h in ((1440, 900), (440, 956), (390, 844)):
            geo, errors, handles = self._measure(w, h, tab="live", live=live)
            page = handles[2]
            try:
                self.assertFalse(errors, f"page errors at {w}px: {errors[:3]}")
                page.wait_for_selector(".lv-alert", timeout=15000)
                if w <= 900:
                    seg = page.evaluate("""(() => { const v = document.querySelector('.lv-view');
                      const b = [...v.querySelectorAll('.lv-seg-btn')];
                      return {h: Math.round(v.getBoundingClientRect().height), n: b.length,
                              labels: b.map(x => x.innerText.trim()),
                              over: Math.max(0, ...b.map(x => Math.round(x.getBoundingClientRect().right - v.getBoundingClientRect().right)))}; })()""")
                    self.assertEqual(4, seg["n"], seg)
                    self.assertLessEqual(seg["h"], 44, f"the view buttons wrap at {w}px: {seg}")
                    self.assertLessEqual(seg["over"], 1, f"a view button runs off at {w}px: {seg}")
                    self.assertTrue(seg["labels"][3].startswith("Shorted (3)"), seg)
                    self.assertFalse(page.evaluate("!!document.querySelector('.lv-shorted').offsetParent"))
                    page.click(".lv-view .lv-seg-btn:nth-child(4)")
                    page.wait_for_timeout(200)
                got = page.evaluate("""(() => {
                  const c = document.querySelector('.lv-shorted'), card = document.querySelector('.lv-card');
                  const m = document.querySelector('.main');
                  return {visible: !!c.offsetParent, head: c.querySelector('.lv-sell-head').innerText,
                          rows: [...c.querySelectorAll('tbody tr')].map(tr => ({
                            sym: tr.querySelector('.lv-sym').innerText.trim(), text: tr.innerText,
                            piling: tr.classList.contains('lv-short-piling')})),
                          feed: !!document.querySelector('.lv-feed').offsetParent,
                          sell: !!document.querySelector('.lv-sell:not(.lv-shorted)').offsetParent,
                          past: Math.round(c.getBoundingClientRect().right - card.getBoundingClientRect().right),
                          tableOver: Math.round(c.querySelector('table').getBoundingClientRect().right - c.getBoundingClientRect().right),
                          scroll: Math.max(0, m.scrollWidth - m.clientWidth)}; })()""")
                self.assertTrue(got["visible"])
                self.assertEqual(["XE", "MOS", "META"], [r["sym"] for r in got["rows"]])
                self.assertTrue(got["rows"][0]["piling"], "the stock whose shorts just piled in is marked")
                self.assertIn("piling in", got["rows"][0]["text"])
                self.assertIn("1 WITH SHORTS PILING IN", got["head"].upper())
                self.assertIn("High", got["rows"][0]["text"])
                self.assertLessEqual(got["past"], 1, f"the list runs off the card at {w}px")
                self.assertLessEqual(got["tableOver"], 1, f"the table runs out of its box at {w}px")
                self.assertLessEqual(got["scroll"], 2, f"the page scrolls sideways at {w}px")
                if w <= 900:
                    self.assertFalse(got["feed"] or got["sell"], "the Shorted view is the list alone")
                else:
                    self.assertTrue(got["feed"] and got["sell"], "on a wide screen it sits under When to sell")
            finally:
                self._close(handles)

    def test_the_live_scanner_reads_at_a_glance(self):
        """v5.29. Jerry, with three screenshots of an open-source day-trading
        scanner: "I would love to add this idea to my app but make it 100x
        better." The screen is drawn from the REAL engine (live_payload()
        walks live_scan through a morning of quotes), and what it must show
        is what makes it better than a feed: each alert says which way, the
        symbol, the setup and WHY in a sentence, and carries its setup's
        own graded record; the ranked lists beside it; the setups editable;
        Setup Check answering for a named stock; and on a phone every row
        fits the screen."""
        live = live_payload()
        for w, h in ((1440, 900), (440, 956)):
            geo, errors, handles = self._measure(w, h, tab="live", live=live)
            page = handles[2]
            try:
                self.assertFalse(errors, f"page errors at {w}px: {errors[:3]}")
                page.wait_for_selector(".lv-alert", timeout=15000)
                rows = page.evaluate("""(() => {
                  const card = document.querySelector('.lv-card');
                  const cr = card.getBoundingClientRect();
                  return [...card.querySelectorAll('.lv-alert')].map(li => ({
                    side: li.querySelector('.lv-side').innerText.trim(),
                    cls: li.className,
                    sym: li.querySelector('.lv-sym').innerText.trim(),
                    setup: li.querySelector('.lv-setup').innerText.trim(),
                    why: li.querySelector('.lv-why').innerText.trim(),
                    rec: li.querySelector('.lv-rec').innerText.trim(),
                    past: Math.max(0, li.getBoundingClientRect().right - cr.right),
                  })); })()""")
                snap = live["snapshot"]
                self.assertEqual(len(snap["alerts"]), len(rows), f"alerts drawn at {w}px")
                for r, a in zip(rows, snap["alerts"]):
                    # The arrow always; the word only where there is room
                    # (v5.30: a phone shows ▲/▼ and the stripe colour).
                    self.assertIn("▲" if a["side"] == "long" else "▼", r["side"])
                    self.assertIn("lv-long" if a["side"] == "long" else "lv-short", r["cls"])
                    if w > 900:
                        self.assertIn("LONG" if a["side"] == "long" else "SHORT", r["side"])
                    self.assertEqual(a["symbol"], r["sym"])
                    self.assertEqual(a["setup"], r["setup"])
                    self.assertEqual(a["why"], r["why"], "the reason is the engine's sentence")
                    self.assertTrue(r["rec"], "every alert carries its setup's record")
                self.assertLessEqual(max(r["past"] for r in rows), 1, f"an alert runs off the card at {w}px")
                ranked = page.evaluate("document.querySelectorAll('.lv-rtable tbody tr').length")
                self.assertEqual(len(snap["rankings"]["gainers"]), ranked, "the gainers list")
                self._lists_show_the_group(page, snap["rankings"]["gainers"], w)
                over = page.evaluate("""(() => { const m = document.querySelector('.main');
                  return Math.max(0, m.scrollWidth - m.clientWidth); })()""")
                self.assertLessEqual(over, 2, f"the page scrolls {over}px sideways at {w}px")
                if w > 900:
                    page.click(".lv-toolbar .research-run-btn")
                    page.wait_for_selector(".lv-ed-item", timeout=8000)
                    n = page.evaluate("document.querySelectorAll('.lv-ed-item').length")
                    self.assertEqual(len(live["setups"]["setups"]), n, "every setup is listed to edit")
                    page.click(".lv-x")
                    page.click(".lv-toolbar .lv-check-btn")
                    page.fill(".lv-check-form input", "NVDA")
                    page.click(".lv-check-form button")
                    page.wait_for_selector(".lv-check-row", timeout=8000)
                    verdicts = page.evaluate("""[...document.querySelectorAll('.lv-check-verdict')]
                                                .map(v => v.innerText.trim())""")
                    # Fired, then live, then stopped by a condition, then idle (v5.30).
                    order = {"fired": 0, "live_blocked": 1, "live": 1, "blocked": 2,
                             "idle": 3, "session": 4, "off": 5}
                    rank = lambda r: order[r["status"]]
                    self.assertEqual([r["verdict"] for r in sorted(live["check"]["setups"], key=rank)],
                                     verdicts)
                else:
                    # v5.30 — Jerry: "Optimize the Live Scanner for my phone
                    # too." Before: the first alert 216px down a 408px
                    # workspace, 119px per alert, the lists 2,167px down.
                    ph = page.evaluate("""(() => {
                      const m = document.querySelector('.main'), mt = m.getBoundingClientRect().top;
                      const a = document.querySelector('.lv-alert');
                      return {first: Math.round(a.getBoundingClientRect().top - mt),
                              h: Math.round(a.getBoundingClientRect().height),
                              head: Math.round(document.querySelector('.lv-card .card-head').getBoundingClientRect().height)}; })()""")
                    self.assertLessEqual(ph["first"], 160, f"the first alert starts {ph['first']}px down")
                    self.assertLessEqual(ph["h"], 100, f"an alert is {ph['h']}px tall on a phone")
                    self.assertLessEqual(ph["head"], 50, f"the header is {ph['head']}px on a phone")
                    page.click(".lv-view .lv-seg-btn:nth-child(2)")
                    page.wait_for_timeout(200)
                    li = page.evaluate("""(() => {
                      const m = document.querySelector('.main'), mt = m.getBoundingClientRect().top;
                      // The lists begin with the group summary when there is one (v5.32).
                      const first = document.querySelector('.lv-groups') || document.querySelector('.lv-rtable');
                      return {table: Math.round(first.getBoundingClientRect().top - mt),
                              strip: Math.round((document.querySelector('.lv-groups') || {getBoundingClientRect: () => ({height: 0})}).getBoundingClientRect().height),
                              seg: Math.round(document.querySelector('.lv-ranks .lv-seg').getBoundingClientRect().height),
                              feed: !!document.querySelector('.lv-feed').offsetParent}; })()""")
                    self.assertLessEqual(li["table"], 160, f"the lists start {li['table']}px down after one tap")
                    self.assertLessEqual(li["seg"], 44, "the list buttons are one row, not four")
                    self.assertLessEqual(li["strip"], 36, "the group summary is one row on a phone")
                    self.assertFalse(li["feed"], "Lists shows the lists instead of the feed")
                    fit = page.evaluate("""(() => {
                      const t = document.querySelector('.lv-rtable'), c = document.querySelector('.lv-ranks');
                      return {over: Math.round(t.getBoundingClientRect().right - c.getBoundingClientRect().right),
                              chip: Math.round(document.querySelector('.lv-rtable .lv-grp').getBoundingClientRect().width)}; })()""")
                    self.assertLessEqual(fit["over"], 1, f"the lists run {fit['over']}px off the screen with the Group column")
                    self.assertGreaterEqual(fit["chip"], 20, "the group label is squeezed to nothing on a phone")
            finally:
                self._close(handles)
        # Before the bell the list to show is the pre-market one, even though
        # the screen mounted before the first answer said so (Codex, #416).
        import copy as _copy
        pre = _copy.deepcopy(live)
        pre["snapshot"]["phase"] = "pre"
        pre["snapshot"]["rankings"]["pm_gainers"] = pre["snapshot"]["rankings"]["gainers"]
        geo, errors, handles = self._measure(1440, 900, tab="live", live=pre)
        page = handles[2]
        try:
            page.wait_for_selector(".lv-rtable", timeout=15000)
            on = page.evaluate("document.querySelector('.lv-ranks .lv-seg-btn.on').innerText.trim()")
            self.assertEqual("Pre-market gainers", on)
        finally:
            self._close(handles)

    def test_friday_is_a_destination_with_its_expiry_on_it(self):
        """v5.24. Jerry: "Lets put anything that has to do with selling
        Friday options or 0DTE on Friday's on its own Tab called Friday. We
        can put it under Workspace." The head card answers WHEN — which
        Friday, how far out, whether today is the 0DTE day — which nothing
        answered before; the boards under it answer what to sell."""
        geo, errors, handles = self._measure(1600, 1000, timezone="America/New_York")
        page = handles[2]
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            tools = [t.strip() for t in page.evaluate(
                """[...document.querySelectorAll('.tab-bar .tab-btn')].map(b => b.textContent)""")]
            self.assertIn("Friday", tools, f"no Friday destination; the bar has {tools[:10]}")
            self.assertEqual(tools.index("Trade") + 1, tools.index("Friday"),
                             "Friday is not next to Trade in Workspace")
            self.assertNotIn("0DTE Juice", tools, "the 0DTE destination was duplicated, not moved")
            page.evaluate("""(() => { const b = [...document.querySelectorAll('.tab-bar .tab-btn')]
              .find(x => x.textContent.trim() === 'Friday'); if (b) b.click(); })()""")
            page.wait_for_timeout(3500)
            card = page.evaluate("""(() => { const c = document.querySelector('.fri-card');
              if (!c) return null;
              return {title: (c.querySelector('.card-title') || {}).textContent || '',
                      pills: [...c.querySelectorAll('.fri-pill')].map(p => p.textContent.trim())}; })()""")
            self.assertIsNotNone(card, "the Friday tab has no head card")
            self.assertIn("expire", card["title"].lower(),
                          f"the head card does not say when the weeklies expire: {card['title']!r}")
            self.assertEqual(3, len(card["pills"]), f"expected three facts, got {card['pills']}")
            # Friday, or Thursday when that Friday is a market holiday (v5.51).
            import market_calendar as mc
            import money_map
            from zoneinfo import ZoneInfo
            now = datetime.now(ZoneInfo("America/New_York"))
            day = now.date()
            exp = money_map.next_friday(day)
            if exp == day and now.hour >= 16:
                exp = money_map.next_friday(day + timedelta(days=1))
            self.assertTrue(mc.is_weekly_expiry(exp))
            self.assertIn(f"Expiry{exp:%a %b} {exp.day}", card["pills"], "the real weekly expiry")
            self.assertTrue(any(p.startswith("0DTE") for p in card["pills"]),
                            f"the card does not say whether today is 0DTE: {card['pills']}")
            titles = page.evaluate(
                """[...document.querySelectorAll('[data-tab="friday"] .card-title')]
                     .map(e => e.textContent.trim())""")
            self.assertGreaterEqual(len(titles), 3,
                                    f"the Friday tab carries only {titles} — the boards are missing")
        finally:
            self._close(handles)

    def test_a_saved_tab_order_naming_the_old_id_puts_friday_where_it_was(self):
        """Codex on #411. A tab order saved before v5.24 still names
        `juice`. The loader kept only ids it knows and appended the rest, so
        the old id was dropped and `friday` arrived LAST — the one
        destination this release is about, at the end of Workspace, for
        everyone who has ever dragged a tab. The default order hid it: this
        stubs a saved one, which is the only case that has the bug."""
        geo, errors, handles = self._measure(
            1600, 1000, timezone="America/New_York",
            tab_order=["trade", "juice", "discover", "analyze", "watchlist",
                       "manage", "journal", "ask"])
        page = handles[2]
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            tools = [t.strip() for t in page.evaluate(
                """[...document.querySelectorAll('.tab-bar .tab-btn')].map(b => b.textContent)""")]
            self.assertIn("Friday", tools, f"Friday is not on the bar: {tools[:10]}")
            self.assertEqual(tools.index("Trade") + 1, tools.index("Friday"),
                             f"Friday did not take the old destination's place: {tools[:10]}")
            self.assertNotIn("0DTE Juice", tools, "the old destination came back")
        finally:
            self._close(handles)

    def test_the_friday_tab_is_usable_on_a_phone(self):
        """v5.25. Jerry: "Optimize the Friday tab for my phone too."

        Measured at 440x956 before: the head card alone was 352px of a
        520px workspace, its three facts were stacked 2+1 by a 132px
        minimum width, and At the line — the tool the tab exists for —
        started below the fold. That is the v5.17 mistake repeated, where
        the market band stood in front of the first tool on Trade.

        What this pins is that the head card stays a head and does not
        become the screen, and that trimming it did not cost either
        warning: one of them is the reason a trade would be wrong."""
        geo, errors, handles = self._measure(
            440, 956, tab="friday", timezone="America/New_York")
        page = handles[2]
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            cards = page.evaluate("""(() => {
              const main = document.querySelector('.main');
              const mt = main.getBoundingClientRect().top;
              return [...document.querySelectorAll('[data-tab="friday"] .card')].map(c => ({
                title: ((c.querySelector('.card-title') || {}).textContent || '').trim(),
                top: Math.round(c.getBoundingClientRect().top - mt),
                h: Math.round(c.getBoundingClientRect().height)})); })()""")
            self.assertGreaterEqual(len(cards), 4,
                                    f"the Friday tab carries only {[c['title'][:28] for c in cards]}")
            head = cards[0]
            self.assertLessEqual(head["h"], 260,
                                 f"the head card is {head['h']}px of a phone workspace — it is the screen")
            self.assertLessEqual(cards[1]["top"], 300,
                                 f"the first tool starts {cards[1]['top']}px down; it is below the fold")
            pills = page.evaluate("""(() => {
              const ps = [...document.querySelectorAll('.fri-pill')];
              const tops = new Set(ps.map(p => Math.round(p.getBoundingClientRect().top)));
              return {n: ps.length, rows: tops.size,
                      clip: Math.max(0, ...ps.map(p => p.scrollWidth - p.clientWidth))}; })()""")
            self.assertEqual(3, pills["n"], "the three facts are not all there")
            self.assertEqual(1, pills["rows"], "the three facts wrapped onto two rows")
            self.assertEqual(0, pills["clip"], f"a fact is cut off by {pills['clip']}px")
            notes = page.evaluate(
                """[...document.querySelectorAll('.fri-card .fri-note')]
                     .filter(n => n.getBoundingClientRect().height > 0).length""")
            self.assertEqual(2, notes, f"{notes} of the two warnings survived the phone trim")
            # And nothing on the tab forces the workspace sideways.
            over = page.evaluate("""(() => { const m = document.querySelector('.main');
              return Math.max(0, m.scrollWidth - m.clientWidth); })()""")
            self.assertLessEqual(over, 2, f"the workspace scrolls {over}px sideways on the Friday tab")
        finally:
            self._close(handles)

    # One destination, measured the way a phone sees it. Each check is a
    # thing that went wrong on a real tab before v5.26 (see the test below).
    _PHONE_PROBE = r"""(tab) => {
      const main = document.querySelector('.main');
      const mr = main.getBoundingClientRect();
      const roots = [...document.querySelectorAll('.tab-panel[data-tab="' + tab + '"]')]
                      .filter(p => p.offsetParent);
      const shown = e => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
        return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
      // Inside something that scrolls sideways on purpose: a wide table's
      // wrapper, a chip strip. Those are allowed past the edge. A `hidden`
      // or `clip` ancestor is not: what it hides past the screen's edge is
      // not scrolled to, it is simply gone (Codex, #413).
      const scrolls = e => { for (let p = e.parentElement; p && p !== main; p = p.parentElement) {
          const o = getComputedStyle(p).overflowX;
          if (o === 'auto' || o === 'scroll') return true; }
        return false; };
      const name = e => String(e.className || e.tagName).slice(0, 30);
      const over = [], tiny = [], inputs = [], taps = [];
      for (const e of roots.flatMap(r => [...r.querySelectorAll('*')])) {
        if (!shown(e)) continue;
        const r = e.getBoundingClientRect(), cs = getComputedStyle(e);
        if (r.right > mr.right + 2 && !scrolls(e)) over.push(name(e) + ' +' + Math.round(r.right - mr.right));
        const own = [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
        if (own && parseFloat(cs.fontSize) < 10 && !e.closest('svg'))
          tiny.push(name(e) + ' ' + cs.fontSize + ' "' + e.textContent.trim().slice(0, 16) + '"');
        const field = (e.tagName === 'INPUT' && !['checkbox', 'radio', 'range', 'color', 'hidden'].includes(e.type))
                      || e.tagName === 'SELECT' || e.tagName === 'TEXTAREA';
        if (field && parseFloat(cs.fontSize) < 16) inputs.push(name(e) + ' ' + cs.fontSize);
        // Buttons only: a link written into a sentence is a line of text tall
        // on purpose, and the chart's attribution logo is TradingView's.
        const inline = e.matches('.fri-link, .su-blink, .sl-link');
        // Both ways: a 22px-wide ✕ is as hard to hit as a 22px-tall one.
        if (e.tagName === 'BUTTON' && !inline && (r.height < 30 || r.width < 30))
          taps.push(name(e) + ' ' + Math.round(r.width) + 'x' + Math.round(r.height) + ' "' + e.textContent.trim().slice(0, 16) + '"');
      }
      const uniq = a => [...new Set(a)];
      return {panels: roots.length, sideways: Math.max(0, main.scrollWidth - main.clientWidth),
              over: uniq(over).slice(0, 5), tiny: uniq(tiny).slice(0, 5),
              inputs: uniq(inputs).slice(0, 5), taps: uniq(taps).slice(0, 5)};
    }"""

    def test_every_destination_is_usable_on_a_phone(self):
        """v5.26. Jerry: "Optimize the rest of the tabs for my phone too."

        v5.25 fixed the Friday tab and its test only looked at the Friday
        tab, so the other twenty-nine went unmeasured. Swept before this
        release, at a 375px phone: Analyze scrolled 44px sideways, text
        boxes on ten tabs were under 16px (iPhone zooms the page in when
        one is tapped, and it does not zoom back out), buttons were as
        short as 12px, and Analyze alone had 35 kinds of text under 10px.

        The destinations are read off the page, not listed here, so a tab
        added later is measured without anyone remembering to add it — the
        very way the Friday card slipped through in v5.25. 375px is the
        narrowest iPhone still sold; Jerry's is 440, so it passes there too."""
        geo, errors, handles = self._measure(
            375, 812, tab="trade", timezone="America/New_York", safe_area=(47, 34))
        page = handles[2]
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            groups = page.evaluate("""[...document.querySelectorAll('.tab-bar .tab-grp')]
                                        .map(b => b.textContent.trim())""")
            self.assertGreaterEqual(len(groups), 4, f"the tab groups did not render: {groups}")
            seen, problems = [], []
            for grp in groups:
                page.evaluate("""(g) => [...document.querySelectorAll('.tab-bar .tab-grp')]
                                   .find(b => b.textContent.trim() === g).click()""", grp)
                page.wait_for_timeout(200)
                ids = page.evaluate("""[...document.querySelectorAll('.tab-bar button[data-tab]')]
                                         .filter(b => b.offsetParent).map(b => b.dataset.tab)""")
                for tid in ids:
                    if tid in seen:
                        continue
                    seen.append(tid)
                    page.evaluate("""(id) => document.querySelector(
                                       '.tab-bar button[data-tab="' + id + '"]').click()""", tid)
                    page.wait_for_timeout(1800)
                    m = page.evaluate(self._PHONE_PROBE, tid)
                    page.evaluate("document.querySelector('.main').scrollTop = 0")
                    where = f"{grp} › {tid}"
                    if not m["panels"]:
                        problems.append(f"{where}: nothing rendered")
                    if m["sideways"] > 2:
                        problems.append(f"{where}: the page scrolls {m['sideways']}px sideways")
                    for key, what in (("over", "past the right edge"),
                                      ("tiny", "text under 10px"),
                                      ("inputs", "a text box iPhone zooms into (under 16px)"),
                                      ("taps", "a button too small to tap (under 30px either way)")):
                        if m[key]:
                            problems.append(f"{where}: {what}: {m[key]}")
            self.assertGreaterEqual(len(seen), 25, f"only {len(seen)} destinations were reached: {seen}")
            self.assertFalse(problems, "\n" + "\n".join(problems))
        finally:
            self._close(handles)

    def test_which_friday_is_the_same_answer_in_every_timezone(self):
        """v5.25 (Codex on #412). The Friday head card and the timing card's
        expiry picker share this tab, and were computing Friday two
        different ways — so outside Eastern the header could name one Friday
        above a picker defaulted to another, and Watch would send the wrong
        expiry.

        The picker's own version was worse than that: it read the BROWSER's
        weekday and hour, then serialised through `toISOString()`, which is
        UTC. From 8pm Eastern the UTC date is already tomorrow, so it
        answered Saturday — in Eastern, on a correctly set clock, for anyone
        looking at the app in the evening. That is the 21:00 case below.

        One definition now, checked against a browser five hours west of the
        one it computes in."""
        for tz in ("America/New_York", "America/Los_Angeles", "Asia/Tokyo"):
            geo, errors, handles = self._measure(1440, 900, timezone=tz)
            page = handles[2]
            try:
                self.assertFalse(errors, f"page errors in {tz}: {errors[:3]}")
                got = page.evaluate("""(() => {
                  const at = (iso) => window.etNextFridayISO(new Date(iso));
                  return {
                    // Eastern is UTC-4 in September.
                    monMorning:  at('2026-09-21T13:00:00Z'),  // Mon 09:00 ET
                    friBefore:   at('2026-09-25T18:00:00Z'),  // Fri 14:00 ET
                    friAfter:    at('2026-09-25T20:30:00Z'),  // Fri 16:30 ET
                    thuEvening:  at('2026-09-25T01:00:00Z'),  // Thu 21:00 ET
                    satMorning:  at('2026-09-26T14:00:00Z'),  // Sat 10:00 ET
                  }; })()""")
            finally:
                self._close(handles)
            self.assertEqual("2026-09-25", got["monMorning"], f"Monday, in {tz}")
            self.assertEqual("2026-09-25", got["friBefore"],
                             f"Friday before the close is still this Friday, in {tz}")
            self.assertEqual("2026-10-02", got["friAfter"],
                             f"after Friday's close it is next week's, in {tz}")
            # The one the old code got wrong even in Eastern: 9pm ET Thursday
            # is already Friday in UTC, and it answered Saturday.
            self.assertEqual("2026-09-25", got["thuEvening"],
                             f"Thursday evening must still be this Friday, in {tz}")
            self.assertEqual("2026-10-02", got["satMorning"], f"Saturday, in {tz}")

    def test_the_phone_jump_control_is_a_picker_not_a_strip(self):
        """Seventeen chips with clipped labels in a horizontally scrolling row
        does not help you reach a panel near the bottom. The tool picker solved
        the same problem with a searchable sheet."""
        geo, errors, handles = self._measure(440, 956)
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            self.assertIsNotNone(
                geo["secnavOpen"],
                "no jump picker on a phone — the strip is still there")
            self.assertIsNone(
                geo["secnavRow"],
                "the phone is rendering the desktop chip strip as well")
            self.assertLessEqual(
                geo["secnavOpen"]["h"], 48,
                f"the picker is {geo['secnavOpen']['h']}px tall — it is one row")
        finally:
            self._close(handles)

    def test_the_workspace_gets_most_of_a_laptop_screen(self):
        # This is the load-bearing one. Before 340/900 = 38%, after 404/900 =
        # 45%, and the floor sits four points clear on both sides.
        self._check_workspace_share(1440, 900, 0.42)

    def test_the_workspace_gets_most_of_a_big_screen(self):
        # A sanity floor, not a tight regression line, and the comment says so
        # rather than the number pretending otherwise. This sandbox measures
        # 566/1117 = 51% while the LIVE deployment measures 521/1117 = 47% on
        # the same commit — real chart tiles and real rails are a few pixels
        # taller than stubbed ones, and the gap is about four points. A floor
        # set just under the sandbox reading would be a floor the running app
        # does not satisfy, which is how the first version of these numbers
        # went red on CI. So it sits under BOTH readings; the laptop check
        # above is the one that catches a regression.
        self._check_workspace_share(2152, 1117, 0.44)

    def _check_gutter(self, width, height):
        """The rails are fixed to the window edges and the content column is
        centred between them. Those are two independent sums, and when they
        disagree the difference shows up as a stripe of plain background
        between the inner rail and the first card — 34px of it at 2152x1117,
        and up to 88px on a 2560px monitor, because the content was capped at
        a hard-coded 1600px while the rails stopped growing at 190px. The cap
        is now derived from the rail width, so this measures the thing you
        can actually see: how much dead space is left over."""
        geo, errors, handles = self._measure(width, height)
        try:
            self.assertFalse(errors, f"page errors at {width}x{height}: {errors[:3]}")
            bar = geo["appbar"]
            self.assertIsNotNone(bar, f"the app bar is missing at {width}x{height}")
            for side, rail in (("left", geo["railL"]), ("right", geo["railR"])):
                self.assertIsNotNone(rail, f"the inner {side} rail is missing at "
                                           f"{width}x{height} — it should show above 2080px")
                # box() returns left and width, not a right edge.
                gap = (bar["l"] - (rail["l"] + rail["w"])) if side == "left" \
                    else (rail["l"] - (bar["l"] + bar["w"]))
                self.assertGreaterEqual(
                    gap, 0,
                    f"the content column runs UNDER the {side} rail at {width}x{height}")
                self.assertLessEqual(
                    gap, 20,
                    f"{gap}px of dead background between the {side} rail and the "
                    f"first card at {width}x{height} — the content column's width "
                    "no longer follows the rails'")
        finally:
            self._close(handles)

    def test_no_dead_band_between_the_rails_and_the_content(self):
        self._check_gutter(2152, 1117)

    def test_no_dead_band_on_a_monitor_wide_enough_to_cap_the_rails(self):
        # Past ~2400px the rails stop growing at 190px. This is the width where
        # a fixed 1600px content column left the most room unused.
        self._check_gutter(2560, 1400)

    def test_no_dead_band_on_a_4k_monitor(self):
        # The fix for the two widths above was first written with a second cap,
        # `min(2200px, …)`. Above 2988px that cap won over the subtraction, the
        # rails stayed at 190px, and the band came back at 438px a side — worse
        # than the 34px the fix was for. Neither of the checks above could see
        # it, because neither is wide enough to reach the crossover. This one
        # is: 3840 is a 4K monitor, and it is the width a cap fails at.
        self._check_gutter(3840, 1600)

    def test_the_frame_is_on_screen_on_a_laptop(self):
        self._check(1440, 900)

    def test_the_frame_is_on_screen_on_a_phone(self):
        self._check(440, 956)

    def test_the_frame_is_on_screen_in_landscape(self):
        self._check(956, 440)

    def test_the_nav_band_costs_the_workspace_column_not_the_sidebar(self):
        """The section switcher spanned BOTH columns at the foot of the top
        frame, so the sidebar started below it: about 130px of sidebar spent on
        a bar that only ever steers the workspace. Measured at 1900x1200 the
        sidebar was 695px tall to the workspace's 695.

        It now sits in the workspace's own column, over the thing it steers,
        and the sidebar begins level with it. The point of the move is that the
        workspace pays exactly what it paid before — the bar crossed the frame
        boundary, it did not take anything new — so this asserts both halves:
        the sidebar gained, and the workspace did not lose."""
        geo, errors, handles = self._measure(1900, 1200)
        try:
            self.assertFalse(errors, f"page errors: {errors[:3]}")
            self.assertEqual(10, geo["tiles"], "the ten charts are still there")
            bar, side, main = geo["tabbar"], geo["sidebar"], geo["main"]
            for name, box in (("section bar", bar), ("sidebar", side)):
                self.assertIsNotNone(box, f"the {name} is missing")
            # Aligned with the workspace, not with the window.
            self.assertEqual(
                main["l"], bar["l"],
                f"the section bar starts at x={bar['l']} and the workspace at "
                f"x={main['l']} — it is not over the thing it steers")
            self.assertLessEqual(
                abs(bar["w"] - main["w"]), 2,
                f"the section bar is {bar['w']}px wide over a {main['w']}px "
                "workspace — it is still spanning the sidebar")
            # The sidebar starts level with it rather than below it.
            self.assertLessEqual(
                abs(side["t"] - bar["t"]), 2,
                f"the sidebar starts at y={side['t']} and the bar at "
                f"y={bar['t']} — the sidebar is still paying for the bar")
            # And the workspace did not lose height to pay for that. The gain
            # is the bar's OWN height, whatever that is this version (100px
            # as four rows, ~29 as one) — pinning a number here pinned the
            # four rows.
            self.assertGreater(bar["h"], 0, "the section bar has no height")
            self.assertGreaterEqual(
                side["h"], main["h"] + bar["h"] - 2,
                f"the sidebar is {side['h']}px against a {main['h']}px "
                f"workspace and a {bar['h']}px bar — it did not gain the bar's height")
            self.assertGreaterEqual(
                main["h"], 600,
                f"the workspace is {main['h']}px tall at 1900x1200; it paid "
                "for the move it was supposed to be neutral on")
        finally:
            self._close(handles)

    # ── v5.10: the strike engine's panel, and the chain-order chart ──────
    def _sell_probe(self, width=1900, height=1200, payload=None):
        """Open Analyze with a real engine result behind it and read back
        what the panel actually drew."""
        pay = payload if payload is not None else sell_payload()
        geo, errs, handles = self._measure(width, height, tab="analyze",
                                           ticker_payload=pay)
        try:
            self.assertEqual(errs, [], f"the page threw while drawing: {errs[:2]}")
            return geo, pay
        finally:
            self._close(handles)

    def test_the_selling_panel_names_a_strike_instead_of_an_extreme(self):
        # The complaint this was built for: the panel used to headline the
        # worst weekly low of the lookback — a crash, not next Friday. It now
        # has to name a sell zone AND a specific strike, and the zone has to
        # sit far inside that extreme.
        geo, pay = self._sell_probe()
        w = geo["sell"]
        self.assertTrue(w["found"], "the weekly selling panel did not render")
        self.assertIn("SELL ZONE", w["text"].upper())
        plan = pay["sellPlan"]
        self.assertTrue(plan["ok"])
        for side in ("put", "call"):
            strike = plan[side]["pick"]["strike"]
            self.assertIn(f"{strike:,.2f}", w["text"],
                          f"the {side} strike the engine chose is not on screen")
        worst = min(r["low_return"] for r in pay["rows"])
        self.assertLess(abs(plan["band"]["zone"]["low"]["pct"]), abs(worst) * 0.75,
                        "the sell zone is as wide as the worst week in the lookback")

    def test_the_panel_says_in_words_what_it_is_recommending(self):
        # Jerry reads the page, not the tooltips. One plain sentence has to
        # carry the strike, the odds and the payoff without a hover.
        geo, pay = self._sell_probe()
        plain = geo["sell"]["plain"]
        self.assertTrue(plain, "the plain-English line is missing")
        self.assertIn("Sell the", plain)
        self.assertIn("closed", plain)
        self.assertIn("%", plain)

    def test_no_line_in_the_selling_panel_is_cut_off(self):
        # The day-of-week line used to be nowrap inside a column narrower
        # than the sentence, so "weekly HIGH already in: 100%" ran off the
        # end. Nothing in this card may overflow its own box.
        geo, _ = self._sell_probe()
        self.assertEqual(geo["sell"]["clipped"], [],
                         "text is running past the edge of its box")

    def test_the_selling_panel_survives_a_phone(self):
        geo, pay = self._sell_probe(width=440, height=956)
        self.assertTrue(geo["sell"]["found"])
        self.assertEqual(geo["sell"]["clipped"], [])
        self.assertLessEqual(geo["doc"]["scrollW"], 440 + 1,
                             "the panel pushed the page sideways on a phone")

    def test_the_chain_chart_puts_calls_left_and_puts_right(self):
        # Every option chain in the world is laid out this way. The chart had
        # them mirrored, so the eye had to translate on every glance.
        geo, _ = self._sell_probe()
        order = geo["oi"]["rowOrder"]
        self.assertEqual(order, ["call", "strike", "put"],
                         f"the chart is laid out {order}, not calls-left")

    def test_the_chart_names_the_busiest_strikes_without_scrolling(self):
        geo, pay = self._sell_probe()
        hot = geo["oi"]["hot"]
        self.assertTrue(hot, "the heaviest-strike strip did not render")
        self.assertIn("OPEN INTEREST", hot.upper())
        self.assertIn("VOLUME", hot.upper())
        self.assertIn("calls", hot)
        self.assertIn("puts", hot)

    def test_a_week_with_nothing_worth_selling_says_so(self):
        # A chain that only quotes strikes right at the money. Every one of
        # them is assigned far too often, so the honest answer is "don't",
        # and the panel has to give it rather than draw an empty column.
        pay = sell_payload(strikes=range(98, 103))
        plan = pay["sellPlan"]
        self.assertFalse(plan["ok"])
        self.assertIsNone(plan["put"]["pick"])
        geo, _ = self._sell_probe(payload=pay)
        text = geo["sell"]["text"]
        self.assertIn("SELL ZONE", text.upper())
        self.assertIn("worth selling", text)
        self.assertEqual(geo["sell"]["clipped"], [])

    def test_last_trades_are_never_shown_as_live_quotes(self):
        # v5.51: outside the session a feed can carry no bids at all. The
        # panel still answers, on last trades, and says what they are.
        pay = sell_payload(last_only=True)
        pick = pay["sellPlan"]["put"]["pick"]
        self.assertTrue(pick["quote_est"])
        for width, height in ((1900, 1200), (440, 956)):
            geo, _ = self._sell_probe(width=width, height=height, payload=pay)
            text = geo["sell"]["text"]
            self.assertIn("Not live quotes", text)
            self.assertIn("last trade, not a live quote", geo["sell"]["plain"])
            self.assertIn("not live", text.lower())
            self.assertNotIn("bid/mid", text.lower())
            self.assertEqual([], geo["sell"]["clipped"])

    def test_a_holiday_week_does_not_call_thursday_friday(self):
        # v5.51: December 31, 2026 is a Thursday, and that week's options end on it.
        pay = sell_payload()
        pay["expiration"], pay["expirations"] = "2026-12-31", ["2026-12-31"]
        geo, _ = self._sell_probe(payload=pay)
        self.assertIn("EXP THU 12/31", geo["sell"]["text"].upper())

    def test_a_payload_with_no_plan_still_draws_the_panel(self):
        # An old cached payload, or a symbol the engine cannot measure. The
        # panel falls back to range location and says so rather than vanishing.
        pay = sell_payload()
        pay.pop("sellPlan")
        geo, _ = self._sell_probe(payload=pay)
        self.assertTrue(geo["sell"]["found"], "the panel disappeared without a plan")
        self.assertIn("RANGE LOCATION", geo["sell"]["text"].upper())

    # ── v5.39: Debt & rates ───────────────────────────────────────────────
    def _debt_answer(self):
        """The card's answer from the REAL debt_risk.card: a CoreWeave-shaped
        profile and annual-report schedule, half of it due within two years."""
        import debt_risk as _dr
        import test_debt_risk as T
        row = _dr.row_fields(T.HEAVY, None, None)
        row["rate_move"], row["rate_r"] = -2.1, -0.16
        facts = T.facts_with(T._annual(T.M, "2025-12-31", "2026-02-20"),
                             quarters={**T._quarters("InterestExpenseDebt", [0.4e9] * 4),
                                       **T._quarters("OperatingIncomeLoss", [-0.1e9] * 4)})
        y = {"2025-10-10": 4.05, "2026-09-12": 4.96, "2026-10-13": 5.21}
        out = _dr.card("DELL", row, facts, y)
        out["on_watchlist"] = True
        return out

    def test_debt_and_rates_card(self):
        debt = self._debt_answer()
        for w, h in ((1900, 1200), (440, 956)):
            geo, errs, handles = self._measure(w, h, tab="analyze", ticker_payload=sell_payload(), debt=debt)
            page = handles[2]
            try:
                self.assertEqual(errs, [], f"the page threw at {w}px: {errs[:2]}")
                page.wait_for_selector(".dr-card .dr-verdict", timeout=15000)
                got = page.evaluate("""(() => {
                  const c = document.querySelector('.dr-card');
                  const clipped = [];
                  for (const e of c.querySelectorAll('*')) {
                    const cs = getComputedStyle(e);
                    if (cs.display === 'none' || cs.overflowX === 'hidden') continue;
                    if (e.scrollWidth > e.clientWidth + 1 && e.clientWidth > 0)
                      clipped.push(String(e.getAttribute('class') || e.tagName).split(' ')[0]);
                  }
                  const m = document.querySelector('.main');
                  return {text: c.innerText, verdict: c.querySelector('.dr-verdict b').innerText,
                          bars: c.querySelectorAll('.dr-wall:not(.dr-si) .dr-bar-row').length,
                          soon: c.querySelectorAll('.dr-wall:not(.dr-si) .dr-bar-row.soon').length,
                          clipped, scroll: Math.max(0, m.scrollWidth - m.clientWidth)}; })()""")
                self.assertEqual("Debt risk: High", got["verdict"])
                self.assertEqual(6, got["bars"], "next 12 months, years 2 to 5, after year 5")
                self.assertEqual(2, got["soon"], "the two due soonest are marked")
                page.wait_for_selector(".dr-si", timeout=8000)
                si = page.evaluate("""(() => { const s = document.querySelector('.dr-si');
                  return {text: s.innerText, bars: s.querySelectorAll('.dr-bar-row').length,
                          rises: s.querySelectorAll('.dr-bar-row.rise').length}; })()""")
                self.assertIn("Short interest, last 6 FINRA reports", si["text"])
                self.assertEqual(6, si["bars"])
                self.assertEqual(3, si["rises"], "the three rising reports are marked")
                self.assertIn("Shorts are piling into ORCL", si["text"], "the live alert sits on the card")
                for bit in ("$51.6B", "12.1x", "142%", "-$9.1B", "$1.6B", "loss", "19.2%",
                            "within two years", "-2.1%", "5.21%", "operating loss"):
                    self.assertIn(bit, got["text"], f"{bit!r} missing at {w}px")
                self.assertEqual([], got["clipped"], f"text runs out of its box at {w}px")
                self.assertLessEqual(got["scroll"], 2, f"the page scrolls sideways at {w}px")
            finally:
                self._close(handles)

    # v5.44 — the Trade chart's 2Y/5Y/10Y, and zoom that survives a refresh.
    _VISIBLE_YEARS = """() => { const el = document.querySelector('.tv-price-chart');
        const c = el && el.__chart; const r = c && c.timeScale().getVisibleRange();
        if (!r) return null;
        const t = (x) => typeof x === 'number' ? x * 1000 : typeof x === 'string' ? Date.parse(x)
                         : Date.UTC(x.year, x.month - 1, x.day);
        return (t(r.to) - t(r.from)) / 31557600000; }"""

    def test_the_trade_chart_reaches_back_two_five_and_ten_years(self):
        geo, errs, handles = self._measure(1440, 900, tab="trade", daily_history=True)
        page = handles[2]
        try:
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
            page.wait_for_function("() => { const e = document.querySelector('.tv-price-chart'); return e && e.__chart; }",
                                   timeout=20000)
            labels = page.evaluate("() => [...document.querySelectorAll('.chart-range button')].map(b => b.innerText.trim())")
            self.assertEqual(["30D", "60D", "120D", "250D", "2Y", "5Y", "10Y"], labels[:7])
            self.assertEqual([], self.daily_history_calls, "a year comes with the dashboard; nothing more is asked")

            page.click(".chart-range button:text-is('10Y')")
            page.wait_for_function("() => /10-year price/i.test(document.body.innerText)", timeout=10000)
            page.wait_for_function(f"() => ({self._VISIBLE_YEARS})() > 9.5", timeout=15000)
            self.assertEqual([10], self.daily_history_calls)

            # Zoom in to the last half year, then make the app render again
            # (the quote poll does this every 15 seconds): the zoom stays.
            page.evaluate("""() => { const c = document.querySelector('.tv-price-chart').__chart;
                const n = c.timeScale().getVisibleLogicalRange();
                c.timeScale().setVisibleLogicalRange({from: n.to - 126, to: n.to}); }""")
            page.wait_for_timeout(300)
            before = page.evaluate(f"({self._VISIBLE_YEARS})()")
            self.assertLess(before, 0.8)
            page.click("button.ma50")
            page.wait_for_timeout(800)
            page.click("button.ma50")
            page.wait_for_timeout(800)
            self.assertAlmostEqual(before, page.evaluate(f"({self._VISIBLE_YEARS})()"), places=2,
                                   msg="a re-render threw the zoom away")

            page.click(".chart-range button:text-is('2Y')")
            page.wait_for_function("() => /2-year price/i.test(document.body.innerText)", timeout=10000)
            page.wait_for_function(f"() => {{ const y = ({self._VISIBLE_YEARS})(); return y > 1.8 && y < 2.3; }}",
                                   timeout=15000)
            self.assertEqual([10, 2], self.daily_history_calls)

            page.click(".chart-range button:text-is('250D')")
            page.wait_for_function("() => /250 day price/i.test(document.body.innerText)", timeout=10000)
            self.assertEqual([10, 2], self.daily_history_calls, "the year it already has")
        finally:
            self._close(handles)

    def test_the_long_ranges_fit_a_phone_and_say_when_history_fails(self):
        geo, errs, handles = self._measure(390, 844, tab="trade", daily_history="error")
        page = handles[2]
        try:
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
            page.wait_for_selector(".chart-range button", timeout=20000)
            got = page.evaluate("""() => { const vw = window.innerWidth;
                const bad = [...document.querySelectorAll('.chart-range button')].filter(b => {
                  const r = b.getBoundingClientRect(); return r.width === 0 || r.left < -1 || r.right > vw + 1; })
                  .map(b => b.innerText);
                const m = document.querySelector('.main');
                return {bad, scroll: Math.max(0, m.scrollWidth - m.clientWidth)}; }""")
            self.assertEqual([], got["bad"], "a range button runs off a phone")
            self.assertLessEqual(got["scroll"], 2, "the page scrolls sideways")
            page.click(".chart-range button:text-is('10Y')")
            page.wait_for_selector(".chart-range-note", timeout=10000)
            page.wait_for_function("() => /Couldn't load 10 years/.test(document.querySelector('.chart-range-note').innerText)",
                                   timeout=10000)
            note = page.inner_text(".chart-range-note")
            self.assertIn("No daily history for AAPL.", note)
            self.assertIn("Showing the last year", note)
            self.assertEqual([], [e for e in errs])
        finally:
            self._close(handles)

    # v5.46 — the Trade chart in market cap.
    _CHART_PARTS = """() => { const el = document.querySelector('.tv-price-chart');
        const p = el && el.__parts && el.__parts(); if (!p || !p.main) return null;
        const day = (t) => typeof t === 'string' ? t : typeof t === 'number' ? new Date(t * 1000).toISOString().slice(0, 10)
                           : `${t.year}-${String(t.month).padStart(2, '0')}-${String(t.day).padStart(2, '0')}`;
        const strip = p.series.find(s => s.options().priceScaleId === 'shares');
        return {
          fmt: p.main.options().priceFormat.type, sample: p.main.priceFormatter().format(2.954e12),
          data: p.main.data().map(d => [day(d.time), d.close === undefined ? (d.value === undefined ? null : d.value) : d.close]),
          lines: p.lines.map(l => ({price: l.options().price, title: l.options().title})),
          strip: strip ? {type: strip.options().lineType, n: strip.data().filter(d => d.value !== undefined).length,
                          marks: strip.markers().length} : null,
          averages: p.series.filter(s => s.options().priceScaleId !== 'shares').map(s => s.options().priceFormat.type),
          volDays: p.vol.data().map(d => day(d.time)),
        }; }"""

    def test_the_trade_chart_draws_market_cap(self):
        hist = share_history_answer()
        geo, errs, handles = self._measure(1440, 900, tab="trade", daily_history=True, share_history=hist)
        page = handles[2]
        try:
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
            page.wait_for_function("() => { const e = document.querySelector('.tv-price-chart'); return e && e.__parts; }",
                                   timeout=20000)
            self.assertEqual(["Price", "Mkt cap"],
                             page.evaluate("() => [...document.querySelectorAll('.chart-mode button')].map(b => b.innerText.trim())"))
            self.assertEqual([], self.share_history_calls, "nothing is asked until market cap is picked")
            page.click(".chart-range button:text-is('10Y')")
            page.wait_for_function(f"() => ({self._VISIBLE_YEARS})() > 9.5", timeout=15000)
            page.click("button.ma50")
            price = page.evaluate(f"({self._CHART_PARTS})()")
            self.assertEqual("price", price["fmt"])
            calls = [l for l in price["lines"] if l["title"] == "call"]
            self.assertEqual(1, len(calls), f"the suggested call is drawn: {price['lines']}")
            strike = calls[0]["price"]
            # Zoomed to the last half year: switching to market cap keeps it.
            page.evaluate("""() => { const c = document.querySelector('.tv-price-chart').__chart;
                const n = c.timeScale().getVisibleLogicalRange();
                c.timeScale().setVisibleLogicalRange({from: n.to - 126, to: n.to}); }""")
            page.wait_for_timeout(300)
            zoom = page.evaluate(f"({self._VISIBLE_YEARS})()")

            page.click(".chart-mode button:text-is('Mkt cap')")
            page.wait_for_function("() => /10-year market cap/i.test(document.body.innerText)", timeout=10000)
            self.assertEqual(["AAPL"], self.share_history_calls)
            cap = page.evaluate(f"({self._CHART_PARTS})()")
            self.assertAlmostEqual(zoom, page.evaluate(f"({self._VISIBLE_YEARS})()"), places=2,
                                   msg="switching to market cap threw the zoom away")
            self.assertEqual("custom", cap["fmt"])
            self.assertEqual("$2.95T", cap["sample"], "the axis reads in trillions and billions")
            self.assertEqual(["custom"], cap["averages"], "the 50-day average is on the market cap too")

            # Each bar is that day's price times that day's filed count.
            bars = daily_history_answer(10)["daily"]
            by_day = dict(cap["data"])
            pts = hist["points"]
            for b in (bars[300], bars[1500], bars[-40]):
                d = b["date"][:10]
                shares = [p["shares"] for p in pts if p["as_of"] <= d][-1]
                self.assertAlmostEqual(b["close"] * shares, by_day[d], delta=b["close"] * shares * 1e-9, msg=d)
            early = bars[100]["date"][:10]
            self.assertIn(early, cap["volDays"], "a day before the first count keeps its place on the axis")
            self.assertIsNone(by_day.get(early), "and has no market cap")
            note = page.inner_text(".card:has(.chart-mode)")
            self.assertRegex(note, r"Market cap starts \w{3} \d+, \d{4}")

            # The suggested call, moved to what the company is worth there.
            lines = {l["title"]: l["price"] for l in cap["lines"]}
            title = f"call ${strike:.2f}"
            self.assertIn(title, lines, f"the call keeps its price in its label: {cap['lines']}")
            self.assertAlmostEqual(strike * pts[-1]["shares"], lines[title], delta=1)
            self.assertTrue(any(t.startswith("now $") for t in lines))

            # The shares strip: a step line with a dot at each filing.
            self.assertEqual(1, cap["strip"]["type"], "a step line")
            self.assertEqual(len(pts), cap["strip"]["marks"])
            readout = page.inner_text(".cap-readout")
            self.assertRegex(readout, r"Market cap \$[\d.]+[TB] = \$[\d.]+ × [\d.]+B shares · shares as of \w{3} \d+, \d{4} \(10-Q\)")
            self.assertIn("Shares outstanding", page.inner_text(".legend"))
            page.click(".cap-about summary")
            self.assertIn("0.4% more than the filing", page.inner_text(".cap-about"))
            # Hovering a bar shows its own sum.
            page.locator(".tv-price-chart").scroll_into_view_if_needed()
            box = page.locator(".tv-price-chart").bounding_box()
            page.mouse.move(box["x"] + box["width"] * 0.25, box["y"] + box["height"] * 0.3)
            page.mouse.move(box["x"] + box["width"] * 0.3, box["y"] + box["height"] * 0.3, steps=4)
            page.wait_for_timeout(300)
            self.assertNotEqual(readout, page.inner_text(".cap-readout"))
            self.assertEqual("cap", page.evaluate(
                "() => JSON.parse(localStorage.getItem('weeklyOptionsTimer.settings.v1')).chartMode"), "remembered")

            # Back to price: the same chart, as it was.
            page.click(".chart-mode button:text-is('Price')")
            page.wait_for_function("() => /10-year price/i.test(document.body.innerText)", timeout=10000)
            back = page.evaluate(f"({self._CHART_PARTS})()")
            self.assertEqual("price", back["fmt"])
            self.assertIsNone(back["strip"])
            self.assertEqual(sorted(l["title"] for l in price["lines"]), sorted(l["title"] for l in back["lines"]))
            self.assertEqual(0, page.locator(".cap-readout").count())

            # Prices that disagree with the unadjusted closes are not
            # multiplied: the 2-year bars here are a different series.
            page.click(".chart-mode button:text-is('Mkt cap')")
            page.click(".chart-range button:text-is('2Y')")
            page.wait_for_function("() => /Market cap is off for AAPL/.test(document.body.innerText)", timeout=15000)
            self.assertIn("2-year price", page.inner_text(".card:has(.chart-mode)").lower().replace("2-year price", "2-year price"))
            self.assertEqual("price", page.evaluate(f"({self._CHART_PARTS})()")["fmt"])
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    def test_a_filing_dot_is_where_its_count_begins(self):
        # Codex, #431: the chart draws a slice of the history. Here the
        # 10-year window opens part-way through a count filed before it:
        # its first bar is not a filing, and has no dot.
        hist = share_history_answer(first_after_days=30)
        geo, errs, handles = self._measure(1440, 900, tab="trade", daily_history=True, share_history=hist)
        page = handles[2]
        try:
            page.wait_for_function("() => { const e = document.querySelector('.tv-price-chart'); return e && e.__parts; }",
                                   timeout=20000)
            page.click(".chart-range button:text-is('10Y')")
            page.wait_for_function(f"() => ({self._VISIBLE_YEARS})() > 9.5", timeout=15000)
            page.click(".chart-mode button:text-is('Mkt cap')")
            page.wait_for_function("() => /10-year market cap/i.test(document.body.innerText)", timeout=10000)
            got = page.evaluate("""() => { const p = document.querySelector('.tv-price-chart').__parts();
                const day = (t) => typeof t === 'string' ? t : `${t.year}-${String(t.month).padStart(2, '0')}-${String(t.day).padStart(2, '0')}`;
                const strip = p.series.find(s => s.options().priceScaleId === 'shares');
                return {first: day(p.vol.data()[0].time), days: p.vol.data().map(d => day(d.time)),
                        marks: strip.markers().map(m => day(m.time))}; }""")
            first = got["first"]
            self.assertTrue(any(p["as_of"] < first for p in hist["points"]), "the window opens part-way through a count")
            self.assertNotIn(first, got["marks"], "the window's first bar is not a filing")
            want = [next(d for d in got["days"] if d >= p["as_of"]) for p in hist["points"] if p["as_of"] > first]
            self.assertEqual(want, got["marks"], "a dot on the first bar each count covers, and nowhere else")
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    # Codex, #431 (second review).
    _AVERAGES = """() => { const p = document.querySelector('.tv-price-chart').__parts();
        const day = (t) => typeof t === 'string' ? t : `${t.year}-${String(t.month).padStart(2, '0')}-${String(t.day).padStart(2, '0')}`;
        return {first: day(p.vol.data()[0].time),
                lines: p.series.filter(s => s.options().priceScaleId !== 'shares')
                               .map(s => ({color: s.options().color, n: s.data().length,
                                           first: s.data().length ? day(s.data()[0].time) : null}))}; }"""

    def test_averages_are_worked_out_before_the_window_is_cut(self):
        # The chart is handed the visible window. Averages worked out on it
        # lost MA200 at 120 days and MA50 at 30, and started late or wrong
        # at the left edge: they are worked out on the whole series.
        geo, errs, handles = self._measure(1440, 900, tab="trade", daily_history=True,
                                           share_history=share_history_answer(first_after_days=30))
        page = handles[2]
        try:
            page.wait_for_function("() => { const e = document.querySelector('.tv-price-chart'); return e && e.__parts; }",
                                   timeout=20000)
            page.click(".chart-range button:text-is('120D')")
            page.click("button.ma200")
            page.wait_for_timeout(800)
            got = page.evaluate(f"({self._AVERAGES})()")
            self.assertEqual(1, len(got["lines"]), f"MA200 is drawn on a 120-day price chart: {got}")
            self.assertEqual(got["first"], got["lines"][0]["first"], "from the window's first bar")
            page.click("button.ma200")
            page.click(".chart-range button:text-is('10Y')")
            page.wait_for_function(f"() => ({self._VISIBLE_YEARS})() > 9.5", timeout=15000)
            page.click(".chart-mode button:text-is('Mkt cap')")
            page.wait_for_function("() => /10-year market cap/i.test(document.body.innerText)", timeout=10000)
            page.click("button.ma50")
            page.wait_for_timeout(800)
            got = page.evaluate(f"({self._AVERAGES})()")
            self.assertEqual(1, len(got["lines"]))
            self.assertEqual(got["first"], got["lines"][0]["first"],
                             "the market cap's MA50 is warm at the window's first bar: its count began long before")
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    # v5.49 — RSI and the probability cone on the TradingView chart. The
    # toggles only ever reached the SVG fallback; on the chart Jerry sees
    # they did nothing.
    _STUDIES = """() => { const el = document.querySelector('.tv-price-chart');
        const p = el && el.__parts && el.__parts(); if (!p || !p.main) return null;
        const day = (t) => typeof t === 'string' ? t : typeof t === 'number' ? new Date(t * 1000).toISOString().slice(0, 10)
                           : `${t.year}-${String(t.month).padStart(2, '0')}-${String(t.day).padStart(2, '0')}`;
        const pts = (s) => s.data().filter(d => d.value !== undefined).map(d => [day(d.time), d.value]);
        const c = el.__chart, vis = c.timeScale().getVisibleRange();
        const volDays = p.vol.data().map(d => day(d.time));
        return {
          height: el.clientHeight, fmt: p.main.options().priceFormat.type,
          rsi: p.rsi ? pts(p.rsi) : null,
          rsiLines: p.rsi ? p.rsiLines.map(l => l.options().price) : [],
          rsiBand: p.rsi ? c.priceScale('rsi').options().scaleMargins : null,
          volBand: c.priceScale('vol').options().scaleMargins,
          cone: (p.cone || []).map(s => ({title: s.options().title, pts: pts(s)})),
          visTo: vis ? day(vis.to) : null,
          volDays, firstBar: volDays[0], lastBar: volDays[volDays.length - 1],
          closes: p.main.data().map(d => [day(d.time), d.close === undefined ? d.value : d.close]),
        }; }"""

    @staticmethod
    def _wilder(closes, n=14):
        """RSI14, Wilder's smoothing: what the chart is meant to draw."""
        out = [None] * len(closes)
        if len(closes) < n + 1:
            return out
        g = l = 0.0
        for i in range(1, n + 1):
            ch = closes[i] - closes[i - 1]
            if ch >= 0:
                g += ch
            else:
                l -= ch
        ag, al = g / n, l / n
        out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
        for i in range(n + 1, len(closes)):
            ch = closes[i] - closes[i - 1]
            ag = (ag * (n - 1) + (ch if ch > 0 else 0)) / n
            al = (al * (n - 1) + (-ch if ch < 0 else 0)) / n
            out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
        return out

    def _studies_ready(self, page, rsi, cone):
        page.wait_for_function(
            "([rsi, cone]) => { const e = document.querySelector('.tv-price-chart'); const p = e && e.__parts && e.__parts();"
            " return p && !!p.rsi === rsi && (p.cone || []).length === cone; }", arg=[rsi, cone], timeout=15000)
        page.wait_for_timeout(300)
        return page.evaluate(f"({self._STUDIES})()")

    def test_the_trade_chart_draws_rsi_and_the_cone(self):
        import math
        geo, errs, handles = self._measure(1440, 900, tab="trade", daily_history=True)
        page = handles[2]
        try:
            page.wait_for_function("() => { const e = document.querySelector('.tv-price-chart'); return e && e.__parts; }",
                                   timeout=20000)
            page.click(".chart-range button:text-is('120D')")
            off = self._studies_ready(page, False, 0)

            page.click("button.rsi")
            got = self._studies_ready(page, True, 0)
            vals = [v for _, v in got["rsi"]]
            self.assertTrue(vals and all(0 <= v <= 100 for v in vals), f"RSI runs 0 to 100: {vals[:5]}")
            self.assertEqual(got["firstBar"], got["rsi"][0][0],
                             "warm at the window's first bar: worked out on the whole series, then cut")
            self.assertEqual(got["lastBar"], got["rsi"][-1][0])
            self.assertEqual([70, 30], sorted(got["rsiLines"], reverse=True), "the 70 and 30 guides")
            self.assertGreater(got["height"], off["height"] + 80, "the chart grows to make room, as the SVG one does")
            self.assertLessEqual(1 - got["volBand"]["bottom"], got["rsiBand"]["top"],
                                 "the RSI has a band of its own, under the volume")

            page.click("button.cone")
            got = self._studies_ready(page, True, 4)
            cone = {c["title"]: c["pts"] for c in got["cone"]}
            self.assertEqual({"+2σ", "+1σ", "-1σ", "-2σ"}, set(cone))
            spot = cone["+1σ"][0][1]
            for title, pts in cone.items():
                self.assertEqual(got["lastBar"], pts[0][0], f"{title} starts at the last bar")
                self.assertAlmostEqual(spot, pts[0][1], places=6)
                self.assertGreater(pts[-1][0], got["lastBar"], f"{title} runs into the future")
                self.assertLessEqual(pts[-1][0], got["visTo"], f"and the chart shows where it ends")
            up1, up2, dn1, dn2 = (cone[t][-1][1] for t in ("+1σ", "+2σ", "-1σ", "-2σ"))
            self.assertTrue(up2 > up1 > spot > dn1 > dn2)
            self.assertAlmostEqual(math.log(up2 / spot), 2 * math.log(up1 / spot), places=9)
            self.assertAlmostEqual(math.log(dn1 / spot), -math.log(up1 / spot), places=9)
            self.assertAlmostEqual(math.log(dn2 / spot), -2 * math.log(up1 / spot), places=9)
            # It widens with the square root of time, counted in days from
            # today in New York (on a weekend the last bar is Friday's).
            d0 = date.fromisoformat(page.evaluate(
                "new Date().toLocaleDateString('en-CA', { timeZone: 'America/New_York' })"))
            d0 = max(d0, date.fromisoformat(got["lastBar"]))
            mid, end = cone["+1σ"][len(cone["+1σ"]) // 2], cone["+1σ"][-1]
            t_mid, t_end = ((date.fromisoformat(p[0]) - d0).days for p in (mid, end))
            self.assertAlmostEqual(math.log(mid[1] / spot) / math.log(end[1] / spot),
                                   math.sqrt(t_mid / t_end), places=9)

            page.click("button.rsi")
            page.click("button.cone")
            back = self._studies_ready(page, False, 0)
            self.assertEqual(off["height"], back["height"])
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    def test_rsi_and_the_cone_in_market_cap(self):
        hist = share_history_answer()
        geo, errs, handles = self._measure(1440, 900, tab="trade", daily_history=True, share_history=hist)
        page = handles[2]
        try:
            page.wait_for_function("() => { const e = document.querySelector('.tv-price-chart'); return e && e.__parts; }",
                                   timeout=20000)
            page.click(".chart-range button:text-is('10Y')")
            page.wait_for_function(f"() => ({self._VISIBLE_YEARS})() > 9.5", timeout=15000)
            page.click("button.rsi")
            page.click("button.cone")
            price = self._studies_ready(page, True, 4)
            page.click(".chart-mode button:text-is('Mkt cap')")
            page.wait_for_function("() => /10-year market cap/i.test(document.body.innerText)", timeout=10000)
            page.wait_for_function("() => document.querySelector('.tv-price-chart').__parts().main.options().priceFormat.type === 'custom'",
                                   timeout=10000)
            cap = self._studies_ready(page, True, 4)

            # The RSI of the market cap: Wilder over each unbroken stretch of
            # market caps, a day with no count ending one.
            caps, runs, run = dict(cap["closes"]), [], []
            for d in cap["volDays"]:
                if d in caps:
                    run.append(d)
                elif run:
                    runs.append(run)
                    run = []
            if run:
                runs.append(run)
            self.assertGreater(len(runs), 0)
            self.assertNotIn(cap["firstBar"], caps, "the window opens before the first count")
            want = []
            for r in runs:
                want += [(d, v) for d, v in zip(r, self._wilder([caps[d] for d in r])) if v is not None]
            self.assertEqual([d for d, _ in want], [d for d, _ in cap["rsi"]])
            for (d, a), (_, b) in zip(want, cap["rsi"]):
                self.assertAlmostEqual(a, b, delta=1e-6, msg=d)
            by_day = dict(price["rsi"])
            self.assertTrue(any(abs(by_day[d] - v) > 1e-6 for d, v in cap["rsi"] if d in by_day),
                            "a change in the share count moves the market cap's RSI, not the price's")

            # The cone is the price cone at today's share count.
            shares = hist["points"][-1]["shares"]
            pc = {c["title"]: c["pts"] for c in price["cone"]}
            for c in cap["cone"]:
                self.assertEqual([d for d, _ in pc[c["title"]]], [d for d, _ in c["pts"]])
                for (d, a), (_, b) in zip(pc[c["title"]], c["pts"]):
                    self.assertAlmostEqual(a * shares / b, 1.0, places=9, msg=f"{c['title']} {d}")
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    def test_no_cone_in_market_cap_without_a_current_count(self):
        # The newest count is too old to stand for today: the strike lines
        # are hidden in market cap, and so is the cone. The RSI needs no
        # count of today's and stays.
        hist = share_history_answer()
        cut = (date.today() - timedelta(days=260)).isoformat()
        pts = [p for p in hist["points"] if p["as_of"] <= cut]
        hist = dict(hist, points=pts, coverage={"from": pts[0]["as_of"], "to": pts[-1]["as_of"]},
                    latest={"as_of": pts[-1]["as_of"], "shares": pts[-1]["shares"], "form": "10-Q"})
        geo, errs, handles = self._measure(1440, 900, tab="trade", daily_history=True, share_history=hist)
        page = handles[2]
        try:
            page.wait_for_function("() => { const e = document.querySelector('.tv-price-chart'); return e && e.__parts; }",
                                   timeout=20000)
            page.click(".chart-range button:text-is('10Y')")
            page.wait_for_function(f"() => ({self._VISIBLE_YEARS})() > 9.5", timeout=15000)
            page.click("button.rsi")
            page.click("button.cone")
            self._studies_ready(page, True, 4)
            page.click(".chart-mode button:text-is('Mkt cap')")
            page.wait_for_function("() => /lines are hidden/.test(document.body.innerText)", timeout=10000)
            cap = self._studies_ready(page, True, 0)
            self.assertEqual("custom", cap["fmt"])
            self.assertTrue(cap["rsi"], "the RSI stays")
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    def test_a_partial_share_history_is_asked_again(self):
        # The server says "partial, retried in ten minutes" (a filing list
        # or the price check could not be had). The page asks again then,
        # rather than keeping the partial answer for as long as it is open.
        partial = dict(share_history_answer(), partial=True,
                       warnings=["SEC's list of filings could not be read just now, so a report missing from its "
                                 "summary data would be missed; retried in a few minutes."])
        ten_minutes = ("(() => { const st = window.setTimeout; window.setTimeout = (fn, ms, ...a) =>"
                       " st(fn, ms === 600000 ? 1500 : ms, ...a); })()")
        geo, errs, handles = self._measure(1440, 900, tab="trade", daily_history=True, init=ten_minutes,
                                           share_history=[partial, share_history_answer()])
        page = handles[2]
        try:
            page.wait_for_selector(".chart-mode button", timeout=20000)
            page.click(".chart-range button:text-is('10Y')")
            page.click(".chart-mode button:text-is('Mkt cap')")
            page.wait_for_function("() => /list of filings could not be read/.test(document.body.textContent)",
                                   timeout=15000)
            deadline = time.time() + 10
            while time.time() < deadline and len(self.share_history_calls) < 2:
                page.wait_for_timeout(250)
            self.assertEqual(2, len(self.share_history_calls), "asked again when the server said to")
            page.wait_for_function("() => !/list of filings could not be read/.test(document.body.textContent)",
                                   timeout=10000)
            page.wait_for_timeout(3000)
            self.assertEqual(2, len(self.share_history_calls), "and not again once it is whole")
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    # v5.47 — market cap on the Patterns swing chart and the 1-minute chart.
    _SWING_PARTS = """(sel) => { const el = document.querySelector(sel);
        const p = el && el.__parts && el.__parts(); if (!p || !p.main) return null;
        const day = (t) => typeof t === 'string' ? t : typeof t === 'number' ? t
                           : `${t.year}-${String(t.month).padStart(2, '0')}-${String(t.day).padStart(2, '0')}`;
        const strip = p.series.find(s => s.options().priceScaleId === 'shares');
        return {fmt: p.main.options().priceFormat.type,
                data: p.main.data().map(d => [day(d.time), d.close === undefined ? null : d.close]),
                levels: p.lines.map(l => ({price: l.options().price, title: l.options().title})),
                legs: p.series.filter(s => s !== strip).map(s => s.data().map(d => [day(d.time), d.value])),
                strip: strip ? strip.data().filter(d => d.value !== undefined).length : 0,
                vwap: p.vwap ? p.vwap.data().slice(0, 1).map(d => d.value) : null}; }"""

    def test_the_swing_chart_draws_market_cap(self):
        rows = swing_rows()
        sw = swings_answer(rows)
        hist = share_history_answer(first_after_days=30, bars=rows)
        pts = hist["points"]
        on = lambda d: [p["shares"] for p in pts if p["as_of"] <= d][-1]
        geo, errs, handles = self._measure(1440, 900, tab="patterns", swings=sw, share_history=hist)
        page = handles[2]
        try:
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
            page.wait_for_function("() => { const e = document.querySelector('.swing-chart'); return e && e.__parts; }",
                                   timeout=30000)
            self.assertEqual(["Price", "Mkt cap"], page.evaluate(
                "() => [...document.querySelectorAll('.swing-chart-mode button')].map(b => b.innerText.trim())"))
            price = page.evaluate(f"({self._SWING_PARTS})('.swing-chart')")
            self.assertEqual("price", price["fmt"])
            page.click(".swing-chart-mode button:text-is('Mkt cap')")
            page.wait_for_function("() => document.querySelector('.swing-chart').__parts().main.options().priceFormat.type === 'custom'",
                                   timeout=15000)
            cap = page.evaluate(f"({self._SWING_PARTS})('.swing-chart')")
            self.assertEqual(["AAPL"], self.share_history_calls)
            by_day = dict(cap["data"])
            for r in (rows[300], rows[1800], rows[-30]):
                d = r["date"][:10]
                self.assertAlmostEqual(r["close"] * on(d), by_day[d], delta=r["close"] * on(d) * 1e-9, msg=d)
            # A swing's two ends, each at its own day's count.
            leg = next(L for L in sw["zigzag_legs"] if L["start_date"] > pts[1]["as_of"] and L["major"])
            want = [[leg["start_date"], leg["start_price"] * on(leg["start_date"])],
                    [leg["end_date"], leg["end_price"] * on(leg["end_date"])]]
            drawn = [l for l in cap["legs"] if l and l[0][0] == leg["start_date"]]
            self.assertEqual(1, len(drawn), "the leg is drawn")
            for (d1, v1), (d2, v2) in zip(want, drawn[0]):
                self.assertEqual(d1, d2)
                self.assertAlmostEqual(v1, v2, delta=v1 * 1e-9)
            # The levels at today's count, their prices kept in the legend.
            now = sw["analysis"]["current_price"]
            self.assertTrue(any(abs(l["price"] - now * pts[-1]["shares"]) < 1 for l in cap["levels"]),
                            f"the 'now' line at today's count: {cap['levels']}")
            legend = page.inner_text(".swing-chart-legend")
            self.assertRegex(legend, r"now\s+\$[\d.,]+ · \$[\d.]+[TBM]")
            self.assertGreater(cap["strip"], 0, "the shares strip is drawn")
            self.assertRegex(page.inner_text(".swing-chart-block .cap-readout"),
                             r"Market cap \$[\d.]+[TBM] = \$[\d.]+ × [\d.]+B shares · shares as of")
            self.assertEqual("cap", page.evaluate(
                "() => JSON.parse(localStorage.getItem('weeklyOptionsTimer.settings.v1')).chartMode"),
                "one setting with the Trade chart")
            page.click(".swing-chart-mode button:text-is('Price')")
            page.wait_for_function("() => document.querySelector('.swing-chart').__parts().main.options().priceFormat.type === 'price'",
                                   timeout=10000)
            back = page.evaluate(f"({self._SWING_PARTS})('.swing-chart')")
            self.assertEqual(sorted(l["price"] for l in price["levels"]), sorted(l["price"] for l in back["levels"]))
            self.assertEqual(0, back["strip"])
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    def test_the_swing_legend_says_what_the_lines_say(self):
        # Codex, #432: a range in the legend gives both ends in market cap
        # too; and with no current count, the level lines are hidden and so
        # are their legend entries (the unfinished swing's caption stays).
        rows = swing_rows()
        sw = swings_answer(rows)
        hist = share_history_answer(first_after_days=30, bars=rows)
        geo, errs, handles = self._measure(1440, 900, tab="patterns", swings=sw, share_history=hist)
        page = handles[2]
        try:
            page.wait_for_function("() => { const e = document.querySelector('.swing-chart'); return e && e.__parts; }",
                                   timeout=30000)
            page.click(".swing-chart-mode button:text-is('Mkt cap')")
            page.wait_for_function("() => document.querySelector('.swing-chart').__parts().main.options().priceFormat.type === 'custom'",
                                   timeout=15000)
            legend = page.inner_text(".swing-chart-legend")
            self.assertRegex(legend, r"zone\s+\$[\d.,]+–\$[\d.,]+ · \$[\d.]+[TBM]–\$[\d.]+[TBM]",
                             "a range gives both ends in market cap")
        finally:
            self._close(handles)
        stale = dict(hist, points=[p for p in hist["points"] if p["as_of"] < (date.today() - timedelta(days=400)).isoformat()])
        stale["latest"] = dict(stale["points"][-1])
        geo, errs, handles = self._measure(1440, 900, tab="patterns", swings=sw, share_history=stale)
        page = handles[2]
        try:
            page.wait_for_function("() => { const e = document.querySelector('.swing-chart'); return e && e.__parts; }",
                                   timeout=30000)
            page.click(".swing-chart-mode button:text-is('Mkt cap')")
            page.wait_for_function("() => /lines are hidden/.test(document.body.innerText)", timeout=15000)
            got = page.evaluate(f"({self._SWING_PARTS})('.swing-chart')")
            self.assertEqual("custom", got["fmt"], "the past is still drawn in market cap")
            self.assertEqual([], got["levels"], "no level lines without a current count")
            legend = page.inner_text(".swing-chart-legend") if page.locator(".swing-chart-legend").count() else ""
            self.assertNotRegex(legend, r"\$", f"and no level prices in the legend: {legend!r}")
            self.assertIn("CURRENT", legend, "the unfinished swing's caption stays")
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    def test_the_swing_readout_is_redone_when_the_units_change(self):
        # Codex, #432: tap a candle on a phone (the crosshair stays where the
        # finger was), then switch to market cap: the readout must not read
        # the tapped bar's prices as market caps ("$0.13K").
        rows = swing_rows()
        geo, errs, handles = self._measure(390, 844, tab="patterns", swings=swings_answer(rows),
                                           share_history=share_history_answer(first_after_days=30, bars=rows))
        page = handles[2]
        try:
            page.wait_for_selector(".swing-chart-toggle", timeout=30000)
            page.click(".swing-chart-toggle")
            page.wait_for_function("() => { const e = document.querySelector('.swing-chart'); return e && e.__parts; }",
                                   timeout=30000)
            last = page.inner_text(".swing-chart-ohlc")
            page.locator(".swing-chart").scroll_into_view_if_needed()
            box = page.locator(".swing-chart").bounding_box()
            page.touchscreen.tap(box["x"] + box["width"] * 0.4, box["y"] + box["height"] * 0.4)
            page.wait_for_timeout(300)
            tapped = page.inner_text(".swing-chart-ohlc")
            self.assertNotEqual(last, tapped, "the tap put the crosshair on a bar")
            page.click(".swing-chart-mode button:text-is('Mkt cap')")
            page.wait_for_function("() => document.querySelector('.swing-chart').__parts().main.options().priceFormat.type === 'custom'",
                                   timeout=15000)
            page.wait_for_timeout(300)
            ro = page.inner_text(".swing-chart-ohlc")
            self.assertNotRegex(ro, r"\$[\d.]+K", f"a price read as a market cap: {ro!r}")
            self.assertRegex(ro, r"C\s+\$[\d.]+[TB]")
            # Redrawing the candles clears the chart's crosshair, so the
            # readout falls back to the newest bar, in the new units.
            self.assertEqual(last.split()[0], ro.split()[0], "the newest bar")
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    def test_the_credit_card_asks_again_when_told(self):
        # Codex, #433: while a company's share counts are still being read
        # the card says past spreads will follow; the server says when to
        # ask again, and the card does, rather than at its next 10-minute poll.
        def answer(note, retry):
            series = [{"date": f"2026-0{1 + i // 28}-{1 + i % 28:02d}", "spread_bps": 100.0 + i, "dd": 3.0,
                       "pd_pct": 1.0, "leverage_pct": 30.0} for i in range(1 if note else 60)]
            return {"symbol": "AAPL", "merton": {"series": series, "latest": series[-1],
                                                 "interpretation": "Model 5Y spread ≈ 100 bps.",
                                                 "inputs": {"shares_basis": "today_only" if note else "filed"},
                                                 "unavailable_reason": None, "history_note": note,
                                                 "retry_after_s": retry},
                    "market": None, "skew": None, "notes": []}
        reading = answer("This company's SEC filings are still being read for its share counts; past model "
                         "spreads appear in a few minutes.", 120)
        whole = answer(None, None)
        retry = ("(() => { const st = window.setTimeout; window.setTimeout = (fn, ms, ...a) =>"
                 " st(fn, ms === 125000 ? 8000 : ms, ...a); })()")
        geo, errs, handles = self._measure(1440, 900, tab="analyze", init=retry, credit_risk=[reading, whole])
        page = handles[2]
        try:
            page.wait_for_function("() => /still being read/.test(document.body.innerText)", timeout=20000)
            page.wait_for_function("() => !/still being read/.test(document.body.innerText)", timeout=15000)
            self.assertEqual(2, self.credit_risk_calls, "asked again when the server said, and only then")
            page.wait_for_timeout(2500)
            self.assertEqual(2, self.credit_risk_calls, "and not again once whole")
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    def test_the_credit_cards_poll_does_not_push_back_its_retry(self):
        # Codex, #433: a partial answer says "ask again in 600s"; the card's
        # 10-minute poll comes first and gets the cached copy. It must not
        # put the due retry off by another 600s.
        def answer(note, retry):
            series = [{"date": f"2026-0{1 + i // 28}-{1 + i % 28:02d}", "spread_bps": 100.0 + i, "dd": 3.0,
                       "pd_pct": 1.0, "leverage_pct": 30.0} for i in range(60)]
            return {"symbol": "AAPL", "merton": {"series": series, "latest": series[-1],
                                                 "interpretation": "Model 5Y spread ≈ 100 bps.",
                                                 "inputs": {"shares_basis": "filed"}, "unavailable_reason": None,
                                                 "history_note": note, "retry_after_s": retry},
                    "market": None, "skew": None, "notes": []}
        partial = answer("The share-count history is incomplete just now: 1 filing could not be read.", 600)
        whole = answer(None, None)
        clocks = ("(() => { const st = window.setTimeout, si = window.setInterval;"
                  " window.setTimeout = (fn, ms, ...a) => st(fn, ms === 605000 ? 7000 : ms, ...a);"
                  " window.setInterval = (fn, ms, ...a) => si(fn, ms === 600000 ? 3000 : ms, ...a); })()")
        geo, errs, handles = self._measure(1440, 900, tab="analyze", init=clocks, credit_risk=[partial, whole])
        page = handles[2]
        try:
            page.wait_for_function("() => /incomplete just now/.test(document.body.innerText)", timeout=20000)
            page.wait_for_function("() => !/incomplete just now/.test(document.body.innerText)", timeout=20000)
            self.assertEqual(2, self.credit_risk_calls, "the due retry happened despite the poll in between")
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    def test_the_credit_card_reopened_on_a_cached_answer_waits_only_what_is_left(self):
        # Codex, #433: switch to another symbol and back, and the card opens
        # on the cached partial answer, ten minutes old. Its "ask again in
        # 600s" was counted from then: what is left is seconds, not 600 more.
        def answer(note, retry):
            series = [{"date": f"2026-0{1 + i // 28}-{1 + i % 28:02d}", "spread_bps": 100.0 + i, "dd": 3.0,
                       "pd_pct": 1.0, "leverage_pct": 30.0} for i in range(60)]
            return {"symbol": "AAPL", "merton": {"series": series, "latest": series[-1],
                                                 "interpretation": "Model 5Y spread ≈ 100 bps.",
                                                 "inputs": {"shares_basis": "filed"}, "unavailable_reason": None,
                                                 "history_note": note, "retry_after_s": retry},
                    "market": None, "skew": None, "notes": []}
        partial = answer("The share-count history is incomplete just now: 1 filing could not be read.", 600)
        whole = answer(None, None)
        # Date.now runs 590s ahead once the test says so.
        clock = ("(() => { const now = Date.now.bind(Date); window.__skew = 0;"
                 " Date.now = () => now() + window.__skew; })()")
        # AAPL, then MSFT, then AAPL's cached copy refreshed behind the
        # scenes: partial all three. The fourth, the retry, is whole.
        geo, errs, handles = self._measure(1440, 900, tab="analyze", init=clock, starred=["AAPL", "MSFT"],
                                           credit_risk=[partial, partial, partial, whole])
        page = handles[2]
        pick = ("(sym) => [...document.querySelectorAll('.preset-pill')]"
                ".find(b => b.textContent.trim().startsWith(sym)).click()")
        try:
            page.wait_for_function("() => /incomplete just now/.test(document.body.innerText)", timeout=20000)
            self.assertEqual(1, self.credit_risk_calls)
            page.evaluate("window.__skew = 590000")
            page.evaluate(pick, "MSFT")
            page.wait_for_function("() => /incomplete just now/.test(document.body.innerText)", timeout=20000)
            page.wait_for_timeout(1000)
            page.evaluate(pick, "AAPL")
            page.wait_for_function("() => !/incomplete just now/.test(document.body.innerText)", timeout=30000)
            self.assertEqual(4, self.credit_risk_calls, "asked again in seconds, not another ten minutes")
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    def test_the_credit_card_says_where_its_debt_came_from(self):
        # v5.49: each day's debt is from the SEC balance sheet dated on or
        # before it; when that history isn't current, Yahoo's latest stands
        # for every day, and the card says so.
        series = [{"date": f"2026-0{1 + i // 28}-{1 + i % 28:02d}", "spread_bps": 100.0 + i, "dd": 3.0,
                   "pd_pct": 1.0, "leverage_pct": 30.0} for i in range(60)]
        note = ("The default point uses Yahoo's latest balance sheet for every day: its SEC filings stopped "
                "tagging its borrowings in the standard fields, so a past day is measured against today's debt.")
        answer = {"symbol": "AAPL", "merton": {"series": series, "latest": series[-1],
                                               "interpretation": "Model 5Y spread ≈ 100 bps.",
                                               "inputs": {"shares_basis": "filed", "default_point": 5e9,
                                                          "default_point_basis": "short + ½·long-term debt (KMV)",
                                                          "default_point_source": "yahoo", "debt_total": 7e9},
                                               "unavailable_reason": None, "history_note": None,
                                               "debt_note": note},
                  "market": None, "skew": None, "notes": []}
        geo, errs, handles = self._measure(1440, 900, tab="analyze", credit_risk=[answer])
        page = handles[2]
        try:
            page.wait_for_selector(".cr-debt-note", timeout=20000)
            self.assertIn("Yahoo's latest balance sheet", page.inner_text(".cr-debt-note"))
            tip = page.evaluate("[...document.querySelectorAll('.cr-stats span')].map(s => s.title).join(' ')")
            self.assertIn("Yahoo's latest balance sheet, for every day", tip)
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    def test_the_earnings_vol_crush_card(self):
        # v5.51: it had not been seen for months (every symbol failed on the
        # server), and its figure was wrong when it was.
        row = {"symbol": "DAL", "next_earnings": "2027-01-12", "days_to_earnings": 17, "expiry": "2027-01-15",
               "iv_now_pct": 61.4, "iv_after_pct": 34.2, "crush_pct": 44.3, "priced_move_pct": 7.9}
        geo, errs, handles = self._measure(390, 844, tab="flow", crush={
            "rows": [row, dict(row, symbol="GOOGL", crush_pct=12.0)], "building": False})
        page = handles[2]
        try:
            page.wait_for_selector(".earnings-crush-card .ec-row", timeout=20000)
            text = page.inner_text(".ec-row")
            for bit in ("DAL", "61%", "34%", "44%", "±7.9%"):
                self.assertIn(bit, text)
            over = page.evaluate("[...document.querySelectorAll('.ec-head, .ec-row, .ec-row span')]"
                                 ".filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.innerText)")
            self.assertEqual([], over, "nothing is cut off on a phone")
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    def test_the_push_card_says_whether_the_site_alarm_is_on(self):
        # v5.51: the alarm was off from September to December and only the
        # code knew. The Manage tab says it, and names the real push service.
        for alarm, provider, says, cls in (
                ({"state": "needs_setup"}, "ntfy", "half on", "ps-warn"),
                ({"state": "on"}, "pushover", "every 10 minutes", ""),
                ({"state": "problem", "message": "The certificate has expired."}, "ntfy", "certificate has expired", "ps-err")):
            geo, errs, handles = self._measure(390, 844, tab="manage", push={
                "configured": True, "provider": provider, "site_alarm": alarm})
            page = handles[2]
            try:
                page.wait_for_selector(".push-settings-card .ps-alarm", timeout=20000)
                self.assertIn(says, page.inner_text(".ps-alarm"))
                if cls:
                    self.assertIn(cls, page.get_attribute(".ps-alarm", "class"))
                self.assertIn("ntfy" if provider == "ntfy" else "pushover",
                              page.inner_text(".push-settings-card .kicker").lower())
                over = page.evaluate("(() => { const e = document.querySelector('.push-settings-card');"
                                     " return e.scrollWidth - e.clientWidth; })()")
                self.assertLessEqual(over, 0, "it fits a phone")
                self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
            finally:
                self._close(handles)

    def test_the_earnings_calendar_from_stocktwits(self):
        # v5.50: X no longer shows an anonymous caller the pinned post, so
        # the calendar comes from Earnings Whispers' StockTwits account. The
        # card shows the picture through the dashboard, says where it came
        # from, sends "View on X" to the profile, and does not try to embed
        # an X post that is not one.
        geo, errs, handles = self._measure(1440, 900, tab="earnops", ewhispers=ew_answer("stocktwits"))
        page = handles[2]
        try:
            page.wait_for_selector(".ew-card .ew-img", timeout=30000)
            pills = page.inner_text(".ew-weekline")
            self.assertIn("Week of November 9, 2026", pills)
            self.assertIn("VIA STOCKTWITS", pills)
            self.assertEqual("https://x.com/eWhispers", page.get_attribute(".ew-xbtn", "href"))
            self.assertIn("stocktwits.com/eWhispers/message/668405930",
                          page.get_attribute(".ew-srcpill", "href"))
            self.assertTrue(any("/api/ewhispers/image" in u for u in self.ewhispers_urls))
            self.assertEqual(0, page.locator(".ew-embed").count(), "no X embed for a StockTwits post")
            self.assertEqual(0, page.locator(".ew-stale").count())
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    def test_an_old_earnings_calendar_says_how_old(self):
        # The card called a six-week-old calendar "last week's".
        geo, errs, handles = self._measure(1440, 900, tab="earnops", ewhispers=ew_answer("old"))
        page = handles[2]
        try:
            page.wait_for_selector(".ew-card .ew-stale", timeout=30000)
            self.assertIn("6 WEEKS OLD", page.inner_text(".ew-weekline"))
            stale = page.inner_text(".ew-stale")
            self.assertIn("This calendar is 6 weeks old", stale)
            self.assertNotIn("last week", stale.lower())
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    def test_the_one_minute_chart_draws_market_cap(self):
        daily = json.loads(_default_payload("AAPL"))["daily"]
        hist = share_history_answer(first_after_days=30, bars=daily)
        for p in hist["points"]:
            p["shares"] = 15.0e9               # one count: today's is not in doubt
        hist["latest"]["shares"] = 15.0e9
        intra = intraday_answer()
        geo, errs, handles = self._measure(1440, 900, tab="trade", share_history=hist, intraday=intra)
        page = handles[2]
        try:
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
            page.wait_for_selector(".chart-mode button", timeout=20000)
            page.click("button:text-is('1-Min')")
            page.wait_for_function("() => { const e = document.querySelector('.tv-price-chart'); const p = e && e.__parts && e.__parts(); return p && p.vwap && p.main.data().length > 0; }",
                                   timeout=20000)
            page.click(".chart-mode button:text-is('Mkt cap')")
            page.wait_for_function("() => document.querySelector('.tv-price-chart').__parts().main.options().priceFormat.type === 'custom'",
                                   timeout=15000)
            cap = page.evaluate(f"({self._SWING_PARTS})('.tv-price-chart')")
            b = intra["bars"][40]
            self.assertAlmostEqual(b["close"] * 15e9, dict(cap["data"])[b["ts"] // 1000], delta=1)
            self.assertAlmostEqual(intra["vwap"]["vwap"][0] * 15e9, cap["vwap"][0], delta=1)
            lv = {l["title"]: l["price"] for l in cap["levels"]}
            self.assertAlmostEqual(223.25 * 15e9, lv["PDH $223.25"], delta=1, msg=cap["levels"])
            self.assertRegex(page.inner_text(".cap-readout"),
                             r"\d+:\d\d [AP]M ET · Market cap \$[\d.]+T = \$[\d.]+ × 15.00B shares · shares as of \w{3} \d+, \d{4} \(10-Q\)")
            self.assertIn("market cap", page.inner_text(".card:has(.chart-mode) .kicker").lower())
            page.click(".chart-mode button:text-is('Price')")
            page.wait_for_function("() => document.querySelector('.tv-price-chart').__parts().main.options().priceFormat.type === 'price'",
                                   timeout=10000)
            back = page.evaluate(f"({self._SWING_PARTS})('.tv-price-chart')")
            self.assertAlmostEqual(b["close"], dict(back["data"])[b["ts"] // 1000], places=6)
            self.assertIn("PDH", [l["title"] for l in back["levels"]])
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    def test_market_cap_fits_a_phone_and_says_when_there_is_none(self):
        building = {"ok": True, "symbol": "AAPL", "status": "building", "refreshing": True,
                    "reason": "Reading this company's SEC filings for its share counts; this takes up to a minute the first time."}
        unsupported = {"ok": True, "symbol": "AAPL", "status": "unsupported", "schema": 2,
                       "reason": "No SEC share counts for this symbol: ETFs, funds and indexes file none."}
        geo, errs, handles = self._measure(390, 844, tab="trade", share_history=[building, unsupported])
        page = handles[2]
        try:
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
            page.wait_for_selector(".chart-mode button", timeout=20000)
            got = page.evaluate("""() => { const vw = window.innerWidth;
                const bad = [...document.querySelectorAll('.toolbar button')].filter(b => {
                  const r = b.getBoundingClientRect(); return r.width === 0 || r.left < -1 || r.right > vw + 1; })
                  .map(b => b.innerText);
                const m = document.querySelector('.main');
                return {bad, scroll: Math.max(0, m.scrollWidth - m.clientWidth)}; }""")
            self.assertEqual([], got["bad"], "a chart button runs off a phone")
            self.assertLessEqual(got["scroll"], 2, "the page scrolls sideways")
            page.click(".chart-mode button:text-is('Mkt cap')")
            page.wait_for_function("() => /up to a minute/.test(document.body.innerText)", timeout=10000)
            page.wait_for_function("() => /isn't available for AAPL/.test(document.body.innerText)", timeout=15000)
            self.assertIn("ETFs", page.inner_text(".cap-note"))
            self.assertEqual("price", page.evaluate(f"({self._CHART_PARTS})()")["fmt"], "the price is still drawn")
            self.assertEqual(2, len(self.share_history_calls), "asked again while building, then not again")
            page.wait_for_timeout(4500)
            self.assertEqual(2, len(self.share_history_calls))
            got = page.evaluate("() => Math.max(0, document.querySelector('.main').scrollWidth - document.querySelector('.main').clientWidth)")
            self.assertLessEqual(got, 2, "the note does not push the page sideways")
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
        finally:
            self._close(handles)

    def test_the_watchlist_has_a_debt_and_rates_view(self):
        geo, errs, handles = self._measure(1900, 1200, tab="watchlist")
        page = handles[2]
        try:
            self.assertEqual(errs, [], f"the page threw: {errs[:2]}")
            page.wait_for_selector(".wl-preset", timeout=15000)
            page.click(".wl-preset:has-text('Debt & rates')")
            page.wait_for_timeout(300)
            got = page.evaluate("""(() => {
              const heads = [...document.querySelectorAll('.wl-table thead th')].map(t => t.innerText.trim());
              const chips = [...document.querySelectorAll('.wl-table .wl-debt')].map(c => ({
                t: c.innerText.trim(), why: c.closest('td').getAttribute('title') || ''}));
              return {heads, chips}; })()""")
            for h in ("Debt risk", "Debt", "Debt/EBITDA", "Debt/Cap", "FCF", "Short %", "Short trend", "Rate move"):
                self.assertTrue(any(x.upper().startswith(h.upper()) for x in got["heads"]),
                                f"no {h!r} column: {got['heads']}")
            high = [c for c in got["chips"] if c["t"] == "High"]
            self.assertEqual(1, len(high), "ORCL alone is High")
            self.assertIn("Burning cash", high[0]["why"], "the reasons ride on the rating")
            page.click(".wl-table thead th:has-text('Debt risk')")
            page.wait_for_timeout(200)
            first = page.evaluate("document.querySelector('.wl-table tbody tr td.wl-sym').innerText")
            self.assertIn("ORCL", first, "sorting Debt risk puts the most exposed first")
            # v5.40: the newest FINRA report's alerts above the table, and the trend column.
            page.wait_for_selector(".wl-si-strip", timeout=8000)
            strip = page.evaluate("""(() => { const s = document.querySelector('.wl-si-strip');
              return {text: s.innerText, chips: [...s.querySelectorAll('.wl-si-chip')].map(c => ({
                t: c.innerText.trim(), why: c.getAttribute('title') || ''}))}; })()""")
            self.assertIn("SHORTS PILING IN", strip["text"].upper())
            self.assertIn("SEP 30, 2026", strip["text"].upper())
            self.assertEqual(1, len(strip["chips"]), strip)
            self.assertTrue(strip["chips"][0]["t"].startswith("ORCL +14%"), strip["chips"][0])
            self.assertIn("High-debt stock", strip["chips"][0]["why"])
            trend = page.evaluate("""[...document.querySelectorAll('.wl-table tbody tr')]
              .filter(tr => tr.querySelector('td.wl-sym').innerText.includes('ORCL'))
              .map(tr => tr.innerText)[0]""")
            self.assertIn("▲3 +26%", trend, "three rising reports, +26% over them")
        finally:
            self._close(handles)

    # ── v5.37: When to sell ───────────────────────────────────────────────
    def test_when_to_sell_shows_the_verdict_and_the_trigger(self):
        geo, pay = self._sell_probe()
        w, plan = geo["wts"], pay["whenToSell"]
        self.assertTrue(w["found"], "the When to sell card did not render")
        self.assertTrue(plan["trigger_price"], plan.get("reason"))
        self.assertEqual(plan["headline"], w["verdict"])
        self.assertIn(f"${plan['trigger_price']:.2f}", w["text"], "the trigger price is not on screen")
        self.assertIn("SELL NOW", w["text"].upper())
        self.assertIn("a contract", w["text"])
        if plan["regime"]["on"]:
            self.assertIn(f"row {plan['regime']['quintile']} of 5", w["text"])
        self.assertTrue(w["sideBySide"], "the two choices should sit side by side on a desktop")
        self.assertEqual(w["clipped"], [])

    def test_when_to_sell_survives_a_phone(self):
        geo, _ = self._sell_probe(width=440, height=956)
        w = geo["wts"]
        self.assertTrue(w["found"])
        self.assertEqual(w["clipped"], [])
        self.assertFalse(w["sideBySide"], "on a phone the two choices stack")
        self.assertLessEqual(geo["doc"]["scrollW"], 440 + 1, "the card pushed the page sideways")

    def test_when_to_sell_says_why_its_trigger_is_the_percentile(self):
        # Codex, #426: a stock in the table whose last week could not be
        # read must not be called "not in your table".
        pay = sell_payload()
        pay["whenToSell"]["regime"].update({"on": False, "source": "percentile", "why": "no_last_week"})
        text = self._sell_probe(payload=pay)[0]["wts"]["text"]
        self.assertIn("Last week's move could not be read", text)
        self.assertNotIn("not in your table", text)

    def test_when_to_sell_without_an_answer_says_so(self):
        pay = sell_payload()
        pay["whenToSell"] = None
        geo, _ = self._sell_probe(payload=pay)
        self.assertTrue(geo["wts"]["found"])
        self.assertIn("Could not work out", geo["wts"]["text"])

    def test_the_app_bar_has_one_way_into_the_shortcuts_not_two(self):
        # The bar's "?" and the status line's "Shortcuts" opened the same
        # sheet. The status line keeps it, beside Search.
        geo, _, handles = self._measure(1900, 1200)
        try:
            self.assertNotIn("?", geo["clock"]["icons"],
                             "the app bar still carries its own shortcuts button")
        finally:
            self._close(handles)

    def test_the_clock_leads_with_whether_you_can_trade(self):
        # State first and coloured, then a divider, then the date. Whether
        # the market is shut is what the glance is for.
        geo, _, handles = self._measure(1900, 1200)
        try:
            c = geo["clock"]
            self.assertIsNotNone(c, "the app bar clock did not render")
            self.assertEqual(c["order"], ["ab-mkt", "ab-clock-sep", "ab-when"])
            self.assertIn(c["state"], ("Markets Open", "Pre-Market",
                                       "After Hours", "Markets Closed"))
            # v5.12: the DOT carries the state and the label stays neutral.
            # One coloured thing in the row, not two saying the same thing —
            # so these two must now DIFFER, and the label must match the
            # date beside it rather than the dot.
            self.assertNotEqual(c["stateColor"], c["dotColor"],
                                "the label is coloured like the dot again")
            self.assertEqual(c["stateColor"], c["whenColor"],
                             "the label does not match the date beside it")
            # ...and a shut market is the red one.
            if c["state"] == "Markets Closed":
                self.assertIn("ab-mkt-shut", c["stateCls"])
        finally:
            self._close(handles)

    def test_the_date_is_short_and_keeps_its_seconds(self):
        # "Sun, September 13, 2026 3:08:24 PM ET" spent the bar on the least
        # useful part. "Sun SEP 13, 3:08:24 PM ET" says the same thing.
        geo, _, handles = self._measure(1900, 1200)
        try:
            when = geo["clock"]["when"]
            self.assertRegex(when, r"^[A-Z][a-z]{2} [A-Z]{3} \d{1,2}, "
                                   r"\d{1,2}:\d{2}:\d{2} [AP]M ET$",
                             f"the clock reads {when!r}")
            self.assertNotRegex(when, r"\b(19|20)\d{2}\b", "the year is back")
        finally:
            self._close(handles)

    def test_the_returns_card_does_not_end_in_empty_space(self):
        # It drew its chart and stopped, leaving ~200px of empty card while
        # the card beside it ran to the bottom. Whatever fills it, the
        # bottom of the card has to be close to the bottom of its content.
        geo, _, handles = self._measure(1900, 1200, tab="analyze",
                                        ticker_payload=sell_payload())
        try:
            r = geo["returns"]
            self.assertIsNotNone(r, "the weekly returns card did not render")
            self.assertLess(r["dead"], 60,
                            f"{r['dead']}px of unused card under the last thing in it")
        finally:
            self._close(handles)

    def test_every_line_across_the_returns_chart_carries_its_value(self):
        """Five lines cross this chart. The two DOTTED ones — the best high
        and worst low in the window — were labelled on the axis from the
        start. The three DASHED ones, the typical week's high, low and
        close, were not: the only place their values appeared was the
        behaviour-summary card above, which never says it is describing
        them. Now every drawn line names its own number, no two labels
        overlap, and the legend still fits on one row."""
        geo, _, handles = self._measure(1900, 1200, tab="analyze",
                                        ticker_payload=sell_payload())
        try:
            r = geo["returns"]
            gut = r["gutter"]
            self.assertTrue(gut, "no labels in the chart's axis gutter")
            pct = [g for g in gut if g["text"].endswith("%")]
            # Two extremes + three medians + whatever generic ticks survive.
            self.assertGreaterEqual(
                len(pct), 5,
                f"only {len(pct)} labelled values in the gutter: "
                + ", ".join(g["text"] for g in gut))
            # BOLD is the record, NORMAL is the typical: both kinds present.
            bold = [g for g in pct if int(g["weight"]) >= 700]
            self.assertEqual(2, len(bold),
                             "the two extremes are not the only bold labels")
            # A label sitting on another label is a label nobody can read.
            for a, b in zip(gut, gut[1:]):
                self.assertGreaterEqual(
                    b["y"] - a["y"], 11,
                    f"{a['text']!r} and {b['text']!r} overlap in the gutter")
            # Three dashed lines are drawn, so three medians are named.
            self.assertEqual(
                3, len([g for g in gut if g["median"]]),
                "a dashed line was drawn without its value: "
                + ", ".join(g["text"] for g in gut if g["median"]))
            # And the dashes are named, not left to be guessed.
            labels = {sw["label"] for sw in r["swatches"]}
            self.assertIn("Typical week", labels,
                          "nothing in the legend says what the dashed lines are")
            self.assertEqual(1, r["legendRows"]["rows"],
                             "the legend wrapped onto a second row")
        finally:
            self._close(handles)

    def test_two_medians_on_the_same_value_both_keep_their_label(self):
        """Codex, on the first cut of this: a label dropped to avoid a
        collision leaves its dashed line drawn and unexplained, which makes
        the legend's promise that every value is on the axis false. A week
        that closes on its low is enough to do it — the median close lands
        on the median low. Both labels are kept and one is stepped clear."""
        payload = sell_payload()
        lows = sorted(r["low_return"] for r in payload["rows"])
        n = len(lows)
        med_low = (lows[n // 2] if n % 2 else (lows[n // 2 - 1] + lows[n // 2]) / 2)
        # Every week now closes exactly at the typical week's low, so the
        # median close and the median low are the SAME number.
        for r in payload["rows"]:
            r["close_return"] = med_low
        geo, _, handles = self._measure(1900, 1200, tab="analyze",
                                        ticker_payload=payload)
        try:
            gut = geo["returns"]["gutter"]
            meds = [g for g in gut if g["median"]]
            self.assertEqual(
                3, len(meds),
                "a median label was dropped instead of moved: "
                + ", ".join(g["text"] for g in meds))
            # The two equal ones are both there, and readable.
            same = [g for g in meds if g["text"] == f"{med_low:.1f}%"]
            self.assertEqual(
                2, len(same),
                f"the two medians at {med_low:.1f}% are not both labelled: "
                + ", ".join(g["text"] for g in meds))
            self.assertGreaterEqual(
                abs(same[0]["y"] - same[1]["y"]), 10,
                "the two equal medians are printed on top of each other")
            for a, b in zip(gut, gut[1:]):
                self.assertGreaterEqual(
                    b["y"] - a["y"], 10,
                    f"{a['text']!r} and {b['text']!r} overlap in the gutter")
        finally:
            self._close(handles)

    def test_this_week_is_not_coloured_like_an_earnings_week(self):
        # Every past earnings week is shaded amber. The week in progress was
        # shaded the same amber, so the one column that is NOT an earnings
        # week looked like one.
        geo, _, handles = self._measure(1900, 1200, tab="analyze",
                                        ticker_payload=sell_payload())
        try:
            sw = {s["label"]: s["color"] for s in geo["returns"]["swatches"]}
            self.assertIn("This week", sw)
            self.assertIn("Earnings week", sw,
                          "the fixture lost its past-earnings week")
            self.assertNotEqual(sw["This week"], sw["Earnings week"],
                                "this week and an earnings week share one colour")
        finally:
            self._close(handles)

    def test_the_recap_says_what_the_weeks_add_up_to(self):
        geo, _, handles = self._measure(1900, 1200, tab="analyze",
                                        ticker_payload=sell_payload())
        try:
            r = geo["returns"]
            self.assertEqual(r["recapTiles"], 4)
            self.assertGreater(r["recapBars"], 8, "the range strip drew no bars")
            for phrase in ("WEEKS CLOSED GREEN", "TYPICAL WEEK RANGE", "RANGE TREND"):
                self.assertIn(phrase, r["recapText"])
            # The strip says "oldest to newest". A comparator that returns
            # NaN leaves an array untouched, so a strip drawn backwards looks
            # exactly like one drawn forwards — nothing errors, the label
            # just becomes a lie. Read the bars' own week labels and check.
            weeks = r["recapBarWeeks"]
            self.assertGreater(len(weeks), 8, "the strip bars carry no week labels")
            import datetime as _dt
            parsed = [_dt.datetime.strptime(w + " 2026", "%b %d %Y") for w in weeks]
            self.assertEqual(parsed, sorted(parsed),
                             f"the strip is labelled oldest to newest but runs {weeks[0]} to {weeks[-1]}")
        finally:
            self._close(handles)

    def test_the_recap_fits_a_phone_without_clipping(self):
        geo, _, handles = self._measure(440, 956, tab="analyze",
                                        ticker_payload=sell_payload())
        try:
            self.assertEqual(geo["returns"]["recapTiles"], 4)
            self.assertLessEqual(geo["doc"]["scrollW"], 441,
                                 "the recap pushed the page sideways")
        finally:
            self._close(handles)

    def test_both_weekly_charts_render_from_raw_unhydrated_rows(self):
        """The shape data.js has NOT touched.

        Every live path hands these components Dates, because hydrateRows
        converts them first — which means no test that goes through
        /api/ticker can reach the raw-string branch at all. This one mounts
        both components directly, off the page's own React, with rows
        exactly as the server sends them: week_start as an ISO string.

        Two different failures live down here. A string comparator returns
        NaN, which leaves the array untouched and draws the strip backwards
        in silence; and fmtDate calls toLocaleDateString, which a string
        does not have, so the render throws. Order AND survival are checked.
        """
        geo, errors, handles = self._measure(1900, 1200, tab="analyze",
                                             ticker_payload=sell_payload())
        try:
            self.assertEqual(errors, [], f"the page threw before the test ran: {errors[:2]}")
            page = handles[1].contexts[0].pages[0]
            out = page.evaluate("""() => {
              const mk = (iso, hi, lo, cl) => ({
                week_start: iso, high_return: hi, low_return: lo,
                close_return: cl, open_return: 0.4,
                high_day: 1, low_day: 3, high_day_name: 'Tue', low_day_name: 'Thu',
              });
              // Deliberately newest-first, the order the server sends.
              const raw = [
                mk('2026-09-07', 6, -4, 1), mk('2026-08-31', 9, -7, -2),
                mk('2026-08-24', 4, -3, 2), mk('2026-08-17', 12, -9, -5),
                mk('2026-08-10', 5, -5, 3), mk('2026-08-03', 7, -2, 4),
                mk('2026-07-27', 3, -8, -1), mk('2026-07-20', 8, -6, 2),
                mk('2026-07-13', 11, -4, 5), mk('2026-07-06', 6, -6, -3),
              ];
              const colors = {up:'#16a34a', down:'#dc2626', warn:'#d97706',
                              now:'#3b6fd4', accent:'#16a34a', fg2:'#999', fg3:'#777'};
              const host = document.createElement('div');
              host.style.cssText = 'position:absolute;left:-9999px;width:900px';
              document.body.appendChild(host);
              const out = {sorted: null, recapThrew: null, chartThrew: null};
              try {
                out.sorted = window._weekRows(raw)
                  .map(r => r.week_start.toISOString().slice(0, 10));
              } catch (e) { out.sorted = 'THREW: ' + e.message; }
              const mount = (el) => {
                const d = document.createElement('div');
                host.appendChild(d);
                const root = ReactDOM.createRoot(d);
                ReactDOM.flushSync(() => root.render(el));
                return d;
              };
              try {
                const d = mount(React.createElement(window.WeeklyRecap,
                  {rows: raw, colors: colors}));
                out.recapThrew = false;
                out.recapBars = [...d.querySelectorAll('.wrc-svg rect title')]
                  .map(t => t.textContent.split(' \\u00b7')[0].trim());
                out.recapTiles = d.querySelectorAll('.wrc-tile').length;
              } catch (e) { out.recapThrew = String(e && e.message || e); }
              try {
                mount(React.createElement(window.ReturnsChart, {
                  rows: raw, medianHigh: 6, medianLow: -5, medianClose: 1,
                  currentReturn: 2, colors: colors, earnings: {past: []},
                }));
                out.chartThrew = false;
              } catch (e) { out.chartThrew = String(e && e.message || e); }
              host.remove();
              return out;
            }""")
            self.assertEqual(out["recapThrew"], False,
                             f"the recap threw on raw rows: {out['recapThrew']}")
            self.assertEqual(out["chartThrew"], False,
                             f"the returns chart threw on raw rows: {out['chartThrew']}")
            self.assertEqual(out["sorted"], sorted(out["sorted"]),
                             f"raw rows did not sort oldest-first: {out['sorted']}")
            self.assertEqual(out["recapTiles"], 4)
            self.assertEqual(out["recapBars"], sorted(
                out["recapBars"], key=lambda w: _dt_key(w)),
                f"the strip drew raw rows out of order: {out['recapBars']}")
        finally:
            self._close(handles)

    def _week_page(self, answer_kw, width=1440, **kw):
        pay = sell_payload()
        base, spot = pay["current"]["baseline"], pay["current"]["current"]
        ans = week_answer("DELL", base, price=spot, **answer_kw)
        _, errors, handles = self._measure(width, 1000, tab="analyze", ticker_payload=pay, week_x=ans,
                                           quotes={"DELL": spot}, **kw)
        self.assertEqual(errors, [], f"the page threw: {errors[:2]}")
        page = handles[1].contexts[0].pages[0]
        page.wait_for_selector(".wx-card", timeout=15000)
        return ans, page, handles

    def test_spike_and_patterns_fit_a_phone(self):
        """v5.53. Spike's right-hand numbers ran off the screen, and a
        pattern's sentence was one letter wide and thousands of pixels tall."""
        row = {"rank": 1, "symbol": "RUN", "expiration": "2026-12-29", "strike": 119.18, "spot": 118.0,
               "move_pct": 18.0, "strike_pct": 19.2, "move_sigma": 5.77, "beyond_sigma": 0.35,
               "sigma_annual": 0.46, "credit": 2.17, "settles": 0.76, "settles_average": 0.51,
               "cushion": 1.5, "reported": True, "left_pct": 2.4, "elapsed": 0.69,
               "edge_per_contract": 141.0, "p_close_above": 0.31, "p_touch": 0.63}
        board = {"ok": True, "rows": [row], "no_trade": False, "market_open": True, "refused": [],
                 "candidates": [], "measured": {"n": 74835, "stocks": 139}, "version": "x"}
        words = "After NVDA closes down 4 days in a row, expect it to rise at least 2.5% about 52% of the time. " * 2
        found = {"symbol": "DELL", "patterns": [{
            "id": "p", "family": "f", "sentence": words, "label": "reliable", "confidence": 70, "actionability": 66,
            "kind": ["bullish", "mean-reverting", "multi-day"], "flags": [], "claim": {"dir": "up"}}],
            "current_setup": {"active": [], "top3": []}, "notes": []}
        for tab, sel in (("trade", ".sk-table .sk-row"), ("patterns", ".pd-head")):
            pay = sell_payload()
            _, errors, handles = self._measure(390, 900, tab=tab, ticker_payload=pay,
                                               quotes={"DELL": pay["current"]["current"]})
            page = handles[1].contexts[0].pages[0]
            for frag, body in (("**/api/spike*", board), ("**/api/patterns?*", found)):
                page.route(frag, lambda r, _q=None, b=body: r.fulfill(
                    status=200, content_type="application/json", body=json.dumps(b)))
            if tab == "trade":
                page.locator(".sk-card", has_text="Sold into strength").get_by_role(
                    "button", name="Refresh").click()
            else:
                page.get_by_role("button", name="analyze").first.click()
            page.wait_for_selector(sel, timeout=15000)
            box = page.eval_on_selector(sel, """e => { const r = e.getBoundingClientRect();
                return {h: r.height, over: Math.max(...[...e.children].map(c => c.getBoundingClientRect().right)) - r.right}; }""")
            self.assertEqual(errors, [])
            self.assertLessEqual(box["over"], 0.5, (tab, box))
            self.assertLess(box["h"], 330, (tab, box))
            self._close(handles)

    def test_this_weeks_high_and_low(self):
        """v5.52: the card, the NOW bar and the day chances are one answer."""
        now = datetime(2026, 12, 16, 11, 30)
        for width in (1440, 390):
            ans, page, handles = self._week_page(
                dict(now=now, moves=[(1, 1.09, .995, 1.05), (1.05, 1.06, 1.0, 1.01), (1.01, 1.02, .97, 1.0)]), width)
            try:
                out = page.evaluate("""() => {
                  const t = (q) => [...document.querySelectorAll(q)].map(e => e.textContent.trim());
                  const card = document.querySelector('.wx-card');
                  return {title: t('.wx-card .card-title')[0], ins: t('.wx-in b'), kicker: t('.wx-card .kicker')[0],
                    sides: t('.wx-side'), fc: document.querySelectorAll('.wk-fc').length,
                    bars: [...document.querySelectorAll('.dow-chart')].map(c => [...c.querySelectorAll('text')].map(e => e.textContent)),
                    past: t('.dow-extremes-label'), note: t('.dow-note').length, cluster: t('.dow-footer').length,
                    over: card.scrollWidth - card.clientWidth};
                }""")
                self.assertEqual(ans["headline"], out["title"])
                self.assertIn("3 sessions left", out["kicker"])
                self.assertEqual([f"{round(ans[s]['in_pct'])}%" for s in ("high", "low")], out["ins"])
                self.assertIn("So far, Mon", out["sides"][0])
                self.assertEqual(2, out["fc"], "the NOW column draws the room left on both sides")
                for side, texts in zip(("high", "low"), out["bars"]):
                    self.assertIn("Today", texts)
                    self.assertIn(f"{round(ans['sessions'][4][side])}%", texts)
                    self.assertTrue(any(x.startswith("usual ") for x in texts), texts)
                self.assertEqual(["Past highs", "Past lows", "Best high", "Worst low"], out["past"])
                self.assertEqual((1, 0), (out["note"], out["cluster"]))
                self.assertLessEqual(out["over"], 0, f"the card overflows at {width}")
            finally:
                self._close(handles)

    def test_the_weekend_shows_next_week(self):
        _, page, handles = self._week_page(dict(now=datetime(2026, 12, 12, 10), moves=[]))
        try:
            self.assertIn("Next week's high and low", page.text_content(".wx-card .kicker"))
            self.assertEqual(0, page.locator(".wx-in").count(), "nothing is in before the week starts")
            self.assertEqual(1, page.locator("svg text").filter(has_text=re.compile("^NEXT$")).count())
        finally:
            self._close(handles)

    def test_week_labels_are_mondays_in_a_browser_west_of_utc(self):
        """The weeks the server sends start on Monday. So must the labels.

        `new Date("2026-09-07")` is midnight UTC, which is the PREVIOUS day
        anywhere west of Greenwich — so in New York every Monday week_start
        rendered as the Sunday before it, across the chart axis, the recap
        strip and both tooltips. It was invisible to every earlier test
        because Playwright runs in UTC unless told otherwise, and invisible
        in review because the dates still looked like plausible dates.

        The browser is put in New York on purpose: a fixture in UTC cannot
        see this class of bug at all.
        """
        pay = sell_payload()
        geo, errors, handles = self._measure(1900, 1200, tab="analyze",
                                             ticker_payload=pay,
                                             timezone="America/New_York")
        try:
            self.assertEqual(errors, [], f"the page threw: {errors[:2]}")
            r = geo["returns"]
            labels = r["axisWeeks"] + r["recapBarWeeks"]
            self.assertGreater(len(labels), 8, "no week labels were drawn")
            # Built from the payload the server actually sent, not from a
            # hardcoded year: every drawn label must be one of THESE days.
            # Off by one in either direction lands outside the set.
            expected = set()
            for row in pay["rows"]:
                d = date.fromisoformat(row["week_start"])
                self.assertEqual(d.weekday(), 0,
                                 f"the fixture itself is wrong: {row['week_start']}")
                expected.add(f"{d.strftime('%b')} {d.day}")
            for lab in labels:
                self.assertIn(lab, expected,
                              f"week label {lab!r} is not one of the Mondays the "
                              f"server sent — the day before it, most likely")
        finally:
            self._close(handles)

    def test_the_range_strip_lines_up_with_the_chart_above_it(self):
        """Two SVGs in one card are read as one picture.

        The strip first shipped with its own geometry — no axis padding, and
        one fewer slot because it has no NOW column — so its bars sat 59px
        left of the chart's at one end and 72px right at the other. Week i
        has to be at the same x in both, so both now derive it from one
        shared grid. This measures the drawn pixels, not the constants.
        """
        geo, errors, handles = self._measure(1900, 1200, tab="analyze",
                                             ticker_payload=sell_payload())
        try:
            self.assertEqual(errors, [], f"the page threw: {errors[:2]}")
            g = geo["returns"]["grid"]
            self.assertIsNotNone(g, "one of the two charts did not render")
            self.assertGreater(g["pairs"], 8, "too few weeks to compare")
            self.assertEqual(g["rings"], g["bars"],
                             "the two charts are drawing different week counts")
            self.assertLessEqual(g["worst"], 1.5,
                                 f"a range bar sits {g['worst']}px from its week "
                                 f"in the chart above")
        finally:
            self._close(handles)

    def test_a_bar_with_a_missing_price_does_not_take_the_page_down(self):
        """lightweight-charts throws "Value is null" out of its Candlestick
        constructor if any one of open/high/low/close is missing, and the throw
        escapes into the page — one uncaught error per render attempt, a dozen
        in ten seconds, and the chart never draws.

        Two of the three call sites filtered on `close != null` alone, which is
        the field a forming bar is least likely to be missing; the third did not
        filter at all. It reached production and only showed itself when the
        market was open, because that is when an incomplete bar exists: every
        check in this repo passed at 7am and twelve of them went red at 9:31.

        A test that needs the bell to ring is not a test, so this one puts the
        hole in the data itself. `MockData.buildDaily` is what feeds the chart
        in the sandbox, so it is wrapped before the app loads and one bar in the
        middle of the series has its `open` removed."""
        holed = """
          (() => {
            let real = undefined;
            Object.defineProperty(window, 'MockData', {
              configurable: true,
              get() { return real; },
              set(v) {
                real = v;
                if (v && typeof v.buildDaily === 'function') {
                  const inner = v.buildDaily.bind(v);
                  v.buildDaily = (...a) => {
                    const rows = inner(...a);
                    if (rows && rows.length > 6) {
                      // Not the last bar: a guard that only skips the newest
                      // row would pass this while still breaking on a hole
                      // anywhere else in the history.
                      rows[rows.length - 4] = { ...rows[rows.length - 4],
                                                open: null };
                      rows[3] = { ...rows[3], high: null };
                    }
                    return rows;
                  };
                }
              },
            });
          })();
        """
        geo, errors, handles = self._measure(1440, 900, init=holed)
        try:
            self.assertFalse(
                errors,
                "a bar with a missing price threw out of the chart and into "
                f"the page: {errors[:3]}")
            # And the rest of the series still draws — dropping the incomplete
            # bar must not mean dropping the chart.
            self.assertEqual(10, geo["tiles"],
                             "the market strip stopped rendering as well")
            self.assertIsNotNone(geo["main"], "the workspace is gone")
        finally:
            self._close(handles)


    def test_two_bars_on_the_same_day_do_not_take_the_page_down(self):
        """The mirror of the test above, and the one that was missing.

        A series is INDEXED BY TIME. lightweight-charts requires those times
        to be strictly ascending; hand it a repeat and its index can no longer
        find a bar, so the renderer throws "Value is null" on every frame and
        the chart never draws.

        This is not hypothetical. The app appends a live bar for today and
        asks "does the series already end with today?" — a question it
        answered by projecting the bar's date into New York. A daily bar's
        date is a CALENDAR date (mock bars are built at local midnight, live
        ones hydrated from a bare YYYY-MM-DD), so the projection landed on the
        previous evening, the test never matched, and today's live bar was
        appended beside today's real one. It only appeared while the market
        was open, which is why every check in this repo passed at 11:00 UTC
        and ten of them went red at 15:30 — including CI, on `main`.

        So the duplicate goes into the data here, and no bell has to ring."""
        doubled = """
          (() => {
            let real = undefined;
            Object.defineProperty(window, 'MockData', {
              configurable: true,
              get() { return real; },
              set(v) {
                real = v;
                if (v && typeof v.buildDaily === 'function') {
                  const inner = v.buildDaily.bind(v);
                  v.buildDaily = (...a) => {
                    const rows = inner(...a);
                    if (rows && rows.length > 6) {
                      // Today twice — exactly what the live bar did — and a
                      // step BACKWARDS in the middle, which a guard that only
                      // looked at the newest row would sail past.
                      rows.push({ ...rows[rows.length - 1] });
                      rows.splice(4, 0, { ...rows[2] });
                    }
                    return rows;
                  };
                }
              },
            });
          })();
        """
        geo, errors, handles = self._measure(1440, 900, init=doubled)
        try:
            self.assertFalse(
                errors,
                "two bars on one day threw out of the chart and into the "
                f"page: {errors[:3]}")
            self.assertEqual(10, geo["tiles"],
                             "the market strip stopped rendering as well")
            self.assertIsNotNone(geo["main"], "the workspace is gone")
        finally:
            self._close(handles)


if __name__ == "__main__":
    unittest.main(verbosity=2)
