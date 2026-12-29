#!/usr/bin/env python3
"""
options_dashboard.py
--------------------
Single-file launcher: pulls live data from Yahoo Finance, computes the same
weekly stats as the Streamlit script, and bakes everything into a
self-contained dashboard.html that opens in your browser.

USAGE
-----
    python options_dashboard.py                    # AAPL, 12 weeks, Monday baseline
    python options_dashboard.py TSLA --weeks 26
    python options_dashboard.py NVDA --baseline friday --buffer 1.5

REQUIREMENTS
-----------
    pip install yfinance pandas numpy
"""

from __future__ import annotations

import argparse
import gzip as _gzip
import hmac
import json
import math
import os
import re
import sys
import socket
import functools
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import urllib.parse
import urllib.request
import webbrowser
from datetime import date, datetime, timedelta, timezone

if __name__ == "__main__" and hasattr(time, "tzset"):
    # The app keeps the market's clock (v5.51). Hosting runs on UTC, where
    # `date.today()` is tomorrow from 7 or 8 PM Eastern. Spelled as a rule
    # rather than a name so it needs no time-zone files on the server; the
    # tests import this module, and keep their own clock.
    os.environ["TZ"] = "EST5EDT,M3.2.0,M11.1.0"
    time.tzset()

try:
    from zoneinfo import ZoneInfo
    _ET = ZoneInfo("America/New_York")
except Exception:
    _ET = None
from http.server import HTTPServer, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

try:
    import numpy as np
    import pandas as pd
    import yfinance as yf
except ImportError:
    sys.exit("Missing dependency.  Run:  pip install yfinance pandas numpy")


# NaN-safe JSON. Python's json emits a bare `NaN`/`Infinity` token, which
# is invalid JSON and makes the browser's JSON.parse throw
# ("Unexpected token 'N'"). Any non-finite float (e.g. a week with no
# data → y_close = NaN) is mapped to null before serialization. All API
# responses go through _dumps so this can never leak again.
_RAW_DUMPS = json.dumps


def _json_safe(o):
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: _json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_json_safe(v) for v in o]
    return o


def _dumps(o, **kw):
    return _RAW_DUMPS(_json_safe(o), **kw)

# Schwab integration — primary data source when configured + authed.
# Module is stdlib-only so import never fails. Falls back to yfinance
# when Schwab returns None (auth failure, rate limit, network).
try:
    from schwab_client import get_client as _get_schwab_client
    _SCHWAB_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[schwab] module load failed: {_exc}", file=sys.stderr)
    _SCHWAB_AVAILABLE = False
    _get_schwab_client = None  # type: ignore

# Level Reprice (v1.28) — Jerry's verified, dependency-free pricer.
# Imported as-is; the math is not reimplemented here. Used by the
# /api/reprice and /api/fade endpoints. Stdlib-only so import is safe.
try:
    import option_reprice as _reprice
    _REPRICE_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[reprice] module load failed: {_exc}", file=sys.stderr)
    _REPRICE_AVAILABLE = False
    _reprice = None  # type: ignore

# Unusual Whales — secondary signal source for unusual options flow,
# Greek exposure, market tide, and per-strike volume/premium. Stdlib-
# only wrapper so import never breaks startup; returns None when no
# UW_API_KEY is set or when calls fail.
try:
    import unusual_whales_client as _uw_client
    _UW_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[uw] module load failed: {_exc}", file=sys.stderr)
    _UW_AVAILABLE = False
    _uw_client = None  # type: ignore

# Analyst price targets and rating changes — combines Finnhub aggregates
# with yfinance per-firm history. Stdlib + yfinance, no other deps.
# Falls back gracefully when Finnhub unconfigured.
try:
    import analyst_client as _analyst_client
    _ANALYST_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[analyst] module load failed: {_exc}", file=sys.stderr)
    _ANALYST_AVAILABLE = False
    _analyst_client = None  # type: ignore

# Morning analyst board — scans a universe for fresh analyst actions,
# enriches movers with premarket data, and ranks by importance.
try:
    import analyst_board as _analyst_board
    _ANALYST_BOARD_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[analyst_board] module load failed: {_exc}", file=sys.stderr)
    _ANALYST_BOARD_AVAILABLE = False
    _analyst_board = None  # type: ignore

# SEC EDGAR offering/dilution filings — the source of record for "is this
# stock selling shares this morning". Optional; catalysts fall back to
# earnings/analyst/macro when it fails to load.
try:
    import sec_filings as _sec_filings
    _SEC_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[sec_filings] module load failed: {_exc}", file=sys.stderr)
    _SEC_AVAILABLE = False
    _sec_filings = None  # type: ignore

# Top-of-app news ticker — the user's Finviz Elite news feed (needs
# FINVIZ_AUTH_TOKEN). Optional; the ticker simply hides when unconfigured.
try:
    import finviz_news as _finviz_news
    _FINVIZ_NEWS_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[finviz_news] module load failed: {_exc}", file=sys.stderr)
    _FINVIZ_NEWS_AVAILABLE = False
    _finviz_news = None  # type: ignore

# Pre-market movers scanner — batch-quotes the universe for the biggest
# gappers, enriches top movers, tags catalysts.
try:
    import movers as _movers
    _MOVERS_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[movers] module load failed: {_exc}", file=sys.stderr)
    _MOVERS_AVAILABLE = False
    _movers = None  # type: ignore

# Trend / momentum screener — MA stack, 52wk high/low, RSI, streaks.
try:
    import trend as _trend
    _TREND_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[trend] module load failed: {_exc}", file=sys.stderr)
    _TREND_AVAILABLE = False
    _trend = None  # type: ignore

# Volatility-rank screener — realized-vol rank for premium selling.
try:
    import ivrank as _ivrank
    _IVRANK_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[ivrank] module load failed: {_exc}", file=sys.stderr)
    _IVRANK_AVAILABLE = False
    _ivrank = None  # type: ignore

# Options Playbook — pure join of trend × HV-rank × watchlist boards into
# buy-calls / buy-puts / sell-puts / sell-calls quadrants (v3.66).
try:
    import playbook as _playbook
    _PLAYBOOK_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[playbook] module load failed: {_exc}", file=sys.stderr)
    _PLAYBOOK_AVAILABLE = False
    _playbook = None  # type: ignore

# Swing pattern recognition — low→high swings, rhythm, projected targets.
try:
    import swings as _swings
    _SWINGS_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[swings] module load failed: {_exc}", file=sys.stderr)
    _SWINGS_AVAILABLE = False
    _swings = None  # type: ignore

_SECTION_CFG: dict = {}


def _threshold_section(name: str) -> dict:
    """One section of thresholds.json — repo defaults with the data-dir
    overlay merged key-by-key, cached 60s. Same discipline as every other
    engine's tunables; each engine holds its own fallback values, so an
    unreadable file degrades to defaults rather than an error. Keys starting
    with an underscore are documentation and never reach an engine."""
    now = time.time()
    hit = _SECTION_CFG.get(name)
    if hit is not None and now - hit[1] < 60:
        return hit[0]
    cfg = {}
    try:
        repo = json.loads((Path(__file__).resolve().parent
                           / "thresholds.json").read_text())
        cfg = dict(repo.get(name) or {})
    except Exception:
        cfg = {}
    try:
        over_p = Path(_STABLE_DIR) / "thresholds.json"
        if over_p.exists():
            over = (json.loads(over_p.read_text()).get(name) or {})
            for k, v in over.items():
                if not str(k).startswith("_"):
                    cfg[k] = v
    except Exception:
        pass
    cfg = {k: v for k, v in cfg.items() if not str(k).startswith("_")}
    _SECTION_CFG[name] = (cfg, now)
    return cfg


def _swing_projection_cfg() -> dict:
    return _threshold_section("swing_projection")

# Weekly range-location scanner — the selling-setup panel's math across
# the whole watchlist (near-lows → sell puts, near-highs → sell calls).
try:
    import range_scan as _rangescan
    _RANGESCAN_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[range_scan] module load failed: {_exc}", file=sys.stderr)
    _RANGESCAN_AVAILABLE = False
    _rangescan = None  # type: ignore

# US Treasuries / rates terminal — yields, curve, CPI, auctions, COT, Fed.
try:
    import treasury as _treasury
    _TREASURY_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[treasury] module load failed: {_exc}", file=sys.stderr)
    _TREASURY_AVAILABLE = False
    _treasury = None  # type: ignore

# Wire the live risk-free curve into the options-math contract (v3.64):
# metrics.risk_free_rate() now answers with the cached 3M T-bill yield
# once any Treasuries consumer has warmed the curve cache, and falls back
# to a clearly-labeled constant otherwise. Peek-only — never blocks.
if _TREASURY_AVAILABLE:
    try:
        import metrics as _metrics_mod
        _metrics_mod.set_rate_provider(_treasury.risk_free_3m_cached)
    except Exception as _exc:  # noqa: BLE001
        print(f"[metrics] rate provider wiring failed: {_exc}", file=sys.stderr)

try:
    import news as _news
    _NEWS_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[news] module load failed: {_exc}", file=sys.stderr)
    _NEWS_AVAILABLE = False
    _news = None  # type: ignore

# Short-seller reports and index adds/drops never get filed with anybody —
# they exist only as headlines. Optional; the Gap Scan falls back to
# UNTAGGED without it.
try:
    import news_catalyst as _news_catalyst
    _NEWS_CATALYST_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[news_catalyst] module load failed: {_exc}", file=sys.stderr)
    _NEWS_CATALYST_AVAILABLE = False
    _news_catalyst = None  # type: ignore

try:
    import watchlist_table as _wltable
    _WLTABLE_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[watchlist_table] module load failed: {_exc}", file=sys.stderr)
    _WLTABLE_AVAILABLE = False
    _wltable = None  # type: ignore

# Candle states (Sectors + Market Context tabs) and gamma exposure. Both are
# optional: without them those tabs report unavailable and nothing else in
# the app changes.
try:
    import market_state as _mstate
    _MSTATE_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[market_state] module load failed: {_exc}", file=sys.stderr)
    _MSTATE_AVAILABLE = False
    _mstate = None  # type: ignore
try:
    import gex_engine as _gex
    _GEX_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[gex_engine] module load failed: {_exc}", file=sys.stderr)
    _GEX_AVAILABLE = False
    _gex = None  # type: ignore

# Best Setup: one explained recommendation from every layer above.
try:
    import setup_scan as _setup
    _SETUP_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[setup_scan] module load failed: {_exc}", file=sys.stderr)
    _SETUP_AVAILABLE = False
    _setup = None  # type: ignore

try:
    import setup_board as _sboard
    _SBOARD_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[setup_board] module load failed: {_exc}", file=sys.stderr)
    _SBOARD_AVAILABLE = False
    _sboard = None  # type: ignore

# Track which source served the most recent ticker request, exposed via
# /api/data_source so the frontend can show a status badge.
_LAST_SOURCE: dict = {"source": "yfinance", "schwab_status": None}


# ── Diagnostic logging ─────────────────────────────────────────────────
# Backend exceptions used to be swallowed silently in 29+ places, making
# "why is this ticker showing —" impossible to debug. This helper writes
# structured warnings to stderr (which jerry/launchctl captures into
# ~/.jerry-dashboard/server.log) so post-mortems are actually possible.
#
# Format: [warn] HH:MM:SS  TICKER  where  ExceptionType: message
# Example: [warn] 14:32:09  SNDK    flow_score  TimeoutError: ...
#
# Use this whenever you'd otherwise write `except Exception: pass`.
_LOG_LOCK = __import__("threading").Lock()

def _log_warn(symbol: str | None, where: str, exc: BaseException) -> None:
    """Log a swallowed exception with context. Never raises — even if
    logging itself fails, we silently move on so the original handler
    behavior (don't crash the request) is preserved."""
    try:
        ts = datetime.now().strftime("%H:%M:%S")
        # Coerce symbol to string defensively — callers sometimes pass
        # ints, None, or other types. `(symbol or "—")[:10]` works for
        # strings/None but explodes on ints.
        sym = (str(symbol) if symbol else "—")[:10]
        msg = f"{type(exc).__name__}: {exc}"[:200]
        line = f"[warn] {ts}  {sym:<8}  {where[:30]:<30}  {msg}\n"
        with _LOG_LOCK:
            sys.stderr.write(line)
            sys.stderr.flush()
    except Exception:
        pass


def _schwab() -> object | None:
    """Returns the singleton Schwab client if it's configured + has a
    valid token file. Returns None if Schwab isn't usable, which signals
    callers to fall through to yfinance."""
    if not _SCHWAB_AVAILABLE or _get_schwab_client is None:
        return None
    try:
        c = _get_schwab_client()
        return c if c.is_configured() else None
    except Exception:
        return None

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "index.html"
OUT = HERE / "options_dashboard.html"

# Owned-symbols cache: (timestamp, [symbols]) across all Schwab accounts.
# Refreshed at most every 5 min so highlighting owned names is cheap.
_OWNED_CACHE: tuple | None = None
_OWNED_LOCK = threading.Lock()

# Daily-high rail cache: (timestamp, [rows]). Live quotes for the whole
# watchlist are batched server-side; recomputed at most every ~20s.
_DHIGH_CACHE: tuple | None = None
_DHIGH_LOCK = threading.Lock()
# Per-symbol "last time it touched today's high": {SYM: {"high": float,
# "ts": epoch}}. Updated each time we recompute the rail — when the session
# high advances or the live price is sitting on the high, we stamp `now`.
_DHIGH_SEEN: dict = {}

# Daily-LOW rail — mirror of the daily-high caches, for the right-side rail.
_DLOW_CACHE: tuple | None = None
_DLOW_LOCK = threading.Lock()
_DLOW_SEEN: dict = {}

# Market-breadth scanner: per-symbol live price + day/52w extremes + group meta.
_BREADTH_CACHE: tuple | None = None
_BREADTH_LOCK = threading.Lock()

# Market-context bar: SPY gamma regime + today's macro events + earnings soon.
_CTX_CACHE: tuple | None = None
_CTX_LOCK = threading.Lock()

# Valuation vs history & peers (per active symbol). 6h cache — fundamentals move slowly.
_VAL_CACHE: dict = {}
_VAL_LOCK = threading.Lock()


def _valuation_history(symbol: str) -> list:
    """Annual trailing P/E for up to the last ~5 fiscal years, computed from
    the income statement (diluted EPS, falling back to net income / diluted
    shares) and each fiscal year's average close. This is the honest way to
    get a '5-year average multiple' — no feed carries forward-P/E history.
    Negative-EPS years are excluded (a P/E is meaningless there).
    No history either unless the earnings are known to be in the currency of
    the price (v5.51): Taiwan Semiconductor's are in Taiwan dollars, and its
    US price over them read as a P/E under 1."""
    tk = yf.Ticker(symbol)
    try:
        info = tk.info or {}
    except Exception:
        info = {}
    if not info.get("financialCurrency") or info["financialCurrency"] != info.get("currency"):
        return []
    try:
        inc = tk.income_stmt
    except Exception:
        inc = None
    if inc is None or getattr(inc, "empty", True):
        return []
    eps_row = None
    for name in ("Diluted EPS", "Basic EPS"):
        if name in inc.index:
            eps_row = inc.loc[name]
            break
    ni = inc.loc["Net Income"] if "Net Income" in inc.index else None
    sh = None
    for name in ("Diluted Average Shares", "Basic Average Shares"):
        if name in inc.index:
            sh = inc.loc[name]
            break
    try:
        hist = tk.history(period="6y", interval="1d", auto_adjust=False)
    except Exception:
        hist = None
    if hist is None or hist.empty:
        return []
    closes = hist["Close"].dropna()
    idx = closes.index
    closes.index = idx.tz_convert(None) if getattr(idx, "tz", None) is not None else idx
    years = []
    for col in inc.columns:
        try:
            fy_end = pd.Timestamp(col)
            if fy_end.tzinfo is not None:
                fy_end = fy_end.tz_convert(None)
        except Exception:
            continue
        eps = None
        if eps_row is not None:
            v = eps_row.get(col)
            if v is not None and v == v:
                eps = float(v)
        if eps is None and ni is not None and sh is not None:
            n, s_ = ni.get(col), sh.get(col)
            if n is not None and n == n and s_ and s_ == s_ and float(s_) > 0:
                eps = float(n) / float(s_)
        if eps is None or eps <= 0:
            continue
        win = closes[(closes.index > fy_end - pd.Timedelta(days=365)) & (closes.index <= fy_end)]
        if len(win) < 30:
            continue
        pe = float(win.mean()) / eps
        if not (0 < pe < 300):                    # drop absurd/near-zero-EPS artifacts
            continue
        years.append({"year": int(fy_end.year), "eps": round(eps, 2), "pe": round(pe, 1)})
    years.sort(key=lambda y: y["year"])
    return years[-5:]


# Open-reversal scanner: dip below the regular open, then reclaim it.
_OPENREV_CACHE: tuple | None = None
_OPENREV_LOCK = threading.Lock()
# Reversal times are immutable once found — memoize per (day, symbol) so each
# symbol costs ONE Schwab intraday call per day, not one per poll.
_OPENREV_TIMES: dict = {}
_OPENREV_TIMES_DAY: str | None = None


def _spy_gamma_regime():
    """Market-level gamma read from the SPY option chain: Σ call γ·OI minus
    Σ put γ·OI over the nearest expiries (same convention the Flow tab uses).
    Positive = dealers long gamma → pinning / mean-reversion (premium-friendly);
    negative = short gamma → trending / explosive (premium is a trap). Best-
    effort; returns None if the chain or greeks aren't available."""
    try:
        sc = _schwab()
        if sc is None:
            return None
        spot = None
        q = sc.get_quote("SPY")
        if q:
            spot = _num(q.get("last"))
        if not spot or spot <= 0:
            return None
        # Two bounded calls, never one unbounded one. SPY lists sixty-odd
        # expirations; asking for all of them at a hundred strikes is
        # megabytes, and _get gives up after 15 seconds — which is why this
        # read had been quietly returning None and the header showed a dash.
        # See _gex_chain for the same fix on the Gamma Exposure tab.
        exps = _gex_expirations(sc, "SPY")[:2]   # nearest 2: most intraday gamma
        if not exps:
            return None
        chain = sc.get_option_chain("SPY", expiration=exps[0], to_date=exps[-1],
                                    strike_count=100)
        if not chain:
            return None
        chains = chain.get("chains") or {}
        exps = [e for e in (chain.get("expirations") or sorted(chains.keys()))
                if e in set(exps)]
        if not exps:
            return None
        net = 0.0
        for exp in exps[:2]:                      # nearest 2 expiries: most intraday gamma
            leg = chains.get(exp) or {}
            for c in (leg.get("calls") or []):
                g, oi = _num(c.get("gamma")), _num(c.get("openInterest"))
                if g and oi:
                    net += g * oi * 100 * spot * spot * 0.01
            for p in (leg.get("puts") or []):
                g, oi = _num(p.get("gamma")), _num(p.get("openInterest"))
                if g and oi:
                    net -= g * oi * 100 * spot * spot * 0.01
        if net == 0:
            return None
        return {"regime": "long" if net > 0 else "short",
                "net_gex": round(net / 1e9, 2), "spot": round(spot, 2)}
    except Exception:
        return None


# Gamma exposure needs a chain with per-contract gamma and open interest.
# Schwab is the only provider here that carries both, so this is the whole
# provider interface: one function, one shape, one honest source label.
#
# Development fixtures are OFF unless GEX_DEV_FIXTURES=1 is set in the
# environment. This dashboard is used to place real trades, and a synthetic
# chain that appears whenever the broker token happens to be expired is a
# trap no badge fully defuses. With the flag off, an unavailable chain says
# so; with it on, every payload is stamped source="fixture" and the view
# renders a warning banner instead of a price.
_GEX_FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "gex_dev_chain.json"


def _gex_dev_fixtures_enabled() -> bool:
    return str(os.environ.get("GEX_DEV_FIXTURES", "")).strip().lower() in ("1", "true", "yes")


# The chain is fetched in TWO bounded steps, never in one unbounded call.
#
# Asking Schwab for a chain without a date filter returns EVERY listed
# expiration. On a single-name stock that is a handful; on SPY or QQQ it is
# sixty-odd expirations of dailies, weeklies, monthlies and LEAPS. At a wide
# strike count that is tens of thousands of contracts and many megabytes,
# and `SchwabClient._get` gives every request 15 seconds before it gives up
# and returns None. The Gamma Exposure tab then reported, accurately but
# uselessly, that no chain was available — for the two symbols most people
# open it for. (The same unbounded fetch is why the header's SPY gamma read
# showed a dash.)
#
# Step one enumerates the expirations at a narrow strike count. Step two
# fetches only the expirations actually being measured, at the wide count
# gamma needs. Both are small; neither grows with how many expirations the
# underlying happens to list.
_GEX_INDEX_STRIKES = 10       # step one: just enough to list the expirations
_GEX_WIDE_STRIKES = 200       # step two: the ladder gamma is actually read on
# How many expirations "several" may mean. Summing every expiration on SPY is
# the unbounded call again by another name, so the multi-expiration option is
# capped and the UI names the real number instead of promising "all".
_GEX_MAX_EXPIRATIONS = 8


def _gex_expirations(sc, symbol: str) -> list[str]:
    """Every expiration the underlying lists, from one narrow-ladder call."""
    try:
        idx = sc.get_option_chain(symbol, strike_count=_GEX_INDEX_STRIKES)
    except Exception as exc:  # noqa: BLE001
        _log_warn(symbol, "gex/expirations", exc)
        return []
    if not idx:
        return []
    return list(idx.get("expirations")
                or sorted((idx.get("chains") or {}).keys()))


def _gex_chain(symbol: str, want: str = ""):
    """(chain, source, fetched_at, available, selected) for one underlying.

    `want` is one expiration date, a comma-separated list, "all" for the
    nearest `_GEX_MAX_EXPIRATIONS`, or empty for the nearest one.
    """
    sc = _schwab()
    if sc is not None:
        available = _gex_expirations(sc, symbol)
        if available:
            if want.lower() == "all":
                selected = available[:_GEX_MAX_EXPIRATIONS]
            elif want:
                selected = [e for e in want.split(",") if e in available] \
                    or available[:1]
            else:
                selected = available[:1]
            try:
                # One date range covering exactly what was asked for. Schwab
                # filters server-side, so the response is bounded by the
                # selection rather than by the underlying's listing depth.
                chain = sc.get_option_chain(
                    symbol, expiration=selected[0], to_date=selected[-1],
                    strike_count=_GEX_WIDE_STRIKES)
                if chain and (chain.get("chains") or {}):
                    # A date RANGE can return expirations between the ends
                    # that were not asked for; keep only the selection.
                    keep = set(selected)
                    chain["chains"] = {e: v for e, v in (chain.get("chains") or {}).items()
                                       if e in keep}
                    chain["expirations"] = sorted(chain["chains"].keys())
                    if chain["chains"]:
                        return (chain, "schwab", _now_iso_utc(),
                                available, sorted(chain["chains"].keys()))
            except Exception as exc:  # noqa: BLE001
                _log_warn(symbol, "gex/chain", exc)
    if _gex_dev_fixtures_enabled():
        try:
            data = json.loads(_GEX_FIXTURE_PATH.read_text())
            chain = data.get("chain") or {}
            und = chain.setdefault("underlying", {})
            und["symbol"] = symbol.upper()
            available = list(chain.get("expirations") or [])
            if want.lower() == "all":
                selected = available[:_GEX_MAX_EXPIRATIONS]
            elif want:
                selected = [e for e in want.split(",") if e in available] or available[:1]
            else:
                selected = available[:1]
            return (chain, "fixture", data.get("generated_at"),
                    available, selected)
        except Exception as exc:  # noqa: BLE001
            _log_warn(symbol, "gex/fixture", exc)
    return None, ("schwab" if sc is not None else None), None, [], []


def _now_iso_utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()

# Top-of-page market overview (futures/indices/rates/commodities). Cached ~15s.
_MKT_CACHE: tuple | None = None
_MKT_LOCK = threading.Lock()
# (key/yfinance symbol, [Schwab candidate symbols], display label, suffix).
# Schwab (real-time) is tried first; Yahoo's live chart endpoint is the
# fallback (and always supplies the sparkline). Multiple Schwab candidates
# are sent per instrument because the exact symbol Schwab wants varies:
#   - Futures: "/ES" (continuous front month). Schwab may echo the active
#     contract key back ("/ESM25"), so matching is prefix-based.
#   - Indices/yields: the Trader API uses "$VIX"/"$TNX"; the ".X" suffix is
#     thinkorswim-desktop notation. We send both and match either.
_MKT_INSTRUMENTS = [
    ("ES=F",  ["/ES"],            "S&P Futures",  ""),
    ("NQ=F",  ["/NQ"],            "NASDAQ Fut.",  ""),
    ("YM=F",  ["/YM"],            "Dow Futures",  ""),
    # DXY (US Dollar Index) goes between Dow and the VIX, and HYG (high-yield
    # credit) sits directly UNDER it. In the 5-wide strip "under" means HYG is
    # the tile 5 slots later (same column, next row) — so DXY is here at slot 4
    # and HYG is placed just before Crude (slot 9). The 8 majors keep their
    # original row positions; only this stacked DXY/HYG column is inserted.
    # DXY: Schwab "$DXY" (or "/DX" futures), Yahoo fallback "DX-Y.NYB".
    ("DX-Y.NYB", ["$DXY", "/DX", "$DXY.X"], "US Dollar",  ""),
    ("^VIX",  ["$VIX", "$VIX.X"], "VIX",          ""),
    ("BTC=F", ["/BTC"],           "Bitcoin Fut.", ""),
    ("GC=F",  ["/GC"],            "Gold Futures", ""),
    ("^TNX",  ["$TNX", "$TNX.X"], "10Y Treasury", "%"),
    ("HYG",      ["HYG"],                   "Hi-Yield",   ""),
    ("CL=F",  ["/CL"],            "Crude Oil",    ""),
]


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _yahoo_quote(sym: str):
    """Near-real-time quote via Yahoo's chart endpoint (public, no crumb).
    meta.regularMarketPrice updates continuously — unlike the daily/5m
    download — so the strip actually ticks. Returns (last, prev_close, spark)."""
    try:
        u = ("https://query1.finance.yahoo.com/v8/finance/chart/"
             + urllib.parse.quote(sym) + "?interval=2m&range=1d")
        req = urllib.request.Request(u, headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
            "Accept": "application/json",
        })
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read())
        res = (data.get("chart", {}).get("result") or [None])[0]
        if not res:
            return None, None, []
        meta = res.get("meta", {}) or {}
        last = _num(meta.get("regularMarketPrice"))
        prev = _num(meta.get("chartPreviousClose")) or _num(meta.get("previousClose"))
        q = ((res.get("indicators", {}) or {}).get("quote") or [{}])[0] or {}
        spark = [float(c) for c in (q.get("close") or []) if c is not None]
        if last is None and spark:
            last = spark[-1]
        return last, prev, spark
    except Exception:
        return None, None, []


def _schwab_match(raw: dict, candidates: list):
    """Find a symbol's quote block in a raw Schwab quotes response, tolerating
    the symbol drift that breaks an exact dict lookup:
      1. exact key (case-insensitive),
      2. futures-root prefix — ask "/ES", Schwab answers under "/ESM25",
      3. index ".X" suffix variants — "$VIX" vs "$VIX.X".
    Returns the raw block (with quote/reference/extended sub-objects) or None."""
    if not raw:
        return None
    keys = list(raw.keys())
    upper = {str(k).upper(): k for k in keys}
    for cand in candidates:
        cu = cand.upper()
        # 1. exact
        if cu in upper:
            return raw[upper[cu]]
        # 2. futures root prefix
        if cu.startswith("/"):
            for ku, orig in upper.items():
                if ku.startswith(cu):
                    return raw[orig]
        # 3. index suffix variants — compare with ".X" stripped both ways
        base = cu[:-2] if cu.endswith(".X") else cu
        for ku, orig in upper.items():
            kb = ku[:-2] if ku.endswith(".X") else ku
            if kb == base:
                return raw[orig]
    return None


def _schwab_extract(block: dict):
    """Pull (last, change_pts, change_pct) from a raw Schwab quote block,
    preferring the freshest extended-session print when it is newer than the
    regular print. Futures put data under "quote"; some asset types use
    "regular". Falls back to mark/close so we never drop a live instrument."""
    if not block:
        return None, None, None
    q = block.get("quote") or block.get("regular") or {}
    ext = block.get("extended") or {}
    reg_last = _num(q.get("lastPrice"))
    reg_close = _num(q.get("closePrice"))
    reg_tt = q.get("tradeTime") or q.get("quoteTime") or 0
    ext_last = _num(ext.get("lastPrice"))
    ext_tt = ext.get("tradeTime") or ext.get("quoteTime") or 0
    use_ext = ext_last is not None and ext_last > 0 and ext_tt > reg_tt
    last = ext_last if use_ext else reg_last
    if last is None:
        last = _num(q.get("mark")) or _num(q.get("closePrice"))
    chg_pts = _num(q.get("netChange"))
    chg_pct = _num(q.get("netPercentChange"))
    if use_ext and reg_close:
        try:
            chg_pts = ext_last - reg_close
            chg_pct = (chg_pts / reg_close) * 100.0
        except (TypeError, ZeroDivisionError):
            pass
    # Schwab returns netPercentChange=null for FUTURE assets (only indices
    # carry it). Derive it from the point change so futures show a % too.
    if chg_pct is None and chg_pts is not None and last is not None:
        prev = last - chg_pts
        if prev:
            chg_pct = (chg_pts / prev) * 100.0
    return last, chg_pts, chg_pct


def _market_overview(debug: bool = False):
    """Last / day-change / intraday sparkline for the macro dashboard strip.
    Real-time price comes from Schwab when the account is entitled (futures via
    "/ES", indices via "$VIX"); otherwise from Yahoo's live chart endpoint
    (regularMarketPrice), fetched in parallel so the strip ticks in near real
    time. Pass debug=True to also return the raw Schwab response keys so the
    exact futures/index symbols Schwab serves can be inspected in-browser."""
    raw: dict = {}
    try:
        sc = _schwab()
        if sc is not None:
            all_cands = [c for _, cands, _, _ in _MKT_INSTRUMENTS for c in cands]
            raw = sc.get_quotes_raw(all_cands) or {}
    except Exception:
        raw = {}

    yahoo: dict = {}
    syms = [s for s, _, _, _ in _MKT_INSTRUMENTS]
    try:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for sym, res in zip(syms, ex.map(_yahoo_quote, syms)):
                yahoo[sym] = res
    except Exception:
        yahoo = {}

    out = []
    for sym, cands, label, suffix in _MKT_INSTRUMENTS:
        ylast, yprev, spark = yahoo.get(sym, (None, None, []))
        last = chg_pts = chg_pct = None
        source = None
        block = _schwab_match(raw, cands)
        sw_last, sw_pts, sw_pct = _schwab_extract(block)
        if sw_last is not None and sw_last > 0:       # Schwab real-time
            last = sw_last
            chg_pts = sw_pts
            chg_pct = sw_pct
            source = "schwab"
        elif ylast is not None:                       # Yahoo live
            last = ylast
            if yprev:
                chg_pts = ylast - yprev
                chg_pct = (chg_pts / yprev * 100.0) if yprev else 0.0
            source = "yahoo"

        # ^TNX is sometimes quoted x10 (43.8 == 4.38% yield). Schwab returns
        # the x10 form ($TNX=43.8) while Yahoo's spark is already in %-scale
        # (4.38), so normalize last and the spark INDEPENDENTLY by their own
        # magnitude — otherwise a Yahoo spark gets wrongly divided to 0.44.
        if sym == "^TNX":
            if last is not None and last > 25:
                last /= 10.0
                if chg_pts is not None: chg_pts /= 10.0
            if spark and max(spark) > 25:
                spark = [c / 10.0 for c in spark]

        if last is None:
            out.append({"key": sym, "label": label, "suffix": suffix, "source": None,
                        "last": None, "change_pct": None, "change_pts": None, "spark": []})
            continue
        if not spark:
            spark = [last]
        # Down-sample the spark to ~40 points to keep the payload small.
        if len(spark) > 40:
            step = len(spark) / 40.0
            spark = [spark[int(i * step)] for i in range(40)]
        out.append({
            "key": sym, "label": label, "suffix": suffix, "source": source,
            "last": round(last, 2),
            "change_pct": round(chg_pct, 2) if chg_pct is not None else None,
            "change_pts": round(chg_pts, 2) if chg_pts is not None else None,
            "spark": [round(x, 2) for x in spark],
        })
    if debug:
        # Surface what Schwab actually returned so the live symbol format can
        # be confirmed in-browser (the sandbox can't reach the Schwab API).
        sample = {}
        for k, v in (raw or {}).items():
            q = (v or {}).get("quote") or (v or {}).get("regular") or {}
            sample[k] = {
                "assetMainType": (v or {}).get("assetMainType"),
                "lastPrice": q.get("lastPrice"),
                "netChange": q.get("netChange"),
                "netPercentChange": q.get("netPercentChange"),
            }
        return {"instruments": out, "schwab_keys": list((raw or {}).keys()),
                "schwab_sample": sample}
    return out


# ═══════════════════════════════════════════════════════════════════════════
#  Mirrors of the Streamlit logic (same formulas, same baseline toggle)
# ═══════════════════════════════════════════════════════════════════════════
def round_strike(px: float) -> float:
    if px <= 0:
        return 0.0
    inc = 0.5 if px < 25 else (1.0 if px < 200 else 5.0)
    return round(px / inc) * inc


def load_weekly_data(symbol: str, num_weeks: int, friday_baseline: bool) -> pd.DataFrame:
    # Schwab first (v3.47): cached daily bars with no third-party rate limits
    # and ~10 years of depth, so the weekly chart extends to 30/52 weeks
    # reliably. yfinance stays as the fallback — its throttling was what made
    # the chart appear capped around ~16 weeks.
    df = None
    try:
        c = _schwab() if _SCHWAB_AVAILABLE else None
        bars = c.get_price_history(symbol, days=num_weeks * 7 + 30) if c is not None else None
        if bars and len(bars) >= 20:
            df = pd.DataFrame([
                {"dt": (b.get("date") or "")[:10], "Open": b.get("open"),
                 "High": b.get("high"), "Low": b.get("low"), "Close": b.get("close")}
                for b in bars if b.get("close") is not None
            ])
            df["dt"] = pd.to_datetime(df["dt"])
            df = df.set_index("dt")[["Open", "High", "Low", "Close"]].astype(float)
    except Exception:
        df = None
    if df is None or df.empty:
        stock = yf.Ticker(symbol)
        end = datetime.today()
        start = end - timedelta(days=num_weeks * 10 + 14)
        df = stock.history(start=start, end=end, auto_adjust=False)
        if df.empty:
            return pd.DataFrame()
        df = df[["Open", "High", "Low", "Close"]].copy()
        df.index = pd.to_datetime(df.index).tz_localize(None)
    df["day"] = df.index.day_of_week
    df["week_start"] = df.index - pd.to_timedelta(df.index.day_of_week, unit="D")
    # Prior close for day-over-day excursion math. For each row this is the
    # close of the prior trading day. Monday's prior close is the previous
    # Friday's close, which crosses the weekend gap and that's intentional —
    # an options seller cares about gap+intraday move on Monday.
    df["prev_close"] = df["Close"].shift(1)

    workdays = df[(df["day"] >= 0) & (df["day"] <= 4)]
    rows = []
    import market_calendar as _mktcal
    today_date = _et_today()
    names = {0: "Mon", 1: "Tue", 2: "Wed", 3: "Thu", 4: "Fri"}
    for mon, grp in workdays.groupby("week_start"):
        if grp.empty:
            continue
        # Skip the week in progress: a week counts once its last session,
        # Friday or the Thursday before a holiday Friday, is behind us (v5.51).
        if not _mktcal.week_finished(grp.index[-1].date(), today_date):
            continue
        # Use the first and last available trading day of the week as the
        # weekly anchors. In a normal week these are Mon and Fri. On a
        # Good Friday week they become Mon and Thu. On an MLK Monday week
        # they become Tue and Fri. The Field names below preserve client
        # compatibility — `monday_open` and `friday_close` now mean
        # "first trading day open" and "last trading day close".
        first_row = grp.iloc[0]
        last_row = grp.iloc[-1]
        week_open = float(first_row["Open"])
        week_close = float(last_row["Close"])
        week_high = float(grp["High"].max())
        week_low = float(grp["Low"].min())
        if friday_baseline:
            # Friday baseline mode wants the close of the prior week's
            # last trading day, not specifically a Friday. The original
            # ffill on Friday closes alone misses Good Friday weeks where
            # the prior week's last day was Thursday. Use the first row's
            # `prev_close` instead, which is general purpose.
            prior = first_row.get("prev_close")
            if prior is None or pd.isna(prior) or float(prior) <= 0:
                continue
            baseline = float(prior)
        else:
            baseline = week_open
        high_ret = (week_high / baseline - 1) * 100
        low_ret = (week_low / baseline - 1) * 100
        close_ret = (week_close / baseline - 1) * 100
        # Open return = Monday's open vs the baseline (prior Friday close
        # in friday_baseline mode, or the open itself in monday_open mode
        # which produces 0%). This is the gap that opens the week.
        open_ret = (week_open / baseline - 1) * 100
        high_day = int(grp["High"].idxmax().day_of_week)
        low_day = int(grp["Low"].idxmin().day_of_week)
        # Per day high/low excursion vs the day's prior close. This captures
        # the typical day-over-day intraday move on each weekday — including
        # the weekend gap on Mondays. NOT vs the weekly baseline. Days with
        # no trading data or a missing prior close (first available row) are
        # omitted so the client can skip them when averaging.
        day_breakdown = {}
        for dow_idx in range(5):
            day_rows = grp[grp["day"] == dow_idx]
            if day_rows.empty:
                continue
            prior = day_rows["prev_close"].iloc[0]
            if pd.isna(prior) or float(prior) <= 0:
                continue
            prior_close = float(prior)
            day_high = float(day_rows["High"].max())
            day_low = float(day_rows["Low"].min())
            day_breakdown[names[dow_idx]] = {
                "high": (day_high / prior_close - 1) * 100,
                "low": (day_low / prior_close - 1) * 100,
            }
        rows.append({
            "week_start": mon.strftime("%Y-%m-%d"),
            "baseline": baseline,
            "monday_open": week_open,
            "friday_close": week_close,
            "week_high": week_high,
            "week_low": week_low,
            "high_return": high_ret,
            "low_return": low_ret,
            "close_return": close_ret,
            "open_return": open_ret,
            "high_day": high_day,
            "low_day": low_day,
            "high_day_name": names.get(high_day, "Fri"),
            "low_day_name": names.get(low_day, "Fri"),
            "day_breakdown": day_breakdown,
        })
    out = pd.DataFrame(rows).sort_values("week_start", ascending=False).reset_index(drop=True)
    return out.head(num_weeks)


def _week_from_bars(bars: list, friday_baseline: bool, price=None, day_open=None) -> dict | None:
    """This week's open, the prior week's close and the price, from daily
    bars. The week opens on its first bar: Tuesday after a Monday holiday
    (v5.51: from Wednesday the page measured from that day's own open).
    `price` and `day_open` are the live quote's; without a price the last
    daily close stands in."""
    today = _et_today()
    monday = today - timedelta(days=today.weekday())
    week_open = prior_close = last_close = None
    for b in bars:
        try:
            bd = date.fromisoformat(str(b["date"])[:10])
        except Exception:
            continue
        if bd < monday:
            prior_close = b.get("close") or prior_close
        elif week_open is None:
            week_open = b.get("open")
        last_close = b.get("close") or last_close
    price = price or last_close
    if price is None:
        return None
    week_open = week_open or day_open or price
    baseline = prior_close if friday_baseline and prior_close is not None else week_open
    return {
        "monday_open": float(week_open),
        "current_price": float(price),
        "baseline_price": float(baseline),
        "week_start": monday.strftime("%Y-%m-%d"),
    }


def load_current_week(symbol: str, friday_baseline: bool) -> dict | None:
    # Try Schwab first. We need monday_open, current_price, and prior
    # week's close; Schwab gives us live current price + history bars.
    sc = _schwab()
    if sc is not None:
        try:
            quote = sc.get_quote(symbol)
            bars = sc.get_price_history(symbol, days=30)
            if quote and bars and quote.get("last") is not None:
                _LAST_SOURCE["source"] = "schwab"
                return _week_from_bars(bars, friday_baseline, price=quote["last"],
                                       day_open=quote.get("open") or quote.get("close_prev"))
        except Exception as exc:  # noqa: BLE001
            print(f"[schwab] load_current_week fallback: {exc}", file=sys.stderr)
    # Fallback: yfinance
    _LAST_SOURCE["source"] = "yfinance"
    stock = yf.Ticker(symbol)
    recent = stock.history(period="10d", auto_adjust=False)
    if recent.empty:
        return None
    recent.index = pd.to_datetime(recent.index).tz_localize(None)
    today = _et_today()
    monday = today - timedelta(days=today.weekday())
    mon_open_series = recent[recent.index.date == monday]["Open"]
    if not mon_open_series.empty:
        monday_open = float(mon_open_series.iloc[0])
    else:
        # Monday fallback: find the first weekday >= this Monday's date.
        wk = recent[(recent.index.date >= monday) & (recent.index.day_of_week < 5)]
        monday_open = float(wk["Open"].iloc[0]) if not wk.empty else float(recent["Open"].iloc[-1])
    current_price = float(recent["Close"].iloc[-1])
    # Prior week's last trading day close. In a normal week this is the
    # prior Friday, but on a Good Friday week the prior week's last day
    # is Thursday. Look for the last weekday strictly before this Monday.
    prior_week = recent[(recent.index.date < monday) & (recent.index.day_of_week < 5)]
    prev_fri_close = float(prior_week["Close"].iloc[-1]) if not prior_week.empty else None
    baseline = prev_fri_close if friday_baseline else monday_open
    if baseline is None:
        baseline = monday_open
    return {
        "monday_open": monday_open,
        "current_price": current_price,
        "baseline_price": float(baseline),
        "week_start": monday.strftime("%Y-%m-%d"),
    }


def _append_today_bar(df, symbol: str):
    """Daily history feeds (Schwab get_price_history, yfinance) usually only
    expose the prior session's close until well after the bell, so charts can
    sit a day behind even though the live quote is current. When today's bar
    is missing, synthesize it from the live Schwab quote (open/high/low +
    the last regular-session trade as close) so indicators and the rendered
    candle include the in-progress session. No-op on weekends/holidays, when today is already
    present, or when the quote didn't actually trade today."""
    if _ET is None or df is None or df.empty:
        return df
    today = datetime.now(_ET).date()
    if today.weekday() >= 5:  # Sat/Sun — no session to add
        return df
    try:
        if df.index[-1].date() >= today:
            return df  # already current
    except Exception:
        return df
    sc = _schwab()
    if sc is None:
        return df
    try:
        q = (sc.get_quotes([symbol]) or {}).get(symbol)
    except Exception as exc:  # noqa: BLE001
        print(f"[schwab] _append_today_bar quote failed: {exc}", file=sys.stderr)
        return df
    if not q:
        return df
    # Only append when the quote genuinely traded today — guards against
    # market holidays, where the quote echoes the prior session.
    tt = q.get("trade_time_ms")
    if not tt:
        return df
    try:
        if datetime.fromtimestamp(tt / 1000, _ET).date() != today:
            return df
    except Exception:
        return df
    last = q.get("last")
    if q.get("session") == "extended":
        # After the bell the day closed at its last regular trade, not at the
        # after-hours print (v5.51: an earnings-night drop was drawn as the
        # day's low and close). Before the open the regular block is still
        # yesterday's, and there is no bar to draw.
        last = q.get("regular_last")
        rt = q.get("regular_trade_ms")
        if rt and datetime.fromtimestamp(rt / 1000, _ET).date() != today:
            return df
    if last is None or float(last) <= 0:
        return df
    last = float(last)
    # Treat 0 / missing as "no value" — pre-market, Schwab reports openPrice
    # and low/high as 0 until the regular session opens.
    def _pos(v):
        try:
            v = float(v)
            return v if v > 0 else None
        except (TypeError, ValueError):
            return None
    op = _pos(q.get("open"))
    # No real session open yet (pre-market/pre-open): don't synthesize a bar,
    # or it renders as a giant 0 -> price candle. Wait for a true open.
    if op is None:
        return df
    hi = _pos(q.get("high"))
    lo = _pos(q.get("low"))
    # Keep the bar internally consistent if the live last pierced the
    # session range Schwab reported (and ignore any zero/None bounds).
    hi = max(v for v in (hi, op, last) if v is not None)
    lo = min(v for v in (lo, op, last) if v is not None)
    vol = q.get("volume")
    try:
        df.loc[pd.Timestamp(today), ["Open", "High", "Low", "Close", "Volume"]] = [
            op, hi, lo, last, float(vol) if vol is not None else 0.0,
        ]
        df = df.sort_index()
    except Exception as exc:  # noqa: BLE001
        print(f"[schwab] _append_today_bar append failed: {exc}", file=sys.stderr)
    return df


def load_daily(symbol: str, days: int = 90) -> list[dict]:
    """Fetch daily OHLC for `days` of display, with extra leading bars used
    only for indicator warmup (MACD plus 200-day MA). Each row carries
    pre-computed `macd`, `signal`, `hist`, `ma50`, and `ma200` values.
    Indicator values that haven't warmed up yet are omitted from the row."""
    end = datetime.today()
    # 200 trading days requires ~290 calendar days. Add a buffer so MA200
    # is reliable across the entire 90-day display window for any ticker
    # with sufficient listing history.
    warmup_calendar_days = 320
    df = None

    # Try Schwab first
    sc = _schwab()
    if sc is not None:
        try:
            bars = sc.get_price_history(symbol, days=days + warmup_calendar_days)
            if bars and len(bars) > 30:
                df = pd.DataFrame(bars)
                df["date"] = pd.to_datetime(df["date"])
                df = df.set_index("date")
                df = df.rename(columns={"open": "Open", "high": "High",
                                          "low": "Low", "close": "Close",
                                          "volume": "Volume"})
                df.index = pd.to_datetime(df.index).tz_localize(None)
                _LAST_SOURCE["source"] = "schwab"
        except Exception as exc:  # noqa: BLE001
            print(f"[schwab] load_daily fallback: {exc}", file=sys.stderr)
            df = None

    # Fallback: yfinance
    if df is None or df.empty:
        _LAST_SOURCE["source"] = "yfinance"
        stock = yf.Ticker(symbol)
        start = end - timedelta(days=days + warmup_calendar_days)
        df = stock.history(start=start, end=end, auto_adjust=False)
        if df.empty:
            return []
        df.index = pd.to_datetime(df.index).tz_localize(None)

    # The history feed often lags the live session by a day; splice in
    # today's in-progress bar from the live quote when it's missing.
    df = _append_today_bar(df, symbol)
    closes = df["Close"].astype(float).tolist()

    def ema(vals, period):
        """EMA seeded with SMA of the first `period` non-NaN values. Skips
        any NaN inputs by carrying the previous EMA value forward, so a
        single bad bar doesn't poison the entire downstream series."""
        out = [None] * len(vals)
        if len(vals) < period:
            return out
        seed_end = -1
        for i in range(period - 1, len(vals)):
            window = vals[i - period + 1:i + 1]
            if all(v == v and v is not None for v in window):
                seed_end = i
                break
        if seed_end < 0:
            return out
        out[seed_end] = sum(vals[seed_end - period + 1:seed_end + 1]) / period
        k = 2 / (period + 1)
        for i in range(seed_end + 1, len(vals)):
            v = vals[i]
            if v != v or v is None:
                out[i] = out[i - 1]
            else:
                out[i] = v * k + out[i - 1] * (1 - k)
        return out

    def sma(vals, period):
        """Simple moving average. Handles NaN by skipping that index."""
        out = [None] * len(vals)
        for i in range(period - 1, len(vals)):
            window = vals[i - period + 1:i + 1]
            if any((v is None) or (v != v) for v in window):
                continue
            out[i] = sum(window) / period
        return out

    e12 = ema(closes, 12)
    e26 = ema(closes, 26)
    macd_line = [None if (a is None or b is None) else a - b for a, b in zip(e12, e26)]
    first_valid = next((i for i, v in enumerate(macd_line) if v is not None), -1)
    signal = [None] * len(closes)
    if first_valid >= 0 and first_valid + 9 <= len(closes):
        s = sum(macd_line[first_valid:first_valid + 9])
        signal[first_valid + 8] = s / 9
        k = 2 / 10
        for i in range(first_valid + 9, len(closes)):
            signal[i] = macd_line[i] * k + signal[i - 1] * (1 - k)
    hist = [None if (a is None or b is None) else a - b for a, b in zip(macd_line, signal)]
    ma50 = sma(closes, 50)
    ma200 = sma(closes, 200)
    # EMA21 — matches TradingView's ta.ema(close, 21). Same EMA helper
    # as MACD: SMA seed for first `period` values, then standard EMA.
    ema21 = ema(closes, 21)

    rows = []
    for i, (ts, r) in enumerate(df.iterrows()):
        # Anchor each date to noon ET so JS `new Date(date)` lands on
        # the correct trading-session date in any browser timezone.
        # ISO date alone gets parsed as UTC midnight which renders as
        # the previous calendar day in any timezone west of UTC.
        row = {
            "date": ts.strftime("%Y-%m-%d") + "T12:00:00-04:00",
            "open": float(r.Open), "high": float(r.High),
            "low": float(r.Low), "close": float(r.Close),
        }
        # Volume (v3.98) — swings.analyze reads it for rel-vol chips and the
        # chart's volume histogram; omitting it made every bar volume 0 on
        # the fast (bars=) path.
        try:
            v = getattr(r, "Volume", None)
            if v is not None and v == v:
                row["volume"] = int(v)
        except Exception:  # noqa: BLE001
            pass
        if macd_line[i] is not None:
            row["macd"] = macd_line[i]
        if signal[i] is not None:
            row["signal"] = signal[i]
        if hist[i] is not None:
            row["hist"] = hist[i]
        if ma50[i] is not None:
            row["ma50"] = ma50[i]
        if ma200[i] is not None:
            row["ma200"] = ma200[i]
        if ema21[i] is not None:
            row["ema21"] = ema21[i]
        rows.append(row)

    return rows[-days:] if len(rows) > days else rows


_WEEKX_BARS: dict = {}       # symbol -> (read at, bars), kept only while Yahoo is the source
_WEEKX_RECORD: dict = {}     # (symbol, last finished day, reports) -> its record on this stock


_FUND_KINDS = ("ETF", "INDEX", "MUTUALFUND")
_KIND: dict = {}             # symbol -> Yahoo's instrument type, which does not change


def _is_fund(symbol: str) -> bool:
    """Does Yahoo call it a fund or an index? Its profile is often refused,
    and its price chart names the type too (v5.53). False when neither says."""
    kind = _KIND.get(symbol)
    if not kind:
        kind = str((_ticker_info(symbol, max_wait=0) or {}).get("quoteType")
                   or (_yahoo_day(symbol) or {}).get("kind") or "").upper()
        if kind:
            _KIND[symbol] = kind
    return kind in _FUND_KINDS


def _report_times(symbol: str) -> list | None:
    """Past and coming report times, New York time without a zone. None when
    they are not known: Yahoo answers a refusal with an empty list too, and
    only a fund truly has none."""
    try:
        frame = _earnings_dates(symbol)
    except Exception as exc:  # noqa: BLE001
        _log_warn(symbol, "report times", exc)
        return None
    if frame is None or frame.empty:
        return [] if _is_fund(symbol) else None
    return [(d.tz_convert(_ET).tz_localize(None) if d.tzinfo else d).to_pydatetime() for d in frame.index]


def _yahoo_day(symbol: str) -> dict | None:
    """Today's price and range from Yahoo's chart endpoint, in the names a
    Schwab quote uses. None when it did not answer."""
    u = ("https://query1.finance.yahoo.com/v8/finance/chart/"
         + urllib.parse.quote(symbol) + "?interval=2m&range=1d")
    req = urllib.request.Request(u, headers={
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            res = json.loads(resp.read())["chart"]["result"][0]
        meta = res["meta"]
        last, ms = float(meta["regularMarketPrice"]), int(meta["regularMarketTime"]) * 1000
    except (OSError, KeyError, IndexError, TypeError, ValueError):
        return None
    opens = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("open") or []
    return {"last": last, "regular_last": last, "trade_time_ms": ms, "regular_trade_ms": ms,
            "kind": meta.get("instrumentType"),
            "open": next((v for v in opens if v), None),
            "high": meta.get("regularMarketDayHigh"), "low": meta.get("regularMarketDayLow")}


def _long_bars(symbol: str) -> list[dict]:
    """About three years of daily bars. Schwab's history is cached by its
    client. Yahoo's is not, and the page asks every 30 seconds."""
    sc = _schwab()
    held = _WEEKX_BARS.get(symbol) if sc is None else None
    if held and time.time() - held[0] < 600:
        return held[1]
    bars = [{**b, "date": str(b["date"])[:10]} for b in load_daily(symbol, 820)]
    if sc is None and bars:
        if len(_WEEKX_BARS) > 200:
            _WEEKX_BARS.clear()
        _WEEKX_BARS[symbol] = (time.time(), bars)
    return bars


def _sized_windows(symbol: str, next_report=None):
    """expiry date -> the past windows at the size this stock moves now
    (move_forecast.sized_windows), or None. Never fatal."""
    import move_forecast as mf
    try:
        bars, reports = _long_bars(symbol), _report_times(symbol)
    except Exception as exc:  # noqa: BLE001
        _log_warn(symbol, "sized windows", exc)
        return lambda expiry: None
    now = datetime.now(_ET).replace(tzinfo=None)
    return lambda expiry: mf.sized_windows(bars, reports, now, expiry, next_report)


def week_extremes_for(symbol: str) -> dict:
    """Where this week's high and low should end (week_extremes.py), from
    daily history with today's range and price taken off the live quote."""
    import market_calendar as _mktcal
    import week_extremes as wx
    symbol = symbol.upper().strip()
    now = datetime.now(_ET).replace(tzinfo=None)
    sc = _schwab()
    bars = _long_bars(symbol)
    q = (sc.get_quotes([symbol]) or {}).get(symbol) if sc is not None else None
    if not q or not q.get("last"):
        q = _yahoo_day(symbol) or {}
    if not q.get("last") and _mktcal.is_open(now):
        # The clock would run on over an old price and an old range.
        return {"ok": False, "symbol": symbol, "reason": "Today's price did not load. It will try again."}

    def at(ms):
        return datetime.fromtimestamp(ms / 1000, _ET).replace(tzinfo=None) if ms else None

    price, price_time = q.get("last"), at(q.get("trade_time_ms"))
    # The history is kept ten minutes: today's bar takes the quote's range.
    rt = at(q.get("regular_trade_ms"))
    if bars and rt and rt.date() == now.date():
        if bars[-1]["date"] < now.date().isoformat():
            o = float(q.get("open") or q["regular_last"])
            bars.append({"date": now.date().isoformat(), "open": o, "high": o, "low": o, "close": o})
        b = bars[-1]
        for v in (q.get("high"), q.get("regular_last")):
            b["high"] = max(b["high"], float(v or 0))
        for v in (q.get("low"), q.get("regular_last")):
            b["low"] = min(b["low"], float(v)) if v and float(v) > 0 else b["low"]
        b["close"] = float(q.get("regular_last") or b["close"])
    reports = _report_times(symbol)
    out = wx.build(symbol, bars, price, now, reports, record=False, price_time=price_time)
    if out.get("ok"):
        key = (symbol, now.date().isoformat(), len(bars), len(reports or ()))
        if key not in _WEEKX_RECORD:
            if len(_WEEKX_RECORD) > 500:
                _WEEKX_RECORD.clear()
            _WEEKX_RECORD[key] = wx.track_record(
                wx.model(), wx.clean(bars), {wx.reaction_date(r) for r in reports or ()}, now.date())
        out["record"] = _WEEKX_RECORD[key]
    return out


_UW_DOWN = ("Unusual Whales did not answer, so today's options flow is unavailable. "
            "That says nothing about how busy the tape is.")


def _flow_session() -> date:
    """The session "today's flow" means: today once the bell has rung, the
    last one before that. Without a start UW sends seven days (v5.51)."""
    import market_calendar as _mktcal
    now = datetime.now(_ET)
    if _mktcal.is_session(now.date()) and now.time() >= _mktcal.SESSION_OPEN:
        return now.date()
    return _mktcal.previous_session(now.date())


def _uw_num(v) -> float | None:
    """UW sends most amounts as strings."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _uw_side_shares(a: dict) -> tuple[float | None, float | None]:
    """How much of a flow alert's premium printed at the ask and at the bid,
    0-1 each; the rest printed in between. None when UW did not say: a
    guessed 50% made every alert half bullish (v5.51)."""
    prem = _uw_num(a.get("total_premium"))
    if not prem or prem <= 0:
        return None, None
    ask, bid = (None if v is None else max(0.0, min(1.0, v / prem))
                for v in (_uw_num(a.get("total_ask_side_prem")), _uw_num(a.get("total_bid_side_prem"))))
    return ask, bid


def _uw_options_day(raw) -> dict:
    """The latest day of UW's options-volume rows, with the totals it leaves
    to the reader. Every field is None when UW did not send it."""
    rows = [r for r in (raw if isinstance(raw, list) else [raw]) if isinstance(r, dict)]
    rec = max(rows, key=lambda r: str(r.get("date") or ""), default={})
    n = {k: _uw_num(rec.get(k)) for k in ("call_volume", "put_volume", "call_premium", "put_premium",
                                          "avg_30_day_call_volume", "avg_30_day_put_volume")}

    def both(a, b):
        return None if n[a] is None or n[b] is None else n[a] + n[b]

    def whole(v):
        return None if v is None else int(v)
    return {
        "call_volume": whole(n["call_volume"]), "put_volume": whole(n["put_volume"]),
        "call_premium": n["call_premium"], "put_premium": n["put_premium"],
        "total_volume": whole(both("call_volume", "put_volume")),
        "total_premium": both("call_premium", "put_premium"),
        "avg_volume": whole(both("avg_30_day_call_volume", "avg_30_day_put_volume")),
        # Contracts, like the call and put volume shown beside it.
        "put_call_ratio": (n["put_volume"] / n["call_volume"]
                           if n["put_volume"] is not None and n["call_volume"] else None),
    }


def _uw_iv_rank(uw: Any, symbol: str) -> dict | None:
    """Where implied volatility sits in its own past year, from UW's daily
    volatility. Worked out here because UW's docs show its ready-made rank
    both as 0.65 and as 10.76. None when there is too little history."""
    rows = [r for r in (uw.iv_rank(symbol) or []) if isinstance(r, dict)]
    rows.sort(key=lambda r: str(r.get("date") or ""))
    vols = [_uw_num(r.get("volatility")) for r in rows]
    if not vols or not vols[-1] or vols[-1] <= 0:
        return None
    return rank_and_percentile([v for v in vols if v and v > 0], vols[-1])


def _normalize_flow_trade(a: dict) -> dict:
    """UW flow alert shapes vary across endpoints and over time. Coerce
    one alert to a stable dict the frontend can render without
    defensively checking every field."""
    def _f(*keys, default=None, cast=None):
        for k in keys:
            v = a.get(k)
            if v is None:
                continue
            if cast is None:
                return v
            try:
                return cast(v)
            except (TypeError, ValueError):
                continue
        return default

    t = (_f("type", "option_type", default="") or "").lower()
    side = "call" if t.startswith("c") else ("put" if t.startswith("p") else "?")
    is_sweep = bool(_f("has_sweep", "is_sweep", default=False) or
                    _f("trade_code", default="") == "SWEEP" or
                    "sweep" in str(_f("flags", default="") or "").lower())
    volume, oi = _f("volume", cast=int), _f("open_interest", cast=int)
    ask_pct, bid_pct = _uw_side_shares(a)
    side_label = ("ask" if (ask_pct or 0) >= 0.6 else "bid" if (bid_pct or 0) >= 0.6
                  else "n/a" if ask_pct is None or bid_pct is None else "mid")
    sentiment = "n/a" if side_label == "n/a" else "bullish" if (side == "call" and side_label == "ask") or (side == "put" and side_label == "bid") \
        else ("bearish" if (side == "put" and side_label == "ask") or (side == "call" and side_label == "bid") else "neutral")
    return {
        "ts": _f("executed_at", "trade_time", "created_at", default=None),
        "side": side,
        "strike": _f("strike", default=None, cast=float),
        "expiry": _f("expiry", "expiration", default=None),
        "price": _f("price", "trade_price", default=None, cast=float),
        # total_size is this alert; volume is the contract's whole day.
        "size": _f("total_size", default=None, cast=int),
        "premium": _f("total_premium", "premium", default=0.0, cast=float),
        "open_interest": oi,
        "volume": volume,
        "iv": _f("implied_volatility", "iv", default=None, cast=float),
        "delta": _f("delta", default=None, cast=float),
        "ask_side_pct": ask_pct,
        "side_label": side_label,
        "is_sweep": is_sweep,
        "sentiment": sentiment,
        "vol_oi_ratio": (volume / oi if volume is not None and oi else None),
    }


def _compute_premium_richness(uw: Any, symbol: str) -> dict:
    """Whether options premium for `symbol` is attractive to someone who
    sells it: a score 0-100 and a short verdict.

    What makes premium rich is implied volatility against its own past year,
    so without that there is no verdict. Options volume against its 30-day
    average and a one-sided put/call ratio can lift the score, but cannot
    call cheap options rich (v5.51: every name UW reads was missing here, so
    the scanner never had a row).
    """
    out = {
        "symbol": symbol,
        "score": 0,
        "verdict": "Insufficient data",
        "verdict_class": "verdict-wait",
        "reason": "Unusual Whales sent no volatility history for this stock, so its "
                  "premium cannot be called rich or thin.",
        "stats": {},
        "data_available": False,
    }
    try:
        rank = _uw_iv_rank(uw, symbol)
        day = _uw_options_day(uw.ticker_options_volume(symbol)) if rank else None
    except Exception as exc:  # noqa: BLE001
        _log_warn(symbol, "uw.premium_richness", exc)
        return out
    if not rank:
        return out

    iv_rank = rank["rank"]
    parts = [iv_rank]
    facts = [f"Implied volatility is at {iv_rank:.0f}% of its one-year range"]
    # A day still trading is always below its average, so only a busy one counts.
    rel_vol = day["total_volume"] / day["avg_volume"] if day["total_volume"] and day["avg_volume"] else None
    if rel_vol is not None and rel_vol >= 1:
        parts.append(min(100, 30 * math.log2(rel_vol) + 30))   # 1x = 30, 2x = 60, 4x = 90
        facts.append(f"options volume is {rel_vol:.1f}x its 30-day average")
    pcr = day["put_call_ratio"]
    if pcr is not None and (pcr >= 1.5 or pcr <= 0.7):
        parts.append(70 if pcr >= 2.0 or pcr <= 0.5 else 50)
        facts.append(f"the put/call ratio is {pcr:.2f}")
    # Neither may argue the volatility down, nor call the cheap half rich.
    score = max(iv_rank, sum(parts) / len(parts))
    score = int(round(score if iv_rank >= 50 else min(score, 59)))

    if score >= 75:
        verdict, verdict_class = "Premium is rich", "verdict-sell"
    elif score >= 60:
        verdict, verdict_class = "Premium is moderately rich", "verdict-partial"
    elif score >= 40:
        verdict, verdict_class = "Premium is fair", "verdict-wait"
    else:
        verdict, verdict_class = "Premium is thin", "verdict-avoid"
    return {
        "symbol": symbol,
        "score": score,
        "verdict": verdict,
        "verdict_class": verdict_class,
        "reason": "; ".join(facts) + ".",
        "stats": {
            "total_volume": day["total_volume"],
            "avg_volume": day["avg_volume"],
            "total_premium": day["total_premium"],
            "put_call_ratio": pcr,
            "iv_rank": iv_rank,
            "iv_percentile": rank["percentile"],
        },
        "data_available": True,
    }


def _compute_momentum_score(uw: Any, symbol: str) -> dict:
    """Score a ticker's intraday momentum opportunity by blending
    today's price action (gap, % from open, RVOL) with UW flow score.

    Returns:
      {
        symbol, score 0-100, verdict, verdict_class, reason,
        stats: {gap_pct, open, last, from_open_pct, rvol,
                flow_overall, flow_bullish, flow_bearish, flow_quality},
        data_available
      }
    """
    out = {
        "symbol": symbol,
        "score": 0,
        "verdict": "No data",
        "verdict_class": "verdict-wait",
        "reason": "",
        "stats": {},
        "data_available": False,
    }

    # Pull today's session data. Use Schwab if available (live), fall
    # back to yfinance via load_daily for prev close / avg volume.
    sc = _schwab()
    session_open = last_close = today_vol = prev_close = None
    avg_vol = None
    if sc is not None:
        try:
            quote = sc.get_quote(symbol)
            if quote:
                last_close = float(quote.get("last") or 0) or None
                prev_close = float(quote.get("close_prev") or 0) or None
                # Today's open from intraday bars
                bars = sc.get_intraday(symbol)
                if bars:
                    bars = [b for b in bars if b.get("open") is not None]
                    if bars:
                        session_open = float(bars[0].get("open"))
                        today_vol = sum((b.get("volume") or 0) for b in bars)
        except Exception as exc:
            _log_warn(symbol, "momentum.intraday", exc)
    # Fall back to daily bars if intraday data unavailable
    if session_open is None or last_close is None:
        try:
            daily = load_daily(symbol, days=5)
            if daily and len(daily) >= 1:
                today_bar = daily[-1]
                session_open = session_open or float(today_bar.get("open") or 0) or None
                last_close = last_close or float(today_bar.get("close") or 0) or None
                if len(daily) >= 2:
                    prev_close = prev_close or float(daily[-2].get("close") or 0) or None
                today_vol = today_vol or int(today_bar.get("volume") or 0) or None
        except Exception as exc:
            _log_warn(symbol, "momentum.daily_fallback", exc)
    if session_open is None or last_close is None:
        return out

    # 20-day average volume
    try:
        daily_for_avg = load_daily(symbol, days=25)
        if daily_for_avg and len(daily_for_avg) >= 2:
            prior_vols = [d.get("volume") or 0 for d in daily_for_avg[:-1] if d.get("volume")]
            if prior_vols:
                avg_vol = sum(prior_vols) / len(prior_vols)
    except Exception as exc:
        _log_warn(symbol, "momentum.avg_vol", exc)

    gap_pct = None
    if prev_close and prev_close > 0:
        gap_pct = ((session_open - prev_close) / prev_close) * 100.0
    from_open_pct = ((last_close - session_open) / session_open) * 100.0
    rvol = (today_vol / avg_vol) if (today_vol and avg_vol and avg_vol > 0) else None

    # UW flow score for the ticker
    flow_overall = flow_bull = flow_bear = flow_quality = None
    flow_reason = None
    if uw is not None:
        try:
            fs = _compute_flow_score(uw, symbol, last_close)
            if fs.get("data_available"):
                flow_overall = fs.get("overall")
                flow_bull = fs.get("bullish")
                flow_bear = fs.get("bearish")
                flow_quality = fs.get("quality")
                flow_reason = fs.get("reason")
        except Exception as exc:
            _log_warn(symbol, "momentum.flow_score", exc)

    # ── Score computation ──
    # Bullish momentum is the bull case for this scanner (intraday
    # long opportunities); bearish momentum is mirror. Final score
    # 0-100 where 50 = neutral. Above 65 = strong bullish, below 35 =
    # strong bearish.
    bull_points = 0.0
    bear_points = 0.0

    # Price action: gap up is bullish, gap down is bearish.
    if gap_pct is not None:
        if gap_pct >= 1.0:
            bull_points += min(20, gap_pct * 4)  # 5% gap = 20 pts
        elif gap_pct <= -1.0:
            bear_points += min(20, abs(gap_pct) * 4)
    # Position vs open (holding gains = bullish; fading = bearish)
    if from_open_pct >= 0.5:
        bull_points += min(20, from_open_pct * 4)
    elif from_open_pct <= -0.5:
        bear_points += min(20, abs(from_open_pct) * 4)
    # RVOL: high relative volume amplifies whichever direction is winning.
    if rvol is not None and rvol >= 1.5:
        rvol_bonus = min(15, (rvol - 1.0) * 10)
        if bull_points > bear_points:
            bull_points += rvol_bonus
        elif bear_points > bull_points:
            bear_points += rvol_bonus
    # UW flow bias: very strong amplifier when present.
    if flow_overall is not None and flow_quality is not None and flow_quality >= 30:
        if flow_overall >= 60:
            bull_points += min(35, (flow_overall - 50) * 1.4)
        elif flow_overall <= 40:
            bear_points += min(35, (50 - flow_overall) * 1.4)

    score = int(round(50 + (bull_points - bear_points) / 2))
    score = max(0, min(100, score))

    # Verdict classification
    has_flow = flow_overall is not None
    flow_aligned = (
        has_flow and (
            (bull_points > bear_points and flow_overall >= 55) or
            (bear_points > bull_points and flow_overall <= 45)
        )
    )
    flow_diverges = (
        has_flow and (
            (bull_points > bear_points + 10 and flow_overall <= 45) or
            (bear_points > bull_points + 10 and flow_overall >= 55)
        )
    )

    unconfirmed = "Flow not yet confirming." if has_flow else "No flow read to confirm it."
    if score >= 70 and flow_aligned:
        verdict = "Flow-confirmed bullish breakout"
        verdict_class = "verdict-sell"
        reason = f"Price ({from_open_pct:+.2f}% from open) + UW flow agree on upside. Bull setup."
    elif score >= 70:
        verdict = "Bullish momentum"
        verdict_class = "verdict-sell"
        reason = f"Price action bullish (gap {gap_pct:+.2f}%, +{from_open_pct:.2f}% from open). {unconfirmed}"
    elif score <= 30 and flow_aligned:
        verdict = "Flow-confirmed bearish breakdown"
        verdict_class = "verdict-avoid"
        reason = f"Price + UW flow agree on downside."
    elif score <= 30:
        verdict = "Bearish momentum"
        verdict_class = "verdict-avoid"
        reason = f"Price action bearish ({from_open_pct:+.2f}% from open). {unconfirmed}"
    elif flow_diverges:
        verdict = "Flow divergence"
        verdict_class = "verdict-partial"
        reason = "Price and flow disagree. Watch for which side wins."
    elif rvol is not None and rvol < 0.7:
        verdict = "Avoid · low liquidity"
        verdict_class = "verdict-wait"
        reason = f"RVOL {rvol:.2f}x is below normal. Thin tape, momentum trades unreliable."
    elif flow_quality is not None and flow_quality < 25 and abs(score - 50) < 10:
        verdict = "Noisy · ignore"
        verdict_class = "verdict-wait"
        reason = "Flow is weak and price is uncommitted."
    else:
        verdict = "Mild lean"
        verdict_class = "verdict-wait"
        reason = "No strong setup yet."

    return {
        "symbol": symbol,
        "score": score,
        "verdict": verdict,
        "verdict_class": verdict_class,
        "reason": reason,
        "stats": {
            "gap_pct": round(gap_pct, 2) if gap_pct is not None else None,
            "session_open": round(session_open, 2),
            "last": round(last_close, 2),
            "from_open_pct": round(from_open_pct, 2),
            "rvol": round(rvol, 2) if rvol is not None else None,
            "today_volume": today_vol,
            "avg_volume": int(avg_vol) if avg_vol else None,
            "flow_overall": flow_overall,
            "flow_bullish": flow_bull,
            "flow_bearish": flow_bear,
            "flow_quality": flow_quality,
            "flow_reason": flow_reason,
        },
        "data_available": True,
    }


def _compute_flow_score(uw: Any, symbol: str, current_price: float = 0.0) -> dict:
    """Build a decision-grade flow score for `symbol` from UW data.

    Returns:
      {
        "symbol": str,
        "overall": int 0-100,             # 50 = neutral
        "bullish": int 0-100,
        "bearish": int 0-100,
        "quality": int 0-100,             # 0 = noise, 100 = high-conviction
        "cc_risk": int 0-100,             # 0 = safe to sell calls, 100 = avoid
        "verdict": str,                   # human-readable
        "verdict_class": str,             # "verdict-sell" | "verdict-wait" | "verdict-avoid" | "verdict-partial"
        "reason": str,                    # why this verdict
        "stats": {                        # raw inputs for transparency
          "total_call_premium": float,
          "total_put_premium": float,
          "ask_side_call_premium": float,
          "ask_side_put_premium": float,
          "call_sweeps": int,
          "put_sweeps": int,
          "call_above_strike_premium": float,  # bullish flow above current price
          "put_below_strike_premium": float,   # bearish flow below current price
          "alert_count": int,
        },
        "data_available": bool,
      }

    Scoring model (relative-to-ticker):
      - Pull today's flow_alerts for the symbol.
      - Sum call premium, put premium, ask-side variants, sweep counts.
      - Bullish = blend of (ask-side call share, call sweep ratio, premium magnitude).
      - Bearish = mirror for puts.
      - Quality = total premium / alert_count (avg trade size signal) +
                  ask-side concentration (high = directional conviction) +
                  premium magnitude vs a noise floor.
      - CC Risk = bullish call premium concentrated AT or ABOVE current
                  price (the calls Jerry would be selling). Even if
                  overall bullish is moderate, calls ABOVE strike are
                  exactly what threatens a covered-call writer.
    """
    # Default empty payload if UW has no flow for this symbol today.
    empty = {
        "symbol": symbol,
        "overall": 50, "bullish": 0, "bearish": 0, "quality": 0, "cc_risk": 0,
        "verdict": "No unusual flow", "verdict_class": "verdict-wait",
        "reason": "Today's options flow is quiet. Standard covered-call decisioning applies.",
        "stats": {
            "total_call_premium": 0.0, "total_put_premium": 0.0,
            "ask_side_call_premium": 0.0, "ask_side_put_premium": 0.0,
            "call_sweeps": 0, "put_sweeps": 0,
            "call_above_strike_premium": 0.0, "put_below_strike_premium": 0.0,
            "alert_count": 0,
        },
        "data_available": False,
    }

    session = _flow_session().isoformat()
    empty["session"] = session
    if session != _et_today().isoformat():
        empty["reason"] = (f"No unusual options flow in the last session ({session}). "
                           "Standard covered-call decisioning applies.")
    # A call that failed is not a quiet tape (v5.51).
    unavailable = {**empty, "overall": None, "verdict": "Flow unavailable",
                   "reason": _UW_DOWN, "unavailable": True}
    alerts = uw.flow_alerts(symbol, limit=200, min_premium=0, newer_than=session)
    if alerts is None:
        return unavailable
    if not alerts:
        return empty
    if not current_price or current_price <= 0:
        # Covered-call risk needs a price; the newest alert carries one.
        current_price = next((p for p in (_uw_num(a.get("underlying_price")) for a in alerts
                                          if isinstance(a, dict)) if p), 0.0)

    # Aggregate — UW alert payloads vary; tolerate missing fields.
    total_call_prem = 0.0
    total_put_prem = 0.0
    ask_call_prem = 0.0
    ask_put_prem = 0.0
    call_sweeps = 0
    put_sweeps = 0
    call_above = 0.0
    put_below = 0.0
    n_alerts = 0
    call_known = put_known = 0.0        # premium whose side UW gave
    for a in alerts:
        try:
            t = (a.get("type") or a.get("option_type") or "").lower()
            prem = float(a.get("total_premium") or a.get("premium") or 0)
            if prem <= 0:
                continue
            n_alerts += 1
            share, _ = _uw_side_shares(a)
            ask_share = prem * (share or 0.0)
            known = prem if share is not None else 0.0
            # Sweep flag — different keys observed across UW responses.
            is_sweep = bool(a.get("has_sweep") or a.get("is_sweep") or
                            (a.get("trade_code") == "SWEEP") or
                            ((a.get("flags") or []) and "sweep" in str(a.get("flags")).lower()))
            try:
                strike = float(a.get("strike") or 0)
            except (TypeError, ValueError):
                strike = 0.0
            if t.startswith("c"):
                total_call_prem += prem
                call_known += known
                ask_call_prem += ask_share
                if is_sweep:
                    call_sweeps += 1
                # Calls AT or ABOVE current price are the dangerous ones
                # for covered-call writers.
                if current_price > 0 and strike >= current_price:
                    call_above += ask_share
            elif t.startswith("p"):
                total_put_prem += prem
                put_known += known
                ask_put_prem += ask_share
                if is_sweep:
                    put_sweeps += 1
                if current_price > 0 and strike <= current_price:
                    put_below += ask_share
        except Exception:  # noqa: BLE001
            continue

    if n_alerts == 0:
        return empty
    if call_known + put_known <= 0:
        return {**unavailable, "reason": "Unusual Whales did not say which side today's options traded "
                                         "on, so the flow cannot be read as bullish or bearish."}

    # ── Bullish sub-score ──
    # Ask-side call concentration + sweep density + total premium magnitude.
    call_ask_share = (ask_call_prem / call_known) if call_known > 0 else 0.0
    call_sweep_share = (call_sweeps / max(1, n_alerts))
    # Magnitude factor: log-scaled. $50K = 30, $500K = 60, $5M = 90.
    import math
    mag_factor = 0.0
    if ask_call_prem > 0:
        mag_factor = max(0, min(100, 30 * math.log10(max(ask_call_prem, 1) / 5000.0)))
    bullish = int(round(
        0.45 * (call_ask_share * 100) +
        0.20 * (call_sweep_share * 100) +
        0.35 * mag_factor
    ))
    bullish = max(0, min(100, bullish))

    # ── Bearish sub-score (mirror) ──
    put_ask_share = (ask_put_prem / put_known) if put_known > 0 else 0.0
    put_sweep_share = (put_sweeps / max(1, n_alerts))
    put_mag = 0.0
    if ask_put_prem > 0:
        put_mag = max(0, min(100, 30 * math.log10(max(ask_put_prem, 1) / 5000.0)))
    bearish = int(round(
        0.45 * (put_ask_share * 100) +
        0.20 * (put_sweep_share * 100) +
        0.35 * put_mag
    ))
    bearish = max(0, min(100, bearish))

    # ── Quality sub-score ──
    # Total ask-side premium (conviction) + sweep prevalence + alert count.
    total_ask = ask_call_prem + ask_put_prem
    quality_mag = 0.0
    if total_ask > 0:
        quality_mag = max(0, min(100, 30 * math.log10(max(total_ask, 1) / 5000.0)))
    quality_count = max(0, min(100, n_alerts * 5))  # 20+ alerts = full credit
    sweep_share = ((call_sweeps + put_sweeps) / max(1, n_alerts))
    quality = int(round(
        0.50 * quality_mag +
        0.25 * quality_count +
        0.25 * (sweep_share * 100)
    ))
    quality = max(0, min(100, quality))

    # ── Covered Call Risk sub-score ──
    # Concentration of bullish flow AT or ABOVE current price is the
    # exact signal that threatens a covered-call writer. Even a moderate
    # overall bullish reading is dangerous if the flow is targeting
    # strikes at-or-above where Jerry would sell.
    if current_price > 0 and ask_call_prem > 0:
        above_share = call_above / ask_call_prem  # 0-1
    else:
        above_share = 0.0
    cc_risk_mag = 0.0
    if call_above > 0:
        cc_risk_mag = max(0, min(100, 30 * math.log10(max(call_above, 1) / 5000.0)))
    # Heavy weight on above-strike concentration; bonus for bullish strength.
    cc_risk = int(round(
        0.55 * (above_share * 100) +
        0.25 * cc_risk_mag +
        0.20 * bullish
    ))
    cc_risk = max(0, min(100, cc_risk))

    # ── Overall flow score (50 = neutral) ──
    # Bullish above 50, bearish below 50, scaled by quality (low quality
    # means the score tilts back toward 50 — noise should not move us).
    raw_tilt = (bullish - bearish) / 2.0  # -50..+50
    quality_factor = quality / 100.0
    overall = int(round(50 + raw_tilt * quality_factor))
    overall = max(0, min(100, overall))

    # ── Verdict for the covered-call use case ──
    # User decision: override fires when Bullish ≥ 70 AND CC Risk ≥ 70.
    verdict = "Flow neutral"
    verdict_class = "verdict-wait"
    reason = "Flow signal is mixed or quiet. Standard covered-call decisioning applies."

    if bullish >= 70 and cc_risk >= 70:
        verdict = "Avoid selling calls"
        verdict_class = "verdict-avoid"
        reason = (f"Aggressive bullish call flow targeting strikes at or above ${current_price:.2f}. "
                  f"Ask-side call premium dominates ({call_ask_share:.0%} ask-side). "
                  f"Selling calls into this risks immediate assignment.")
    elif bullish >= 60 and cc_risk >= 60:
        verdict = "Sell higher strike only"
        verdict_class = "verdict-partial"
        reason = (f"Bullish flow is meaningful and concentrated above current price. "
                  f"If selling calls, push strike further OTM than usual to avoid the targeted zone.")
    elif bearish >= 70 and quality >= 50:
        verdict = "Downside risk elevated"
        verdict_class = "verdict-partial"
        reason = (f"Heavy put flow ({put_ask_share:.0%} ask-side). "
                  f"Covered calls collect premium but offer limited downside protection. "
                  f"Consider collar or reduce stock exposure.")
    elif bullish < 40 and bearish < 40 and quality < 30:
        verdict = "Noisy flow — ignore"
        verdict_class = "verdict-wait"
        reason = "Total flow magnitude is low and direction is mixed. Not enough conviction to act on."
    elif overall >= 55 and bullish < 60:
        verdict = "Mild bullish lean"
        verdict_class = "verdict-sell"
        reason = "Slight positive bias but not strong enough to threaten a covered-call sale at typical OTM strikes."
    elif overall <= 45 and bearish < 60:
        verdict = "Mild bearish lean"
        verdict_class = "verdict-sell"
        reason = "Slight negative bias. Covered-call premium may compensate, but watch for follow-through."
    else:
        verdict = "Flow supports selling calls"
        verdict_class = "verdict-sell"
        reason = "Flow is neutral-to-fading. Premium harvest looks clean at the usual delta target."

    return {
        "symbol": symbol,
        "overall": overall,
        "bullish": bullish,
        "bearish": bearish,
        "quality": quality,
        "cc_risk": cc_risk,
        "verdict": verdict,
        "verdict_class": verdict_class,
        "reason": reason,
        "stats": {
            "total_call_premium": round(total_call_prem, 2),
            "total_put_premium": round(total_put_prem, 2),
            "ask_side_call_premium": round(ask_call_prem, 2),
            "ask_side_put_premium": round(ask_put_prem, 2),
            "call_sweeps": call_sweeps,
            "put_sweeps": put_sweeps,
            "call_above_strike_premium": round(call_above, 2),
            "put_below_strike_premium": round(put_below, 2),
            "alert_count": n_alerts,
        },
        "session": session,
        "data_available": True,
    }


# ─── Pure math layer ───────────────────────────────────────────────
# EMA, RSI, ATR and Black-Scholes price and greeks live in metrics.py
# (v1.40 split). Names re-imported so call sites are unchanged.
from metrics import (  # noqa: F401
    _ema,
    _rsi,
    _atr,
    _norm_cdf,
    _bs_delta,
    _bs_theta,
    _bs_gamma,
    _bs_vega,
    _bs_price,
    one_sigma_move,
    normalize_iv,
    rank_and_percentile,
    risk_free_rate,
    year_fraction,
)



def backtest_ema_pullback(symbol: str, direction: str = "long",
                          lookback_days: int = 365,
                          ema_fast: int = 9, ema_med: int = 21,
                          ema_slow: int = 50, slope_bars: int = 10) -> dict:
    """Backtest the EMA pullback strategy on daily bars.

    Configurable EMA periods (default 9/21/50) and trend-slope lookback
    (default 10 bars). The strategy logic is identical regardless of
    period choice — only the indicator values change.

    Long setup (rules ALL must be true):
      Trend: close > fast > med > slow EMA, slow EMA rising over slope_bars.
      Pullback: low of (current bar OR prior 1-2 bars) touched fast EMA from above
                (low <= fast EMA × 1.005).
      Confirmation: bar closes back above fast EMA AND closes green AND closes
                    above prior bar's high.
      Filter: RSI(14) between 40 and 70 at confirmation bar.
      Filter: confirmation bar's range <= 1.5 × ATR(14) (no climax candle).

    Short setup mirrors the above for downtrends.
    """
    direction = direction.lower().strip()
    if direction not in ("long", "short"):
        return {"error": "direction must be 'long' or 'short'"}
    # Sanity-clamp EMA periods so users can't pass garbage and crash the loop.
    ema_fast = max(2, min(200, int(ema_fast or 9)))
    ema_med = max(ema_fast + 1, min(300, int(ema_med or 21)))
    ema_slow = max(ema_med + 1, min(500, int(ema_slow or 50)))
    slope_bars = max(2, min(50, int(slope_bars or 10)))

    bars = load_daily(symbol, days=lookback_days)
    if not bars or len(bars) < ema_slow + slope_bars + 5:
        return {"error": f"insufficient daily bars (need ≥ {ema_slow + slope_bars + 5})"}

    closes = [b["close"] for b in bars]
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    opens = [b["open"] for b in bars]
    ema9 = _ema(closes, ema_fast)
    ema21 = _ema(closes, ema_med)
    ema50 = _ema(closes, ema_slow)
    rsi14 = _rsi(closes, 14)
    atr14 = _atr(bars, 14)

    trades: list[dict] = []

    in_trade = False
    entry_idx = entry_price = stop = 0
    entry_date = ""
    bars_in_trade = 0

    # Need ema_slow + slope_bars bars of warmup
    start = ema_slow + slope_bars
    for i in range(start, len(bars)):
        if any(x[i] is None for x in (ema9, ema21, ema50, rsi14, atr14)):
            continue
        if any(x[i - slope_bars] is None for x in (ema50,)):
            continue

        c = closes[i]; h = highs[i]; l = lows[i]; o = opens[i]
        e9 = ema9[i]; e21 = ema21[i]; e50 = ema50[i]
        r = rsi14[i]; a = atr14[i]
        prev_h = highs[i - 1]; prev_l = lows[i - 1]

        # Manage open trade first
        if in_trade:
            bars_in_trade += 1
            exit_reason = None
            exit_price = None
            if direction == "long":
                if l <= stop:
                    exit_reason = "stop"
                    exit_price = stop
                elif c < e21 and bars_in_trade >= 1:
                    exit_reason = "trend_break"
                    exit_price = c
                elif bars_in_trade >= 10:
                    exit_reason = "time_stop"
                    exit_price = c
            else:  # short
                if h >= stop:
                    exit_reason = "stop"
                    exit_price = stop
                elif c > e21 and bars_in_trade >= 1:
                    exit_reason = "trend_break"
                    exit_price = c
                elif bars_in_trade >= 10:
                    exit_reason = "time_stop"
                    exit_price = c

            if exit_reason:
                pnl_pct = ((exit_price - entry_price) / entry_price * 100.0
                           if direction == "long"
                           else (entry_price - exit_price) / entry_price * 100.0)
                risk_per_share = abs(entry_price - stop)
                r_multiple = ((exit_price - entry_price) / risk_per_share
                              if direction == "long"
                              else (entry_price - exit_price) / risk_per_share) if risk_per_share > 0 else 0
                trades.append({
                    "entry_date": entry_date,
                    "exit_date": bars[i]["date"][:10] if isinstance(bars[i]["date"], str) else str(bars[i]["date"])[:10],
                    "entry_price": round(entry_price, 2),
                    "exit_price": round(exit_price, 2),
                    "stop": round(stop, 2),
                    "pnl_pct": round(pnl_pct, 2),
                    "r_multiple": round(r_multiple, 2),
                    "bars_held": bars_in_trade,
                    "exit_reason": exit_reason,
                })
                in_trade = False

        # Look for new entry (only if not in trade)
        if not in_trade:
            # Trend filter
            if direction == "long":
                trend_ok = (c > e9 > e21 > e50) and (e50 > ema50[i - slope_bars])
            else:
                trend_ok = (c < e9 < e21 < e50) and (e50 < ema50[i - slope_bars])
            if not trend_ok:
                continue

            # Pullback: confirmation candle must follow a touch of 9 EMA
            # within prior 1-2 bars (i.e. yesterday or day before).
            if direction == "long":
                touched = (prev_l <= ema9[i - 1] * 1.005) or \
                          (lows[i - 2] <= ema9[i - 2] * 1.005 if ema9[i - 2] else False)
            else:
                touched = (prev_h >= ema9[i - 1] * 0.995) or \
                          (highs[i - 2] >= ema9[i - 2] * 0.995 if ema9[i - 2] else False)
            if not touched:
                continue

            # Confirmation candle (today)
            if direction == "long":
                conf = (c > e9) and (c > o) and (c > prev_h)
            else:
                conf = (c < e9) and (c < o) and (c < prev_l)
            if not conf:
                continue

            # RSI filter
            if direction == "long":
                if not (40 <= r <= 70):
                    continue
            else:
                if not (30 <= r <= 60):
                    continue

            # No climax candle
            today_range = h - l
            if today_range > 1.5 * a:
                continue

            # Need bar i+1 for entry — guard against last bar
            if i + 1 >= len(bars):
                continue

            entry_idx = i + 1
            entry_price = opens[entry_idx]
            if direction == "long":
                stop = l - 0.10 * a
            else:
                stop = h + 0.10 * a
            entry_date = bars[entry_idx]["date"][:10] if isinstance(bars[entry_idx]["date"], str) else str(bars[entry_idx]["date"])[:10]
            in_trade = True
            bars_in_trade = 0

    # Close any open trade at last bar
    if in_trade and trades and entry_price > 0:
        last = bars[-1]
        last_close = last["close"]
        pnl_pct = ((last_close - entry_price) / entry_price * 100.0
                   if direction == "long"
                   else (entry_price - last_close) / entry_price * 100.0)
        risk_per_share = abs(entry_price - stop)
        r_multiple = ((last_close - entry_price) / risk_per_share
                      if direction == "long"
                      else (entry_price - last_close) / risk_per_share) if risk_per_share > 0 else 0
        trades.append({
            "entry_date": entry_date,
            "exit_date": last["date"][:10] if isinstance(last["date"], str) else str(last["date"])[:10],
            "entry_price": round(entry_price, 2),
            "exit_price": round(last_close, 2),
            "stop": round(stop, 2),
            "pnl_pct": round(pnl_pct, 2),
            "r_multiple": round(r_multiple, 2),
            "bars_held": bars_in_trade,
            "exit_reason": "open_at_end",
        })

    # Stats
    wins = [t for t in trades if t["pnl_pct"] > 0]
    losses = [t for t in trades if t["pnl_pct"] <= 0]
    n_trades = len(trades)
    win_rate = (len(wins) / n_trades * 100.0) if n_trades else 0.0
    avg_win_pct = (sum(t["pnl_pct"] for t in wins) / len(wins)) if wins else 0.0
    avg_loss_pct = (sum(t["pnl_pct"] for t in losses) / len(losses)) if losses else 0.0
    expectancy_pct = (win_rate / 100.0 * avg_win_pct) + ((1 - win_rate / 100.0) * avg_loss_pct)
    sum_wins = sum(t["pnl_pct"] for t in wins)
    sum_losses_abs = abs(sum(t["pnl_pct"] for t in losses))
    profit_factor = (sum_wins / sum_losses_abs) if sum_losses_abs > 0 else (float('inf') if sum_wins > 0 else 0.0)

    # ── REALISTIC PERFORMANCE METRICS ──
    # The OLD equity curve compounded pnl_pct/100 each trade, which is
    # equivalent to "bet 100% of capital every trade" — not how anyone
    # actually trades. That math made winners look like get-rich-quick
    # and losers look catastrophic.
    #
    # Two honest replacements, both reported:
    #
    # 1) total_R: sum of R-multiples. R = (exit_price - entry_price) /
    #    risk_per_share where risk_per_share = entry_price - stop. This is
    #    the standard Van Tharp / Tom Basso strategy report. It says
    #    "strategy made N units of risk over the year." Independent of
    #    position size and capital. Most useful single number.
    #
    # 2) equity curve at 1% risk: simulate a 1% account-equity risk per
    #    trade. New equity = equity × (1 + 0.01 × R_multiple). This is
    #    realistic position sizing — what the strategy actually returns
    #    if you risk 1% of equity per trade.
    sum_r = sum(t.get("r_multiple", 0) for t in trades)
    avg_r = (sum_r / n_trades) if n_trades else 0.0
    win_r_avg = (sum(t["r_multiple"] for t in wins) / len(wins)) if wins else 0.0
    loss_r_avg = (sum(t["r_multiple"] for t in losses) / len(losses)) if losses else 0.0
    expectancy_R = (win_rate / 100.0 * win_r_avg) + ((1 - win_rate / 100.0) * loss_r_avg)

    # Equity curve at 1% risk per trade
    RISK_PCT = 0.01  # 1% of equity per trade — Jerry's preferred risk size
    equity = 1.0
    eq_pts = []
    peak = equity
    max_dd = 0.0
    for t in trades:
        # Each R worth of stop-distance = RISK_PCT of equity, so trade
        # P&L in equity terms is R × RISK_PCT.
        equity *= (1.0 + t.get("r_multiple", 0) * RISK_PCT)
        eq_pts.append({"date": t["exit_date"], "equity": round(equity, 4)})
        if equity > peak:
            peak = equity
        dd = (peak - equity) / peak * 100.0 if peak > 0 else 0.0
        if dd > max_dd:
            max_dd = dd
    total_return_pct = (equity - 1.0) * 100.0

    # Profit factor must be JSON-serialisable (no inf).
    if profit_factor == float('inf'):
        profit_factor = 999.99

    return {
        "symbol": symbol.upper(),
        "direction": direction,
        "lookback_days": lookback_days,
        "ema_fast": ema_fast,
        "ema_med": ema_med,
        "ema_slow": ema_slow,
        "slope_bars": slope_bars,
        "bars_tested": len(bars),
        "n_trades": n_trades,
        "win_rate_pct": round(win_rate, 1),
        "avg_win_pct": round(avg_win_pct, 2),
        "avg_loss_pct": round(avg_loss_pct, 2),
        "expectancy_pct": round(expectancy_pct, 2),
        # New honest metrics — see comments above
        "total_R": round(sum_r, 2),                       # sum of R-multiples
        "avg_R": round(avg_r, 2),                         # average R per trade
        "expectancy_R": round(expectancy_R, 3),           # R-weighted expectancy
        "win_R_avg": round(win_r_avg, 2),
        "loss_R_avg": round(loss_r_avg, 2),
        "risk_pct_per_trade": RISK_PCT * 100,             # 1.0 — for label
        "profit_factor": round(profit_factor, 2),
        "max_dd_pct": round(max_dd, 2),
        "total_return_pct": round(total_return_pct, 2),   # NOW: 1% risk model
        "trades": trades,
        "equity_curve": eq_pts,
    }


def ema_pullback_setup_state(symbol: str, direction: str = "long",
                             ema_fast: int = 9, ema_med: int = 21,
                             ema_slow: int = 50, slope_bars: int = 10) -> dict:
    """Live setup state for the EMA pullback strategy on `symbol`.
    Used by the watchlist scanner to flag tickers currently in setup.

    Configurable EMA periods (default 9/21/50) and trend-slope lookback
    (default 10 bars). Same logic as the backtest.

    Returns one of these states:
      "no_trend"      — fails trend filter; not a candidate
      "in_trend"      — trend OK but no recent fast EMA touch
      "pulled_back"   — trend OK, recent fast EMA touch, awaiting confirmation
      "confirmed"     — confirmation candle printed today (entry tomorrow)
    """
    direction = direction.lower().strip()
    if direction not in ("long", "short"):
        return {"error": "direction must be 'long' or 'short'"}
    ema_fast = max(2, min(200, int(ema_fast or 9)))
    ema_med = max(ema_fast + 1, min(300, int(ema_med or 21)))
    ema_slow = max(ema_med + 1, min(500, int(ema_slow or 50)))
    slope_bars = max(2, min(50, int(slope_bars or 10)))

    bars = load_daily(symbol, days=max(120, ema_slow + slope_bars + 30))
    if not bars or len(bars) < ema_slow + slope_bars + 5:
        return {"symbol": symbol, "state": "no_data"}

    closes = [b["close"] for b in bars]
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    opens = [b["open"] for b in bars]
    ema9 = _ema(closes, ema_fast)
    ema21 = _ema(closes, ema_med)
    ema50 = _ema(closes, ema_slow)
    rsi14 = _rsi(closes, 14)
    atr14 = _atr(bars, 14)

    i = len(bars) - 1
    if any(x[i] is None for x in (ema9, ema21, ema50, rsi14, atr14)) or ema50[i - slope_bars] is None:
        return {"symbol": symbol, "state": "no_data"}

    c = closes[i]; h = highs[i]; l = lows[i]; o = opens[i]
    e9 = ema9[i]; e21 = ema21[i]; e50 = ema50[i]
    r = rsi14[i]; a = atr14[i]
    prev_h = highs[i - 1]; prev_l = lows[i - 1]

    # Trend
    if direction == "long":
        trend_ok = (c > e9 > e21 > e50) and (e50 > ema50[i - slope_bars])
    else:
        trend_ok = (c < e9 < e21 < e50) and (e50 < ema50[i - slope_bars])
    if not trend_ok:
        return {
            "symbol": symbol, "state": "no_trend",
            "close": round(c, 2), "ema9": round(e9, 2),
            "ema21": round(e21, 2), "ema50": round(e50, 2),
            "rsi14": round(r, 1),
        }

    # Pullback (last 1-2 bars touched 9 EMA from the trend side)
    if direction == "long":
        touched = (prev_l <= ema9[i - 1] * 1.005) or \
                  (lows[i - 2] <= ema9[i - 2] * 1.005 if ema9[i - 2] else False)
    else:
        touched = (prev_h >= ema9[i - 1] * 0.995) or \
                  (highs[i - 2] >= ema9[i - 2] * 0.995 if ema9[i - 2] else False)

    # Confirmation
    if direction == "long":
        conf = touched and (c > e9) and (c > o) and (c > prev_h) \
               and (40 <= r <= 70) and ((h - l) <= 1.5 * a)
    else:
        conf = touched and (c < e9) and (c < o) and (c < prev_l) \
               and (30 <= r <= 60) and ((h - l) <= 1.5 * a)

    if conf:
        # Suggested stop
        if direction == "long":
            stop_px = round(l - 0.10 * a, 2)
        else:
            stop_px = round(h + 0.10 * a, 2)
        return {
            "symbol": symbol, "state": "confirmed",
            "close": round(c, 2), "ema9": round(e9, 2),
            "ema21": round(e21, 2), "ema50": round(e50, 2),
            "rsi14": round(r, 1), "atr14": round(a, 2),
            "suggested_stop": stop_px,
            "suggested_entry": "next bar open",
        }
    if touched:
        return {
            "symbol": symbol, "state": "pulled_back",
            "close": round(c, 2), "ema9": round(e9, 2),
            "ema21": round(e21, 2), "ema50": round(e50, 2),
            "rsi14": round(r, 1), "atr14": round(a, 2),
        }
    return {
        "symbol": symbol, "state": "in_trend",
        "close": round(c, 2), "ema9": round(e9, 2),
        "ema21": round(e21, 2), "ema50": round(e50, 2),
        "rsi14": round(r, 1), "atr14": round(a, 2),
    }


def _et_today() -> date:
    """Today in New York. The server's clock is UTC, a day ahead from 7 or
    8 PM Eastern."""
    return datetime.now(_ET).date() if _ET is not None else date.today()


def _weekly_expiries(expirations, friday_from: date | None = None, day_from: date | None = None) -> list[date]:
    """The weekly expiries among `expirations`, soonest first: Fridays, and
    the Thursday of a week whose Friday is a holiday (v5.51: next week's
    2026-12-31 was skipped for 2027-01-08). `friday_from` counts by the
    Friday the week closes on, `day_from` by the expiry day itself."""
    import market_calendar as _mktcal
    out = set()
    for e in expirations or []:
        try:
            d = pd.Timestamp(e).date()
        except Exception:  # noqa: BLE001
            continue
        if not _mktcal.is_weekly_expiry(d):
            continue
        if friday_from is not None and _mktcal.expiry_friday(d) < friday_from:
            continue
        if day_from is not None and d < day_from:
            continue
        out.add(d)
    return sorted(out)


def _asked_expiry(target_exp, expirations) -> date | None:
    """The expiry asked for by name, when it is listed at all (v5.51: a daily
    or monthly one was silently swapped for the nearest Friday)."""
    if not target_exp:
        return None
    try:
        req = pd.Timestamp(target_exp).date()
        return req if any(pd.Timestamp(e).date() == req for e in expirations or []) else None
    except Exception:  # noqa: BLE001
        return None


def next_friday(from_: date | None = None) -> date:
    """The Friday closing the week to trade: this week's, or next week's from
    expiry day on (Thursday when the Friday is a holiday). New York's day,
    not the server's UTC one (v5.51)."""
    import market_calendar as _mktcal
    d = from_ or _et_today()
    fri = _mktcal.expiry_friday(d)
    return fri if d < _mktcal.weekly_expiry(fri) else fri + timedelta(days=7)


def load_option_chain(
    symbol: str,
    target_fri: date,
    target_exp: str | None = None,
) -> tuple[list, list, str | None, list[str]]:
    # Try Schwab first.
    sc = _schwab()
    if sc is not None:
        try:
            chain = sc.get_option_chain(symbol)
            if chain and chain.get("expirations"):
                # Weekly expiries from target_fri's week on (same as the yf path)
                valid = _weekly_expiries(chain["expirations"], friday_from=target_fri)
                if valid:
                    expirations_str = [e.strftime("%Y-%m-%d") for e in valid[:13]]
                    exp = _asked_expiry(target_exp, chain["expirations"]) or valid[0]
                    exp_str = exp.strftime("%Y-%m-%d")
                    legs = chain["chains"].get(exp_str)
                    if legs:
                        # Schwab already provides Greeks. Pass them through;
                        # back-fill any missing fields with our own BS calc
                        # using the underlying's last as spot.
                        spot = chain.get("underlying", {}).get("last") or 0
                        days_to_exp = max((exp - date.today()).days, 1)
                        T = days_to_exp / 365.0
                        def _greek(v, lo, hi):
                            # Schwab marks greeks it can't compute as -999
                            # (frequent outside regular hours) and sometimes
                            # NaN. Anything outside the plausible range is
                            # "missing" so it gets a BS backfill instead of
                            # reaching the client as a bogus live value.
                            try:
                                f = float(v)
                            except (TypeError, ValueError):
                                return None
                            if f != f or f < lo or f > hi:
                                return None
                            return f
                        # Live rate + this symbol's dividend yield, so the
                        # BS backfill below matches the greeks Schwab sends.
                        _gr, _gq = _greek_inputs(symbol)
                        def _normalize_rows(rows, side):
                            out = []
                            for r in rows:
                                strike = float(r.get("strike", 0))
                                bid = float(r.get("bid") or 0)
                                ask = float(r.get("ask") or 0)
                                last = float(r.get("last") or 0)
                                iv = float(r.get("iv") or 0)
                                delta = _greek(r.get("delta"), -1.0, 1.0)
                                theta = _greek(r.get("theta"), -900.0, 900.0)
                                gamma = _greek(r.get("gamma"), -900.0, 900.0)
                                vega = _greek(r.get("vega"), -900.0, 900.0)
                                # est flags tell the client which greeks are
                                # Schwab's own vs our BS backfill, so the UI
                                # can label estimates honestly.
                                delta_est = delta is None
                                theta_est = theta is None
                                if delta is None:
                                    delta = _delta_from_iv(spot, strike, T, iv, side, r=_gr, q=_gq)
                                if theta is None:
                                    theta = _bs_theta(spot, strike, T, iv, side, r=_gr, q=_gq)
                                if gamma is None:
                                    gamma = _bs_gamma(spot, strike, T, iv, r=_gr, q=_gq)
                                if vega is None:
                                    vega = _bs_vega(spot, strike, T, iv, r=_gr, q=_gq)
                                out.append({
                                    "strike": strike,
                                    **_leg_quote(bid, ask, last),
                                    "volume": int(r.get("volume") or 0),
                                    "openInterest": int(r.get("openInterest") or 0),
                                    "iv": iv,
                                    "delta": delta,
                                    "theta": theta,
                                    "gamma": gamma,
                                    "vega": vega,
                                    "delta_est": delta_est,
                                    "theta_est": theta_est,
                                })
                            return sorted(out, key=lambda x: x["strike"])
                        _LAST_SOURCE["source"] = "schwab"
                        return (_normalize_rows(legs.get("calls", []), "call"),
                                _normalize_rows(legs.get("puts", []), "put"),
                                exp_str,
                                expirations_str)
        except Exception as exc:  # noqa: BLE001
            print(f"[schwab] load_option_chain fallback: {exc}", file=sys.stderr)
    # Fallback: yfinance
    _LAST_SOURCE["source"] = "yfinance"
    stock = yf.Ticker(symbol)
    try:
        exps = stock.options
    except Exception as exc:
        _log_warn(symbol, "yf.options", exc)
        return [], [], None, []
    valid = _weekly_expiries(exps, friday_from=target_fri)
    if not valid:
        return [], [], None, []

    # Limit the picker list to roughly the next 13 weekly Fridays so the
    # dropdown stays scannable. The full list of monthlies remains in yf.
    expirations_str = [e.strftime("%Y-%m-%d") for e in valid[:13]]

    exp = _asked_expiry(target_exp, exps) or valid[0]

    try:
        opt = stock.option_chain(exp.strftime("%Y-%m-%d"))
    except Exception as exc:
        _log_warn(symbol, "yf.option_chain", exc)
        return [], [], None, expirations_str

    def safe_float(v, default=0.0):
        try:
            f = float(v)
            return default if f != f else f  # NaN check
        except (TypeError, ValueError):
            return default

    def safe_int(v, default=0):
        return int(safe_float(v, default))

    spot = float(stock.history(period="1d", auto_adjust=False)["Close"].iloc[-1])
    days_to_exp = max((exp - date.today()).days, 1)
    T = days_to_exp / 365.0

    # yfinance publishes no greeks, so every one below is ours: give them the
    # live rate and dividend yield rather than the library defaults.
    _gr, _gq = _greek_inputs(symbol)
    def to_rows(df, side):
        out = []
        for r in df.itertuples():
            strike = safe_float(getattr(r, "strike", 0))
            bid = safe_float(getattr(r, "bid", 0))
            ask = safe_float(getattr(r, "ask", 0))
            last = safe_float(getattr(r, "lastPrice", 0))
            iv = safe_float(getattr(r, "impliedVolatility", 0))
            out.append({
                "strike": strike,
                **_leg_quote(bid, ask, last),
                "volume": safe_int(getattr(r, "volume", 0)),
                "openInterest": safe_int(getattr(r, "openInterest", 0)),
                "iv": iv,
                "delta": _delta_from_iv(spot, strike, T, iv, side, r=_gr, q=_gq),
                "theta": _bs_theta(spot, strike, T, iv, side, r=_gr, q=_gq),
                "gamma": _bs_gamma(spot, strike, T, iv, r=_gr, q=_gq),
                "vega": _bs_vega(spot, strike, T, iv, r=_gr, q=_gq),
                # yfinance chains carry no greeks — everything above is BS.
                "delta_est": True,
                "theta_est": True,
            })
        return sorted(out, key=lambda x: x["strike"])

    return to_rows(opt.calls, "call"), to_rows(opt.puts, "put"), exp.strftime("%Y-%m-%d"), expirations_str




def _hv_realized(closes: list[float], window: int = 20) -> float | None:
    """Annualized realized volatility from a list of close prices.
    Returns None if the closes list is too short."""
    import math
    if len(closes) < window + 1:
        return None
    # Log returns over the trailing `window` days
    rets = []
    for i in range(len(closes) - window, len(closes)):
        if i <= 0:
            continue
        if closes[i - 1] <= 0 or closes[i] <= 0:
            continue
        rets.append(math.log(closes[i] / closes[i - 1]))
    if len(rets) < 2:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(252)


def _strike_for_delta(spot: float, target_delta: float, T: float, sigma: float,
                       side: str, r: float = 0.045, q: float = 0.0) -> float:
    """Find the strike that yields the target delta via binary search.
    side='call' → target_delta should be 0..1 (e.g. 0.20).
    side='put'  → target_delta should be -1..0 (e.g. -0.20).
    Returns the strike rounded to nearest dollar.
    """
    import math
    if spot <= 0 or T <= 0 or sigma <= 0:
        return spot
    # For a call: as strike increases, delta decreases. Binary search the
    # strike between spot * 0.5 and spot * 1.8.
    lo = spot * 0.5
    hi = spot * 1.8
    for _ in range(40):
        mid = (lo + hi) / 2
        d = _bs_delta(spot, mid, T, sigma, side, r, q)
        if side == "call":
            # higher strike = lower delta
            if d > target_delta:
                lo = mid
            else:
                hi = mid
        else:
            # higher strike = LESS negative put delta (closer to zero)
            if d < target_delta:
                hi = mid
            else:
                lo = mid
    return round((lo + hi) / 2)


# ─────────────────────────────────────────────────────────────────────────
# Earnings ladder (#3) — for the past N earnings dates, the move the report
# made (close before it to close after it) against the stock's usual 5-day
# move going in.
# ─────────────────────────────────────────────────────────────────────────
def _ttl_memoize(ttl_seconds: float):
    """In-memory TTL memoization for pure-ish per-symbol builders. Keys on the
    call args, serves a cached result while fresh, and never caches failures
    (None or a dict carrying an "error" key) so one upstream hiccup can't pin a
    bad result. Thread-safe."""
    def deco(fn):
        store: dict = {}
        lock = threading.Lock()

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                key = (args, tuple(sorted(kwargs.items())))
            except Exception:
                return fn(*args, **kwargs)   # unhashable args — skip cache
            now = time.time()
            with lock:
                hit = store.get(key)
                if hit is not None and (now - hit[0]) < ttl_seconds:
                    return hit[1]
            val = fn(*args, **kwargs)
            if val is not None and not (isinstance(val, dict) and val.get("error")):
                with lock:
                    store[key] = (time.time(), val)
                    if len(store) > 256:
                        store.pop(min(store, key=lambda k: store[k][0]), None)
            return val
        return wrapper
    return deco


def _finished_closes(pairs) -> dict:
    """{iso date: close} without today's while the market is trading: a close
    so far is not a close."""
    import market_calendar as _mktcal
    now = datetime.now(_ET) if _ET is not None else datetime.now()
    live = now.date().isoformat() if _mktcal.is_open(now) else None
    return {d: float(c) for d, c in pairs if d != live}


@_ttl_memoize(900)        # earnings dates don't change intraday
def build_earnings_ladder(symbol: str, n_events: int = 8) -> dict:
    """For the past N earnings events on `symbol`, compute:
        - realized_move_pct: abs % move, the close before the report to the
          close after it (earnings_scan.earnings_reactions)
        - usual_move_pct: a 5-day ATM straddle priced from the stock's own
          20-day volatility going in, as % of spot
        - inside_usual: the report moved it no more than that
    Returns {ticker, events: [...], summary: {inside_usual, n, ...}, source}.
    No past option price is in here, so nothing about who won (v5.51): the
    20 quiet days before a report are not what its options cost."""
    import math
    out = {"ticker": symbol, "events": [], "summary": {}, "source": "hv20"}
    try:
        import yfinance as yf
    except Exception as exc:
        out["error"] = f"yfinance not available: {exc}"
        return out
    try:
        tk = yf.Ticker(symbol)
        # earnings_dates: yfinance returns a DataFrame indexed by earnings
        # datetime, with columns including 'EPS Estimate', 'Reported EPS',
        # 'Surprise(%)'. We just need the index dates.
        ed = None
        try:
            ed = tk.get_earnings_dates(limit=n_events * 4)  # over-fetch then trim
        except Exception:
            ed = getattr(tk, "earnings_dates", None)
        if ed is None or len(ed) == 0:
            out["error"] = "No earnings history available"
            return out
        # Filter to past events only (yfinance includes upcoming).
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        # yfinance index is timezone-aware DatetimeIndex
        past = []
        for ts in ed.index:
            try:
                # Some yfinance versions return tz-naive; handle both
                dt = ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else ts
                if dt.tzinfo is None:
                    from datetime import timezone as _tz
                    dt = dt.replace(tzinfo=_tz.utc)
                if dt < now:
                    past.append(dt)
            except Exception:
                continue
        past.sort(reverse=True)
        past = past[:n_events]
        if not past:
            out["error"] = "No past earnings found"
            return out
        # Pull a wide history range covering the earliest event
        oldest = min(past).date()
        from datetime import timedelta
        hist_start = (oldest - timedelta(days=60)).isoformat()
        hist_end = (max(past).date() + timedelta(days=10)).isoformat()
        hist = tk.history(start=hist_start, end=hist_end, auto_adjust=False)
        if hist is None or len(hist) == 0:
            out["error"] = "Price history empty"
            return out
        by_day = _finished_closes((str(d.date()), c) for d, c in hist["Close"].dropna().items())
        hist_dates, closes = list(by_day), list(by_day.values())
        import earnings_scan as _es
        events_out = []
        for r in reversed(_es.earnings_reactions(ed.index, by_day)[-n_events:]):
            pre_idx = hist_dates.index(r["before"])
            if pre_idx < 21:
                continue
            spot = closes[pre_idx]
            # HV20 leading into earnings
            window_closes = closes[pre_idx - 21:pre_idx + 1]
            hv20 = _hv_realized(window_closes, window=20)
            if hv20 is None or hv20 <= 0 or spot <= 0:
                continue
            T = 5.0 / 365.0
            usual = (_bs_price(spot, spot, T, hv20, "call")
                     + _bs_price(spot, spot, T, hv20, "put")) / spot * 100.0
            moved = abs(r["move_pct"])
            events_out.append({
                "date": r["date"],
                "spot": round(spot, 2),
                "hv20_pct": round(hv20 * 100, 1),
                "usual_move_pct": round(usual, 2),
                "realized_move_pct": round(moved, 2),
                "inside_usual": moved <= usual,
            })
        out["events"] = events_out
        if events_out:
            n = len(events_out)
            out["summary"] = {
                "n": n,
                "inside_usual": sum(e["inside_usual"] for e in events_out),
                "avg_usual": round(sum(e["usual_move_pct"] for e in events_out) / n, 2),
                "avg_realized": round(sum(e["realized_move_pct"] for e in events_out) / n, 2),
            }
    except Exception as exc:  # noqa: BLE001
        import traceback
        out["error"] = f"{exc}"
        out["trace"] = traceback.format_exc()[:500]
    return out


# ─────────────────────────────────────────────────────────────────────────
# Walk-forward backtest (#5) — every Monday in the test window, "open" a
# strategy at synthetic strikes, hold to Friday expiration, mark P/L.
# Synthetic prices use HV20 as IV proxy (B1 approach).
# ─────────────────────────────────────────────────────────────────────────
def backtest_strategy(symbol: str, strategy: str, weeks: int = 52,
                      target_delta: float = 0.20) -> dict:
    """Walk-forward weekly backtest. Strategies supported:
    covered_call, cash_secured_put, short_strangle, iron_condor,
    bull_put_spread, jade_lizard, wheel.
    Returns weekly P/L series + summary stats. All P/L in $/share unless
    flagged otherwise. Conservative bias: spread/slippage ignored.
    """
    # Same rate + dividend inputs the live chain uses, so a backtested
    # "0.20 delta" strike is the same strike the app would actually pick.
    _bt_r, _bt_q = _greek_inputs(symbol)
    import math
    import market_calendar as _mktcal
    out = {
        "ticker": symbol,
        "strategy": strategy,
        "weeks_requested": weeks,
        "target_delta": target_delta,
        "trades": [],
        "summary": {},
        "source": "synthetic-hv20",
    }
    try:
        import yfinance as yf
    except Exception as exc:
        out["error"] = f"yfinance not available: {exc}"
        return out
    try:
        from datetime import date, timedelta
        end = date.today()
        # Pull enough history: need 30 extra days for HV warmup
        start = end - timedelta(days=int(weeks * 7) + 60)
        tk = yf.Ticker(symbol)
        hist = tk.history(start=start.isoformat(), end=end.isoformat(), auto_adjust=False)
        if hist is None or len(hist) < 30:
            out["error"] = "Insufficient price history"
            return out
        dates_idx = [d.date() for d in hist.index]
        closes = list(hist["Close"].astype(float))
        # Find every Monday in the dataset that has a corresponding Friday
        # 4 trading days later. We iterate and score each cycle.
        trades = []
        i = 21  # need 20 days of history for HV
        while i < len(dates_idx) - 5:
            d = dates_idx[i]
            if d.weekday() != 0:  # Monday
                i += 1
                continue
            # The week's expiry: Friday, or Thursday when that Friday is a
            # holiday (v5.51: those weeks were left out). Skip the week if
            # its bar isn't in the dataset.
            friday_idx = None
            expiry = _mktcal.weekly_expiry(_mktcal.expiry_friday(d))
            for j in range(i + 1, min(i + 8, len(dates_idx))):
                if dates_idx[j] == expiry:
                    friday_idx = j
                    break
            if friday_idx is None:
                i += 1
                continue
            spot = closes[i]
            spot_exp = closes[friday_idx]
            iv = _hv_realized(closes[max(0, i - 21):i + 1], window=20)
            if iv is None or iv <= 0:
                i += 1
                continue
            dte = (dates_idx[friday_idx] - d).days
            T = dte / 365.0
            # Build the strategy's legs at entry, compute entry credit/debit
            # via _bs_price, then compute expiration P/L from intrinsic
            # value at spot_exp.
            legs = _build_legs_for_backtest(strategy, spot, T, iv, target_delta,
                                            _bt_r, _bt_q)
            if not legs:
                i += 1
                continue
            entry_credit = 0.0
            for leg in legs:
                # qty positive = long (we paid premium); qty negative = short (we received)
                px = _bs_price(spot, leg["strike"], T, iv, leg["type"])
                entry_credit += -leg["sign"] * px  # short=+credit, long=−credit
            # Expiration P/L: intrinsic at spot_exp for each leg
            exp_pl = 0.0
            for leg in legs:
                intrinsic = (max(0.0, spot_exp - leg["strike"]) if leg["type"] == "call"
                             else max(0.0, leg["strike"] - spot_exp))
                # Long = +intrinsic gained; short = −intrinsic owed
                exp_pl += leg["sign"] * intrinsic
            total_pl = entry_credit + exp_pl
            trades.append({
                "monday": d.isoformat(),
                "friday": dates_idx[friday_idx].isoformat(),
                "spot_open": round(spot, 2),
                "spot_close": round(spot_exp, 2),
                "iv": round(iv, 4),
                "credit": round(entry_credit, 2),
                "exp_value": round(exp_pl, 2),
                "pl": round(total_pl, 2),
                "win": total_pl > 0,
                "strikes": [leg["strike"] for leg in legs],
            })
            i = friday_idx + 1  # jump to after this Friday
        if not trades:
            out["error"] = "No valid weekly cycles found"
            return out
        # Summary stats
        n = len(trades)
        wins = sum(1 for t in trades if t["win"])
        total_pl = sum(t["pl"] for t in trades)
        avg_pl = total_pl / n
        # Max drawdown over running cumulative P/L
        cum = 0.0; peak = 0.0; max_dd = 0.0
        for t in trades:
            cum += t["pl"]
            peak = max(peak, cum)
            max_dd = max(max_dd, peak - cum)
        # Sharpe-ish: mean / stdev, annualized roughly by sqrt(52)
        mean_pl = avg_pl
        var = sum((t["pl"] - mean_pl) ** 2 for t in trades) / (n - 1) if n > 1 else 0
        stdev = math.sqrt(var)
        sharpe = (mean_pl / stdev) * math.sqrt(52) if stdev > 0 else 0.0
        # Annualized return as % of spot using avg spot over period
        avg_spot = sum(t["spot_open"] for t in trades) / n
        annual_pct = (total_pl / avg_spot) * 100.0 * (52.0 / n) if avg_spot > 0 and n > 0 else 0.0
        out["trades"] = trades
        out["summary"] = {
            "n_cycles": n,
            "wins": wins,
            "win_rate_pct": round(100.0 * wins / n, 1),
            "total_pl": round(total_pl, 2),
            "avg_pl": round(avg_pl, 2),
            "max_drawdown": round(max_dd, 2),
            "sharpe_approx": round(sharpe, 2),
            "annual_return_pct": round(annual_pct, 2),
            "avg_spot": round(avg_spot, 2),
        }
    except Exception as exc:  # noqa: BLE001
        import traceback
        out["error"] = f"{exc}"
        out["trace"] = traceback.format_exc()[:500]
    return out


def _build_legs_for_backtest(strategy: str, spot: float, T: float,
                              iv: float, target_delta: float,
                              r: float = 0.045, q: float = 0.0) -> list:
    """Returns list of {type, strike, sign} legs for the strategy.
    sign=+1 for long, -1 for short. The strikes use _strike_for_delta
    for premium-selling strategies; defined-risk strategies use natural
    wing widths.
    """
    legs = []
    # 0.20 delta short call, 0.20 delta short put — the foundation
    sc_strike = _strike_for_delta(spot, target_delta, T, iv, "call", r, q)
    sp_strike = _strike_for_delta(spot, -target_delta, T, iv, "put", r, q)
    if strategy == "covered_call":
        # Long stock + short OTM call. Stock leg approximated by holding
        # shares; for backtest purposes use put-call parity: long stock
        # = long ATM call + short ATM put. But that distorts results.
        # Simpler: for covered call we model JUST the call premium leg
        # since the stock P/L is independent of IV and a straight
        # underlying P/L plot. Note this clearly in summary.
        legs.append({"type": "call", "strike": sc_strike, "sign": -1})
    elif strategy == "cash_secured_put":
        legs.append({"type": "put", "strike": sp_strike, "sign": -1})
    elif strategy == "short_strangle":
        legs.append({"type": "call", "strike": sc_strike, "sign": -1})
        legs.append({"type": "put",  "strike": sp_strike, "sign": -1})
    elif strategy == "iron_condor":
        # Short strangle + long wings ~$5 further OTM
        wing = max(2.0, round(spot * 0.02))
        legs.append({"type": "call", "strike": sc_strike, "sign": -1})
        legs.append({"type": "call", "strike": sc_strike + wing, "sign": +1})
        legs.append({"type": "put",  "strike": sp_strike, "sign": -1})
        legs.append({"type": "put",  "strike": sp_strike - wing, "sign": +1})
    elif strategy == "bull_put_spread":
        wing = max(2.0, round(spot * 0.02))
        legs.append({"type": "put", "strike": sp_strike, "sign": -1})
        legs.append({"type": "put", "strike": sp_strike - wing, "sign": +1})
    elif strategy == "jade_lizard":
        # Short put + bear call spread. Width chosen so total credit ≥ width
        wing = max(2.0, round(spot * 0.02))
        legs.append({"type": "put",  "strike": sp_strike, "sign": -1})
        legs.append({"type": "call", "strike": sc_strike, "sign": -1})
        legs.append({"type": "call", "strike": sc_strike + wing, "sign": +1})
    elif strategy == "wheel":
        # Per-week the wheel simulates a CSP. If assigned (spot < strike at
        # expiry), real wheel switches to covered call next week. Modeling
        # the full state machine is more complex; the simplified version
        # backtests as a sequence of CSPs which captures the income side.
        legs.append({"type": "put", "strike": sp_strike, "sign": -1})
    else:
        return []
    return legs



# yfinance's earnings_dates, fetched once per symbol and shared. Both
# loaders below need it and both used to fetch it — two identical slow calls
# in every build, and it is a build-time dependency of every symbol switch.
# A real answer is kept for an hour; earnings dates do not move inside one.
# An empty answer is kept only briefly, because yfinance answers a throttle
# with an empty frame, and an empty frame pinned for an hour would read as
# "no earnings" on a symbol that reports next week — the one thing a
# premium seller must not be told. Failures are not kept at all.
_EARN_CACHE: dict = {}      # symbol -> (fetched_at, earnings_dates)
_EARN_INFLIGHT: dict = {}   # symbol -> {"done": Event, "error": exc | None}
_EARN_LOCK = threading.Lock()
_EARN_TTL = 3600
_EARN_EMPTY_TTL = 300
_EARN_FLIGHT_WAIT = 60.0


def _earnings_dates(symbol: str):
    """The earnings_dates frame for `symbol`, one fetch shared by everyone
    asking at once. Raises what yfinance raised, so each caller keeps its
    own handling of a failure."""
    now = time.time()
    with _EARN_LOCK:
        hit = _EARN_CACHE.get(symbol)
        if hit is not None:
            frame = hit[1]
            ttl = _EARN_EMPTY_TTL if (frame is None or frame.empty) else _EARN_TTL
            if (now - hit[0]) < ttl:
                return frame
        flight = _EARN_INFLIGHT.get(symbol)
        leader = flight is None
        if leader:
            flight = {"done": threading.Event(), "error": None}
            _EARN_INFLIGHT[symbol] = flight
    if not leader:
        flight["done"].wait(_EARN_FLIGHT_WAIT)
        if flight["error"] is not None:
            raise flight["error"]
        with _EARN_LOCK:
            hit = _EARN_CACHE.get(symbol)
        if hit is None:
            raise RuntimeError(f"earnings dates for {symbol} did not arrive in time")
        return hit[1]
    try:
        frame = yf.Ticker(symbol).earnings_dates
        with _EARN_LOCK:
            _EARN_CACHE[symbol] = (time.time(), frame)
            if len(_EARN_CACHE) > 2000:
                _EARN_CACHE.pop(next(iter(_EARN_CACHE)))
        return frame
    except Exception as exc:  # noqa: BLE001
        flight["error"] = exc
        raise
    finally:
        with _EARN_LOCK:
            _EARN_INFLIGHT.pop(symbol, None)
        flight["done"].set()


def check_earnings(symbol: str) -> tuple[bool, str | None]:
    try:
        earnings = _earnings_dates(symbol)
        if earnings is None or earnings.empty:
            return False, None
        today = date.today()
        next_week_end = today + timedelta(days=(6 - today.weekday()))
        for d in earnings.index:
            ed = d.date()
            if today <= ed <= next_week_end:
                return True, ed.strftime("%Y-%m-%d")
        # also return upcoming-but-further date for display
        upcoming = [d.date() for d in earnings.index if d.date() >= today]
        return False, upcoming[0].strftime("%Y-%m-%d") if upcoming else None
    except Exception as exc:
        _log_warn(symbol, "check_earnings", exc)
        return False, None


def load_earnings_history(symbol: str, weeks: int) -> dict:
    """Return earnings dates within the lookback window plus the next future date.

    Used by the front-end to mark earnings on the candlestick and weekly
    returns charts. Always returns ISO date strings (YYYY-MM-DD).
    """
    try:
        earnings = _earnings_dates(symbol)
    except Exception:
        return {"past": [], "next": None}
    if earnings is None or earnings.empty:
        return {"past": [], "next": None}
    today = date.today()
    cutoff = today - timedelta(days=weeks * 7 + 14)
    past, future = [], []
    for d in earnings.index:
        try:
            ed = d.date()
        except Exception:
            continue
        if cutoff <= ed <= today:
            past.append(ed.strftime("%Y-%m-%d"))
        elif ed > today:
            future.append(ed.strftime("%Y-%m-%d"))
    past.sort()
    future.sort()
    return {"past": past, "next": future[0] if future else None}


# ═══════════════════════════════════════════════════════════════════════════
#  Build payload + bake HTML
# ═══════════════════════════════════════════════════════════════════════════
def _iv30_rank(symbol: str) -> dict:
    """Where the stock's latest 30-day IV sits in its own year of them. The
    pages that price one expiry ranked that expiry's IV against this 30-day
    history (v5.51): a same-day option's 90% "ranked" 100 on any stock. A
    reading more than five days old ranks nothing."""
    hist = _iv_history_load(symbol)
    last = hist[-1] if hist else {}
    try:
        fresh = (_et_today() - date.fromisoformat(str(last.get("date"))[:10])).days <= 5
    except ValueError:
        fresh = False
    return _iv_history_compute_rank(hist, last["iv"] if fresh else None)


def _chain_iv30(chain: dict | None) -> float | None:
    """The 30-day IV of a whole chain, by the premium engine's own measure,
    or None. An expiry standing alone counts only near 30 days: the front
    week is another number (v5.51)."""
    if _pedge is None or not chain:
        return None
    try:
        got = _pedge.iv30(chain, _et_today(), _pedge.config()[0], market_open=_intraday.market_open())
    except Exception as exc:  # noqa: BLE001
        print(f"[scan] 30-day IV failed: {exc}", file=sys.stderr)
        return None
    if not got or (got["method"] == "nearest_expiry" and not 20 <= got["lower"]["dte"] <= 45):
        return None
    return got["iv30"]


def build_scan_snapshot(symbol: str) -> dict:
    """Lightweight scan-mode snapshot for the watchlist scanner.

    Returns just the bits needed to compute a 'best strategy here, right
    now' score on the frontend. Skips daily bars, full chain rendering,
    and position valuation. Aims for ~1 second per symbol on a warm
    yfinance cache.

    Output schema:
      symbol, price, change_pct, hv20 (annualized), iv30_avg, iv30_basis
      ("30-day", or "nearest expiry" when there is no such reading), iv_rank,
      richness, expected_high, expected_low, dte_front,
      put_safe_pct, call_safe_pct, earnings_in_days, error?
    """
    out = {"symbol": symbol}
    try:
        # ── Try Schwab first for price + chain ───────────────────────
        sc = _schwab()
        price = None
        prev = None
        # Schwab path
        if sc is not None:
            try:
                q = sc.get_quote(symbol)
                if q and q.get("last"):
                    price = float(q["last"])
                    if q.get("close_prev"):
                        prev = float(q["close_prev"])
            except Exception as exc:  # noqa: BLE001
                print(f"[scan] schwab quote failed for {symbol}: {exc}", file=sys.stderr)
        # Fallback to yfinance for any missing piece
        if price is None or prev is None:
            stock = yf.Ticker(symbol)
            hist = stock.history(period="2d", auto_adjust=False)
            if hist.empty and price is None:
                return {"symbol": symbol, "error": "no price data"}
            if price is None:
                price = float(hist["Close"].iloc[-1])
            if prev is None and not hist.empty:
                prev = float(hist["Close"].iloc[-2]) if len(hist) >= 2 else price
        out["price"] = round(price, 4)
        out["change_pct"] = round(((price - prev) / prev) * 100.0, 3) if prev else 0.0

        # Front expiration + ATM IV. Try Schwab chain first; fall back to yf.
        front_iv = iv30 = None
        front_exp = None
        atm_call_iv = atm_put_iv = None
        chain_handled = False
        if sc is not None:
            try:
                full = sc.get_option_chain(symbol)
                if full and full.get("expirations"):
                    iv30 = _chain_iv30(full)
                    today = date.today()
                    valid = []
                    for e in full["expirations"]:
                        try:
                            ed = pd.Timestamp(e).date()
                        except Exception:
                            continue
                        if ed >= today:
                            valid.append(ed)
                    valid.sort()
                    if valid:
                        front_exp = valid[0].strftime("%Y-%m-%d")
                        legs = full["chains"].get(front_exp)
                        if legs:
                            calls = legs.get("calls") or []
                            puts = legs.get("puts") or []
                            if calls:
                                atm_c = min(calls, key=lambda r: abs(r.get("strike", 0) - price))
                                if atm_c.get("iv") not in (None, 0):
                                    atm_call_iv = float(atm_c["iv"])
                            if puts:
                                atm_p = min(puts, key=lambda r: abs(r.get("strike", 0) - price))
                                if atm_p.get("iv") not in (None, 0):
                                    atm_put_iv = float(atm_p["iv"])
                            chain_handled = True
            except Exception as exc:  # noqa: BLE001
                print(f"[scan] schwab chain failed for {symbol}: {exc}", file=sys.stderr)
        # Fallback: yfinance chain
        if not chain_handled:
            stock_for_chain = yf.Ticker(symbol)
            try:
                exps = list(stock_for_chain.options or [])
            except Exception:
                exps = []
            if exps:
                front_exp = exps[0]
                try:
                    ch = stock_for_chain.option_chain(front_exp)
                    cdf = ch.calls
                    pdf = ch.puts
                    if not cdf.empty:
                        cidx = (cdf["strike"] - price).abs().idxmin()
                        atm_call_iv = float(cdf.loc[cidx, "impliedVolatility"]) if "impliedVolatility" in cdf.columns else None
                    if not pdf.empty:
                        pidx = (pdf["strike"] - price).abs().idxmin()
                        atm_put_iv = float(pdf.loc[pidx, "impliedVolatility"]) if "impliedVolatility" in pdf.columns else None
                except Exception:
                    pass
        if atm_call_iv and atm_put_iv:
            front_iv = (atm_call_iv + atm_put_iv) / 2.0
        elif atm_call_iv:
            front_iv = atm_call_iv
        elif atm_put_iv:
            front_iv = atm_put_iv

        # DTE to front expiration
        if front_exp:
            try:
                fe_dt = datetime.strptime(front_exp, "%Y-%m-%d").date()
                out["dte_front"] = max(1, (fe_dt - date.today()).days)
            except Exception:
                out["dte_front"] = 7
        else:
            out["dte_front"] = 7

        shown_iv = iv30 or front_iv
        out["iv30_avg"] = round(shown_iv, 4) if shown_iv else None
        out["iv30_basis"] = ("30-day" if iv30 else "nearest expiry") if shown_iv else None

        # yfinance still needed for HV history + earnings dates regardless
        # of which source provided price/chain.
        stock = yf.Ticker(symbol)

        # 20-day HV (annualized).
        try:
            hv_hist = stock.history(period="2mo", auto_adjust=False)["Close"]
            rets = hv_hist.pct_change().dropna()
            if len(rets) >= 20:
                hv20 = float(rets.tail(20).std() * (252 ** 0.5))
                out["hv20"] = round(hv20, 4)
        except Exception:
            out["hv20"] = None

        # Richness = IV / HV. Above 1.2 = juicy premium.
        if out.get("iv30_avg") and out.get("hv20"):
            out["richness"] = round(out["iv30_avg"] / out["hv20"], 3)
        else:
            out["richness"] = None

        # ── IV rank / IV percentile (v1.14) ─────────────────────────
        # Persist today's 30-day IV, then compute rank and percentile
        # from the local history. Best-effort: any failure leaves
        # iv_rank/iv_pct null and the rest of the snapshot unaffected.
        # Only a 30-day reading is ranked, and only one taken while the
        # market trades is stored (v5.51): the front week's replaced the
        # premium scan's reading of the day, 85% for 32% in an earnings week.
        out["iv_rank"] = None
        out["iv_pct"] = None
        out["iv_rank_days"] = 0
        try:
            if iv30 and _intraday.market_open():
                _iv_history_append(symbol, iv30)
            hist = _iv_history_load(symbol)
            out["iv_rank_days"] = len(hist)
            if iv30:
                rank = _iv_history_compute_rank(hist, iv30)
                out["iv_rank"] = rank["iv_rank"]
                out["iv_pct"] = rank["iv_pct"]
        except Exception as exc:  # noqa: BLE001
            print(f"[scan] iv_rank failed for {symbol}: {exc}", file=sys.stderr)

        # Expected weekly range from front IV: spot * (1 ± IV * sqrt(dte/365))
        if front_iv and out.get("dte_front"):
            move = front_iv * ((out["dte_front"] / 365.0) ** 0.5)
            out["expected_high"] = round(price * (1 + move), 2)
            out["expected_low"] = round(price * (1 - move), 2)
        else:
            out["expected_high"] = None
            out["expected_low"] = None

        # Safety percentages — distance from current price to the expected
        # range bounds, used by scoring to prefer setups with cushion.
        if out.get("expected_high") and out.get("expected_low"):
            out["call_safe_pct"] = round(((out["expected_high"] - price) / price) * 100.0, 2)
            out["put_safe_pct"]  = round(((price - out["expected_low"])  / price) * 100.0, 2)
        else:
            out["call_safe_pct"] = None
            out["put_safe_pct"]  = None

        # Earnings proximity
        try:
            ed = stock.earnings_dates
            if ed is not None and not ed.empty:
                today = date.today()
                future = [d.date() for d in ed.index if d.date() >= today]
                if future:
                    out["earnings_in_days"] = (min(future) - today).days
                else:
                    out["earnings_in_days"] = None
            else:
                out["earnings_in_days"] = None
        except Exception:
            out["earnings_in_days"] = None

    except Exception as exc:  # noqa: BLE001
        return {"symbol": symbol, "error": str(exc)}
    return out


@_ttl_memoize(60)         # basing profile only shifts on new bars
def build_basing_profile(symbol: str, lookback_weeks: int = 12) -> dict:
    """Build a mean-reversion / basing profile for today's session.

    Combines:
      - Today's % move vs yesterday's close
      - Typical same-weekday close-to-close behavior over lookback
      - Time-at-price profile (TPO-like) from 1-min bars
      - Volume-at-price profile from 1-min bars
      - Value Area High/Low (70% volume) around POC

    The frontend uses these to assess if the stock is stretched beyond
    its normal weekday close behavior AND holding a base at the POC.
    """
    out: dict = {"symbol": symbol}
    sc = _schwab()
    if sc is None:
        return {"symbol": symbol, "error": "schwab not configured"}

    # ── Today's move ────────────────────────────────────────────────
    quote = sc.get_quote(symbol)
    if not quote or quote.get("last") is None:
        return {"symbol": symbol, "error": "no live quote"}
    last_price = float(quote["last"])
    prev_close = float(quote.get("close_prev") or 0) or None
    today_pct = ((last_price - prev_close) / prev_close * 100.0) if prev_close else None

    # ── Typical same-weekday close-to-prior-close behavior ──────────
    # Use stock's daily history for the lookback window. Group by weekday,
    # compute distribution of close-to-prior-close % for that weekday.
    today_dow = datetime.now(_ET if _ET else None).weekday()  # 0=Mon
    daily_bars = sc.get_price_history(symbol, days=max(60, lookback_weeks * 7 + 14))
    typical = {"median": None, "p10": None, "p90": None, "samples": 0}
    if daily_bars and len(daily_bars) > 5:
        same_dow_returns = []
        for i in range(1, len(daily_bars)):
            try:
                d_iso = daily_bars[i]["date"][:10]
                d_obj = datetime.strptime(d_iso, "%Y-%m-%d").date()
                if d_obj.weekday() != today_dow:
                    continue
                prior = float(daily_bars[i - 1]["close"])
                close = float(daily_bars[i]["close"])
                if prior <= 0:
                    continue
                pct = (close - prior) / prior * 100.0
                same_dow_returns.append(pct)
            except (KeyError, ValueError, TypeError):
                continue
        # Last lookback_weeks observations (newest first means slice tail)
        same_dow_returns = same_dow_returns[-lookback_weeks:]
        if same_dow_returns:
            sorted_r = sorted(same_dow_returns)
            n = len(sorted_r)
            typical = {
                "median": sorted_r[n // 2],
                "p10": sorted_r[max(0, int(n * 0.10) - 1)] if n >= 10 else sorted_r[0],
                "p90": sorted_r[min(n - 1, int(n * 0.90))] if n >= 10 else sorted_r[-1],
                "samples": n,
            }

    # ── Stretched? ──────────────────────────────────────────────────
    stretched = False
    if today_pct is not None and typical["p10"] is not None and typical["p90"] is not None:
        max_normal = max(abs(typical["p10"]), abs(typical["p90"]))
        stretched = abs(today_pct) > 1.5 * max_normal

    # ── Intraday profile from 1-min bars ────────────────────────────
    bars = sc.get_intraday(symbol)
    # Defensive filter: keep only bars whose timestamp falls on today's
    # date in ET. Schwab can return yesterday's bars before market open
    # or in the first minutes after open if their cache hasn't rolled.
    if bars and _ET is not None:
        today_et = datetime.now(_ET).date()
        bars = [
            b for b in bars
            if b.get("ts")
            and datetime.fromtimestamp(b["ts"] / 1000.0, tz=_ET).date() == today_et
        ]
    bins_out: list[dict] = []
    poc_price = None
    tpo_price = None
    val_high = None
    val_low = None
    holding_base = False
    session_open = None
    session_high = None
    session_low = None

    if bars and len(bars) > 5:
        # Bin width: tighter of (0.2% of price) or ATR-ish proxy from
        # bars themselves. Round to a sensible cents step.
        bin_width = max(0.05, round(last_price * 0.002, 2))
        # Find session min/max from bars to size the histogram
        all_low = min((b["low"] for b in bars if b.get("low")), default=last_price)
        all_high = max((b["high"] for b in bars if b.get("high")), default=last_price)
        # Build bins. Use price floor to bin index.
        from math import floor
        def bin_idx(p: float) -> int:
            return int(floor((p - all_low) / bin_width))
        n_bins = bin_idx(all_high) + 1
        if n_bins <= 0 or n_bins > 5000:  # sanity cap
            n_bins = 1
        time_buckets = [0.0] * n_bins
        vol_buckets = [0.0] * n_bins
        # 2D heatmap: rows = price bins, cols = 15-min time buckets across
        # the regular 9:30am-4:00pm session (390 min / 15 = 26 cols).
        # Each cell holds minutes spent at that price during that window.
        # Time buckets sized by minute-of-session derived from each bar's
        # epoch-ms timestamp converted to ET.
        TIME_BIN_MIN = 15
        N_TIME_BINS = 26  # 9:30am..4:00pm in 15-min slots
        heatmap = [[0.0] * N_TIME_BINS for _ in range(n_bins)]
        # Parallel volume heatmap: same shape, holds shares traded per cell.
        # Lets the frontend swap between Time and Volume views with one click.
        vol_heatmap = [[0.0] * N_TIME_BINS for _ in range(n_bins)]
        # Session OHLC for today's bars (in chronological order). The first
        # bar's open is today's open; running min/max of high/low across all
        # bars is the session high/low.
        try:
            session_open = float(bars[0].get("open") or last_price)
        except Exception:
            session_open = last_price
        highs = [b.get("high") for b in bars if b.get("high")]
        lows = [b.get("low") for b in bars if b.get("low")]
        session_high = float(max(highs)) if highs else last_price
        session_low = float(min(lows)) if lows else last_price
        try:
            from zoneinfo import ZoneInfo as _ZI_local
            _ET_local = _ZI_local("America/New_York")
        except Exception:
            _ET_local = None
        def _time_bin_idx(epoch_ms: int) -> int:
            try:
                ts = epoch_ms / 1000.0
                if _ET_local is not None:
                    dt = datetime.fromtimestamp(ts, tz=_ET_local)
                else:
                    dt = datetime.fromtimestamp(ts)
                # minutes since 9:30am ET
                mins = (dt.hour * 60 + dt.minute) - (9 * 60 + 30)
                if mins < 0:
                    return 0
                idx = mins // TIME_BIN_MIN
                if idx >= N_TIME_BINS:
                    return N_TIME_BINS - 1
                return int(idx)
            except Exception:
                return 0
        for b in bars:
            lo = b.get("low") or 0
            hi = b.get("high") or 0
            vol = b.get("volume") or 0
            ts_ms = b.get("ts") or 0
            if hi <= 0 or lo <= 0 or hi < lo:
                continue
            i_lo = max(0, bin_idx(lo))
            i_hi = min(n_bins - 1, bin_idx(hi))
            n_touched = max(1, i_hi - i_lo + 1)
            # Each 1-min bar contributes 1 minute total, distributed
            # evenly across the bins it touched. Volume similarly split.
            t_per = 1.0 / n_touched
            v_per = vol / n_touched
            t_bin = _time_bin_idx(ts_ms)
            for j in range(i_lo, i_hi + 1):
                time_buckets[j] += t_per
                vol_buckets[j] += v_per
                heatmap[j][t_bin] += t_per
                vol_heatmap[j][t_bin] += v_per

        # Build output bin list
        for i in range(n_bins):
            price_lo = all_low + i * bin_width
            bins_out.append({
                "price": round(price_lo + bin_width / 2, 4),
                "time_min": round(time_buckets[i], 2),
                "volume": int(vol_buckets[i]),
                # Per-time-bucket minutes spent at this price (length 26).
                # Frontend renders as heatmap row: 9:30 → 16:00 in 15-min cells.
                "heat": [round(v, 3) for v in heatmap[i]],
                # Per-time-bucket shares traded at this price (length 26).
                # Same shape as heat — frontend toggles between the two.
                "vol_heat": [int(v) for v in vol_heatmap[i]],
            })
        # POC = bin with most volume
        if vol_buckets and any(v > 0 for v in vol_buckets):
            poc_idx = max(range(n_bins), key=lambda i: vol_buckets[i])
            poc_price = round(all_low + poc_idx * bin_width + bin_width / 2, 4)
            # Value area: expand from POC outward until ≥70% volume captured
            total_vol = sum(vol_buckets)
            if total_vol > 0:
                target = total_vol * 0.70
                lo_i = hi_i = poc_idx
                captured = vol_buckets[poc_idx]
                while captured < target and (lo_i > 0 or hi_i < n_bins - 1):
                    above = vol_buckets[hi_i + 1] if hi_i < n_bins - 1 else -1
                    below = vol_buckets[lo_i - 1] if lo_i > 0 else -1
                    if above >= below:
                        hi_i += 1
                        captured += above
                    else:
                        lo_i -= 1
                        captured += below
                val_low = round(all_low + lo_i * bin_width, 4)
                val_high = round(all_low + (hi_i + 1) * bin_width, 4)
        # TPO = bin with most time
        if time_buckets and any(t > 0 for t in time_buckets):
            tpo_idx = max(range(n_bins), key=lambda i: time_buckets[i])
            tpo_price = round(all_low + tpo_idx * bin_width + bin_width / 2, 4)

        # Holding base: last 30 min of bars stay within 0.5% of POC
        if poc_price and len(bars) >= 30:
            tail = bars[-30:]
            in_band = sum(
                1 for b in tail
                if b.get("close") is not None
                and abs(float(b["close"]) - poc_price) / poc_price <= 0.005
            )
            holding_base = in_band >= 25  # at least 25 of last 30

    bounce_signal = bool(stretched and holding_base and today_pct is not None and today_pct < 0)

    # ── Sell-now-or-wait verdict ─────────────────────────────────────
    # Single one-line recommendation built from existing signals:
    #   - typical_dow.p90  → upper bound of normal Wed (etc.) close
    #   - today_pct        → where today is
    #   - holding_base     → last 30 min within 0.5% of POC
    #   - stretched        → today_pct outside 1.5x normal range
    # Logic mirrors the basic covered-call timing rules:
    #   * Stretched up + holding base = good time to sell calls
    #   * Stretched up + still trending = wait, sell partial
    #   * Inside normal range, no signal = wait
    #   * Stretched DOWN = avoid (premium will be poor + further upside likely)
    verdict = None
    reason = None
    if today_pct is not None and typical.get("p90") is not None and typical.get("p10") is not None:
        # Local copy of the day-of-week label since `out` hasn't been
        # updated with `today_dow` yet at this point in the function.
        dow_label = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][today_dow]
        p90 = typical["p90"]
        p10 = typical["p10"]
        median = typical.get("median") or 0.0
        # Where is today within the typical Mon-Fri range, expressed as 0..100%
        # using p10 as floor and p90 as ceiling. >100% = above 90th percentile.
        if p90 > p10:
            stretch_pct = (today_pct - p10) / (p90 - p10) * 100.0
        else:
            stretch_pct = 50.0
        stretch_pct = round(stretch_pct, 1)
        if today_pct < 0 and stretched:
            verdict = "Avoid"
            reason = f"Stretched DOWN ({today_pct:+.2f}%). Premium poor and risk of further weakness."
        elif stretch_pct >= 90 and holding_base:
            verdict = "Sell now"
            reason = f"At {stretch_pct:.0f}% of typical {dow_label} range and holding base near POC."
        elif stretch_pct >= 90:
            verdict = "Sell partial"
            reason = f"At {stretch_pct:.0f}% of typical {dow_label} range but momentum still active."
        elif stretch_pct >= 70:
            verdict = "Sell partial"
            reason = f"At {stretch_pct:.0f}% of typical {dow_label} range. Reasonable premium zone."
        elif stretch_pct >= 40:
            verdict = "Wait"
            reason = f"Only {stretch_pct:.0f}% of typical {dow_label} range. Better levels likely."
        else:
            verdict = "Wait"
            reason = f"At {stretch_pct:.0f}% of typical {dow_label} range. Too early. Expect more upside."

    out.update({
        "last_price": last_price,
        "prev_close": prev_close,
        "today_pct": today_pct,
        "today_dow": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][today_dow],
        "typical_dow": typical,
        "stretched": stretched,
        "bins": bins_out,
        "poc_price": poc_price,
        "tpo_price": tpo_price,
        "value_area_high": val_high,
        "value_area_low": val_low,
        "holding_base": holding_base,
        "bounce_signal": bounce_signal,
        # Heatmap metadata: 15-min cells across the 9:30am-4:00pm session.
        "time_bin_min": 15,
        "n_time_bins": 26,
        # Session reference values
        "session_open": session_open,
        "session_high": session_high,
        "session_low": session_low,
        "session_volume": int(sum(b.get("volume") or 0 for b in (bars or []))),
        # One-line covered-call timing verdict
        "verdict": verdict,
        "verdict_reason": reason,
    })
    return out


def build_weekly_range(symbol: str) -> dict:
    """Compute the implied weekly range and suggested 0.20 delta strikes
    for selling OTM calls and puts. Uses ATM straddle price as the
    market's implied weekly move — same logic the earnings ladder uses
    for IV crush analysis.

    Output schema:
      symbol, spot, monday_open?, dte, atm_iv, implied_move_pct,
      implied_high, implied_low, call_strike_20d, put_strike_20d,
      call_credit_20d, put_credit_20d, total_credit_20d,
      preferred_strategy?, error?

    Notes on accuracy:
      • Implied move = (ATM call mid + ATM put mid) / spot. Defines the
        1-standard-deviation range pricing.
      • implied_high/low = spot ± straddle_price.
      • 0.20 delta strikes located via interpolation across the chain.
      • Falls back gracefully on missing data — partial output is OK.
    """
    # Live rate + dividend yield for any delta we have to compute ourselves;
    # this ladder is what the delta-target strike picker reads.
    _gr, _gq = _greek_inputs(symbol)
    out: dict = {"symbol": symbol}
    try:
        # Try Schwab first via the same wrapper layer used elsewhere.
        sc = _schwab()
        spot = None
        chain = None
        front_exp_str = None
        # ── Fetch quote + chain ──────────────────────────────────────
        if sc is not None:
            try:
                q = sc.get_quote(symbol)
                if q and q.get("last"):
                    spot = float(q["last"])
                full = sc.get_option_chain(symbol)
                if full and full.get("expirations"):
                    # The closest weekly expiry from today on
                    valid = _weekly_expiries(full["expirations"], day_from=_et_today())
                    if valid:
                        front_exp_str = valid[0].strftime("%Y-%m-%d")
                        chain = full["chains"].get(front_exp_str)
                        if not spot and full.get("underlying", {}).get("last"):
                            spot = float(full["underlying"]["last"])
            except Exception as exc:  # noqa: BLE001
                print(f"[weekly_range] schwab fetch failed for {symbol}: {exc}", file=sys.stderr)
        # Fallback: yfinance
        if not chain or not spot:
            stock = yf.Ticker(symbol)
            hist = stock.history(period="2d", auto_adjust=False)
            if hist.empty:
                return {"symbol": symbol, "error": "no price data"}
            spot = float(hist["Close"].iloc[-1])
            try:
                exps = list(stock.options or [])
            except Exception:
                return {"symbol": symbol, "error": "no chain"}
            valid = _weekly_expiries(exps, day_from=_et_today())
            if not valid:
                return {"symbol": symbol, "spot": round(spot, 2), "error": "no weekly Friday"}
            front_exp_str = valid[0].strftime("%Y-%m-%d")
            try:
                opt = stock.option_chain(front_exp_str)
            except Exception:
                return {"symbol": symbol, "spot": round(spot, 2), "error": "chain fetch failed"}
            # Convert yf DataFrames to the same shape Schwab returns
            calls = []
            puts = []
            for _, r in opt.calls.iterrows():
                calls.append({
                    "strike": float(r.get("strike", 0) or 0),
                    "bid": float(r.get("bid") or 0),
                    "ask": float(r.get("ask") or 0),
                    "last": float(r.get("lastPrice") or 0),
                    "iv": float(r.get("impliedVolatility") or 0),
                })
            for _, r in opt.puts.iterrows():
                puts.append({
                    "strike": float(r.get("strike", 0) or 0),
                    "bid": float(r.get("bid") or 0),
                    "ask": float(r.get("ask") or 0),
                    "last": float(r.get("lastPrice") or 0),
                    "iv": float(r.get("impliedVolatility") or 0),
                })
            chain = {"calls": sorted(calls, key=lambda r: r["strike"]),
                     "puts":  sorted(puts,  key=lambda r: r["strike"])}

        out["spot"] = round(spot, 2)
        out["expiration"] = front_exp_str
        try:
            fe = datetime.strptime(front_exp_str, "%Y-%m-%d").date()
            dte = max(1, (fe - date.today()).days)
        except Exception:
            dte = 5
        out["dte"] = dte

        # Monday open this week (for projection baseline)
        try:
            today = date.today()
            monday = today - timedelta(days=today.weekday())
            if sc is not None:
                bars = sc.get_price_history(symbol, days=10)
                if bars:
                    for b in bars:
                        if b.get("date") == monday.isoformat():
                            out["monday_open"] = round(float(b.get("open", 0)), 2)
                            break
            if "monday_open" not in out:
                stk = yf.Ticker(symbol)
                wk = stk.history(period="7d", auto_adjust=False)
                if not wk.empty:
                    wk.index = pd.to_datetime(wk.index).tz_localize(None)
                    mon = wk[wk.index.date == monday]
                    if not mon.empty:
                        out["monday_open"] = round(float(mon["Open"].iloc[0]), 2)
        except Exception:
            pass

        calls = chain.get("calls") or []
        puts = chain.get("puts") or []
        if not calls or not puts:
            out["error"] = "empty chain"
            return out

        # Helper: bid/ask mid, fall back to last
        def mid(row):
            b = float(row.get("bid") or 0)
            a = float(row.get("ask") or 0)
            if b > 0 and a > 0:
                return (b + a) / 2.0
            l = float(row.get("last") or 0)
            return l if l > 0 else 0.0

        # ── ATM straddle = implied move ─────────────────────────────
        # Closest call strike to spot
        atm_call = min(calls, key=lambda r: abs((r.get("strike") or 0) - spot))
        atm_put = min(puts, key=lambda r: abs((r.get("strike") or 0) - spot))
        atm_call_px = mid(atm_call)
        atm_put_px = mid(atm_put)
        atm_iv = None
        try:
            ivs = []
            if atm_call.get("iv"): ivs.append(float(atm_call["iv"]))
            if atm_put.get("iv"):  ivs.append(float(atm_put["iv"]))
            if ivs: atm_iv = sum(ivs) / len(ivs)
        except Exception:
            pass
        out["atm_iv"] = round(atm_iv, 4) if atm_iv else None

        if atm_call_px > 0 and atm_put_px > 0:
            straddle = atm_call_px + atm_put_px
            out["implied_move_dollars"] = round(straddle, 2)
            out["implied_move_pct"] = round((straddle / spot) * 100.0, 2)
            out["implied_high"] = round(spot + straddle, 2)
            out["implied_low"] = round(spot - straddle, 2)
        elif atm_iv:
            # Last-resort: theoretical straddle from IV + sqrt(t)
            move = atm_iv * ((dte / 365.0) ** 0.5)
            out["implied_move_pct"] = round(move * 100.0, 2)
            out["implied_high"] = round(spot * (1 + move), 2)
            out["implied_low"] = round(spot * (1 - move), 2)

        # ── 0.20 delta strikes ──────────────────────────────────────
        # Many chains include delta in greeks (Schwab does); yf doesn't.
        # If delta is missing on a row, fall back to BS using the row's IV.
        T = dte / 365.0

        def with_delta(rows, side):
            out_rows = []
            for r in rows:
                strike = float(r.get("strike") or 0)
                if strike <= 0: continue
                d = r.get("delta")
                if d is None or d != d:  # NaN check
                    iv = float(r.get("iv") or 0)
                    if iv <= 0: continue
                    d = _delta_from_iv(spot, strike, T, iv, side, r=_gr, q=_gq)
                out_rows.append((strike, abs(float(d)), r))
            return out_rows

        call_with = with_delta(calls, "call")
        put_with = with_delta(puts, "put")

        def find_target(rows, target_abs_delta=0.20):
            """Find the strike whose abs delta is closest to target.
            Among multiple, prefer the one furthest OTM (safer)."""
            if not rows: return None
            best = min(rows, key=lambda r: abs(r[1] - target_abs_delta))
            return best

        call_pick = find_target(call_with, 0.20)
        put_pick = find_target(put_with, 0.20)
        if call_pick:
            strike, d, row = call_pick
            out["call_strike_20d"] = strike
            out["call_delta"] = round(d, 3)
            out["call_credit_20d"] = round(mid(row), 2)
        if put_pick:
            strike, d, row = put_pick
            out["put_strike_20d"] = strike
            out["put_delta"] = round(d, 3)
            out["put_credit_20d"] = round(mid(row), 2)
        if "call_credit_20d" in out and "put_credit_20d" in out:
            out["total_credit_20d"] = round(out["call_credit_20d"] + out["put_credit_20d"], 2)

    except Exception as exc:  # noqa: BLE001
        out["error"] = str(exc)
    return out



# Last good payload per (symbol, weeks, baseline, expiration), served
# with a stale flag when a fresh build_payload fails (v1.39). Capped so
# memory stays bounded across many tickers.
_TICKER_LAST_GOOD: dict = {}
_TICKER_LG_LOCK = threading.Lock()
_TICKER_LG_MAX = 40
# Short-TTL "fresh" cache: re-selecting a symbol you just viewed (tab flip,
# back-and-forth) serves the built payload instantly instead of rebuilding it.
# The live price is overlaid separately by the frontend's quote polling, so a
# few seconds of staleness on the heavy payload (bars/chain/earnings) is fine.
_TICKER_FRESH: dict = {}
_TICKER_TTL = 10.0  # seconds
# Builds in progress, by cache key. A symbol switched to, away from, and
# back to inside one build used to start a second full build — bars, chain,
# earnings, info — while the first was still running. The second request
# now waits for the first and serves its result.
_TICKER_INFLIGHT: dict = {}
_TICKER_FLIGHT_WAIT = 120.0  # seconds; a cold build can wait on yfinance


def _ticker_payload(cache_key: tuple, builder) -> dict:
    """The payload for `cache_key`: a fresh cached one, else one build
    shared by everyone asking for it at the same time.

    Raises whatever the build raised, to every request that waited on it,
    so each takes the same last-good-or-error path it would have taken
    building alone.
    """
    with _TICKER_LG_LOCK:
        hit = _TICKER_FRESH.get(cache_key)
        if hit is not None and (time.time() - hit[0]) < _TICKER_TTL:
            return hit[1]
        flight = _TICKER_INFLIGHT.get(cache_key)
        leader = flight is None
        if leader:
            flight = {"done": threading.Event(), "error": None}
            _TICKER_INFLIGHT[cache_key] = flight
    if not leader:
        flight["done"].wait(_TICKER_FLIGHT_WAIT)
        if flight["error"] is not None:
            raise flight["error"]
        with _TICKER_LG_LOCK:
            hit = _TICKER_FRESH.get(cache_key)
            built = hit[1] if hit is not None else _TICKER_LAST_GOOD.get(cache_key)
        if built is None:
            raise RuntimeError(f"build of {cache_key[0]} did not finish in time")
        return built
    try:
        payload = builder()
        with _TICKER_LG_LOCK:
            _TICKER_LAST_GOOD[cache_key] = payload
            _TICKER_FRESH[cache_key] = (time.time(), payload)
            while len(_TICKER_LAST_GOOD) > _TICKER_LG_MAX:
                _TICKER_LAST_GOOD.pop(next(iter(_TICKER_LAST_GOOD)))
            while len(_TICKER_FRESH) > _TICKER_LG_MAX:
                _TICKER_FRESH.pop(next(iter(_TICKER_FRESH)))
        return payload
    except Exception as exc:  # noqa: BLE001
        flight["error"] = exc
        raise
    finally:
        with _TICKER_LG_LOCK:
            _TICKER_INFLIGHT.pop(cache_key, None)
        flight["done"].set()
# Per-symbol swing analysis is a full year of pivots + a UW flow read; cache so
# flipping back to a symbol (or the Patterns tab re-mounting) is instant.
_SWINGS_CACHE: dict = {}
_SWINGS_LOCK = threading.Lock()
_SWINGS_TTL = 90.0  # seconds

# yfinance .info is the slowest yfinance call; its fields (name / sector / P/E /
# valuation / dividend) change slowly. Cache 12h so /api/ticker doesn't pay for
# it on every load. Only good results are cached (a throttled empty isn't pinned).
_INFO_CACHE: dict = {}
_INFO_LOCK = threading.Lock()
_INFO_TTL = 12 * 3600


# One in-flight .info fetch per symbol, and a bound on how long a request will
# wait for it (v3.86).
#
# WHY: the old version released _INFO_LOCK before the network call, so N
# concurrent cold requests for the same symbol each made their OWN .info call —
# and .info is the slowest yfinance call there is. That matters more than it
# looks: the server speaks HTTP/1.1 keep-alive and a browser opens only ~6
# connections per host, so a handful of slow requests stalls everything queued
# behind them. That is the mechanism behind panels that sit there doing
# nothing while an unrelated card loads.
#
# Now: the first caller starts one background fetch, everyone else waits on the
# same result, and nobody waits longer than _INFO_DEADLINE. On timeout the
# caller gets {} (every caller already tolerates that — the function has always
# returned {} on failure) while the fetch keeps running and fills the cache, so
# the next request is instant instead of repeating the stall.
_INFO_INFLIGHT: dict = {}
_INFO_DEADLINE = 4.0


def _ticker_info(symbol: str, max_wait: float | None = None) -> dict:
    now = time.time()
    with _INFO_LOCK:
        hit = _INFO_CACHE.get(symbol)
        if hit is not None and (now - hit[0]) < _INFO_TTL:
            return hit[1]
        waiter = _INFO_INFLIGHT.get(symbol)
        mine = waiter is None
        if mine:
            waiter = threading.Event()
            _INFO_INFLIGHT[symbol] = waiter

    if mine:
        def _fetch() -> None:
            try:
                info = yf.Ticker(symbol).info or {}
            except Exception:
                info = {}
            # Only cache a real answer; a throttled empty must not be pinned
            # for 12 hours.
            if info.get("shortName") or info.get("longName") or info.get("marketCap"):
                with _INFO_LOCK:
                    _INFO_CACHE[symbol] = (time.time(), info)
                    if len(_INFO_CACHE) > 2000:
                        _INFO_CACHE.pop(next(iter(_INFO_CACHE)))
            with _INFO_LOCK:
                _INFO_INFLIGHT.pop(symbol, None)
            waiter.set()

        threading.Thread(target=_fetch, daemon=True,
                         name=f"ticker-info:{symbol}").start()

    waiter.wait(_INFO_DEADLINE if max_wait is None else max_wait)
    with _INFO_LOCK:
        hit = _INFO_CACHE.get(symbol)
    return hit[1] if hit else {}


def _dividend_yield_cached(symbol: str) -> float:
    """This symbol's continuous dividend yield as a DECIMAL, for Black-Scholes.

    NON-BLOCKING BY DESIGN: reads only the already-warm .info cache and
    returns 0.0 on a miss, never fetching. .info is the slowest yfinance call
    (see _ticker_info), and the greeks that use this run inside the option
    chain hot path — paying for a cold fetch here is exactly what makes a
    panel feel stalled. /api/ticker warms this cache on every dashboard load,
    so by the time a chain renders it is normally populated.

    Computed from dollar dividend rate / price rather than info["dividendYield"],
    whose format has flipped between yfinance versions and once turned AAPL's
    0.35 percent into 35 percent (see build_payload). The upper bound below is
    the backstop for exactly that failure.
    """
    try:
        with _INFO_LOCK:
            hit = _INFO_CACHE.get(symbol)
        info = hit[1] if hit else None
        if not info:
            return 0.0
        drate = info.get("dividendRate") or info.get("trailingAnnualDividendRate")
        price = (info.get("currentPrice") or info.get("regularMarketPrice")
                 or info.get("previousClose"))
        if drate and price and float(price) > 0:
            q = float(drate) / float(price)
            # A yield over 50% is a data error, not a stock. Never feed it in.
            return q if 0.0 <= q < 0.50 else 0.0
    except Exception:
        pass
    return 0.0


def _leg_quote(bid: float, ask: float, last: float) -> dict:
    """The quote fields of one chain row. Built from the last trade only when
    there is no quote at all, and marked: a zero bid under a live ask means
    nobody is buying (v5.51)."""
    est = bid <= 0 and ask <= 0 and last > 0
    mid = (bid + ask) / 2 if (bid > 0 and ask > 0) else last
    return {"bid": last * 0.97 if est else bid, "ask": last * 1.03 if est else ask,
            "quote_est": est, "last": last or mid}


def _delta_from_iv(spot, strike, T, iv, side, r, q) -> float | None:
    """The delta an IV gives, or None without one (v5.51): _bs_delta answers
    0.50 then, and a strike far out of the money read as an even bet."""
    return _bs_delta(spot, strike, T, iv, side, r=r, q=q) if iv and iv > 0 else None


def _greek_inputs(symbol: str) -> tuple[float, float]:
    """(r, q) for the Black-Scholes greek fallbacks.

    Every fallback greek call site used to take the library defaults —
    r=0.045 and q=0.0 — even though the app already knows the live 3-month
    Treasury rate AND each symbol's dividend yield. On income names that is
    not a rounding error: at 90 DTE / 30% IV the strike this app labels
    "0.20 delta" is really 0.187 for JPM, 0.171 for O and 0.168 for VZ,
    a 16% relative miss on precisely the tickers a covered-call or
    cash-secured-put book is built from.
    """
    try:
        r, _src = risk_free_rate()
    except Exception:
        r = 0.045
    return r, _dividend_yield_cached(symbol)


def build_profile(symbol: str) -> dict:
    """Company profile (description, sector/industry, HQ, website, key
    executives) — the Yahoo Finance "Profile" page, from the cached .info."""
    info = _ticker_info(symbol) or {}
    officers = []
    for o in (info.get("companyOfficers") or [])[:6]:
        if not o.get("name"):
            continue
        officers.append({
            "name": o.get("name"),
            "title": o.get("title"),
            "pay": o.get("totalPay"),
            "age": o.get("age"),
        })
    addr = ", ".join(str(x) for x in [
        info.get("address1"), info.get("city"), info.get("state"),
        info.get("zip"), info.get("country")] if x)
    return {
        "symbol": symbol,
        "name": info.get("longName") or info.get("shortName"),
        "sector": info.get("sector"),
        "industry": info.get("industry"),
        "summary": info.get("longBusinessSummary"),
        "website": info.get("website"),
        "ir_website": info.get("irWebsite"),
        "employees": info.get("fullTimeEmployees"),
        "country": info.get("country"),
        "city": info.get("city"),
        "address": addr,
        "phone": info.get("phone"),
        "market_cap": info.get("marketCap"),
        "exchange": info.get("fullExchangeName") or info.get("exchange"),
        "officers": officers,
    }


def build_payload(
    ticker: str,
    weeks: int,
    friday_baseline: bool,
    target_exp: str | None = None,
) -> dict:
    weekly = load_weekly_data(ticker, weeks, friday_baseline)
    if weekly.empty:
        # CRITICAL: this used to call sys.exit() — fine when run as a CLI
        # but fatal in server mode because SystemExit isn't caught by
        # `except Exception` and kills the handler thread, leaving the
        # client with "Empty reply from server" or "Unexpected token '<'".
        # Raise a regular ValueError so the endpoint's try/except returns
        # a clean JSON 500 to the frontend.
        raise ValueError(f"No data for {ticker}.")
    target_fri = next_friday()

    # These six loaders are independent and each is a network round-trip
    # (Schwab / yfinance / option chain). Run them concurrently so symbol-load
    # latency is the slowest single call, not the sum of all of them. yfinance
    # builds an independent Ticker per call and the Schwab client is read-mostly
    # with its own TTL cache, so this is safe.
    def _load_info():
        return _ticker_info(ticker)   # 12h-cached; .info is the slow yfinance call

    with ThreadPoolExecutor(max_workers=6) as _ex:
        f_current = _ex.submit(load_current_week, ticker, friday_baseline)
        f_daily = _ex.submit(load_daily, ticker, 260)
        f_chain = _ex.submit(load_option_chain, ticker, target_fri, target_exp)
        f_earn = _ex.submit(check_earnings, ticker)
        f_earnhist = _ex.submit(load_earnings_history, ticker, weeks)
        f_info = _ex.submit(_load_info)
        current = f_current.result()
        daily = f_daily.result()
        calls, puts, exp, expirations = f_chain.result()
        has_earnings, earnings_date = f_earn.result()
        earnings_history = f_earnhist.result()
        info = f_info.result()
    if current is None:
        # No live price: the last daily close (v5.51; it was the close of the
        # OLDEST week shown).
        current = _week_from_bars(daily, friday_baseline)
    name = info.get("shortName") or info.get("longName") or ticker
    sector = info.get("sector") or ""
    # Dividend yield (v1.33). Computed from the dollar dividend rate over
    # the price, both in dollars, so there is no fraction-versus-percent
    # ambiguity. The old approach trusted info["dividendYield"], whose
    # format flipped between yfinance versions and turned AAPL's 0.35
    # percent into 35 percent. dividendRate is forward annual dollars;
    # trailingAnnualDividendRate is the trailing dollar amount. Price and
    # rate come from the same info dict so they stay consistent.
    div_yield = None
    try:
        drate = info.get("dividendRate") or info.get("trailingAnnualDividendRate")
        iprice = (info.get("currentPrice") or info.get("regularMarketPrice")
                  or info.get("previousClose"))
        if drate and iprice and float(iprice) > 0:
            div_yield = round(float(drate) / float(iprice) * 100, 2)
    except Exception:
        div_yield = None

    # Valuation multiples (v1.70) for the sidebar.
    def _num(x, dp=1):
        try:
            v = float(x)
            return round(v, dp) if v == v else None    # drop NaN
        except (TypeError, ValueError):
            return None
    pe = _num(info.get("trailingPE"))
    forward_pe = _num(info.get("forwardPE"))

    # Days until the next earnings report (earnings_date is the next upcoming
    # date from check_earnings; may be None for ETFs / no coverage).
    days_to_earnings = None
    if earnings_date:
        try:
            ed = datetime.strptime(earnings_date, "%Y-%m-%d").date()
            days_to_earnings = (ed - date.today()).days
        except Exception:
            days_to_earnings = None

    rows = weekly.to_dict("records")

    cur_price = current["current_price"] if current else float(rows[0]["friday_close"])
    atm = round_strike(cur_price)

    # Vol Rank — percentile rank of current realized vol within the past
    # 252 trading days. Uses rolling 30-day annualized stdev of log returns.
    # This is "HV Rank" — a free proxy for IV Rank since we don't have a
    # year of historical option IV. Useful for "is vol elevated right now"
    # which is the question premium-sellers actually need answered.
    vol_rank = None
    vol_pct = None
    vol_rank_n = None
    hv_current = None
    if len(daily) >= 31:
        import math
        closes_full = [d["close"] for d in daily]
        # Reuse the daily bars already fetched by load_daily(260) — about a
        # year of trading days — instead of re-downloading another full year of
        # history here. Eliminates one upstream round-trip on every symbol load.
        try:
            if len(closes_full) >= 31:
                full_closes = closes_full
                # Log returns
                logrets = []
                for i in range(1, len(full_closes)):
                    a, b = full_closes[i - 1], full_closes[i]
                    if a > 0 and b > 0:
                        logrets.append(math.log(b / a))
                    else:
                        logrets.append(0.0)
                # Rolling 30-day annualized stdev
                window = 30
                hv_series = []
                for i in range(window - 1, len(logrets)):
                    w = logrets[i - window + 1:i + 1]
                    mean = sum(w) / len(w)
                    var = sum((x - mean) ** 2 for x in w) / max(1, len(w) - 1)
                    hv_series.append(math.sqrt(var) * math.sqrt(252))
                if hv_series:
                    hv_current = hv_series[-1]
                    # Shared rank math (metrics.rank_and_percentile) — same
                    # definition as ivrank.py and the IV-history rank (v3.64
                    # consolidation of three divergent copies).
                    rk = rank_and_percentile(hv_series, hv_current)
                    if rk is not None:
                        vol_rank = rk["rank"]
                        vol_pct = rk["percentile"]
                        vol_rank_n = rk["n"]
        except Exception:
            pass

    # ── The strike engine (weekly_sell.py). Which strike is actually worth
    # selling for THIS expiry, measured on this symbol's own k-session
    # history and the live chain — not a fixed delta, and not the worst
    # thing the stock ever did. Never fatal: a failure here leaves the
    # panel on its own numbers rather than taking the whole payload down.
    # No chain read: the week's expiry by the calendar, Thursday when that
    # Friday is a holiday (v5.51).
    import market_calendar as _mktcal
    week_exp = _mktcal.weekly_expiry(_mktcal.expiry_friday(target_fri)).isoformat()
    sell_plan = None
    sized = _sized_windows(ticker, earnings_date)
    try:
        import weekly_sell
        sell_plan = weekly_sell.build_plan(
            spot=cur_price,
            bars=daily,
            calls=calls,
            puts=puts,
            expiration=exp or week_exp,
            earnings_date=earnings_date,
            windows_fn=sized(date.fromisoformat((exp or week_exp)[:10])),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[weekly_sell] {ticker}: {exc}", file=sys.stderr)
        sell_plan = None

    # ── When to sell (when_to_sell.py, v5.37): wait for this week's trigger,
    # sell now, sell the tap, or skip — trigger_sell's decision on the same
    # bars and chain, with Jerry's regime table. Never fatal.
    when_to_sell = None
    try:
        import when_to_sell as _wts
        when_to_sell = _wts.build(
            ticker,
            spot=cur_price,
            bars=daily,
            calls=calls,
            puts=puts,
            earnings_dates=list((earnings_history or {}).get("past") or []) + [earnings_date],
            today=datetime.now(_ET),       # with the time: a premium, and a week, end at the bell (v5.51)
            data_dir=_STABLE_DIR,
            hv=hv_current,
            # The page's chain may be another week's (a later expiry picked,
            # or next Friday's on a Friday): then this week's is fetched.
            chain_expiry=exp,
            windows_for=sized,
            chain_fn=lambda d: (lambda r: (r[0], r[1]) if r[2] == d.isoformat() else ((), ()))(
                load_option_chain(ticker, d, d.isoformat())),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[when_to_sell] {ticker}: {exc}", file=sys.stderr)
        when_to_sell = None

    return {
        "ticker": ticker.upper(),
        "fetchedAt": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "expiration": exp or week_exp,
        "expirations": expirations,
        "baselineMode": "friday" if friday_baseline else "monday",
        "rows": rows,
        "daily": daily,
        "current": {
            "current": cur_price,
            "baseline": current["baseline_price"] if current else float(rows[0]["friday_close"]),
            "monday_open": current["monday_open"] if current else cur_price,
            "name": name,
            "sector": sector,
            "dividend_yield": div_yield,
            "pe": pe,
            "forward_pe": forward_pe,
            "ytd_base": (_ytd.base_close(daily) if _YTD_AVAILABLE else None),
            "earnings": has_earnings,
            "earningsDate": earnings_date,
            "next_earnings": earnings_date,
            "days_to_earnings": days_to_earnings,
            "week_start": current["week_start"] if current else target_fri.strftime("%Y-%m-%d"),
        },
        "chain": {"calls": calls, "puts": puts, "atm": atm},
        "sellPlan": sell_plan,
        "whenToSell": when_to_sell,
        # HV rank — realized-vol proxy for IV rank (labeled as such in the
        # UI). volRankN = sample size (days of 30d-window HV readings).
        "volRank": vol_rank,
        "volPct": vol_pct,
        "volRankN": vol_rank_n,
        "volRankKind": "hv_proxy",
        "hvCurrent": hv_current,
        "earningsHistory": earnings_history,
    }


# ═══════════════════════════════════════════════════════════════════════════
#  Credit-risk monitor (Bloomberg-style CDS view from free data)
# ═══════════════════════════════════════════════════════════════════════════
_CREDIT_CACHE: dict = {}
_CREDIT_LOCK = threading.Lock()
_CREDIT_TTL = 3600            # merton/debt/FRED refresh hourly; skew is live
_CREDIT_RETRY_TTL = 120       # share counts still being read, or partial: asked again soon


def _credit_shares(symbol: str, bars: list, yahoo_shares):
    """What each day's close is multiplied by for the model spread (v5.48).
    The share count the company filed for that day (share_history), after
    the same price check the charts make; with no filed history to use,
    today's count for today alone. A past day is never given today's count.
    -> (count(day) or None, inputs, history_note or None, retry seconds or None)"""
    hist = None
    if _SHIST_AVAILABLE and _shist is not None:
        try:
            hist = _shist.get(symbol, wait=5.0)
        except Exception:  # noqa: BLE001
            hist = None
    hist = hist or {}
    status = hist.get("status")
    # Asked again when the share history will have something new (Codex,
    # #433): in a minute or two while filings are being read; when it
    # retries a partial or failed history itself (ten minutes) otherwise.
    if status == "building" or hist.get("refreshing"):
        retry = _CREDIT_RETRY_TTL
    elif status not in ("ok", "unsupported") or hist.get("partial"):
        # When the kept history is rebuilt, which may be seconds away if
        # another caller has held it a while (Codex, #433).
        try:
            left = _shist.expires_in(symbol)
        except Exception:  # noqa: BLE001
            left = None
        full = getattr(_shist, "PARTIAL_TTL_S", 600)
        retry = full if left is None else max(15, min(full, int(left) + 5))
    else:
        retry = None
    last_day = str(bars[-1]["date"])[:10] if bars else None
    today = (lambda day: float(yahoo_shares) if day == last_day else None) if (yahoo_shares and last_day) else None
    inputs = {"shares_basis": "today_only" if today else None, "shares_outstanding": yahoo_shares,
              "shares_source": "Yahoo's current count, for today only" if today else None}
    if status == "ok":
        chk = _shist.price_basis(hist, bars)
        if chk["status"] != "mismatch":
            now = _shist.shares_on(hist, last_day) if last_day else None

            def filed(day):
                c = _shist.shares_on(hist, day)
                if c:
                    return c["shares"]
                return today(day) if today else None
            notes = []
            if not now:
                latest = (hist.get("latest") or {}).get("as_of")
                notes.append(f"The newest SEC share count is from {latest}, too old to stand for recent days, so "
                             "they have no model spread" + ("; today's uses Yahoo's current count." if today else "."))
            # A partial history is said, with what made it so (Codex, #433):
            # an unread filing may hold a count that changed.
            if hist.get("partial"):
                gaps = [w for w in hist.get("warnings") or []
                        if re.search(r"could(?: not|n't)|refresh just failed", w)]
                notes.append("The share-count history is incomplete just now: " + " ".join(gaps) if gaps else
                             "The share-count history is incomplete just now; it is retried in a few minutes.")
            note = " ".join(notes) or None
            return filed, {"shares_basis": "filed",
                           "shares_outstanding": now["shares"] if now else yahoo_shares,
                           "shares_as_of": now["as_of"] if now else None,
                           "shares_form": now.get("form") if now else None,
                           "shares_source": hist.get("source"),
                           "share_coverage": hist.get("coverage"),
                           "price_check": chk["status"]}, note, retry
        w = chk["worst"] or {}
        note = ("Past model spreads aren't shown: this price history doesn't match Yahoo's unadjusted closes "
                f"({w.get('diff_pct', 0):+.1f}% on {w.get('date')}). It looks adjusted for dividends or for a split "
                "the share counts aren't on yet, which would put past market caps off.")
    elif status == "building":
        note = ("This company's SEC filings are still being read for its share counts; past model spreads "
                "appear in a few minutes.")
    elif status == "unsupported":
        note = f"No past model spreads: they need the share count filed for each day. {hist.get('reason') or ''}".strip()
    else:
        note = (f"Share counts couldn't be loaded ({hist.get('reason') or 'share history unavailable'}); "
                "past model spreads appear once they are.")
    if today:
        note += " Today's spread uses Yahoo's current share count."
    return today, inputs, note, retry


def _credit_debt(symbol: str, bars: list, short, long, total):
    """Each day's default point (v5.49): from the balance sheet the company
    filed with the SEC dated on or before that day, not the latest one held
    for every day. When the borrowings on its latest one can't be told (a
    filer that stopped tagging them in the standard fields: Ford, Deere) or
    it cannot be read, Yahoo's latest balance sheet stands for every day, and
    the card says so.
    -> (point(day) or a number or None, inputs, note or None)"""
    import credit_risk as _cr
    import fundamentals as _fnd
    last_day = str(bars[-1]["date"])[:10] if bars else date.today().isoformat()
    try:
        sheets = _fnd.balance_sheets(_fnd.company_facts(symbol))
    except Exception:  # noqa: BLE001
        sheets = []
    now = _fnd.sheet_on(sheets, last_day)
    if now and now["debt"] is not None:
        def point(day):
            on = _fnd.sheet_on(sheets, day)
            if not on or on["debt"] is None:
                return None
            return _cr.default_point(on["short"], on["long"], None)
        return point, {
            "default_point": point(last_day),
            "default_point_basis": "short + ½·long-term debt (KMV)",
            "default_point_source": "sec",
            "default_point_as_of": now["end"], "default_point_form": now["form"],
            "debt_short": now["short"], "debt_long": now["long"],
        }, None
    dp = _cr.default_point(short, long, total)
    inputs = {"default_point": dp,
              "default_point_basis": ("short + ½·long-term debt (KMV)" if (short is not None or long is not None)
                                      else "75% of total debt (split unavailable)" if total is not None else None),
              "default_point_source": "yahoo" if dp is not None else None,
              "debt_short": short, "debt_long": long}
    if dp is None:
        return None, inputs, None
    why = ("its latest SEC balance sheet doesn't tag all its borrowings in the standard fields"
           if now else "its SEC balance sheets couldn't be read")
    return dp, inputs, (f"The default point uses Yahoo's latest balance sheet for every day: {why}, "
                        "so a past day is measured against today's debt.")


def build_credit_risk(symbol: str) -> dict:
    """Per-symbol credit monitor: Merton model 5Y spread series (market cap
    + equity vol + balance-sheet debt), live crash-put skew gauge, and the
    REAL traded credit-index backdrop (ICE BofA OAS via FRED). Single-name
    CDS quotes are paid dealer data — never shown, never faked."""
    import credit_risk as _cr
    symbol = symbol.upper().strip()
    now = time.time()
    with _CREDIT_LOCK:
        hit = _CREDIT_CACHE.get(symbol)
    base = hit[1] if hit and now - hit[0] < (hit[2] if len(hit) > 2 else _CREDIT_TTL) else None

    if base is None:
        base = {"symbol": symbol}
        # Schwab, then Yahoo (v5.49): with Schwab down the model had no
        # price history at all. About fourteen months of trading days.
        try:
            bars = load_daily(symbol, days=290)
        except Exception as exc:  # noqa: BLE001
            print(f"[credit] price history failed for {symbol}: {exc}", file=sys.stderr)
            bars = []
        # Balance sheet + shares (yfinance, best-effort, labeled).
        shares = debt_short = debt_long = debt_total = None
        try:
            tk = yf.Ticker(symbol)
            info = tk.info or {}
            shares = info.get("sharesOutstanding")
            debt_total = info.get("totalDebt")
            try:
                bs = tk.balance_sheet
                if bs is not None and not bs.empty:
                    col = bs.columns[0]
                    for row_name, target in (("Current Debt", "short"),
                                             ("Current Debt And Capital Lease Obligation", "short"),
                                             ("Long Term Debt", "long"),
                                             ("Long Term Debt And Capital Lease Obligation", "long")):
                        if row_name in bs.index:
                            v = bs.loc[row_name, col]
                            if v == v and v is not None:
                                if target == "short" and debt_short is None:
                                    debt_short = float(v)
                                elif target == "long" and debt_long is None:
                                    debt_long = float(v)
            except Exception:
                pass
        except Exception as exc:  # noqa: BLE001
            print(f"[credit] fundamentals failed for {symbol}: {exc}", file=sys.stderr)
        # v5.49: each past day's debt from the balance sheet filed for it.
        dp, debt_inputs, debt_note = _credit_debt(symbol, bars, debt_short, debt_long, debt_total)
        r_rf, r_src = risk_free_rate()
        # v5.48: each past day's market cap from the share count filed for
        # it, not today's (credit monitor's old shortcut).
        count, share_inputs, history_note, retry = _credit_shares(symbol, bars, shares)
        series = []
        if bars and count is not None and dp is not None:
            series = _cr.merton_series(bars, count, dp, r_rf)
        # The newest point is the current spread only if it is the newest
        # bar's: a series that stops weeks ago (the last filed count too old,
        # no count from Yahoo) has none, and says so (Codex, #433).
        last_day = str(bars[-1]["date"])[:10] if bars else None
        latest = series[-1] if series and series[-1]["date"] == last_day else None
        base.update({
            "merton": {
                "series": series[-260:],
                "latest": latest,
                "inputs": {
                    **share_inputs,
                    **debt_inputs,
                    "debt_total": debt_total,
                    "equity_vol": "rolling HV60 (annualized)",
                    "risk_free": {"rate": r_rf, "source": r_src},
                    "tenor_years": _cr.T_YEARS,
                    "lgd": _cr.LGD,
                },
                "interpretation": (_cr.interpret(series, latest["leverage_pct"] if latest else None)
                                   if latest or not series else
                                   f"No current model spread: the newest, {series[-1]['spread_bps']:.0f} bps, "
                                   f"is from {series[-1]['date']}."),
                "unavailable_reason": (None if series else
                                       "missing price history" if not bars else
                                       "shares outstanding unavailable" if count is None else
                                       "balance-sheet debt unavailable" if dp is None else
                                       # Codex, #433: say which is short, the prices or the counts.
                                       "not enough price history yet: the model needs 60 trading days "
                                       "of volatility" if len(bars) <= 60 else
                                       "no filed share count covers these days"
                                       if not any(count(str(b["date"])[:10]) for b in bars) else
                                       "the model could not be solved for these days"),
                "history_note": history_note,
                "debt_note": debt_note,
            },
        })
        # REAL credit-index backdrop (traded, free): ICE BofA OAS via FRED.
        market = {}
        try:
            for key, sid, label in (("ig", "BAMLC0A0CM", "US IG OAS"),
                                    ("bbb", "BAMLC0A4CBBB", "US BBB OAS"),
                                    ("hy", "BAMLH0A0HYM2", "US High-Yield OAS")):
                rows = _treasury._fred_series(sid) or []
                if rows:
                    vals = [(d, v * 100.0) for d, v in rows[-280:] if v is not None]
                    if vals:
                        cur = vals[-1][1]
                        # 30 days back, not the 1st of this month (v5.51).
                        then = (date.fromisoformat(vals[-1][0][:10]) - timedelta(days=30)).isoformat()
                        m_ago = next((v for d, v in reversed(vals) if d <= then), None)
                        market[key] = {"label": label, "series_id": sid,
                                       "bps": round(cur, 0),
                                       "spark": [round(v, 0) for _, v in vals[-120:]],
                                       "as_of": vals[-1][0],
                                       "chg_1m_bps": round(cur - m_ago, 0) if m_ago else None}
        except Exception as exc:  # noqa: BLE001
            print(f"[credit] FRED OAS failed: {exc}", file=sys.stderr)
        base["market"] = {**market,
                          "source": "ICE BofA option-adjusted spreads (FRED, official; traded index data)"} if market else None
        base["notes"] = [
            "Single-name CDS quotes (e.g. 'NVDA 5Y CDS') are OTC dealer data sold by S&P Global/Bloomberg/ICE — no free source exists, so none is shown.",
            "The Merton 5Y spread is a STRUCTURAL MODEL estimate from market cap, equity volatility and balance-sheet debt (Moody's-KMV approach) — it trends with real CDS but is not a traded quote.",
            ("Market cap each day = that day's close × the share count the company filed for it (SEC 10-Q/10-K "
             "cover pages, on today's split basis); a day with no filed count is left out, never given today's. "
             if share_inputs.get("shares_basis") == "filed" else
             "Only today's model spread is shown: a past day's market cap needs the share count filed for that "
             "day, never today's. ")
            + ("The default point (short-term debt plus half the long-term) is from the SEC balance sheet "
               "dated on or before each day (10-Q/10-K), so a past day is measured against the debt it had then."
               if debt_inputs.get("default_point_source") == "sec" else
               "The default point uses Yahoo's latest balance sheet for every day."),
            "The IG/BBB/HY spreads ARE real traded index data (ICE BofA via FRED).",
        ]
        with _CREDIT_LOCK:
            _CREDIT_CACHE[symbol] = (now, base, retry or _CREDIT_TTL)
            if len(_CREDIT_CACHE) > 40:
                oldest = min(_CREDIT_CACHE, key=lambda k: _CREDIT_CACHE[k][0])
                _CREDIT_CACHE.pop(oldest, None)

    out = dict(base)
    # When to ask again (Codex, #433): a history still being read, or
    # partial, is rebuilt when the cache gives way; the page is told how
    # long that is from now, so it does not wait for its 10-minute poll.
    with _CREDIT_LOCK:
        cur = _CREDIT_CACHE.get(symbol)
    if cur and len(cur) > 2 and cur[2] != _CREDIT_TTL and out.get("merton"):
        out["merton"] = dict(out["merton"], retry_after_s=max(5, int(cur[2] - (time.time() - cur[0])) + 1))
    # Live crash-put skew gauge (fresh each request; chain TTL applies).
    skew = None
    sc = _schwab()
    if sc is not None:
        try:
            full = sc.get_option_chain(symbol, strike_count=80) or {}
            spot = float((full.get("underlying") or {}).get("last") or 0)
            best_exp, best_diff = None, 9e9
            today = date.today()
            for e in (full.get("expirations") or []):
                try:
                    dte = (date.fromisoformat(str(e)[:10]) - today).days
                except ValueError:
                    continue
                if 45 <= dte <= 240 and abs(dte - 120) < best_diff:
                    best_exp, best_diff = str(e)[:10], abs(dte - 120)
            if best_exp and spot > 0:
                ch = (full.get("chains") or {}).get(best_exp) or {}
                import credit_risk as _cr2
                dte = (date.fromisoformat(best_exp) - today).days
                g = _cr2.skew_gauge(ch.get("calls") or [], ch.get("puts") or [],
                                    spot, dte)
                if g:
                    skew = {**g, "expiry": best_exp, "dte": dte, "spot": spot,
                            "note": ("Dealers hedge single-name CDS with deep OTM puts — "
                                     "this is the LIVE equity-market price of credit fear.")}
        except Exception:
            pass
    out["skew"] = skew
    out["as_of"] = (datetime.now(_ET).isoformat() if _ET else datetime.utcnow().isoformat())
    return out


SHIM_TEMPLATE = """
<script id="__live_data" type="application/json">__JSON__</script>
<script>
(function () {
  const CACHE = {};
  const PRESETS = {};

  function hydrate(rows) {
    return rows.map(r => Object.assign({}, r, { week_start: new Date(r.week_start) }));
  }
  function hydrateDaily(daily) {
    return daily.map(d => Object.assign({}, d, { date: new Date(d.date) }));
  }

  function install(payload) {
    const sym = payload.ticker;
    const rows = hydrate(payload.rows);
    const daily = hydrateDaily(payload.daily);
    const cur = Object.assign({}, payload.current, {
      week_start: new Date(payload.current.week_start),
    });
    CACHE[sym] = { rows, daily, current: cur, chain: payload.chain, expiration: payload.expiration };
    // Keep CACHE bounded — drop the least recently inserted symbols once we
    // exceed the limit. 30 is plenty for a typical day's rotation.
    const _MAX_CACHE = 30;
    const _keys = Object.keys(CACHE);
    if (_keys.length > _MAX_CACHE) {
      // Drop oldest (insertion order is preserved in JS objects)
      _keys.slice(0, _keys.length - _MAX_CACHE).forEach(k => { delete CACHE[k]; });
    }
    PRESETS[sym] = {
      name: cur.name, current: cur.current, baseline: cur.baseline,
      vol: 0.02, drift: 0.001, earningsThisWeek: !!cur.earnings, sector: cur.sector,
    };
    window.__LIVE = payload;
    const banner = document.getElementById("__live_banner");
    if (banner) {
      banner.textContent = "● LIVE · " + sym + " · " + payload.fetchedAt + " · baseline: " + payload.baselineMode;
    }
    return CACHE[sym];
  }

  function buildWeekly(symbol)      { const e = CACHE[symbol]; return e ? { rows: e.rows, current: e.current } : { rows: [], current: { current: 0, baseline: 0, name: symbol, sector: "", earnings: false } }; }
  function buildDaily(symbol)       { return (CACHE[symbol] || {}).daily || []; }
  function buildOptionChain(symbol) { return (CACHE[symbol] || {}).chain || { calls: [], puts: [], atm: 0 }; }
  function nextFriday() {
    const sym = (window.__LIVE && window.__LIVE.ticker) || Object.keys(CACHE)[0];
    const exp = (CACHE[sym] || {}).expiration;
    return exp ? new Date(exp + "T16:00:00") : new Date();
  }
  function median(arr) {
    if (!arr.length) return 0;
    const s = [...arr].sort((a, b) => a - b);
    const m = Math.floor(s.length / 2);
    return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
  }
  function mode(arr) {
    const c = new Map();
    for (const v of arr) c.set(v, (c.get(v) || 0) + 1);
    let best = null, bc = -1;
    for (const [k, n] of c) if (n > bc) { best = k; bc = n; }
    return best;
  }
  function roundStrike(px) {
    if (px <= 0) return 0;
    const inc = px < 25 ? 0.5 : px < 200 ? 1.0 : 5.0;
    return Math.round(px / inc) * inc;
  }

  window.MockData = {
    PRESETS, buildWeekly, buildDaily, buildOptionChain,
    nextFriday, median, mode, roundStrike,
  };
  window.__installLive = install;

  install(JSON.parse(document.getElementById("__live_data").textContent));
})();
</script>
"""


def bake(payload: dict) -> str:
    if not TEMPLATE.exists():
        sys.exit(f"Could not find dashboard template at {TEMPLATE}")
    html = TEMPLATE.read_text(encoding="utf-8")
    json_blob = _dumps(payload, default=str)
    shim = SHIM_TEMPLATE.replace("__JSON__", json_blob)
    if 'src="data.js"' in html:
        html = html.replace('<script src="data.js"></script>', shim)
    else:
        html = html.replace("</head>", shim + "\n</head>")

    earnings_warn = ""
    if payload["current"].get("earnings"):
        earnings_warn = (
            f'<div style="position:fixed;top:48px;right:8px;z-index:9999;'
            f'background:#7f1d1d;color:#fecaca;padding:6px 10px;border-radius:8px;'
            f'font:600 11px ui-monospace,monospace;border:1px solid #991b1b">'
            f'⚠ EARNINGS THIS WEEK · {payload["current"].get("earningsDate","")}</div>'
        )
    banner = (
        f'<div id="__live_banner" style="position:fixed;top:8px;right:8px;z-index:9999;'
        f'background:#0f172a;color:#a3e635;padding:6px 10px;border-radius:8px;'
        f'font:500 11px ui-monospace,monospace;border:1px solid #1e293b">'
        f'● LIVE · {payload["ticker"]} · {payload["fetchedAt"]} · '
        f'baseline: {payload["baselineMode"]}</div>{earnings_warn}'
    )
    html = html.replace("<body>", "<body>" + banner)
    return html


# ═══════════════════════════════════════════════════════════════════════════
#  Live server: serves the dashboard + a /api/ticker?symbol=XXX endpoint
#  the page calls when the user types a new ticker.
# ═══════════════════════════════════════════════════════════════════════════
# ─── Ticker autocomplete index ────────────────────────────────────────────
# SEC publishes an authoritative list of all US-listed company tickers. The
# file is roughly 1MB and is fetched once on first use, then cached in memory.
# ETFs and indices are not in the SEC list (they are not corporate filers),
# so we ship a hand maintained list of the popular ones below. If the SEC
# fetch fails (network blocked, rate limit), the equity list and ETF list
# below still serve as a usable fallback covering the most traded names.

# Hand maintained list of ~250 of the most actively traded US equities,
# weighted toward names with weekly options. Not exhaustive. Used as a
# fallback when the SEC fetch fails, and merged with the SEC index when it
# succeeds (dedupe keeps the SEC entry with the proper company name).
_TOP_EQUITIES = [
    # Mega cap tech
    ("AAPL", "Apple Inc."), ("MSFT", "Microsoft Corp."), ("NVDA", "NVIDIA Corp."),
    ("GOOGL", "Alphabet Inc. Class A"), ("GOOG", "Alphabet Inc. Class C"),
    ("AMZN", "Amazon.com Inc."), ("META", "Meta Platforms Inc."),
    ("TSLA", "Tesla Inc."), ("AVGO", "Broadcom Inc."), ("ORCL", "Oracle Corp."),
    ("CRM", "Salesforce Inc."), ("ADBE", "Adobe Inc."), ("NFLX", "Netflix Inc."),
    ("AMD", "Advanced Micro Devices"), ("INTC", "Intel Corp."), ("QCOM", "Qualcomm Inc."),
    ("CSCO", "Cisco Systems"), ("IBM", "IBM Corp."), ("TXN", "Texas Instruments"),
    ("MU", "Micron Technology"), ("AMAT", "Applied Materials"), ("LRCX", "Lam Research"),
    ("KLAC", "KLA Corp."), ("ASML", "ASML Holding"), ("TSM", "Taiwan Semiconductor"),
    ("ARM", "Arm Holdings"), ("PANW", "Palo Alto Networks"), ("CRWD", "CrowdStrike"),
    ("FTNT", "Fortinet"), ("ZS", "Zscaler"), ("NET", "Cloudflare"), ("SNOW", "Snowflake"),
    ("DDOG", "Datadog"), ("MDB", "MongoDB"), ("WDAY", "Workday"), ("NOW", "ServiceNow"),
    ("INTU", "Intuit"), ("UBER", "Uber Technologies"), ("LYFT", "Lyft"),
    ("SHOP", "Shopify"), ("SQ", "Block Inc."), ("PYPL", "PayPal"), ("COIN", "Coinbase"),
    ("HOOD", "Robinhood"), ("SOFI", "SoFi Technologies"), ("AFRM", "Affirm Holdings"),
    ("RBLX", "Roblox"), ("U", "Unity Software"), ("DOCU", "DocuSign"),
    ("ZM", "Zoom Communications"), ("TEAM", "Atlassian"), ("OKTA", "Okta"),
    ("TWLO", "Twilio"), ("PLTR", "Palantir"), ("SMCI", "Super Micro Computer"),
    ("DELL", "Dell Technologies"), ("HPQ", "HP Inc."), ("HPE", "Hewlett Packard Enterprise"),
    ("ANET", "Arista Networks"), ("MRVL", "Marvell Technology"), ("ON", "ON Semiconductor"),
    ("LITE", "Lumentum Holdings"), ("COHR", "Coherent Corp."), ("WOLF", "Wolfspeed"),
    # Banks and financials
    ("JPM", "JPMorgan Chase"), ("BAC", "Bank of America"), ("WFC", "Wells Fargo"),
    ("GS", "Goldman Sachs"), ("MS", "Morgan Stanley"), ("C", "Citigroup"),
    ("USB", "US Bancorp"), ("PNC", "PNC Financial"), ("TFC", "Truist Financial"),
    ("SCHW", "Charles Schwab"), ("BLK", "BlackRock"), ("AXP", "American Express"),
    ("V", "Visa Inc."), ("MA", "Mastercard"), ("BRK.B", "Berkshire Hathaway B"),
    ("ICE", "Intercontinental Exchange"), ("CME", "CME Group"), ("SPGI", "S&P Global"),
    ("MCO", "Moody's"), ("COF", "Capital One"), ("DFS", "Discover Financial"),
    ("AIG", "American International Group"), ("MET", "MetLife"), ("PRU", "Prudential Financial"),
    ("ALL", "Allstate"), ("PGR", "Progressive"), ("TRV", "Travelers"), ("CB", "Chubb"),
    # Healthcare and pharma
    ("UNH", "UnitedHealth Group"), ("JNJ", "Johnson & Johnson"), ("LLY", "Eli Lilly"),
    ("PFE", "Pfizer"), ("ABBV", "AbbVie"), ("MRK", "Merck"), ("TMO", "Thermo Fisher"),
    ("ABT", "Abbott Laboratories"), ("DHR", "Danaher"), ("BMY", "Bristol-Myers Squibb"),
    ("AMGN", "Amgen"), ("GILD", "Gilead Sciences"), ("VRTX", "Vertex Pharmaceuticals"),
    ("REGN", "Regeneron"), ("BIIB", "Biogen"), ("MRNA", "Moderna"), ("BNTX", "BioNTech"),
    ("CVS", "CVS Health"), ("CI", "Cigna"), ("HUM", "Humana"), ("ELV", "Elevance Health"),
    ("MDT", "Medtronic"), ("BSX", "Boston Scientific"), ("SYK", "Stryker"),
    ("ISRG", "Intuitive Surgical"), ("HCA", "HCA Healthcare"), ("ZTS", "Zoetis"),
    ("NVO", "Novo Nordisk"), ("ALNY", "Alnylam Pharmaceuticals"), ("CRSP", "CRISPR Therapeutics"),
    # Consumer and retail
    ("WMT", "Walmart Inc."), ("COST", "Costco Wholesale"), ("HD", "Home Depot"),
    ("LOW", "Lowe's Companies"), ("TGT", "Target Corp."), ("KR", "Kroger"),
    ("DG", "Dollar General"), ("DLTR", "Dollar Tree"), ("BBY", "Best Buy"),
    ("TJX", "TJX Companies"), ("ROST", "Ross Stores"), ("ULTA", "Ulta Beauty"),
    ("LULU", "Lululemon Athletica"), ("NKE", "Nike Inc."), ("SBUX", "Starbucks"),
    ("MCD", "McDonald's"), ("CMG", "Chipotle Mexican Grill"), ("YUM", "Yum! Brands"),
    ("DRI", "Darden Restaurants"), ("DPZ", "Domino's Pizza"), ("WING", "Wingstop"),
    ("PG", "Procter & Gamble"), ("KO", "Coca-Cola"), ("PEP", "PepsiCo"),
    ("MDLZ", "Mondelez International"), ("CL", "Colgate-Palmolive"), ("KMB", "Kimberly-Clark"),
    ("EL", "Estee Lauder"), ("MO", "Altria Group"), ("PM", "Philip Morris International"),
    ("BTI", "British American Tobacco"), ("DEO", "Diageo"), ("STZ", "Constellation Brands"),
    ("BUD", "Anheuser-Busch InBev"), ("TAP", "Molson Coors"), ("MNST", "Monster Beverage"),
    ("KDP", "Keurig Dr Pepper"), ("CELH", "Celsius Holdings"),
    # Industrials, energy, autos
    ("BA", "Boeing"), ("CAT", "Caterpillar"), ("DE", "Deere & Company"),
    ("HON", "Honeywell"), ("LMT", "Lockheed Martin"), ("RTX", "RTX Corp."),
    ("NOC", "Northrop Grumman"), ("GD", "General Dynamics"), ("GE", "General Electric"),
    ("MMM", "3M"), ("EMR", "Emerson Electric"), ("ETN", "Eaton Corp."),
    ("UPS", "United Parcel Service"), ("FDX", "FedEx"), ("UNP", "Union Pacific"),
    ("CSX", "CSX Corp."), ("NSC", "Norfolk Southern"), ("ODFL", "Old Dominion Freight"),
    ("DAL", "Delta Air Lines"), ("UAL", "United Airlines"), ("AAL", "American Airlines"),
    ("LUV", "Southwest Airlines"), ("SAVE", "Spirit Airlines"),
    ("F", "Ford Motor"), ("GM", "General Motors"), ("STLA", "Stellantis"),
    ("RIVN", "Rivian"), ("LCID", "Lucid Group"), ("NIO", "NIO Inc."),
    ("LI", "Li Auto"), ("XPEV", "XPeng"), ("FSR", "Fisker"),
    ("XOM", "Exxon Mobil"), ("CVX", "Chevron"), ("COP", "ConocoPhillips"),
    ("OXY", "Occidental Petroleum"), ("MPC", "Marathon Petroleum"), ("PSX", "Phillips 66"),
    ("VLO", "Valero Energy"), ("EOG", "EOG Resources"), ("PXD", "Pioneer Natural Resources"),
    ("SLB", "Schlumberger"), ("HAL", "Halliburton"), ("BKR", "Baker Hughes"),
    ("FANG", "Diamondback Energy"), ("DVN", "Devon Energy"), ("APA", "APA Corp."),
    ("CCJ", "Cameco"), ("URA", "Global X Uranium"),
    # Comms, media, entertainment
    ("DIS", "Walt Disney"), ("CMCSA", "Comcast"), ("VZ", "Verizon"),
    ("T", "AT&T"), ("TMUS", "T-Mobile US"), ("CHTR", "Charter Communications"),
    ("WBD", "Warner Bros. Discovery"), ("PARA", "Paramount Global"), ("FOX", "Fox Corp."),
    ("FOXA", "Fox Corp. A"), ("PINS", "Pinterest"), ("SNAP", "Snap Inc."),
    ("SPOT", "Spotify Technology"), ("RDDT", "Reddit Inc."), ("BABA", "Alibaba"),
    ("PDD", "PDD Holdings"), ("JD", "JD.com"), ("BIDU", "Baidu"), ("NTES", "NetEase"),
    # Real estate and utilities
    ("PLD", "Prologis"), ("AMT", "American Tower"), ("CCI", "Crown Castle"),
    ("EQIX", "Equinix"), ("PSA", "Public Storage"), ("O", "Realty Income"),
    ("SPG", "Simon Property Group"), ("WELL", "Welltower"), ("AVB", "AvalonBay Communities"),
    ("EQR", "Equity Residential"), ("VICI", "VICI Properties"),
    ("NEE", "NextEra Energy"), ("DUK", "Duke Energy"), ("SO", "Southern Co."),
    ("AEP", "American Electric Power"), ("D", "Dominion Energy"), ("EXC", "Exelon"),
    ("XEL", "Xcel Energy"), ("ED", "Consolidated Edison"), ("WEC", "WEC Energy Group"),
    # Materials
    ("LIN", "Linde plc"), ("APD", "Air Products"), ("SHW", "Sherwin-Williams"),
    ("DD", "DuPont"), ("DOW", "Dow Inc."), ("FCX", "Freeport-McMoRan"),
    ("NUE", "Nucor"), ("STLD", "Steel Dynamics"), ("CLF", "Cleveland-Cliffs"),
    ("X", "United States Steel"), ("AA", "Alcoa"), ("NEM", "Newmont"),
    ("GOLD", "Barrick Gold"), ("AEM", "Agnico Eagle Mines"),
    # Crypto-adjacent and high-volume retail favorites
    ("MSTR", "MicroStrategy"), ("MARA", "Marathon Digital"), ("RIOT", "Riot Platforms"),
    ("CLSK", "CleanSpark"), ("WULF", "TeraWulf"),
    ("AMC", "AMC Entertainment"), ("GME", "GameStop"), ("BBBY", "Bed Bath & Beyond"),
    ("BB", "BlackBerry"), ("NOK", "Nokia"), ("FUBO", "FuboTV"), ("DKNG", "DraftKings"),
    ("PENN", "Penn Entertainment"), ("MGM", "MGM Resorts"), ("LVS", "Las Vegas Sands"),
    ("WYNN", "Wynn Resorts"), ("CZR", "Caesars Entertainment"),
    ("CAR", "Avis Budget Group"), ("HTZ", "Hertz Global Holdings"),
    ("MAR", "Marriott International"), ("HLT", "Hilton Worldwide"),
    ("H", "Hyatt Hotels"), ("CHH", "Choice Hotels"),
    # ADRs and others popular for options
    ("SE", "Sea Limited"), ("MELI", "MercadoLibre"), ("GLOB", "Globant"),
    ("CHWY", "Chewy"), ("ETSY", "Etsy"), ("EBAY", "eBay"), ("W", "Wayfair"),
    ("ABNB", "Airbnb"), ("BKNG", "Booking Holdings"), ("EXPE", "Expedia Group"),
    # Additional S&P 500 names that didn't fit categories above
    ("CARR", "Carrier Global"), ("OTIS", "Otis Worldwide"),
    ("TT", "Trane Technologies"), ("PH", "Parker Hannifin"),
    ("ITW", "Illinois Tool Works"), ("ROK", "Rockwell Automation"),
    ("EMR", "Emerson Electric"), ("PCAR", "PACCAR"),
    ("IR", "Ingersoll Rand"), ("DOV", "Dover Corp."),
    ("FAST", "Fastenal"), ("GWW", "W.W. Grainger"),
    ("URI", "United Rentals"), ("WM", "Waste Management"),
    ("RSG", "Republic Services"), ("WMB", "Williams Companies"),
    ("EPD", "Enterprise Products Partners"), ("ET", "Energy Transfer"),
    ("MPLX", "MPLX LP"), ("KMI", "Kinder Morgan"), ("OKE", "ONEOK"),
    ("HES", "Hess Corp."), ("CTRA", "Coterra Energy"),
    ("EQT", "EQT Corp."), ("MRO", "Marathon Oil"),
    ("CHK", "Chesapeake Energy"), ("AR", "Antero Resources"),
    ("RRC", "Range Resources"), ("SM", "SM Energy"),
    ("SWN", "Southwestern Energy"), ("PR", "Permian Resources"),
    ("CIVI", "Civitas Resources"), ("CPE", "Callon Petroleum"),
    # Financials, payments, insurance
    ("WBA", "Walgreens Boots Alliance"), ("MCK", "McKesson"),
    ("CAH", "Cardinal Health"), ("ABC", "AmerisourceBergen"),
    ("HUM", "Humana"), ("CNC", "Centene"), ("MOH", "Molina Healthcare"),
    ("ICUI", "ICU Medical"), ("EW", "Edwards Lifesciences"),
    ("BAX", "Baxter International"), ("BDX", "Becton Dickinson"),
    ("HOLX", "Hologic"), ("RMD", "ResMed"),
    ("DXCM", "DexCom"), ("PODD", "Insulet"),
    ("ALGN", "Align Technology"), ("WAT", "Waters Corp."),
    ("MTD", "Mettler-Toledo"), ("IDXX", "IDEXX Laboratories"),
    ("A", "Agilent Technologies"), ("ILMN", "Illumina"),
    ("CRL", "Charles River Laboratories"), ("LH", "LabCorp"),
    ("DGX", "Quest Diagnostics"), ("IQV", "IQVIA Holdings"),
    ("PKI", "PerkinElmer"), ("TFX", "Teleflex"),
    ("STE", "STERIS plc"), ("WST", "West Pharmaceutical Services"),
    # Banks, insurance, asset managers
    ("RJF", "Raymond James Financial"), ("LPLA", "LPL Financial"),
    ("TROW", "T. Rowe Price"), ("NTRS", "Northern Trust"),
    ("STT", "State Street"), ("BK", "Bank of New York Mellon"),
    ("FITB", "Fifth Third Bancorp"), ("RF", "Regions Financial"),
    ("HBAN", "Huntington Bancshares"), ("KEY", "KeyCorp"),
    ("CFG", "Citizens Financial"), ("MTB", "M&T Bank"),
    ("ZION", "Zions Bancorporation"), ("CMA", "Comerica"),
    ("FCNCA", "First Citizens BancShares"), ("PNFP", "Pinnacle Financial Partners"),
    ("WAL", "Western Alliance Bancorp"),
    ("AON", "Aon plc"), ("MMC", "Marsh & McLennan"),
    ("AJG", "Arthur J. Gallagher"), ("WTW", "Willis Towers Watson"),
    ("BRO", "Brown & Brown"), ("AFL", "Aflac"),
    ("HIG", "Hartford Financial"), ("LNC", "Lincoln National"),
    ("PFG", "Principal Financial"), ("UNM", "Unum Group"),
    ("RGA", "Reinsurance Group of America"), ("EG", "Everest Group"),
    ("RNR", "RenaissanceRe Holdings"),
    # Industrials, transports
    ("EXPD", "Expeditors International"), ("CHRW", "C.H. Robinson"),
    ("XPO", "XPO Inc."), ("KNX", "Knight-Swift Transportation"),
    ("WERN", "Werner Enterprises"), ("LSTR", "Landstar System"),
    ("R", "Ryder System"), ("JBHT", "J.B. Hunt Transport"),
    ("GD", "General Dynamics"), ("HII", "Huntington Ingalls Industries"),
    ("LDOS", "Leidos Holdings"), ("LHX", "L3Harris Technologies"),
    ("BAH", "Booz Allen Hamilton"), ("CACI", "CACI International"),
    ("KBR", "KBR Inc."), ("TDG", "TransDigm Group"),
    ("HEI", "HEICO Corp."), ("AXON", "Axon Enterprise"),
    ("ALK", "Alaska Air Group"), ("JBLU", "JetBlue Airways"),
    ("HA", "Hawaiian Holdings"), ("ALGT", "Allegiant Travel"),
    ("CPA", "Copa Holdings"), ("RYAAY", "Ryanair Holdings"),
    # Tech and software extras
    ("ADSK", "Autodesk"), ("ANSS", "Ansys"), ("CDNS", "Cadence Design Systems"),
    ("SNPS", "Synopsys"), ("KLAC", "KLA Corp."), ("CTSH", "Cognizant"),
    ("INFY", "Infosys"), ("WIT", "Wipro"), ("ACN", "Accenture plc"),
    ("EPAM", "EPAM Systems"), ("DXC", "DXC Technology"),
    ("LDOS", "Leidos"), ("FFIV", "F5 Inc."), ("AKAM", "Akamai Technologies"),
    ("VRSN", "VeriSign"), ("GDDY", "GoDaddy"), ("WIX", "Wix.com"),
    ("CRWV", "CoreWeave"), ("NBIS", "Nebius Group"),
    ("APP", "AppLovin"), ("UNITY", "Unity Software"),
    ("PATH", "UiPath"), ("AI", "C3.ai"), ("BBAI", "BigBear.ai"),
    ("SOUN", "SoundHound AI"), ("IONQ", "IonQ"),
    ("RGTI", "Rigetti Computing"), ("QUBT", "Quantum Computing"),
    ("MARA", "Marathon Digital"), ("RIOT", "Riot Platforms"),
    ("CIFR", "Cipher Mining"), ("BITF", "Bitfarms"),
    ("HUT", "Hut 8"), ("CAN", "Canaan"),
    # Nuclear, SMR, energy transition
    ("OKLO", "Oklo Inc."), ("SMR", "NuScale Power"),
    ("NNE", "Nano Nuclear Energy"), ("LEU", "Centrus Energy"),
    ("UEC", "Uranium Energy"), ("UUUU", "Energy Fuels"),
    ("DNN", "Denison Mines"), ("URG", "Ur-Energy"),
    ("VST", "Vistra Corp."), ("NRG", "NRG Energy"),
    ("CEG", "Constellation Energy"), ("PCG", "PG&E"),
    ("ENPH", "Enphase Energy"), ("SEDG", "SolarEdge Technologies"),
    ("FSLR", "First Solar"), ("RUN", "Sunrun"),
    ("NOVA", "Sunnova Energy"), ("ARRY", "Array Technologies"),
    ("SHLS", "Shoals Technologies"), ("PLUG", "Plug Power"),
    ("BE", "Bloom Energy"), ("BLDP", "Ballard Power Systems"),
    ("FCEL", "FuelCell Energy"), ("CWEN", "Clearway Energy"),
    # Defense, aerospace contractors (extras)
    ("PLD", "Prologis"), ("DLR", "Digital Realty Trust"),
    ("WELL", "Welltower"), ("VTR", "Ventas"),
    ("PEAK", "Healthpeak Properties"), ("EQR", "Equity Residential"),
    ("ESS", "Essex Property Trust"), ("MAA", "Mid-America Apartment Communities"),
    ("UDR", "UDR Inc."), ("CPT", "Camden Property Trust"),
    ("INVH", "Invitation Homes"), ("AMH", "American Homes 4 Rent"),
    ("HST", "Host Hotels & Resorts"), ("PK", "Park Hotels & Resorts"),
    ("RHP", "Ryman Hospitality"), ("STAG", "STAG Industrial"),
    ("REXR", "Rexford Industrial Realty"), ("EGP", "EastGroup Properties"),
    # Misc S&P 500 / Russell 1000 names commonly traded for options
    ("DHI", "D.R. Horton"), ("LEN", "Lennar"), ("PHM", "PulteGroup"),
    ("NVR", "NVR Inc."), ("TOL", "Toll Brothers"), ("KBH", "KB Home"),
    ("MTH", "Meritage Homes"), ("TPH", "Tri Pointe Homes"),
    ("BLDR", "Builders FirstSource"), ("BCC", "Boise Cascade"),
    ("LPX", "Louisiana-Pacific"), ("WY", "Weyerhaeuser"),
    ("EXP", "Eagle Materials"), ("VMC", "Vulcan Materials"),
    ("MLM", "Martin Marietta Materials"), ("MAS", "Masco Corp."),
    ("FBHS", "Fortune Brands"), ("AOS", "A.O. Smith"),
    ("WSO", "Watsco Inc."), ("POOL", "Pool Corp."),
    ("LECO", "Lincoln Electric"),
    # Consumer discretionary extras
    ("VFC", "VF Corp."), ("HBI", "Hanesbrands"), ("PVH", "PVH Corp."),
    ("RL", "Ralph Lauren"), ("TPR", "Tapestry"), ("CPRI", "Capri Holdings"),
    ("DECK", "Deckers Outdoor"), ("CROX", "Crocs"), ("SKX", "Skechers"),
    ("UAA", "Under Armour"), ("FL", "Foot Locker"), ("DKS", "Dick's Sporting Goods"),
    ("ASO", "Academy Sports + Outdoors"), ("HIBB", "Hibbett Sports"),
    ("BBY", "Best Buy"), ("M", "Macy's"), ("KSS", "Kohl's"),
    ("JWN", "Nordstrom"), ("GPS", "Gap Inc."), ("ANF", "Abercrombie & Fitch"),
    ("AEO", "American Eagle Outfitters"), ("URBN", "Urban Outfitters"),
    ("BURL", "Burlington Stores"), ("GO", "Grocery Outlet"),
    ("FIVE", "Five Below"), ("OLLI", "Ollie's Bargain Outlet"),
    ("PSMT", "PriceSmart"), ("BJ", "BJ's Wholesale Club"),
    # Media and streaming extras
    ("TKO", "TKO Group Holdings"), ("FUBO", "FuboTV"),
    ("CURI", "CuriosityStream"), ("DLB", "Dolby Laboratories"),
    ("IMAX", "IMAX Corp."), ("AMC", "AMC Entertainment"),
    ("CNK", "Cinemark Holdings"), ("MAR", "Marriott"),
    ("LYV", "Live Nation Entertainment"), ("MSGS", "Madison Square Garden Sports"),
    ("MSGE", "Madison Square Garden Entertainment"),
    ("WWE", "TKO Group (WWE)"), ("EDR", "Endeavor Group"),
    # Industrials and growth
    ("DAL", "Delta Air Lines"), ("UAL", "United Airlines"),
    ("LUV", "Southwest Airlines"), ("AAL", "American Airlines"),
    # Cannabis and other specialty
    ("TLRY", "Tilray Brands"), ("CGC", "Canopy Growth"),
    ("ACB", "Aurora Cannabis"), ("CRON", "Cronos Group"),
    ("SNDL", "SNDL Inc."), ("CURLF", "Curaleaf Holdings"),
    ("GTBIF", "Green Thumb Industries"), ("TCNNF", "Trulieve Cannabis"),
    # Fintech, insurtech
    ("LMND", "Lemonade"), ("ROOT", "Root Inc."), ("METC", "Ramaco Resources"),
    ("UPST", "Upstart Holdings"), ("LC", "LendingClub"),
    ("FICO", "Fair Isaac"), ("EFX", "Equifax"),
    ("TRU", "TransUnion"), ("MORN", "Morningstar"),
    ("FDS", "FactSet Research Systems"), ("MSCI", "MSCI Inc."),
    ("NDAQ", "Nasdaq Inc."), ("CBOE", "CBOE Global Markets"),
    ("MKTX", "MarketAxess Holdings"), ("TW", "Tradeweb Markets"),
    # Comm services + smaller IT
    ("FOXF", "Fox Factory Holding"), ("ROL", "Rollins Inc."),
    ("CMG", "Chipotle Mexican Grill"), ("DPZ", "Domino's Pizza"),
    ("WING", "Wingstop"), ("TXRH", "Texas Roadhouse"),
    ("DRI", "Darden Restaurants"), ("CAVA", "CAVA Group"),
    ("SHAK", "Shake Shack"), ("EAT", "Brinker International"),
]


_ETF_LIST = [
    {"symbol": "SPY",  "name": "SPDR S&P 500 ETF Trust", "type": "ETF"},
    {"symbol": "QQQ",  "name": "Invesco QQQ Trust", "type": "ETF"},
    {"symbol": "IWM",  "name": "iShares Russell 2000 ETF", "type": "ETF"},
    {"symbol": "DIA",  "name": "SPDR Dow Jones Industrial Average ETF", "type": "ETF"},
    {"symbol": "VOO",  "name": "Vanguard S&P 500 ETF", "type": "ETF"},
    {"symbol": "VTI",  "name": "Vanguard Total Stock Market ETF", "type": "ETF"},
    {"symbol": "VEA",  "name": "Vanguard FTSE Developed Markets ETF", "type": "ETF"},
    {"symbol": "VWO",  "name": "Vanguard FTSE Emerging Markets ETF", "type": "ETF"},
    {"symbol": "EFA",  "name": "iShares MSCI EAFE ETF", "type": "ETF"},
    {"symbol": "EEM",  "name": "iShares MSCI Emerging Markets ETF", "type": "ETF"},
    {"symbol": "TLT",  "name": "iShares 20+ Year Treasury Bond ETF", "type": "ETF"},
    {"symbol": "IEF",  "name": "iShares 7-10 Year Treasury Bond ETF", "type": "ETF"},
    {"symbol": "SHY",  "name": "iShares 1-3 Year Treasury Bond ETF", "type": "ETF"},
    {"symbol": "AGG",  "name": "iShares Core US Aggregate Bond ETF", "type": "ETF"},
    {"symbol": "BND",  "name": "Vanguard Total Bond Market ETF", "type": "ETF"},
    {"symbol": "HYG",  "name": "iShares iBoxx High Yield Corporate Bond ETF", "type": "ETF"},
    {"symbol": "LQD",  "name": "iShares iBoxx Investment Grade Corporate Bond ETF", "type": "ETF"},
    {"symbol": "GLD",  "name": "SPDR Gold Shares", "type": "ETF"},
    {"symbol": "IAU",  "name": "iShares Gold Trust", "type": "ETF"},
    {"symbol": "SLV",  "name": "iShares Silver Trust", "type": "ETF"},
    {"symbol": "GDX",  "name": "VanEck Gold Miners ETF", "type": "ETF"},
    {"symbol": "GDXJ", "name": "VanEck Junior Gold Miners ETF", "type": "ETF"},
    {"symbol": "USO",  "name": "United States Oil Fund", "type": "ETF"},
    {"symbol": "UNG",  "name": "United States Natural Gas Fund", "type": "ETF"},
    {"symbol": "XLF",  "name": "Financial Select Sector SPDR Fund", "type": "ETF"},
    {"symbol": "XLK",  "name": "Technology Select Sector SPDR Fund", "type": "ETF"},
    {"symbol": "XLE",  "name": "Energy Select Sector SPDR Fund", "type": "ETF"},
    {"symbol": "XLV",  "name": "Health Care Select Sector SPDR Fund", "type": "ETF"},
    {"symbol": "XLU",  "name": "Utilities Select Sector SPDR Fund", "type": "ETF"},
    {"symbol": "XLY",  "name": "Consumer Discretionary Select Sector SPDR Fund", "type": "ETF"},
    {"symbol": "XLP",  "name": "Consumer Staples Select Sector SPDR Fund", "type": "ETF"},
    {"symbol": "XLI",  "name": "Industrial Select Sector SPDR Fund", "type": "ETF"},
    {"symbol": "XLB",  "name": "Materials Select Sector SPDR Fund", "type": "ETF"},
    {"symbol": "XLC",  "name": "Communication Services Select Sector SPDR Fund", "type": "ETF"},
    {"symbol": "XLRE", "name": "Real Estate Select Sector SPDR Fund", "type": "ETF"},
    {"symbol": "ARKK", "name": "ARK Innovation ETF", "type": "ETF"},
    {"symbol": "ARKG", "name": "ARK Genomic Revolution ETF", "type": "ETF"},
    {"symbol": "ARKW", "name": "ARK Next Generation Internet ETF", "type": "ETF"},
    {"symbol": "TQQQ", "name": "ProShares UltraPro QQQ", "type": "ETF"},
    {"symbol": "SQQQ", "name": "ProShares UltraPro Short QQQ", "type": "ETF"},
    {"symbol": "SPXL", "name": "Direxion Daily S&P 500 Bull 3x", "type": "ETF"},
    {"symbol": "SPXS", "name": "Direxion Daily S&P 500 Bear 3x", "type": "ETF"},
    {"symbol": "SOXL", "name": "Direxion Daily Semiconductor Bull 3x", "type": "ETF"},
    {"symbol": "SOXS", "name": "Direxion Daily Semiconductor Bear 3x", "type": "ETF"},
    {"symbol": "TNA",  "name": "Direxion Daily Small Cap Bull 3x", "type": "ETF"},
    {"symbol": "TZA",  "name": "Direxion Daily Small Cap Bear 3x", "type": "ETF"},
    {"symbol": "FAS",  "name": "Direxion Daily Financial Bull 3x", "type": "ETF"},
    {"symbol": "FAZ",  "name": "Direxion Daily Financial Bear 3x", "type": "ETF"},
    {"symbol": "UVXY", "name": "ProShares Ultra VIX Short Term Futures", "type": "ETF"},
    {"symbol": "VXX",  "name": "iPath Series B S&P 500 VIX Short Term Futures ETN", "type": "ETF"},
    {"symbol": "BITO", "name": "ProShares Bitcoin Strategy ETF", "type": "ETF"},
    {"symbol": "IBIT", "name": "iShares Bitcoin Trust ETF", "type": "ETF"},
    {"symbol": "FBTC", "name": "Fidelity Wise Origin Bitcoin Fund", "type": "ETF"},
    {"symbol": "GBTC", "name": "Grayscale Bitcoin Trust", "type": "ETF"},
    {"symbol": "ETHE", "name": "Grayscale Ethereum Trust", "type": "ETF"},
    {"symbol": "MDY",  "name": "SPDR S&P MidCap 400 ETF", "type": "ETF"},
    {"symbol": "SCHD", "name": "Schwab US Dividend Equity ETF", "type": "ETF"},
    {"symbol": "JEPI", "name": "JPMorgan Equity Premium Income ETF", "type": "ETF"},
    {"symbol": "JEPQ", "name": "JPMorgan Nasdaq Equity Premium Income ETF", "type": "ETF"},
    {"symbol": "EWZ",  "name": "iShares MSCI Brazil ETF", "type": "ETF"},
    {"symbol": "FXI",  "name": "iShares China Large-Cap ETF", "type": "ETF"},
    {"symbol": "EWJ",  "name": "iShares MSCI Japan ETF", "type": "ETF"},
    {"symbol": "INDA", "name": "iShares MSCI India ETF", "type": "ETF"},
    {"symbol": "ITB",  "name": "iShares US Home Construction ETF", "type": "ETF"},
    {"symbol": "XHB",  "name": "SPDR S&P Homebuilders ETF", "type": "ETF"},
    {"symbol": "SMH",  "name": "VanEck Semiconductor ETF", "type": "ETF"},
    {"symbol": "SOXX", "name": "iShares Semiconductor ETF", "type": "ETF"},
    {"symbol": "IBB",  "name": "iShares Biotechnology ETF", "type": "ETF"},
    {"symbol": "XBI",  "name": "SPDR S&P Biotech ETF", "type": "ETF"},
    {"symbol": "KRE",  "name": "SPDR S&P Regional Banking ETF", "type": "ETF"},
    {"symbol": "KBE",  "name": "SPDR S&P Bank ETF", "type": "ETF"},
    {"symbol": "VNQ",  "name": "Vanguard Real Estate ETF", "type": "ETF"},
]

_TICKER_INDEX: list[dict] | None = None
_CIK_BY_SYMBOL: dict[str, int] = {}     # filled by load_ticker_index()


def cik_for_symbol(symbol: str) -> int | None:
    """Ticker -> SEC CIK, off the index the app already downloads for
    autocomplete. Saves sec_filings a second 777KB fetch of the same file."""
    if not _CIK_BY_SYMBOL:
        load_ticker_index()
    return _CIK_BY_SYMBOL.get((symbol or "").upper().strip())


def load_ticker_index() -> list[dict]:
    """Lazy load. SEC company_tickers.json + hand maintained equity & ETF
    fallbacks. Cached after first call."""
    global _TICKER_INDEX
    if _TICKER_INDEX is not None:
        return _TICKER_INDEX
    items: list[dict] = []
    seen: set[str] = set()

    # Hand maintained equity fallback first, so even if SEC is unreachable
    # we still resolve AAPL, NVDA, WMT, etc. The popular flag boosts these
    # in autocomplete ranking ahead of obscure same-prefix tickers.
    for sym, name in _TOP_EQUITIES:
        items.append({"symbol": sym, "name": name, "type": "EQUITY", "popular": True})
        seen.add(sym)

    try:
        # SEC requires a User-Agent in the format "Name email@example.com" per
        # https://www.sec.gov/os/accessing-edgar-data. Browser-style UAs are
        # blocked with 403. Generic project tags also fail.
        url = "https://www.sec.gov/files/company_tickers.json"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "WeeklyOptionsTimer admin@example.com",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        added = 0
        for v in data.values():
            sym = (v.get("ticker") or "").upper().strip()
            name = (v.get("title") or "").strip()
            if not sym:
                continue
            # Keep the CIK even for symbols already in the hand list — it is
            # the key to that company's EDGAR filings (sec_filings.py).
            try:
                cik = int(v.get("cik_str") or 0) or None
            except (TypeError, ValueError):
                cik = None
            if cik:
                _CIK_BY_SYMBOL[sym] = cik
            if sym not in seen:
                items.append({"symbol": sym, "name": name, "type": "EQUITY"})
                seen.add(sym)
                added += 1
        sys.stderr.write(f"loaded {added} additional tickers from SEC ({len(items)} total)\n")
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write(
            f"SEC ticker fetch failed: {exc}. "
            f"Using hand maintained list of {len(items)} equities + ETFs only.\n"
        )
    for etf in _ETF_LIST:
        if etf["symbol"] not in seen:
            items.append({**etf, "popular": True})
            seen.add(etf["symbol"])
    _TICKER_INDEX = items
    return items


def yahoo_search(q: str) -> list[dict]:
    """Local autocomplete over the SEC + ETF + curated equity index.

    Function name is preserved for backwards compatibility with the HTTP
    handler. Despite the name, this no longer calls Yahoo, which started
    blocking non browser callers.
    """
    q = (q or "").upper().strip()
    if not q:
        return []
    items = load_ticker_index()
    prefix: list[dict] = []
    contains: list[dict] = []
    name_match: list[dict] = []
    q_lower = q.lower()
    for it in items:
        sym = it["symbol"]
        if sym == q:
            prefix.insert(0, it)  # exact symbol match always first
        elif sym.startswith(q):
            prefix.append(it)
        elif q in sym:
            contains.append(it)
        elif q_lower in (it.get("name") or "").lower():
            name_match.append(it)

    # Within each bucket, sort by:
    #   1. exact match flag
    #   2. popular flag — curated names (AAPL, NVDA, WMT, popular ETFs) rank
    #      ahead of obscure same-prefix tickers like NVA or AAA*
    #   3. type rank — equities outrank ETFs which outrank mutual funds
    #   4. shorter symbols (more likely to be the canonical name)
    #   5. alphabetical
    type_rank = {"EQUITY": 0, "ETF": 1, "MUTUALFUND": 2}
    def sort_key(x):
        return (
            0 if x["symbol"] == q else 1,
            0 if x.get("popular") else 1,
            type_rank.get(x.get("type") or "", 3),
            len(x["symbol"]),
            x["symbol"],
        )
    prefix.sort(key=sort_key)
    contains.sort(key=sort_key)
    name_match.sort(key=sort_key)
    return (prefix + contains + name_match)[:12]


# ─── Persistence layer ─────────────────────────────────────────────
# All ~/.jerry-dashboard state I/O lives in storage.py (v1.39 split).
# Every name is re-imported here so existing call sites and tests keep
# working unchanged.
from storage import (  # noqa: F401
    _stable_data_dir,
    _STABLE_DIR,
    _WATCHLIST_PATH,
    _SERVER_LOG_PATH,
    _SERVER_LOG_LOCK,
    _SERVER_LOG_MAX,
    _request_log,
    StoreError,
    _file_lock,
    _IV_HISTORY_DIR,
    _IV_HISTORY_MAX,
    _iv_history_path,
    _iv_history_load,
    _iv_history_append,
    _iv_history_compute_rank,
    _DISMISSED_ALERTS_PATH,
    _safe_parse_date,
    _load_dismissed_alerts,
    _save_dismissed_alerts,
    _TRADE_JOURNAL_PATH,
    _load_trade_journal,
    _save_trade_journal,
    _same_closed_trade,
    _PICK_JOURNAL_PATH,
    _load_pick_journal,
    _save_pick_journal,
    _FADE_STAGES_PATH,
    _load_fade_stages,
    _save_fade_stages,
    _SENT_ALERTS_PATH,
    _PUSH_RESEND_HOURS,
    _load_sent_alerts,
    _save_sent_alerts,
    _load_watchlist,
    _save_watchlist,
    _validate_watchlist_payload,
    _watchlist_diag,
    _PREFS_PATH,
    _load_prefs,
    _save_prefs,
    _validate_prefs_payload,
)


# ── Reversal Radar / intraday module (v3.19) ───────────────────────────────
# All VWAP, day-level, and radar logic lives in intraday.py; it gets its
# dependencies injected here (lazily via lambdas, so definition order in
# this module doesn't matter).
import intraday as _intraday

def _radar_flow_fn(symbol, price):
    """Fresh UW flow score for the radar's flow-at-extreme bonus. The radar
    caches and budgets these calls itself (max 8/cycle, 5-min TTL)."""
    if _UW_AVAILABLE and _uw_client is not None:
        uw = _uw_client.get_client()
        if uw is not None:
            return _compute_flow_score(uw, symbol, float(price or 0.0))
    return None


if _MSTATE_AVAILABLE and _mstate is not None:
    # `with_strat=True` — this is the only consumer of the per-symbol candle
    # extremes, and the only reason they are excluded from the board by
    # default (see watchlist_table.get_board).
    _mstate.configure(
        schwab_getter=lambda: _schwab(),
        board_getter=lambda with_strat=True: (
            (_wltable.get_board(with_strat=with_strat)
             if (_WLTABLE_AVAILABLE and _wltable is not None) else {}) or {}),
        data_dir=_STABLE_DIR,
        cfg=_threshold_section("market_state"),
    )

if _SETUP_AVAILABLE and _setup is not None:
    # The chain getter is the SAME two-step bounded fetch the Gamma Exposure
    # tab uses, so the recommendation and that tab can never disagree about
    # what the chain is.
    _setup.configure(
        schwab_getter=lambda: _schwab(),
        chain_getter=lambda sym: _gex_chain(sym),
        # Wrapped in a lambda on purpose: this wiring runs at import
        # time, before _edge_next_earnings is defined further down the
        # file. A direct reference here is a NameError at startup.
        earnings_fn=lambda sym: _edge_next_earnings(sym),
    )

_intraday.configure(
    schwab_getter=lambda: _schwab(),
    board_getter=lambda: ((_wltable.get_board() if (_WLTABLE_AVAILABLE and _wltable is not None) else {}) or {}),
    data_dir=_STABLE_DIR,
    em_getter=lambda sym: _EM_LASTGOOD.get((sym, "")),
    flow_fn=_radar_flow_fn,
    chain_fn=lambda sym: (lambda c: c.get_option_chain(sym) if c is not None else None)(_schwab()),
    minute_day_fn=lambda sym, d: (lambda c: c.get_intraday_day(sym, d) if c is not None else None)(_schwab()),
    notify_fn=lambda title, msg: (_push_notify(title, msg, priority=0)
                                  if _push_configured() else None),
)

# ── Earnings Opportunities scanner ─────────────────────────────────────────
try:
    import earnings_scan as _earnscan
    _earnscan.configure(
        schwab_getter=lambda: _schwab(),
        wlboard_getter=lambda: ((_wltable.get_board() if (_WLTABLE_AVAILABLE and _wltable is not None) else {}) or {}),
        chain_loader=load_option_chain,
        data_dir=_STABLE_DIR,
    )
    _EARNSCAN_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[earnings_scan] module load failed: {_exc}", file=sys.stderr)
    _EARNSCAN_AVAILABLE = False
    _earnscan = None  # type: ignore

# ── Premium Juice scanner (v3.22) ───────────────────────────────────────────
import juice as _juice


def _juice_pivots(symbol, spot):
    c = _schwab()
    if c is None:
        return None
    return _em_pivot_levels(c.get_price_history(symbol, days=200) or [], spot)


_juice.configure(
    schwab_getter=lambda: _schwab(),
    board_getter=lambda: ((_wltable.get_board() if (_WLTABLE_AVAILABLE and _wltable is not None) else {}) or {}),
    iv_rank_fn=lambda sym, _iv: _iv30_rank(sym),
    pivots_fn=_juice_pivots,
)

# ── Sold into strength: today's runs, priced (SPIKE_FADE.md) ────────────────
# Rides the board and the bars the app already keeps; one bounded chain call
# per name that has actually run, and only while somebody is watching.
try:
    import spike_evidence as _spikeev
    import spike_scan as _spike
    _spike.configure(
        schwab_getter=lambda: _schwab(),
        board_getter=lambda: ((_wltable.get_board() if (_WLTABLE_AVAILABLE and _wltable is not None) else {}) or {}),
        bars_fn=lambda sym: (lambda c: c.get_price_history(sym, days=900) if c is not None else None)(_schwab()),
        market_open_fn=lambda: _intraday.market_open(),
        now_fn=(lambda: datetime.now(_ET)) if _ET is not None else None,
        # deferred by a lambda: the catalyst helper is defined further down
        # this module, and passing the bare name here would fail at import
        catalyst_fn=lambda sym: _gap_news_catalyst(sym),
        reports_fn=lambda sym: _report_times(sym),
        # where every name is right now; the board's own prices are rebuilt
        # only twice a day
        quotes_fn=lambda syms: (lambda c: c.get_quotes(syms) if c is not None else None)(_schwab()),
        data_dir=_STABLE_DIR,
    )
    _SPIKE_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[spike_scan] wiring failed: {_exc}", file=sys.stderr)
    _SPIKE_AVAILABLE = False
    _spike = None  # type: ignore
    _spikeev = None  # type: ignore

# ── Year to date: one anchor for the ticker card and the watchlist chips ───
# The live price against last year's final close. The bases are cached per
# symbol per day, so a sidebar full of chips costs nothing once warm.
try:
    import ytd as _ytd
    _ytd.configure(
        data_dir=_STABLE_DIR,
        bars_fn=lambda sym, days: load_daily(sym, days),
        now_fn=(lambda: datetime.now(_ET)) if _ET is not None else None,
    )
    _YTD_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[ytd] wiring failed: {_exc}", file=sys.stderr)
    _YTD_AVAILABLE = False
    _ytd = None  # type: ignore

# ── At the line: reached its usual high or low, priced (STRETCH.md) ─────────
# Same board, same bars, same broker as Sold into strength; both sides and
# two horizons; runs in the background while the market is open so an alert
# reaches the phone whether or not the tab is open.
try:
    import stretch_evidence as _stretchev
    import stretch_scan as _stretch
    _stretch.configure(
        schwab_getter=lambda: _schwab(),
        board_getter=lambda: ((_wltable.get_board() if (_WLTABLE_AVAILABLE and _wltable is not None) else {}) or {}),
        bars_fn=lambda sym: (lambda c: c.get_price_history(sym, days=900) if c is not None else None)(_schwab()),
        market_open_fn=lambda: _intraday.market_open(),
        now_fn=(lambda: datetime.now(_ET)) if _ET is not None else None,
        # the filing-aware tag: earnings, EDGAR events (a buyout among them),
        # offerings, analyst actions, then headlines — the headline-only
        # helper cannot see a merger
        catalyst_fn=lambda sym: _gap_catalyst(sym),
        # where every name is right now; the board's own prices are rebuilt
        # only twice a day
        quotes_fn=lambda syms: (lambda c: c.get_quotes(syms) if c is not None else None)(_schwab()),
        notify_fn=lambda title, msg, priority=0: _push_notify(title, msg, priority=priority),
        data_dir=_STABLE_DIR,
        base_url=os.environ.get("PUBLIC_BASE_URL") or "https://dashboard.jerrytrade.com",
    )
    _STRETCH_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[stretch_scan] wiring failed: {_exc}", file=sys.stderr)
    _STRETCH_AVAILABLE = False
    _stretch = None  # type: ignore
    _stretchev = None  # type: ignore

# ── Daily edge: next-day call/put signals on the six daily-expiry ETFs ──────
# SMH, QQQ, SPY, IWM, XLF, GLD. Rules measured on two years of hourly bars
# (DAILY_EDGE.md); a light quote pass every minute while the market is open,
# a chain call only when a signal is live, a push on each first signal.
try:
    import daily_edge as _dedge
    _dedge.configure(
        schwab_getter=lambda: _schwab(),
        quotes_fn=lambda syms: (lambda c: c.get_quotes(syms) if c is not None else None)(_schwab()),
        bars_fn=lambda sym: (lambda c: c.get_price_history(sym, days=90) if c is not None else None)(_schwab()),
        now_fn=(lambda: datetime.now(_ET)) if _ET is not None else None,
        notify_fn=lambda title, msg, priority=0: _push_notify(title, msg, priority=priority),
        data_dir=_STABLE_DIR,
        base_url=os.environ.get("PUBLIC_BASE_URL") or "https://dashboard.jerrytrade.com",
    )
    _DEDGE_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[daily_edge] wiring failed: {_exc}", file=sys.stderr)
    _DEDGE_AVAILABLE = False
    _dedge = None  # type: ignore

# ── Live Scanner: what is moving right now, and why (v5.29) ─────────────────
# One batch quote per ~300 names every 30 seconds while the market is open,
# over the watchlist board's universe. Alerts, rankings and each setup's own
# graded track record; runs whether or not the tab is open.
def _scanner_board_rows():
    """The watchlist rows the Live Scanner quotes and builds its Shorted
    high-debt list from: the board as of the last finished scan. Mid-scan
    the board holds only the chunks done so far, and a stock left out is not
    quoted; one that broke its 52-week low before its first quote would never
    alert (Codex, #428). The saved board stands in during the first scan
    after a restart."""
    return _wltable.settled_rows() if (_WLTABLE_AVAILABLE and _wltable is not None) else []


def _shorted_live_rows():
    """The Live Scanner's Shorted high-debt list, for its pushes."""
    if not (globals().get("_STREND_AVAILABLE") and _strend is not None):
        return []
    return (_strend.shorted_debt(_scanner_board_rows()) or {}).get("rows") or []


try:
    import live_scan as _live
    _live.configure(
        quotes_fn=lambda syms: (lambda c: c.get_quotes(syms) if c is not None else None)(_schwab()),
        universe_fn=lambda: _scanner_board_rows(),
        notify_fn=lambda title, msg, priority=0: _push_notify(title, msg, priority=priority),
        now_fn=(lambda: datetime.now(_ET)) if _ET is not None else None,
        data_dir=_STABLE_DIR,
        # v5.34: gamma flip and dark pool levels for the stocks in play.
        levels_fn=lambda sym: (lambda uw: (__import__("money_map").live_levels(uw, sym)
                                           if uw is not None else None))(
            _uw_client.get_client() if (_UW_AVAILABLE and _uw_client is not None) else None),
        # v5.38: When to sell. Each regime-table stock's trigger for the week,
        # from the same year of bars the ticker page's card reads.
        sell_fn=lambda sym, day: __import__("when_to_sell").weekly_trigger(
            sym, load_daily(sym, 260), day,
            earnings_dates=(load_earnings_history(sym, 60) or {}).get("past") or []),
        sell_symbols_fn=lambda: __import__("when_to_sell").table_symbols(),
        # v5.42: the Shorted high-debt list, for the "dropping" push.
        shorted_fn=lambda: _shorted_live_rows(),
    )
    _LIVE_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[live_scan] wiring failed: {_exc}", file=sys.stderr)
    _LIVE_AVAILABLE = False
    _live = None  # type: ignore

# ── Shares outstanding over time, from SEC filings (v5.45) ──────────────────
# Step 1 of market-cap charts: every count a company filed on a 10-Q/10-K
# cover page, on today's split basis, checked against Yahoo today. See
# share_history.py for what is and is not supported.
def _shist_facts(symbol: str):
    """Company Facts for share_history: None when SEC has none for the
    ticker, an error when SEC could not be reached or is switched off
    (tried again soon)."""
    import fundamentals as _fnd_sh
    facts = _fnd_sh.company_facts(symbol)
    could_not_ask = not _fnd_sh.available() or _fnd_sh.last_fetch_failed(symbol)
    if facts is None and could_not_ask:
        raise OSError("SEC Company Facts could not be fetched")
    if facts is not None and could_not_ask:
        # The last good facts after a failed refresh: used, and the history
        # built from them is retried soon rather than kept 12 hours.
        facts = dict(facts, _stale=True)
    return facts


def _shist_splits(symbol: str) -> list:
    """[(date, ratio)] for share_history. A lookup that failed raises: an
    empty answer from a throttled Yahoo is not "this stock never split"."""
    acts = _gap_actions(symbol)
    if not acts.get("ok"):
        raise OSError("split history unavailable")
    return sorted((acts.get("split_ratios") or {}).items())


def _shist_prices(symbol: str) -> list:
    """[(date, close)], one a month, for checking a market-cap chart's
    prices (v5.46): Yahoo's auto_adjust=False closes, split-adjusted and not
    dividend-adjusted. A lookup that failed raises."""
    acts = _gap_actions(symbol)
    if not acts.get("ok"):
        raise OSError("price history unavailable")
    return list(acts.get("ref_closes") or [])


def _shist_filings(symbol: str) -> list:
    """The company's own SEC filing list, for the 10-Qs and 10-Ks Company
    Facts missed (v5.46). Empty is SEC not answering (sec_filings swallows
    the error), never "no filings": every company with Company Facts has
    filed, so it raises."""
    rows = _sec_filings.filings(symbol) if (_SEC_AVAILABLE and _sec_filings is not None) else []
    if not rows:
        raise OSError("SEC filing list unavailable")
    return rows


def _shist_fetch(url: str, limit=None) -> bytes:
    if not (_SEC_AVAILABLE and _sec_filings is not None and _sec_filings.available()):
        raise OSError("SEC unavailable")
    return _sec_filings._fetch(url, limit=limit, timeout=30)


try:
    import share_history as _shist
    _shist.configure(
        data_dir=_STABLE_DIR,
        facts_fn=_shist_facts,
        fetch_fn=_shist_fetch,
        splits_fn=_shist_splits,
        prices_fn=_shist_prices,
        filings_fn=_shist_filings,
        quote_fn=lambda s: (lambda i: {"price": i.get("currentPrice") or i.get("regularMarketPrice"),
                                       "market_cap": i.get("marketCap")})(_ticker_info(s, max_wait=8.0) or {}),
    )
    _SHIST_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[share_history] wiring failed: {_exc}", file=sys.stderr)
    _SHIST_AVAILABLE = False
    _shist = None  # type: ignore

# ── Short-interest trend alerts for high-debt stocks (v5.40) ────────────────
_SHORT_DEBT_CACHE: dict = {}   # v5.41: the Live Scanner's shorted high-debt list, a minute at a time
# FINRA's twice-monthly short-interest report against the watchlist's Debt &
# rates ratings: an alert when shorts pile into a High or Elevated debt stock.
try:
    import short_trend as _strend
    import hf_sources as _strend_src
    _strend.configure(
        data_dir=_STABLE_DIR,
        # None for a report cut short by a failed page: not kept, tried again (Codex, #428)
        fetch_fn=lambda st: _strend_src.finra_short_interest(st, complete_only=True),
        settlements_fn=lambda d: _strend_src.finra_settlements(d, n=_strend.SETTLEMENTS_KEEP),
        public_on_fn=lambda st: _strend_src.finra_public_on(st),
        # the board's status, so a report waits for a finished scan, with the
        # last finished scan's rows: a scan that failed part way leaves half
        # a board behind (Codex, #428)
        board_fn=lambda: (dict(_wltable.get_board(), rows=_wltable.settled_rows())
                          if (_WLTABLE_AVAILABLE and _wltable is not None) else {}),
        # returns {"ok": ...}: a failed send is retried on the next check
        notify_fn=lambda title, msg: (_push_notify(title, msg, priority=0) if _push_configured() else None),
        today_fn=(lambda: datetime.now(_ET).date()) if _ET is not None else None,
    )
    _STREND_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[short_trend] wiring failed: {_exc}", file=sys.stderr)
    _STREND_AVAILABLE = False
    _strend = None  # type: ignore

# ── Hedge Fund Intelligence: Named Fund Watch (HEDGE_FUND_INTEL.md) ─────────
# EDGAR is the source of record; Unusual Whales is a cross-check. The sector
# of a held name comes from the app's own board first (the user's sector map)
# and from nothing else — an unmapped position is reported as unmapped.
try:
    # Nine engine modules used to be imported here only so the request
    # handler could reach them. They now belong to hf_routes, which is the
    # single place that answers a hedge request; this file keeps the three it
    # actually wires and nothing else.
    import hf_routes as _hfroutes
    import hf_scan as _hfscan
    import hf_sources as _hfsrc
    import hf_watch as _hfwatch
    _hfsrc.configure(data_dir=_STABLE_DIR,
                     now_fn=(lambda: datetime.now(_ET)) if _ET is not None else None)
    _hfscan.configure(
        data_dir=_STABLE_DIR,
        uw_getter=lambda: (_uw_client.get_client() if _UW_AVAILABLE else None),
        sector_fn=lambda sym: _sell_sector_for(sym),
        sector_norm=lambda name: ((_mstate.SECTOR_BY_ETF.get(_mstate.sector_etf(name)) or {}).get("name")
                                  if "_mstate" in globals() and _mstate is not None else str(name)),
        now_fn=(lambda: datetime.now(_ET)) if _ET is not None else None,
        # The weekly report needs both layers. hf_scan does not import
        # hf_watch either — the payload is handed over the same way the
        # aggregate sentence is handed back, so the dependency stays
        # one-way in both directions.
        funds_fn=lambda: _hfwatch.snapshot(),
        positions_fn=lambda: _hfwatch.positions(),
        # The board decides what deserves a push; this app already
        # knows how to deliver one.
        alert_fn=lambda title, msg, priority=0: _push_notify(title, msg, priority=priority),
        # A lambda, not the function itself: this block runs at import
        # and _push_configured is defined much further down the file.
        # Naming it directly raised at import time, and the whole
        # hedge feature fell back to 503 unavailable.
        push_ready_fn=lambda: _push_configured(),
    )
    _hfwatch.configure(
        data_dir=_STABLE_DIR,
        uw_getter=lambda: (_uw_client.get_client() if _UW_AVAILABLE else None),
        sector_fn=lambda sym: _sell_sector_for(sym),
        # Fold any source's sector label onto the app's eleven SPDR sector
        # names, so a 13F roll-up and the Sectors tab speak the same words.
        sector_norm=lambda name: ((_mstate.SECTOR_BY_ETF.get(_mstate.sector_etf(name)) or {}).get("name")
                                  if "_mstate" in globals() and _mstate is not None else str(name)),
        # The aggregate layer's sentence, handed over finished. hf_watch does
        # not import hf_scan: the two layers meet here and nowhere else.
        trend_fn=lambda: _hfscan.headline(),
        # And the other direction, also injected: the EDGAR sweep runs every
        # six hours and the pulse worker every twelve, so an activist filing
        # used to wait on a clock it has nothing to do with. Now the sweep
        # tells the alert layer as soon as the filings are in hand.
        after_sweep_fn=lambda: _hfscan.alerts_check(),
        now_fn=(lambda: datetime.now(_ET)) if _ET is not None else None,
    )
    # Whether a notification provider is configured is the app's business,
    # not the hedge layer's — and it is ASKED rather than inferred, because
    # inferring it from a sender that exists either way is what made the
    # panel claim push was set up when it was not.
    _hfroutes.configure(push_configured_fn=lambda: _push_configured())
    _HF_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[hf_watch] wiring failed: {_exc}", file=sys.stderr)
    _HF_AVAILABLE = False
    _hfwatch = None  # type: ignore
    _hfsrc = None  # type: ignore
    _hfscan = None  # type: ignore
    _hfroutes = None  # type: ignore

# ── Natural-language backtesting lab (v3.43) ────────────────────────────────
import backtest as _backtest


def _backtest_universe() -> dict:
    """Starred watchlist symbols first (the user's active names); the full
    list as fallback. The engine caps counts itself and warns when it clips."""
    try:
        wl = _load_watchlist()
        syms = wl.get("symbols") or []
        starred = [s["symbol"] for s in syms if s.get("starred")]
        return {"starred": starred, "all": [s["symbol"] for s in syms]}
    except Exception:
        return {"starred": [], "all": []}


def _backtest_earnings_dates(symbol: str) -> list:
    """Past + known-future earnings dates (ISO) for the backtest earnings
    filter (v2). Best-effort: an empty list makes the engine warn loudly
    instead of silently pretending the filter applied."""
    try:
        h = load_earnings_history(symbol, weeks=110)
        out = list(h.get("past") or [])
        if h.get("next"):
            out.append(h["next"])
        return out
    except Exception:
        return []


_VIX_CACHE: dict = {"t": 0.0, "data": {}}


def _backtest_vix_closes() -> dict:
    """{date: ^VIX close} for the IV model's regime scaler. Cached 6h;
    empty dict (labeled 'unavailable' downstream) when Yahoo is out."""
    now = time.time()
    if _VIX_CACHE["data"] and now - _VIX_CACHE["t"] < 21600:
        return _VIX_CACHE["data"]
    try:
        h = yf.Ticker("^VIX").history(period="2y", auto_adjust=False)
        if h is not None and not h.empty:
            data = {str(d.date()): float(v) for d, v in h["Close"].dropna().items()}
            _VIX_CACHE.update({"t": now, "data": data})
            return data
    except Exception as exc:  # noqa: BLE001
        print(f"[backtest] VIX fetch failed: {exc}", file=sys.stderr)
    return _VIX_CACHE["data"]


_backtest.configure(
    schwab_getter=lambda: _schwab(),
    minute_day_fn=lambda sym, d: (lambda c: c.get_intraday_day(sym, d) if c is not None else None)(_schwab()),
    universe_fn=_backtest_universe,
    data_dir=_STABLE_DIR,
    earnings_fn=_backtest_earnings_dates,
    iv_history_fn=lambda sym: _iv_history_load(sym),
    vix_fn=_backtest_vix_closes,
)

# Trading plans (Backtest v2, B5) — research → checklist, never automation.
import bt_plans as _bt_plans
_bt_plans.configure(_STABLE_DIR)

# Chain snapshot store (Backtest v2, B2): every chain the app fetches is
# snapshotted once per symbol per day, so backtests increasingly price
# entry fills from REAL bid/ask instead of the model.
try:
    import chain_store as _chain_store
    _chain_store.configure(_STABLE_DIR)
    # Filing-table readings live beside the rest of the Investment cache.
    # A filing is immutable, so a reading of one is written once and kept.
    try:
        import filing_tables as _filing_tables
        _filing_tables.configure(_STABLE_DIR)
    except Exception:                                # pragma: no cover
        pass

    def _market_day():
        """Today on the EXCHANGE's clock, or None when it cannot be read.

        `date.today()` is the container's, and this app runs on a UTC
        container: at nine in the evening in New York it is already tomorrow.
        A chain dated that way is filed under a day that has not happened,
        and the next day's real capture is then refused as a duplicate.

        There is deliberately no fallback. A snapshot nobody can date is not
        stored, because a wrongly dated one cannot be told from a right one
        afterwards and there is no source to repair it from.
        """
        try:
            return _invest.market_now().date()
        except Exception:  # noqa: BLE001
            return None

    def _record_chain(sym: str, payload: dict) -> bool:
        """Snapshot a fetched chain, with the provider and the state of the
        world that day recorded alongside it.

        An option price a week before earnings is a different observation
        from one a week after, and a snapshot that does not say which is a
        number without a context. Best-effort: a failure here must never
        break the live request that produced the chain.

        The trading day is stated explicitly. This is the passive path —
        every chain any tab fetches arrives here — so an evening browse used
        to write tomorrow's date and cost the store the following day's real
        capture. The store refuses a non-trading day of its own accord.
        """
        today = _market_day()
        if today is None:
            return False
        event = None
        try:
            nxt = str((_invest_earnings(sym) or {}).get("next") or "")[:10]
            if nxt:
                event = {"next_earnings": nxt,
                         "days_to_earnings":
                             (date.fromisoformat(nxt) - today).days}
        except Exception:  # noqa: BLE001
            event = None
        return _chain_store.record(sym, payload, today=today.isoformat(),
                                   source="schwab", event=event)

    if _SCHWAB_AVAILABLE:
        import schwab_client as _schwab_client_mod
        _schwab_client_mod.set_chain_recorder(_record_chain)
except Exception as _exc:  # noqa: BLE001
    print(f"[chain_store] wiring failed: {_exc}", file=sys.stderr)

# ── Priced-for-Perfection pre-earnings model (v3.67) + whisper sources (v3.68)
try:
    import whisper_sources as _whisper_sources
    _whisper_sources.configure(data_dir=_STABLE_DIR)
    _WHISPER_SOURCES_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[whisper_sources] wiring failed: {_exc}", file=sys.stderr)
    _WHISPER_SOURCES_AVAILABLE = False
    _whisper_sources = None  # type: ignore
# ── Earnings Whispers weekly X calendar (v3.87) ────────────────────────────
try:
    import front_door as _front_door
except Exception as _exc:  # noqa: BLE001
    print(f"[front_door] unavailable: {_exc}", file=sys.stderr)
    _front_door = None  # type: ignore

try:
    import ewhispers as _ewhispers
    _ewhispers.configure(data_dir=_STABLE_DIR)
    _EWHISPERS_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[ewhispers] wiring failed: {_exc}", file=sys.stderr)
    _EWHISPERS_AVAILABLE = False
    _ewhispers = None  # type: ignore
try:
    import perfection_data as _perfection_data
    _perfection_data.configure(
        schwab_getter=lambda: _schwab(),
        data_dir=_STABLE_DIR,
        peers_getter=lambda: (_wltable.get_board() if (_WLTABLE_AVAILABLE and _wltable is not None) else None),
        iv_history_load=_iv_history_load,
    )
    _PERFECTION_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[perfection] wiring failed: {_exc}", file=sys.stderr)
    _PERFECTION_AVAILABLE = False
    _perfection_data = None  # type: ignore

# ── Prior High Recovery scanner (v3.91) ─────────────────────────────────────
try:
    import recovery as _recovery
    _recovery.configure(
        schwab_getter=lambda: _schwab(),
        board_getter=lambda: ((_wltable.get_board() if (_WLTABLE_AVAILABLE and _wltable is not None) else {}) or {}),
        data_dir=_STABLE_DIR,
    )
    _RECOVERY_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[recovery] wiring failed: {_exc}", file=sys.stderr)
    _RECOVERY_AVAILABLE = False
    _recovery = None  # type: ignore


# ── "Ask AI" natural-language layer (v4.00) ─────────────────────────────────
# Plain English → the Backtest Lab's rule JSON (OpenAI key optional; strict
# grammar fallback) + a universal latest-bar scanner over the same rules.
def _nl_tags() -> dict:
    """{tag: [SYMBOLS]} from the user's imported CSV tags (watchlist table
    board rows — the same source the Recovery tab's TAG column uses), merged
    with any per-symbol tag lists on the watchlist itself."""
    out: dict[str, list] = {}

    def add(tag, sym):
        tag = str(tag).strip()
        sym = str(sym).upper().strip()
        if not tag or not sym:
            return
        out.setdefault(tag, [])
        if sym not in out[tag]:
            out[tag].append(sym)

    try:
        board = (_wltable.get_board() if (_WLTABLE_AVAILABLE and _wltable is not None) else {}) or {}
        for r in board.get("rows") or []:
            if r.get("tag"):
                add(r["tag"], r.get("symbol"))
    except Exception:
        pass
    try:
        for s in (_load_watchlist().get("symbols") or []):
            for t in (s.get("tags") or []):
                add(t, s.get("symbol"))
    except Exception:
        pass
    return out


try:
    import nl_engine as _nl
    _nl.configure(
        data_dir=_STABLE_DIR,
        universe_fn=_backtest_universe,
        tags_fn=_nl_tags,
        bars_fn=lambda sym, days: load_daily(sym, days),
        push_fn=lambda title, msg: (_push_notify(title, msg, priority=0)
                                    if _push_configured() else None),
        et_tz=_ET,
    )
    _NL_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[nl_engine] wiring failed: {_exc}", file=sys.stderr)
    _NL_AVAILABLE = False
    _nl = None  # type: ignore

# ── Friday 0DTE timing engine (v4.10, spec v3.0+v3.1) ───────────────────────
# Optimal-stopping premium timing: intraday option tape + Monte Carlo
# simulation core + intent-aware risk + portfolio rollup. All dependencies
# injected lazily so definition order in this module doesn't matter.
try:
    import intraday_option_store as _otape
    import timing_engine as _timing
    _otape.configure(
        data_dir=_STABLE_DIR,
        chain_fn=lambda sym, exp: (lambda c: c.get_option_chain(sym, expiration=exp)
                                   if c is not None else None)(_schwab()),
        schwab_getter=lambda: _schwab(),
        candidates_fn=lambda: _timing.list_candidates(),
        juice_fn=lambda: list((_juice_rows_passive() or [])),
        cfg_fn=lambda: _timing.config(),
        et_tz=_ET,
    )
    _timing.configure(
        data_dir=_STABLE_DIR,
        schwab_getter=lambda: _schwab(),
        chain_fn=lambda sym, exp: (lambda c: c.get_option_chain(sym, expiration=exp)
                                   if c is not None else None)(_schwab()),
        quote_fn=lambda sym: (lambda c: c.get_quote(sym) if c is not None else None)(_schwab()),
        intraday_fn=lambda sym: (lambda c: c.get_intraday(sym) if c is not None else None)(_schwab()),
        minute_day_fn=lambda sym, d: (lambda c: c.get_intraday_day(sym, d) if c is not None else None)(_schwab()),
        juice_fn=lambda: list((_juice_rows_passive() or [])),
        push_fn=lambda title, msg: (_push_notify(title, msg, priority=1)
                                    if _push_configured() else None),
        tape=_otape,
        et_tz=_ET,
    )
    _TIMING_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[timing_engine] wiring failed: {_exc}", file=sys.stderr)
    _TIMING_AVAILABLE = False
    _timing = None  # type: ignore
    _otape = None  # type: ignore


# ── Premium Edge engine (v4.20) ─────────────────────────────────────────────
# IV30 (variance-interpolated) vs walk-forward ExpectedRV30 → VRP scanner +
# intent-aware contract selection. Pure math in premium_edge.py /
# vol_forecast.py; the funnel/scheduler in edge_scan.py. Docs: PREMIUM_EDGE.md.

_EDGE_EARN_CACHE: dict = {}


def _edge_earn_moves(symbol: str):
    """Average earnings-day reaction over the last 8 reports (MEASURED close
    to close, earnings_scan.earnings_reactions: the ladder's average) for
    the edge engine's event-variance adjustment. Cached 6h; None (never a guess) when history is thin. A
    lookup that failed is asked again after 5 minutes (v5.51)."""
    key = symbol.upper()
    hit = _EDGE_EARN_CACHE.get(key)
    if hit and time.time() - hit[0] < hit[2]:
        return hit[1]
    out, ttl = None, 300
    try:
        import earnings_scan as _es
        ed = _earnings_dates(symbol)
        bars = load_daily(symbol, 780) if ed is not None and not ed.empty else None
        if bars:
            ttl = 6 * 3600
            closes = _finished_closes((str(b.get("date"))[:10], b["close"]) for b in bars if b.get("close"))
            stats = _es.hist_earnings_stats(
                [r["move_pct"] for r in _es.earnings_reactions(ed.index, closes)[-8:]])
            if stats:
                out = {"avg_abs": stats["avg_abs"], "n": stats["n"]}
    except Exception as exc:  # noqa: BLE001
        print(f"[edge] earnings moves {symbol}: {exc}", file=sys.stderr)
    _EDGE_EARN_CACHE[key] = (time.time(), out, ttl)
    return out


def _edge_next_earnings(symbol: str) -> dict:
    """Next earnings date — from the watchlist board (free) first, then the
    yfinance-backed history loader."""
    try:
        if _WLTABLE_AVAILABLE and _wltable is not None:
            for r in ((_wltable.get_board() or {}).get("rows") or []):
                if (r.get("symbol") or "").upper() == symbol.upper():
                    if r.get("next_earnings"):
                        return {"next": r["next_earnings"]}
                    break
    except Exception:
        pass
    try:
        eh = load_earnings_history(symbol, weeks=8) or {}
        return {"next": eh.get("next") or None}
    except Exception:
        return {"next": None}


def _edge_macro_events() -> list:
    """Upcoming macro events: CPI + FOMC from treasury's hand-maintained
    schedule, jobs report from the BLS schedule (v5.51)."""
    from datetime import date as _d, timedelta as _td
    out = []
    try:
        import treasury as _tsy
        today = _d.today().isoformat()
        for _yr, dates in (_tsy.MACRO_SCHEDULE.get("cpi") or {}).items():
            out.extend({"kind": "CPI", "date": dd} for dd in dates if dd >= today)
        out.extend({"kind": "FOMC", "date": dd}
                   for dd in (_tsy.MACRO_SCHEDULE.get("fomc") or []) if dd >= today)
        dd = _d.today()
        for _ in range(3):
            dd, _src = _tsy.next_jobs_report(dd)
            out.append({"kind": "JOBS", "date": dd.isoformat()})
            dd += _td(days=1)
    except Exception:
        pass
    out.sort(key=lambda e: e["date"])
    return out[:12]


try:
    import edge_scan as _edge
    import premium_edge as _pedge
    _edge.configure(
        schwab_getter=lambda: _schwab(),
        board_getter=lambda: ((_wltable.get_board() if (_WLTABLE_AVAILABLE and _wltable is not None) else {}) or {}),
        earnings_fn=_edge_next_earnings,
        earn_moves_fn=_edge_earn_moves,
        macro_fn=_edge_macro_events,
        vix_fn=_backtest_vix_closes,
        iv_append_fn=_iv_history_append,
        market_open_fn=lambda now=None: _intraday.market_open(),
        data_dir=_STABLE_DIR,
        et_tz=_ET,
        watchlist_fn=_backtest_universe,
        reports_fn=_report_times,
    )
    _EDGE_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[premium_edge] wiring failed: {_exc}", file=sys.stderr)
    _EDGE_AVAILABLE = False
    _edge = None  # type: ignore
    _pedge = None  # type: ignore


# ── Best Sales Today wiring (SHORT_PREMIUM.md) ───────────────────────────────
# Rides the Premium Edge chain fetch: sell_scan registers as a chain consumer
# so one bounded chain per name feeds both engines inside the same budget.
def _sell_sector_for(sym: str):
    try:
        board = (_wltable.get_board() if (_WLTABLE_AVAILABLE and _wltable is not None) else {}) or {}
        for r in board.get("rows") or []:
            if r.get("symbol") == sym:
                return r.get("sector") or None
    except Exception:  # noqa: BLE001
        pass
    return None


def _sell_provider_status() -> dict:
    try:
        sc = _schwab()
        return sc.status() if sc is not None else {}
    except Exception:  # noqa: BLE001
        return {}


try:
    import sell_scan as _sell
    import sp_forward as _spfwd
    _sell.configure(
        data_dir=_STABLE_DIR,
        board_getter=lambda: ((_wltable.get_board() if (_WLTABLE_AVAILABLE and _wltable is not None) else {}) or {}),
        market_open_fn=lambda: _intraday.market_open(),
        status_fn=_sell_provider_status,
        sector_fn=_sell_sector_for,
        spy_regime_fn=_spy_gamma_regime,
        # Exchange time, not the container's. The server runs in UTC, so a
        # naive stamp reads as the viewer's own clock (10:39 AM on a screen
        # whose clock says 6:39), and "evaluated today" would flip a day at
        # 8 PM Eastern while the session is still the same one.
        now_fn=(lambda: datetime.now(_ET)) if _ET is not None else None,
    )
    _spfwd.configure(
        data_dir=_STABLE_DIR,
        bars_fn=lambda sym: (_schwab().get_price_history(sym, days=400) if _schwab() is not None else None),
        market_open_fn=lambda: _intraday.market_open(),
    )
    _SELL_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[sell_scan] wiring failed: {_exc}", file=sys.stderr)
    _SELL_AVAILABLE = False
    _sell = None  # type: ignore
    _spfwd = None  # type: ignore


# ── Premarket Gap Fade & Rebound scanner wiring (GAP_SCANNER.md) ─────────────

_GAP_ACT_CACHE: dict = {}      # symbol -> (ts, {"splits", "dividends"})
_GAP_EARN_CACHE: dict = {}     # symbol -> (good until, past report dates or None)


def _gap_daily(symbol: str, days: int) -> dict:
    """Daily bars + which source produced them, so the event store can label
    adjusted (schwab) vs raw (yfinance fallback) history."""
    bars = load_daily(symbol, days=days) or []
    return {"bars": bars, "source": _LAST_SOURCE.get("source")}


def _gap_actions(symbol: str) -> dict:
    """Declared corporate actions (split dates + dividend amounts by date)
    via yfinance, cached 24h. Empty offline — the engine's heuristic
    detector still guards the store."""
    hit = _GAP_ACT_CACHE.get(symbol)
    # A failed lookup is kept ten minutes, not a day: "ok" says whether the
    # answer is one (v5.45; an empty answer from a throttled Yahoo is not
    # "this stock never split").
    if hit and time.time() - hit[0] < (24 * 3600 if hit[1].get("ok") else 600):
        return hit[1]
    out = {"splits": set(), "dividends": {}, "ok": False}
    if not os.environ.get("JERRY_NO_NET") and yf is not None:
        try:
            t = yf.Ticker(symbol)
            # The full daily history carries both columns. It is read with
            # raise_errors because yfinance otherwise answers a failed
            # download with an empty frame, and an empty answer is not
            # "this stock never split" (Codex, #430). A real ticker always
            # has prices, so an empty frame is a failure too.
            try:
                h = t.history(period="max", auto_adjust=False, actions=True, raise_errors=True)
            except TypeError:                    # a yfinance without raise_errors
                h = t.history(period="max", auto_adjust=False, actions=True)
            if h is not None and len(h):
                cols = getattr(h, "columns", [])
                if "Stock Splits" in cols:
                    sp = h["Stock Splits"]
                    sp = sp[sp.fillna(0) != 0]
                    out["splits"] = {str(ix)[:10] for ix in sp.index}
                    # v5.45: the ratios too, for putting filed share counts
                    # on today's split basis (share_history.py).
                    out["split_ratios"] = {str(ix)[:10]: float(v) for ix, v in sp.items()
                                           if v and float(v) > 0}
                if "Dividends" in cols:
                    dv = h["Dividends"]
                    dv = dv[dv.fillna(0) != 0]
                    out["dividends"] = {str(ix)[:10]: float(v) for ix, v in dv.items()}
                if "Close" in cols:
                    # v5.46: the first close of each month, which a
                    # market-cap chart checks its own prices against. These
                    # are split-adjusted and not dividend-adjusted
                    # (auto_adjust=False), the basis share counts need.
                    cl = h["Close"].dropna()
                    months: dict = {}
                    for ix, v in cl.items():
                        months.setdefault(str(ix)[:7], (str(ix)[:10], round(float(v), 6)))
                    out["ref_closes"] = [months[k] for k in sorted(months) if months[k][1] > 0]
                out["ok"] = True
        except Exception:
            pass
    _GAP_ACT_CACHE[symbol] = (time.time(), out)
    return out


def _gap_earn_hist(symbol: str) -> set | None:
    """Past earnings report dates (~3y), cached 12h. Powers the hard rule
    that earnings gaps never contaminate non-earnings statistics.

    None when Yahoo did not answer and never has: not known, which is not
    "never reported" (v5.51: one refusal was kept as that for 12 hours).
    A refusal is asked again after 5 minutes, on the last good answer."""
    hit = _GAP_EARN_CACHE.get(symbol)
    if hit and time.time() < hit[0]:
        return hit[1]
    dates, ttl = (hit[1] if hit else None), 300
    try:
        ed = _earnings_dates(symbol)
        if ed is not None and not ed.empty:      # a throttle answers with an empty table
            dates = {str(d)[:10] for d in load_earnings_history(symbol, weeks=160)["past"]}
            ttl = 12 * 3600
    except Exception:  # noqa: BLE001
        pass
    _GAP_EARN_CACHE[symbol] = (time.time() + ttl, dates)
    return dates


def _gap_earn_tags(symbol: str) -> set:
    """The report dates the gap store tags its events by. With none known,
    the days it already has as EARNINGS: a refused call must not turn them
    into ordinary gaps (v5.51)."""
    dates = _gap_earn_hist(symbol)
    if dates is None:
        dates = {e["date"] for e in _gap.load_store(symbol)["events"] if e.get("catalyst_kind") == "EARNINGS"}
    return dates


_DEEP_EARN_CACHE: dict = {}    # symbol -> (good until, payload)


def _sec_filing_dates(symbol: str) -> list:
    """Every 10-Q / 10-K filing date on record for `symbol`, oldest first.

    The SEC Company Facts already cached for the Investment tab carry the
    `filed` date of each periodic report, which reaches back to the start of
    XBRL (2009-2010) — roughly four times deeper than the earnings calendar
    yfinance exposes. `Assets` appears in every balance sheet, so one concept
    enumerates every filing without walking the whole document.

    A filing date is NOT a report date: the press release lands on or a few
    days before the filing. It is used here only as an approximate window,
    and every caller is told which dates are exact and which are proxies.
    """
    try:
        import fundamentals as _fnd
    except Exception:
        return []
    try:
        facts = _fnd.company_facts(symbol) or {}
    except Exception:
        return []
    gaap = (facts.get("facts") or {}).get("us-gaap") or {}
    out: set = set()
    for name in ("Assets", "Liabilities", "StockholdersEquity",
                 "NetIncomeLoss", "Revenues"):
        entry = gaap.get(name)
        if not entry:
            continue
        for rows in (entry.get("units") or {}).values():
            for r in rows or ():
                if r.get("form") in ("10-Q", "10-K") and r.get("filed"):
                    out.add(str(r["filed"])[:10])
        if out:
            break
    return sorted(out)


# ── Debt & rates (v5.39): one stock's debt, schedule, interest and rate move ──
_DEBT_CARD_CACHE: dict = {}
_DEBT_CARD_TTL = 1800.0


def _ten_year_series() -> list:
    """The 10-year Treasury yield, daily, about 13 months back (FRED DGS10)."""
    import debt_risk as _dr
    return _dr.ten_year_series(_treasury._fred_series if _treasury is not None else None)


# v5.44: 2Y/5Y/10Y on the Trade chart. The dashboard payload carries a year
# of daily bars; a long range is asked for once and kept ten minutes.
_DAILY_HIST_CACHE: dict = {}
_DAILY_HIST_TTL = 600.0
_DAILY_HIST_YEARS = (2, 5, 10)
_DAILY_HIST_KEYS = ("open", "high", "low", "close", "volume", "ma50", "ma200", "ema21",
                    "macd", "signal", "hist")


def build_daily_history(symbol: str, years: int) -> dict:
    """Daily bars for the last `years` years, the same rows /api/ticker
    carries (split-adjusted, with the warmed-up moving averages and MACD).
    Asked for in calendar days so the Yahoo fallback, which counts calendar
    days, covers the whole span too, then trimmed to exactly `years`."""
    sym = (symbol or "").upper().strip()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.\-^=]{0,11}", sym):
        return {"ok": False, "error": "Not a symbol."}
    if years not in _DAILY_HIST_YEARS:
        return {"ok": False, "error": f"years must be one of {', '.join(map(str, _DAILY_HIST_YEARS))}"}
    key = (sym, years)
    hit = _DAILY_HIST_CACHE.get(key)
    if hit and time.time() - hit[0] < _DAILY_HIST_TTL:
        return hit[1]
    rows = load_daily(sym, int(years * 365.25)) or []
    cutoff = (datetime.today() - timedelta(days=int(years * 365.25))).strftime("%Y-%m-%d")
    out_rows = []
    for r in rows:
        d = str(r.get("date") or "")
        if d[:10] < cutoff:
            continue
        row = {"date": d}
        for k in _DAILY_HIST_KEYS:
            v = r.get(k)
            if v is not None:
                row[k] = round(float(v), 4) if k != "volume" else int(v)
        out_rows.append(row)
    out = {"ok": bool(out_rows), "symbol": sym, "years": years, "daily": out_rows,
           "first": out_rows[0]["date"][:10] if out_rows else None,
           "source": _LAST_SOURCE.get("source")}
    if not out_rows:
        out["error"] = f"No daily history for {sym}."
    else:
        _DAILY_HIST_CACHE[key] = (time.time(), out)
        if len(_DAILY_HIST_CACHE) > 60:
            _DAILY_HIST_CACHE.pop(next(iter(_DAILY_HIST_CACHE)))
    return out


def build_debt_card(symbol: str) -> dict:
    """The Debt & rates card. The watchlist row when the stock is on the
    board (the same numbers the table shows); otherwise the same fields
    worked out now from its Yahoo profile and a year of daily bars. The
    debt schedule and interest come from its SEC filings."""
    import debt_risk as _dr
    sym = (symbol or "").upper().strip()
    if not sym:
        return {"ok": False, "error": "no symbol"}
    hit = _DEBT_CARD_CACHE.get(sym)
    if hit and time.time() - hit[0] < _DEBT_CARD_TTL:
        return hit[1]
    yields = {str(d)[:10]: float(v) for d, v in _ten_year_series()}
    row = None
    try:
        board = (_wltable.get_board() if (_WLTABLE_AVAILABLE and _wltable is not None) else {}) or {}
        row = next((r for r in (board.get("rows") or []) if str(r.get("symbol") or "").upper() == sym), None)
    except Exception:  # noqa: BLE001
        row = None
    if row is None or (row.get("debt_risk") is None and row.get("debt_total") is None):
        try:
            closes = {str(b["date"])[:10]: float(b["close"]) for b in (load_daily(sym, 200) or [])
                      if b.get("close") is not None}
            # a thin profile gets fast_info's market value first (Codex, #428)
            fresh = _dr.ticker_fields(yf.Ticker(sym), closes, yields)
            row = dict(row or {}, **fresh)
        except Exception as exc:  # noqa: BLE001
            print(f"[debt] {sym}: {exc}", file=sys.stderr)
    facts = None
    try:
        import fundamentals as _fnd
        facts = _fnd.company_facts(sym)
    except Exception:  # noqa: BLE001
        facts = None
    on_board = row is not None and bool(row.get("last") is not None or row.get("company"))
    out = _dr.card(sym, row, facts, yields)
    out["on_watchlist"] = on_board
    _DEBT_CARD_CACHE[sym] = (time.time(), out)
    if len(_DEBT_CARD_CACHE) > 200:
        _DEBT_CARD_CACHE.pop(next(iter(_DEBT_CARD_CACHE)))
    return out


def _deep_earn_hist(symbol: str) -> dict:
    """The deepest point-in-time earnings history the app has, as ISO dates.

    Two sources, never silently mixed:

      REPORTED  yfinance's earnings calendar — the actual report dates, but
                only about four years deep.
      FILED     SEC 10-Q/10-K filing dates for everything OLDER than that,
                expanded into a small window ending on the filing day,
                because the release precedes the filing by up to a week.

    Ten years of price history with four years of earnings dates would let
    the projection call every pre-2022 episode "clean" — an absence of data
    reading as an absence of events. The window is deliberately generous:
    over-tagging costs sample size and says so on screen, while under-tagging
    silently teaches the zone that an earnings gap was ordinary.
    """
    hit = _DEEP_EARN_CACHE.get(symbol)
    if hit and time.time() < hit[0]:
        return hit[1]
    known, filings = _gap_earn_hist(symbol), _sec_filing_dates(symbol)
    reported = sorted(known or ())
    dates = set(reported)
    earliest_reported = reported[0] if reported else None
    proxy = 0
    for f in filings:
        if earliest_reported and f >= earliest_reported:
            continue                      # the exact date is already known
        try:
            d0 = datetime.strptime(f, "%Y-%m-%d").date()
        except Exception:
            continue
        proxy += 1
        for back in range(0, 8):          # release ≤ 7 calendar days before
            dates.add((d0 - timedelta(days=back)).strftime("%Y-%m-%d"))
    src = ("reported dates from the earnings calendar"
           if not proxy else
           (f"{len(reported)} exact report dates plus {proxy} older SEC "
            f"filing windows"))
    payload = {
        "dates": dates,
        "meta": {
            "source": "yfinance earnings calendar + SEC 10-Q/10-K filings",
            "label": src,
            "n_reported": len(reported),
            "n_proxy_filings": proxy,
            "earliest_exact": earliest_reported,
            "proxy_window_days": 7,
        },
    }
    # Either source missing may be a refusal: asked again soon (v5.51).
    _DEEP_EARN_CACHE[symbol] = (time.time() + (12 * 3600 if known and filings else 300), payload)
    return payload


def _gap_analyst_action(symbol: str, days: tuple) -> dict | None:
    """The freshest rating change for `symbol` dated within `days`, as a gap
    catalyst. Upgrades and downgrades get their own kinds — a downgrade
    behind a gap UP is a very different setup from an upgrade behind one.

    Board first (already scanned, free), then a per-symbol lookup so a
    gapper outside the 8am board universe still gets tagged. Both sources
    carry action_class/firm/grades, so the label is quoted from the data,
    never inferred."""
    def _from_row(a: dict) -> dict | None:
        cls = (a.get("action_class") or "").lower()
        firm = a.get("firm") or "analyst"
        prior, new = a.get("prior_grade"), a.get("new_grade")
        grades = f"{prior} → {new}" if prior and new else (new or "")
        if cls == "upgrade":
            return {"kind": "UPGRADE",
                    "label": f"{firm}{': ' + grades if grades else ''}"}
        if cls == "downgrade":
            return {"kind": "DOWNGRADE",
                    "label": f"{firm}{': ' + grades if grades else ''}"}
        if cls == "initiate":
            return {"kind": "ANALYST ACTION",
                    "label": f"{firm} initiated{' at ' + new if new else ''}"}
        if cls == "target_change":
            pct = a.get("target_change_pct")
            way = "raised" if (pct or 0) > 0 else "cut"
            return {"kind": "ANALYST ACTION",
                    "label": f"{firm} {way} target"
                             + (f" {abs(pct):.0f}%" if pct is not None else "")}
        if cls in ("reiterate", "unknown", ""):
            return None
        return {"kind": "ANALYST ACTION", "label": f"{firm} {cls}"}

    try:
        if _ANALYST_BOARD_AVAILABLE and _analyst_board is not None:
            for a in (_analyst_board.get_board() or {}).get("actions", [])[:200]:
                if (a.get("ticker") or "").upper() == symbol.upper() \
                        and str(a.get("date", ""))[:10] in days:
                    hit = _from_row(a)
                    if hit:
                        return hit
    except Exception:
        pass
    try:
        if _ANALYST_AVAILABLE and _analyst_client is not None:
            hist = (_analyst_client.get_client()
                    .get_analyst_data(symbol) or {}).get("history") or []
            for a in hist[:12]:                     # newest first
                if str(a.get("date", ""))[:10] in days:
                    hit = _from_row(a)
                    if hit:
                        return hit
    except Exception:
        pass
    return None


def _gap_offering(symbol: str, days: tuple) -> dict | None:
    """An offering or dilution filing inside `days`, from SEC EDGAR.

    This is the single most common reason a small cap gaps down hard
    premarket, and until now it landed in the app as UNTAGGED. The label is
    read out of the filing itself — what was sold and how much — so a
    utility pricing bonds is dropped rather than called dilution."""
    if not (_SEC_AVAILABLE and _sec_filings is not None):
        return None
    try:
        hit = _sec_filings.latest_event(symbol, days)
    except Exception:
        return None
    if not hit:
        return None
    return {"kind": hit["kind"], "label": hit.get("label"),
            "form": hit.get("form"), "filed": hit.get("accepted") or hit.get("date"),
            "url": hit.get("url")}


def _gap_offering_dates(symbol: str) -> dict:
    """{date -> OFFERING|DILUTION} across the symbol's filing history, so a
    past gap day can carry the same tag as this morning's."""
    if not (_SEC_AVAILABLE and _sec_filings is not None):
        return {}
    try:
        return _sec_filings.event_dates(symbol) or {}
    except Exception:
        return {}


_GAP_PREAMBLE = re.compile(
    r"^.{0,200}?\b(?:announcing|announced|announces)\s+that\s+", re.I | re.S)


def _gap_trim(quote: str, cap: int = 120) -> str:
    """A quoted sentence cut to fit one line, on a word boundary. The whole
    sentence still travels to the tooltip — this only shortens the display.

    Filings open with the same preamble every time ("On May 4, 2026, the
    Company issued a press release announcing that…"), which is exactly long
    enough to push the part that matters past the cut. Drop it and the line
    starts at "the FDA has approved…" instead."""
    q = " ".join((quote or "").split())
    trimmed = _GAP_PREAMBLE.sub("", q, count=1)
    if len(trimmed) >= 40:                      # never strip down to nothing
        q = trimmed[0].upper() + trimmed[1:]
    if len(q) <= cap:
        return q
    cut = q[:cap].rsplit(" ", 1)[0].rstrip(",;:—- ")
    return cut + "…"


_GAP_DEAL_WARNING = (
    "This company is in a deal. While a takeover price is fixed, the stock "
    "trades to that price instead of moving on its own — so its gap history "
    "is not describing the same stock any more."
)
# A reverse split is the one catalyst that changes the numbers rather than
# the company: a 1-for-10 multiplies the quoted price by ten overnight, and
# every gap percentage below was computed on the old scale.
_GAP_SPLIT_WARNING = (
    "This stock just did a reverse split. The share price and share count "
    "changed by arithmetic, not by trading, so the gap history below was "
    "measured on a different price scale."
)


def _gap_filing_event(symbol: str, days: tuple) -> dict | None:
    """The most consequential thing the company told the SEC inside `days`.

    Covers what no public feed does: FDA rejections (the FDA never publishes
    a Complete Response Letter — only the company does), buyouts, trial
    readouts, bankruptcy, delisting notices, restatements, activist stakes,
    buybacks, reverse splits, and the insiders' own open-market trades.
    Several come free from the 8-K item codes and form types; the rest are
    read out of the filing itself."""
    if not (_SEC_AVAILABLE and _sec_filings is not None):
        return None
    try:
        hit = _sec_filings.latest_event_tag(symbol, days)
    except Exception:
        return None
    if not hit:
        return None
    out = {"kind": hit["kind"],
           "label": _gap_trim(hit.get("quote") or hit.get("label")),
           "quote": hit.get("quote"),
           "filed": hit.get("accepted") or hit.get("date"),
           "url": hit.get("url")}
    if _sec_filings.pins_the_price(hit["kind"]):
        out["warning"] = _GAP_DEAL_WARNING
    elif _sec_filings.rescales_history(hit["kind"]):
        out["warning"] = _GAP_SPLIT_WARNING
    return out


def _gap_filing_event_dates(symbol: str, dates, budget: int = 8) -> dict:
    """{gap date -> kind} for past gap days, from the filings that landed on
    them. Budgeted: a symbol's history fills in over a few scans rather than
    stalling one."""
    if not (_SEC_AVAILABLE and _sec_filings is not None):
        return {}
    try:
        return _sec_filings.event_tag_dates(symbol, dates, budget=budget) or {}
    except Exception:
        return {}


_GAP_NEWS_CACHE: dict = {}      # symbol -> (ts, catalyst | None)
# A headline lookup is four network fetches. It is the last thing tried and
# the weakest evidence in the list, so it must never be able to stall a
# morning scan: a handful per five-minute window, then it waits.
_GAP_NEWS_BUDGET = {"window": 0.0, "spent": 0}
_GAP_NEWS_PER_WINDOW = 8
_GAP_NEWS_WINDOW_S = 300.0


def _gap_company_name(symbol: str) -> str | None:
    for row in load_ticker_index():
        if row.get("symbol") == symbol.upper():
            return row.get("name")
    return None


def _gap_news_catalyst(symbol: str) -> dict | None:
    """Last resort, and the only tag in the list that comes from a headline
    rather than a filing: a short-seller report or an index add/drop.

    Called ONLY when nothing filed explains the gap, both because that is
    what the evidence deserves and because the news feed costs four network
    fetches a symbol. Cached 10 minutes."""
    if not (_NEWS_CATALYST_AVAILABLE and _news_catalyst is not None
            and _NEWS_AVAILABLE and _news is not None):
        return None
    if os.environ.get("JERRY_NO_NET"):
        return None
    now = time.time()
    hit = _GAP_NEWS_CACHE.get(symbol)
    if hit and now - hit[0] < 600:
        return hit[1]
    if now - _GAP_NEWS_BUDGET["window"] > _GAP_NEWS_WINDOW_S:
        _GAP_NEWS_BUDGET.update(window=now, spent=0)
    if _GAP_NEWS_BUDGET["spent"] >= _GAP_NEWS_PER_WINDOW:
        return None            # not cached: the next window tries again
    _GAP_NEWS_BUDGET["spent"] += 1
    out = None
    try:
        name = _gap_company_name(symbol)
        feed = _news.get_news(symbol, name=name, limit=40) or {}
        found = _news_catalyst.catalyst_from_news(symbol, feed, name)
        if found:
            out = {"kind": found["kind"], "label": _gap_trim(found["quote"]),
                   "quote": found["quote"], "url": found.get("url"),
                   "filed": found.get("published"),
                   "evidence": "headline", "source": found.get("source")}
    except Exception:
        out = None
    _GAP_NEWS_CACHE[symbol] = (time.time(), out)
    return out


def _gap_catalyst(symbol: str) -> dict:
    """Today's catalyst tag from REAL sources only: earnings (bulk calendar
    with BMO/AMC timing), FDA approvals and rejections plus offering/dilution
    filings from SEC EDGAR, analyst upgrades/downgrades and other rating
    actions, macro event day. M&A still has no data source in this app and is
    never fabricated — everything else is UNTAGGED."""
    from datetime import date as _d, timedelta as _td
    today = _d.today().isoformat()
    yesterday = (_d.today() - _td(days=1)).isoformat()
    try:
        em = _bulk_earnings_map(7) or {}
        e = em.get(symbol.upper())
        if e:
            ed, timing = str(e.get("date"))[:10], (e.get("timing") or "").upper()
            if ed == today and timing != "AMC":
                return {"kind": "EARNINGS", "label": f"reports today {timing or ''}".strip()}
            if ed == today and timing == "AMC":
                return {"kind": "EARNINGS", "label": "reports today AMC"}
            if ed == yesterday and timing == "AMC":
                return {"kind": "EARNINGS", "label": "reported last night (AMC)"}
    except Exception:
        pass
    try:
        if (_gap_earn_hist(symbol) or set()) & {today, yesterday}:
            return {"kind": "EARNINGS", "label": "just reported"}
    except Exception:
        pass
    # What the company itself filed outranks everything but earnings — a
    # buyout, a rejection, a bankruptcy IS the gap. Below a certain weight
    # (an officer change, a restructuring charge) a share sale explains the
    # morning better, so the offering goes first instead.
    ev = _gap_filing_event(symbol, (today, yesterday))
    off = _gap_offering(symbol, (today, yesterday))
    strong = ev and _sec_filings is not None \
        and _sec_filings.outranks_offering(ev["kind"])
    if ev and (strong or not off):
        if off:
            # good news is routinely followed by a raise the same morning;
            # both are real and Jerry needs to see the second one
            ev["label"] = (f"{ev['label']} · also filed: "
                           f"{(off.get('label') or 'an offering').lower()}")
        return ev
    if off:
        return off
    if ev:
        return ev
    act = _gap_analyst_action(symbol, (today, yesterday))
    if act:
        return act
    try:
        for m in _edge_macro_events():
            if m.get("date") == today:
                return {"kind": "MACRO", "label": f"{m.get('kind')} today"}
    except Exception:
        pass
    # Nothing was filed and no feed knows anything. Only now is it worth
    # reading headlines, for the two catalysts nobody ever files.
    hl = _gap_news_catalyst(symbol)
    if hl:
        return hl
    return {"kind": "UNTAGGED", "label": None}


def _gap_sector_etf(symbol: str) -> str | None:
    try:
        if _WLTABLE_AVAILABLE and _wltable is not None:
            for r in (_wltable.get_board() or {}).get("rows", []):
                if (r.get("symbol") or "").upper() == symbol.upper():
                    sec = r.get("sector")
                    if sec and _recovery is not None:
                        return _recovery._SECTOR_ETF.get(sec)
    except Exception:
        pass
    return None


if _SEC_AVAILABLE and _sec_filings is not None:
    _sec_filings.configure(cik_fn=cik_for_symbol, data_dir=_STABLE_DIR)

try:
    import gap_scan as _gap
    _gap.configure(
        schwab_getter=lambda: _schwab(),
        watchlist_fn=_backtest_universe,
        universe_fn=lambda: (_analyst_board._load_universe()
                             if (_ANALYST_BOARD_AVAILABLE and _analyst_board is not None) else []),
        board_fn=lambda: ((_wltable.get_board()
                           if (_WLTABLE_AVAILABLE and _wltable is not None) else {}) or {}),
        daily_fn=_gap_daily,
        actions_fn=_gap_actions,
        earn_hist_fn=_gap_earn_tags,
        catalyst_fn=_gap_catalyst,
        offering_fn=_gap_offering_dates,
        filing_event_fn=_gap_filing_event_dates,
        sector_etf_fn=_gap_sector_etf,
        earn_next_fn=_edge_next_earnings,
        data_dir=_STABLE_DIR,
    )
    _GAP_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[gap_scan] wiring failed: {_exc}", file=sys.stderr)
    _GAP_AVAILABLE = False
    _gap = None  # type: ignore


# ── Korea Lead wiring (overnight context above the Gap Scan) ────────────────
# Korea closes before New York opens, so what Seoul did today is a completed
# fact by the time a U.S. chip stock has to pick an opening price. The
# Korean series come from Yahoo — Schwab does not carry the KOSPI, Samsung
# or SK Hynix — and everything on the U.S. side reuses the loaders already
# wired above rather than growing a second copy.


def _korea_target_quote(symbol: str) -> dict | None:
    """The live quote for a Korea Lead target, in the shape the gap math
    already speaks: last, prior regular close, today's official open once
    there is one, and how old the print is.

    Schwab first, because it is the only source here that carries a real
    premarket print AND today's official opening price. The Yahoo fallback
    can supply the premarket comparison but not the official open, so it
    says which it is rather than passing off one as the other.
    """
    sc = _schwab()
    if sc is not None:
        try:
            q = (sc.get_quotes([symbol]) or {}).get(symbol)
            if q and q.get("last") and q.get("close_prev"):
                # bid/ask travel with it so Korea Lead can show a midpoint
                # gap beside the traded one. They do NOT carry their own
                # timestamp here — `stale_seconds` is derived from the trade
                # time alone — so a fresh-looking spread can never be used to
                # argue that an old print is current. Korea Lead knows that
                # and gates on the trade age only.
                return {"last": q.get("last"), "close_prev": q.get("close_prev"),
                        "open": q.get("open"),
                        "bid": q.get("bid"), "ask": q.get("ask"),
                        "session": q.get("session"),
                        "stale_seconds": q.get("stale_seconds"),
                        "source": "Schwab quote"}
        except Exception as exc:  # noqa: BLE001
            _log_warn(symbol, "korea/quote schwab", exc)
    # The fallback is honest about what it is. This endpoint's
    # regularMarketPrice is the last REGULAR-session price, so before 9:30 it
    # is yesterday's four o'clock close and the "previous close" beside it is
    # the day before that — which subtract into yesterday's full-day return
    # wearing this morning's label. Carrying the provider's own timestamp is
    # what lets Korea Lead catch that: the age comes back at fifteen-odd
    # hours and the premarket comparison is refused by name instead of
    # printing a number that looks entirely reasonable.
    try:
        last, prev, stamp = _yahoo_quote_timed(symbol)
        if last and prev:
            age = None
            if stamp:
                age = max(0.0, time.time() - float(stamp))
            return {"last": last, "close_prev": prev, "open": None,
                    "bid": None, "ask": None, "session": None,
                    "stale_seconds": age,
                    "source": "Yahoo Finance quote (delayed)"}
    except Exception as exc:  # noqa: BLE001
        _log_warn(symbol, "korea/quote yahoo", exc)
    return None


def _yahoo_quote_timed(sym: str):
    """(last, prev_close, provider epoch seconds) from the chart endpoint.

    Deliberately a separate reader rather than a change to `_yahoo_quote`,
    which a dozen callers use for a ticking price and which has no business
    growing a third return value for one of them. The only addition here is
    the provider's own `regularMarketTime`: without it there is no way to
    tell a live print from a sixteen-hour-old one, and the caller above
    depends on being able to.
    """
    u = ("https://query1.finance.yahoo.com/v8/finance/chart/"
         + urllib.parse.quote(sym) + "?interval=2m&range=1d")
    req = urllib.request.Request(u, headers={
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
        "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        data = json.loads(resp.read())
    res = (data.get("chart", {}).get("result") or [None])[0]
    if not res:
        return None, None, None
    meta = res.get("meta", {}) or {}
    last = _num(meta.get("regularMarketPrice"))
    prev = _num(meta.get("chartPreviousClose")) or _num(meta.get("previousClose"))
    stamp = meta.get("regularMarketTime")
    try:
        stamp = int(stamp) if stamp else None
    except (TypeError, ValueError):
        stamp = None
    return last, prev, stamp


try:
    import korea_lead as _korea
    _korea.configure(
        daily_fn=_gap_daily,
        quote_fn=_korea_target_quote,
        data_dir=_STABLE_DIR,
        # The market clock, never the container's. Seoul and New York are
        # both derived from it, and a container drifting in UTC would date
        # every Korean session a day off.
        now_fn=lambda: datetime.now(_ET) if _ET is not None
        else datetime.now(timezone.utc),
    )
    _KOREA_AVAILABLE = True
    try:
        # The forward capture loop is IMPORTED here and STARTED in serve()
        # beside every other background worker. It used to start right here,
        # at import time, which meant merely importing this module — a test,
        # a script, a REPL — spawned a daemon thread that fetched Korean
        # market data and wrote bar caches into whatever directory
        # korea_lead was last pointed at. In the test suite that was a
        # different TemporaryDirectory every few seconds, and the thread
        # would write a bar file into one while it was being deleted:
        # `OSError: [Errno 39] Directory not empty: 'bars'`, intermittently,
        # in an unrelated test.
        #
        # The original intent — "record mornings nobody was watching",
        # i.e. do not wait for a first request — is unchanged: the server
        # is what runs around the clock, so starting with the server starts
        # it just as early. Only importers stop getting a thread.
        import korea_capture as _korea_capture
    except Exception as _exc3:  # noqa: BLE001
        print(f"[korea_capture] import failed: {_exc3}", file=sys.stderr)
        _korea_capture = None  # type: ignore
    try:
        import korea_research as _korea_research
        _korea_research.configure(data_dir=_STABLE_DIR)
    except Exception as _exc2:  # noqa: BLE001
        # The panel does not need the research layer. If this half fails to
        # load, Korea Lead itself keeps working and only the Details
        # research sections go missing.
        print(f"[korea_research] wiring failed: {_exc2}", file=sys.stderr)
        _korea_research = None  # type: ignore
except Exception as _exc:  # noqa: BLE001
    print(f"[korea_lead] wiring failed: {_exc}", file=sys.stderr)
    _KOREA_AVAILABLE = False
    _korea = None  # type: ignore
    _korea_research = None  # type: ignore
    _korea_capture = None  # type: ignore


# ── Investment tab (v4.41) ──────────────────────────────────────────────────
# Providers are injected, never re-implemented: the quote comes from the same
# Schwab-first path everything else uses, the estimates from the analyst
# client, the 10-year yield from treasury.py's official curve, and the price
# history from load_daily. Swapping any of them later touches this block
# alone — invest_scan and the tab keep the same normalized field names.

def _invest_quote(symbol: str) -> dict | None:
    """Current share price: Schwab first, then the Yahoo chart fallback."""
    sc = _schwab()
    if sc is not None:
        try:
            q = (sc.get_quotes([symbol]) or {}).get(symbol) or {}
            last = q.get("last")
            if last and float(last) > 0:
                tt = q.get("trade_time_ms")
                when = (datetime.fromtimestamp(tt / 1000, _ET).isoformat(
                    timespec="seconds") if tt else None)
                return {"price": float(last), "source": "Schwab quote",
                        "as_of": when}
        except Exception as exc:  # noqa: BLE001
            _log_warn(symbol, "invest/quote schwab", exc)
    try:
        last, _prev, _spark = _yahoo_quote(symbol)
        if last and float(last) > 0:
            return {"price": float(last),
                    "source": "Yahoo Finance quote (delayed)", "as_of": None}
    except Exception as exc:  # noqa: BLE001
        _log_warn(symbol, "invest/quote yahoo", exc)
    return None


def _invest_estimates(symbol: str) -> dict | None:
    if not _ANALYST_AVAILABLE:
        return None
    try:
        return _analyst_client.get_client().get_eps_estimates(symbol)
    except Exception as exc:  # noqa: BLE001
        _log_warn(symbol, "invest/estimates", exc)
        return None


def _invest_ten_year() -> dict | None:
    try:
        return _treasury.ten_year()
    except Exception as exc:  # noqa: BLE001
        _log_warn(None, "invest/treasury", exc)
        return None


def _invest_earnings(symbol: str) -> dict:
    """Next and last report dates, for the earnings-cycle state."""
    out = {"next": None, "last": None}
    try:
        out["next"] = (_edge_next_earnings(symbol) or {}).get("next")
    except Exception as exc:  # noqa: BLE001
        _log_warn(symbol, "invest/earnings next", exc)
    try:
        past = sorted(_backtest_earnings_dates(symbol) or [])
        today = datetime.now(_ET).date().isoformat()
        past = [d for d in (str(x)[:10] for x in past) if d <= today]
        out["last"] = past[-1] if past else None
    except Exception as exc:  # noqa: BLE001
        _log_warn(symbol, "invest/earnings last", exc)
    return out


def _invest_event(symbol: str) -> dict | None:
    """The most consequential STRUCTURAL filing of the last year: a
    restatement, reverse split, late filing and the like, by the Gap tab's
    filing tagger. None says there is none; when SEC's list cannot be read
    this raises, which the Investment tab takes as not known.

    v5.51: `latest_event_tag` takes the days themselves, and was given the
    pair (0, 365), so no filing was ever in it. It also returns one event of
    any kind, and a buyout or a merger would stand in front of a restatement."""
    rows = _sec_filings.filings(symbol) if (_SEC_AVAILABLE and _sec_filings is not None) else []
    if not rows:
        raise LookupError("SEC filing list unavailable")
    since = (_et_today() - timedelta(days=365)).isoformat()
    best, reads = None, 0
    for row in rows:
        if str(row.get("date") or "")[:10] < since or not _sec_filings._taggable(row):
            continue
        # The item codes are free. Opening a document is not, and its verdict
        # is kept, so four new ones a pass, as the tagger itself does.
        unread = (row.get("form") == "8-K"
                  and (row.get("accession") or "") not in _sec_filings._fda_store(symbol))
        said = [_sec_filings.tag_from_metadata(row),
                _sec_filings.read_filing_event(symbol, row, allow_read=not unread or reads < 4)]
        reads += unread
        for hit in said:
            if (hit and hit.get("kind") in _invest._STRUCTURAL_KINDS
                    and _sec_filings._rank(hit["kind"]) > _sec_filings._rank(best and best["kind"])):
                best = hit
    return best


def _invest_cc_chain(symbol: str, max_dte: int = 50,
                     strike_count: int = 50) -> dict | None:
    """The near-dated chain for the covered-call capture, and nothing else.

    One bounded request per followed ticker per day: expirations from today
    out to about six weeks, and a ring of strikes around the money. That
    covers every tenor the covered-call simulator sells — weekly, two to
    three weeks, one to one and a half months — and every strike its rules
    can choose, including a fair-value-aware strike well above the price.

    Nothing here back-fills. A chain that is not captured today is simply
    not available for today, ever.
    """
    sc = _schwab()
    if sc is None:
        return None
    today = date.today()
    try:
        ch = sc.get_option_chain(
            symbol, expiration=today.isoformat(),
            to_date=(today + timedelta(days=int(max_dte))).isoformat(),
            strike_count=int(strike_count))
    except Exception as exc:  # noqa: BLE001
        _log_warn(symbol, "invest/cc-chain", exc)
        return None
    return ch if (ch and ch.get("chains")) else None


def _invest_tables(symbol: str, wanted) -> dict | None:
    """Operating measures read out of the company's own SEC filing tables.

    Client assets, assets under management, net new money, a published
    combined ratio, a published funds-from-operations figure: none of these
    is in XBRL, because none of them is a line of a financial statement.
    They are read from the tables of filings fetched through the app's own
    SEC transport, by accession, and every reading is cached forever because
    a filing never changes.
    """
    if not (_SEC_AVAILABLE and _sec_filings is not None):
        return None
    try:
        import filing_tables as _ft
        return _ft.collect(_sec_filings, symbol, wanted)
    except Exception as exc:  # noqa: BLE001
        _log_warn(symbol, "invest/filing-tables", exc)
        return None


def _invest_chain(symbol: str) -> dict | None:
    """The FULL option chain for the Investment tab, long expirations included.

    Phase 3 needs contracts one to two years out, which no other path in this
    app asks for — the short-dated scanners deliberately request a narrow
    window. Schwab's chain already carries every listed expiration in the
    normalized {underlying, expirations, chains} shape the rest of the app
    speaks, so it is returned as-is. The yfinance fallback rebuilds that same
    shape one expiration at a time, and only for the tenors Phase 3 actually
    scans, because pulling every weekly out to 2028 would be dozens of calls
    for contracts nothing reads.
    """
    sc = _schwab()
    if sc is not None:
        try:
            ch = sc.get_option_chain(symbol, strike_count=120)
            if ch and ch.get("chains"):
                return ch
        except Exception as exc:  # noqa: BLE001
            _log_warn(symbol, "invest/chain schwab", exc)
    try:
        stock = yf.Ticker(symbol)
        exps = list(stock.options or [])
        if not exps:
            return None
        today = date.today()
        spot = float(stock.history(period="1d",
                                   auto_adjust=False)["Close"].iloc[-1])
        out = {"underlying": {"symbol": symbol.upper(), "last": spot},
               "expirations": [], "chains": {}, "source": "yfinance"}
        wanted = []
        for e in exps:
            try:
                ed = pd.Timestamp(e).date()
            except Exception:
                continue
            dte = (ed - today).days
            # The two windows Phase 3 scans: the short-dated put coverage and
            # the long-dated call window.
            if 5 <= dte <= 80 or 250 <= dte <= 760:
                wanted.append((e, ed))
        for e, ed in wanted[:14]:
            try:
                opt = stock.option_chain(e)
            except Exception:
                continue

            def _rows(df):
                res = []
                for r in df.itertuples():
                    try:
                        res.append({
                            "strike": float(getattr(r, "strike", 0) or 0),
                            "bid": float(getattr(r, "bid", 0) or 0),
                            "ask": float(getattr(r, "ask", 0) or 0),
                            "last": float(getattr(r, "lastPrice", 0) or 0),
                            "iv": float(getattr(r, "impliedVolatility", 0) or 0),
                            "volume": float(getattr(r, "volume", 0) or 0),
                            "openInterest": float(getattr(r, "openInterest", 0) or 0),
                            "delta": None,
                        })
                    except (TypeError, ValueError):
                        continue
                return sorted(res, key=lambda x: x["strike"])
            key = ed.isoformat()
            out["chains"][key] = {"calls": _rows(opt.calls),
                                  "puts": _rows(opt.puts)}
            out["expirations"].append(key)
        out["expirations"].sort()
        return out if out["chains"] else None
    except Exception as exc:  # noqa: BLE001
        _log_warn(symbol, "invest/chain yfinance", exc)
        return None


def _invest_starred() -> list:
    """The starred watchlist — the names the owner actually follows. The
    Investment scanner defaults to these rather than the full 1,289-name
    list, which would be 1,289 filings downloads for a table nobody asked
    for."""
    try:
        return list((_backtest_universe() or {}).get("starred") or [])
    except Exception as exc:  # noqa: BLE001
        _log_warn(None, "invest/starred", exc)
        return []


def _invest_rate(years) -> dict | None:
    """The Treasury par yield matched to a holding period."""
    try:
        return _treasury.rate_for_years(years)
    except Exception as exc:  # noqa: BLE001
        _log_warn(None, "invest/rate", exc)
        return None


try:
    import invest_scan as _invest
    import peers as _peers_mod
    _peers_mod.configure(
        universe_fn=lambda: (_backtest_universe() or {}).get("all") or [],
        quote_fn=_invest_quote,
        data_dir=_STABLE_DIR,
    )
    _invest.configure(
        quote_fn=_invest_quote,
        estimates_fn=_invest_estimates,
        ten_year_fn=_invest_ten_year,
        daily_fn=_gap_daily,
        earnings_fn=_invest_earnings,
        events_fn=_invest_event,
        benchmark_fn=_gap_sector_etf,
        chain_fn=_invest_chain,
        rate_fn=_invest_rate,
        earn_moves_fn=_edge_earn_moves,
        # Declared dividends by ex-date, so the covered-call simulator
        # credits them on the days they were actually paid rather than
        # spreading a filed annual rate across the year.
        actions_fn=_gap_actions,
        # The narrow near-dated chain the covered-call capture asks for once
        # a day per followed ticker. Deliberately NOT the full chain: the
        # simulator sells calls out to about six weeks and reads nothing
        # beyond that, so pulling every listed expiration would be a large
        # request for data nothing uses.
        cc_chain_fn=_invest_cc_chain,
        # The strict filing-table reader. It reads only documents fetched
        # through the app's own SEC transport, by accession, and caches every
        # reading forever because a filing never changes.
        tables_fn=_invest_tables,
        # Phase 7: the capture-health report says so when a trading day did
        # not finish, through the push this app already has rather than
        # through one of its own.
        alert_fn=lambda title, msg: (_push_notify(title, msg, priority=1)
                                     if _push_configured() else None),
        data_dir=_STABLE_DIR,
    )
    _INVEST_AVAILABLE = True
except Exception as _exc:  # noqa: BLE001
    print(f"[invest_scan] wiring failed: {_exc}", file=sys.stderr)
    _INVEST_AVAILABLE = False
    _invest = None  # type: ignore


def _juice_rows_passive() -> list:
    """0DTE juice board rows WITHOUT triggering a scan (snapshot() lazily
    starts the worker; the tape's discovery tier must not)."""
    try:
        import juice as _jc
        return list(_jc._STATE.get("rows") or [])
    except Exception:
        return []


# ── Per-stock pattern discovery engine (v3.44) ──────────────────────────────
import patterns as _patterns

_patterns.configure(
    schwab_getter=lambda: _schwab(),
    universe_fn=_backtest_universe,
    data_dir=_STABLE_DIR,
    notify_fn=lambda title, msg: (_push_notify(title, msg, priority=0)
                                  if _push_configured() else None),
    board_getter=lambda: ((_wltable.get_board() if (_WLTABLE_AVAILABLE and _wltable is not None) else {}) or {}),
    minute_day_fn=lambda sym, d: (lambda c: c.get_intraday_day(sym, d) if c is not None else None)(_schwab()),
)


def _watchlist_overrides(wl: dict | None = None) -> dict:
    """Build the CSV-source-of-truth override map for the watchlist table
    scanner: ``{SYMBOL: {tag, sector, industry, weekly}}``.

    These come from the user's imported CSV (persisted per-symbol in the
    watchlist) and take priority over Yahoo/Schwab so we don't re-fetch
    sector/industry the user already supplied. Only non-empty values are
    included so the scanner falls back to live data when a field is blank.
    """
    if wl is None:
        try:
            wl = _load_watchlist()
        except Exception:
            return {}
    out: dict = {}
    for item in (wl.get("symbols") or []):
        sym = (item.get("symbol") or "").upper().strip()
        if not sym:
            continue
        ov: dict = {}
        if item.get("tag"):
            ov["tag"] = item["tag"]
        if item.get("sector"):
            ov["sector"] = item["sector"]
        if item.get("industry"):
            ov["industry"] = item["industry"]
        if item.get("weekly") is not None:
            ov["weekly"] = item["weekly"]
        if ov:
            out[sym] = ov
    return out


def _push_watchlist_overrides(wl: dict | None = None) -> None:
    """Recompute and push the CSV override map into the table scanner."""
    if not _WLTABLE_AVAILABLE:
        return
    try:
        _wltable.set_overrides(_watchlist_overrides(wl))
    except Exception:
        pass







# ── Closed-position trade journal (v1.15) ──────────────────────────
# Persists every closed position so the win-rate tracker can compute
# realized P/L, win rate, average premium, best and worst trades.
# Append-only with idempotent dedupe on a composite key.


# ── Level Reprice live quote + saved fades (v1.28) ─────────────────


def _live_contract_mid(symbol: str, strike: float, kind: str,
                       target_exp: str | None):
    """Live mid for one option contract via the SAME chain path the rest
    of the app uses (load_option_chain → Schwab primary, yfinance
    fallback, extended hours honored). Returns dict with mid, bid, ask,
    last, iv, source, exp, or None when the contract is not found.
    Mid is (bid+ask)/2, half the ask when nobody bids; the chain already
    fills both from the last trade when there is no quote at all."""
    try:
        tgt = pd.Timestamp(target_exp).date() if target_exp else None
    except Exception:
        tgt = None
    target_fri = next_friday()
    if tgt is not None and tgt >= date.today():
        target_fri = tgt
    calls, puts, exp_str, _exps = load_option_chain(
        symbol, target_fri, target_exp)
    legs = calls if kind == "call" else puts
    if not legs:
        return None
    # Nearest strike match (chains are pre-sorted by strike).
    best = min(legs, key=lambda r: abs(float(r.get("strike", 0)) - strike))
    if abs(float(best.get("strike", 0)) - strike) > 0.51:
        return None  # no contract at (or adjacent to) that strike
    bid = float(best.get("bid") or 0)
    ask = float(best.get("ask") or 0)
    last = float(best.get("last") or 0)
    mid = (bid + ask) / 2 if ask > 0 else bid
    return {
        "mid": round(mid, 4) if mid else None,
        "bid": bid or None,
        "ask": ask or None,
        "last": last or None,
        "iv": float(best.get("iv") or 0) or None,
        "strike": float(best.get("strike", 0)),
        "exp": exp_str,
        "source": _LAST_SOURCE.get("source"),
    }


def _reprice_week_chains(symbol: str, max_days: int = 8):
    """Return the near-term expirations (next `max_days` days, every
    weekday, NOT filtered to Fridays) each with normalized legs, so the
    Level Reprice expiry picker can offer Mon/Wed/Fri and 0DTE on names
    like AAPL and the index ETFs. Mirrors the leg shape load_option_chain
    produces. Schwab primary, yfinance fallback. Returns
    {expirations: [{date, dte}], chains: {date: {calls, puts}}, source}."""
    # Same inputs as the live chain path, so repriced greeks agree with it.
    _gr, _gq = _greek_inputs(symbol)
    today = date.today()
    horizon = today + timedelta(days=max_days)
    out = {"expirations": [], "chains": {}, "source": None}

    def _add(exp_str, calls, puts):
        out["chains"][exp_str] = {"calls": calls, "puts": puts}
        ed = pd.Timestamp(exp_str).date()
        out["expirations"].append({"date": exp_str, "dte": max((ed - today).days, 0)})

    # Schwab first — its raw chain already carries every expiration.
    sc = _schwab()
    if sc is not None:
        try:
            chain = sc.get_option_chain(symbol, strike_count=160)
            if chain and chain.get("chains"):
                spot = (chain.get("underlying", {}) or {}).get("last") or 0
                for exp_str in sorted(chain["chains"].keys()):
                    try:
                        ed = pd.Timestamp(exp_str).date()
                    except Exception:
                        continue
                    if ed < today or ed > horizon:
                        continue
                    dte = max((ed - today).days, 0)
                    T = max(dte, 0.5) / 365.0
                    legs = chain["chains"][exp_str]

                    def _norm(rows, side):
                        res = []
                        for r in rows:
                            strike = float(r.get("strike", 0))
                            bid = float(r.get("bid") or 0)
                            ask = float(r.get("ask") or 0)
                            last = float(r.get("last") or 0)
                            iv = float(r.get("iv") or 0)
                            delta = r.get("delta")
                            if delta is None or delta != delta:
                                delta = _delta_from_iv(spot, strike, T, iv, side, r=_gr, q=_gq)
                            res.append({
                                "strike": strike,
                                **_leg_quote(bid, ask, last),
                                "iv": iv,
                                "delta": delta,
                            })
                        return sorted(res, key=lambda x: x["strike"])
                    _add(exp_str, _norm(legs.get("calls", []), "call"),
                         _norm(legs.get("puts", []), "put"))
                if out["expirations"]:
                    out["source"] = "schwab"
                    out["expirations"].sort(key=lambda e: e["date"])
                    _LAST_SOURCE["source"] = "schwab"
                    return out
        except Exception as exc:  # noqa: BLE001
            print(f"[reprice] schwab week chains fallback: {exc}", file=sys.stderr)

    # Fallback: yfinance, all expirations within the horizon.
    try:
        stock = yf.Ticker(symbol)
        exps = list(stock.options or [])
        spot = float(stock.history(period="1d", auto_adjust=False)["Close"].iloc[-1])
        for e in exps:
            try:
                ed = pd.Timestamp(e).date()
            except Exception:
                continue
            if ed < today or ed > horizon:
                continue
            dte = max((ed - today).days, 0)
            T = max(dte, 0.5) / 365.0
            try:
                opt = stock.option_chain(e)
            except Exception:
                continue

            def _norm(df, side):
                res = []
                for r in df.itertuples():
                    try:
                        strike = float(getattr(r, "strike", 0))
                        bid = float(getattr(r, "bid", 0) or 0)
                        ask = float(getattr(r, "ask", 0) or 0)
                        last = float(getattr(r, "lastPrice", 0) or 0)
                        iv = float(getattr(r, "impliedVolatility", 0) or 0)
                    except (TypeError, ValueError):
                        continue
                    if strike != strike:
                        continue
                    res.append({
                        "strike": strike,
                        **_leg_quote(bid, ask, last),
                        "iv": iv,
                        "delta": _delta_from_iv(spot, strike, T, iv, side, r=_gr, q=_gq),
                    })
                return sorted(res, key=lambda x: x["strike"])
            _add(e, _norm(opt.calls, "call"), _norm(opt.puts, "put"))
        out["expirations"].sort(key=lambda e: e["date"])
        out["source"] = "yfinance" if out["expirations"] else None
        _LAST_SOURCE["source"] = "yfinance"
    except Exception as exc:  # noqa: BLE001
        print(f"[reprice] yfinance week chains failed: {exc}", file=sys.stderr)
    return out






def _pushover_configured() -> bool:
    return bool(os.environ.get("PUSHOVER_APP_TOKEN")) and bool(os.environ.get("PUSHOVER_USER_KEY"))


def _pushover_send(title: str, message: str, priority: int = 0,
                   url: str = None, url_title: str = None) -> dict:
    """Send a push notification. Returns dict with ok/status/response.
    Best-effort: any failure logged and returned in the result dict
    instead of raising. priority 0 = normal, 1 = high (bypasses quiet
    hours), -1 = silent."""
    token = os.environ.get("PUSHOVER_APP_TOKEN", "").strip()
    user = os.environ.get("PUSHOVER_USER_KEY", "").strip()
    if not token or not user:
        return {"ok": False, "error": "not configured", "configured": False}
    payload = {"token": token, "user": user, "title": title, "message": message,
               "priority": str(int(priority))}
    if url:
        payload["url"] = url
    if url_title:
        payload["url_title"] = url_title
    try:
        body = urllib.parse.urlencode(payload).encode("utf-8")
        req = urllib.request.Request("https://api.pushover.net/1/messages.json",
                                     data=body, method="POST")
        with urllib.request.urlopen(req, timeout=8) as resp:
            status = resp.status
            response_body = resp.read().decode("utf-8", errors="replace")
        return {"ok": status == 200, "status": status, "response": response_body,
                "configured": True}
    except Exception as exc:  # noqa: BLE001
        print(f"[pushover] send failed: {exc}", file=sys.stderr)
        return {"ok": False, "error": str(exc), "configured": True}


def _ntfy_configured() -> bool:
    return bool(os.environ.get("NTFY_TOPIC", "").strip())


def _ntfy_send(title: str, message: str, priority: int = 0) -> dict:
    """Send a push via ntfy.sh — free, no account. Set NTFY_TOPIC to a
    private/random topic string and subscribe to it in the free ntfy app.
    Optional NTFY_SERVER overrides the default https://ntfy.sh host."""
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return {"ok": False, "error": "not configured", "configured": False}
    server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").strip().rstrip("/")
    pr = {1: "5", 0: "3", -1: "2"}.get(int(priority), "3")  # ntfy uses 1..5
    try:
        req = urllib.request.Request(f"{server}/{topic}",
                                     data=message.encode("utf-8"), method="POST")
        # HTTP headers must be ASCII — strip any emoji/glyphs from the title.
        req.add_header("Title", title.encode("ascii", "ignore").decode() or "Jerry")
        req.add_header("Priority", pr)
        with urllib.request.urlopen(req, timeout=8) as resp:
            status = resp.status
        return {"ok": status == 200, "status": status, "configured": True}
    except Exception as exc:  # noqa: BLE001
        print(f"[ntfy] send failed: {exc}", file=sys.stderr)
        return {"ok": False, "error": str(exc), "configured": True}


def _push_configured() -> bool:
    return _ntfy_configured() or _pushover_configured()


def _push_notify(title: str, message: str, priority: int = 0,
                 url: str = None, url_title: str = None) -> dict:
    """Unified push: prefer free ntfy, also send via Pushover if set."""
    results = {}
    sent = False
    if _ntfy_configured():
        results["ntfy"] = _ntfy_send(title, message, priority)
        sent = sent or results["ntfy"].get("ok")
    if _pushover_configured():
        results["pushover"] = _pushover_send(title, message, priority, url, url_title)
        sent = sent or results["pushover"].get("ok")
    if not results:
        return {"ok": False, "error": "no push provider configured", "configured": False}
    return {"ok": sent, "configured": True, "providers": results}


def _migrate_legacy_watchlist() -> None:
    """One-time migration: if a watchlist.json exists in the project
    folder (legacy location) but not in the stable location, copy it.
    Runs once on startup. Idempotent — checks the stable file before
    touching anything."""
    if _WATCHLIST_PATH.exists():
        return
    legacy = HERE / "watchlist.json"
    if legacy.exists():
        try:
            _WATCHLIST_PATH.write_text(legacy.read_text())
            print(f"[migrate] watchlist: {legacy} -> {_WATCHLIST_PATH}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001
            print(f"[migrate] watchlist failed: {exc}", file=sys.stderr)


_migrate_legacy_watchlist()


# _watchlist_lock() and _default_watchlist() live in storage.py alongside
# their only callers (_load_watchlist/_save_watchlist). They used to be
# defined here, which raised NameError at runtime because storage.py
# could not see them.


# ──────────────────────────────────────────────────────────────────────
# Market Calendar — watchlist earnings calendar + economic calendar.
# Powers the "Market Calendar" tab. Earnings data is layered on top of the
# already-enriched watchlist board (company/sector/industry/market-cap/
# returns) plus a per-symbol EPS & revenue detail fetch. Economic events
# come from yfinance's Reuters-sourced calendar, classified into
# importance tiers with curated market-impact notes.
# ──────────────────────────────────────────────────────────────────────

def _mc_float(x):
    """yfinance hands back NaN floats and numpy types — normalize to a clean
    Python float or None so JSON stays tidy."""
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return None if f != f else f  # drop NaN


@_ttl_memoize(6 * 3600)
def _earnings_detail(symbol: str, target_date: str | None = None) -> dict:
    """EPS & revenue estimates/actuals plus report-time (BMO/AMC) for the
    earnings event nearest `target_date` (ISO). yfinance-sourced, cached 6h.
    Every field degrades to None when the data isn't published yet.

    Every field is about that one report (v5.51). For days after it Yahoo's
    newest income statement is still the quarter before, and its analyst
    calendar is already the quarter after: each is used only when its own
    date fits this report. A call that failed sets "error", which the cache
    does not keep."""
    out = {
        "report_time": None, "eps_estimate": None, "eps_actual": None,
        "eps_surprise": None, "revenue_estimate": None, "revenue_actual": None,
        "revenue_surprise": None,
    }
    try:
        tk = yf.Ticker(symbol)
    except Exception:
        return out

    tgt = None
    if target_date:
        try:
            tgt = datetime.strptime(target_date[:10], "%Y-%m-%d").date()
        except Exception:
            tgt = None

    # Two reports of one company are two months apart or more, so within a
    # month it is the same report, whatever day each source puts on it.
    event = tgt
    same_report = lambda d: event is not None and abs((d - event).days) <= 30

    # EPS estimate / actual / surprise + report time, from the tz-aware
    # earnings_dates table (index holds the ET datetime of the print).
    try:
        ed = tk.get_earnings_dates(limit=16)
    except Exception:
        ed = None
    if ed is None or ed.empty:
        out["error"] = "earnings dates unavailable"      # a throttle answers empty
    else:
        try:
            pairs = [(ts, ts.date()) for ts in ed.index]
            ev_ts = None
            if tgt is not None:
                best = min(pairs, key=lambda p: abs((p[1] - tgt).days))
                if not same_report(best[1]):
                    raise LookupError("this report is not in the table")
                ev_ts = best[0]
            else:
                fut = sorted([p for p in pairs if p[1] >= date.today()], key=lambda p: p[1])
                ev_ts = fut[0][0] if fut else pairs[0][0]
            event = ev_ts.date()
            erow = ed.loc[ev_ts]
            out["eps_estimate"] = _mc_float(erow.get("EPS Estimate"))
            out["eps_actual"] = _mc_float(erow.get("Reported EPS"))
            out["eps_surprise"] = _mc_float(erow.get("Surprise(%)"))
            try:
                hr = int(ev_ts.hour)
                if hr == 0:
                    out["report_time"] = None          # midnight = time not supplied
                elif hr < 12:
                    out["report_time"] = "BMO"
                elif hr >= 16:
                    out["report_time"] = "AMC"
            except Exception:
                pass
        except Exception:
            pass

    # Revenue estimate (and EPS estimate fallback) from the analyst calendar.
    try:
        cal = tk.calendar or {}
        if any(same_report(d) for d in (cal.get("Earnings Date") or [])):
            out["revenue_estimate"] = _mc_float(cal.get("Revenue Average"))
            if out["eps_estimate"] is None:
                out["eps_estimate"] = _mc_float(cal.get("Earnings Average"))
    except Exception:
        out["error"] = "analyst calendar unavailable"

    # Actual revenue — only meaningful once the quarter has been reported.
    if out["eps_actual"] is not None:
        try:
            qis = tk.quarterly_income_stmt
            if qis is not None and not qis.empty and "Total Revenue" in qis.index:
                # Its quarter ended up to 75 days before the report; the
                # quarter before that one ended 100 or more.
                for col in qis.columns:
                    if 0 < (event - pd.Timestamp(col).date()).days <= 75:
                        out["revenue_actual"] = _mc_float(qis.loc["Total Revenue", col])
                        break
        except Exception:
            out["error"] = "income statement unavailable"

    # Fill in surprises we can compute ourselves.
    if out["eps_surprise"] is None and out["eps_actual"] is not None and out["eps_estimate"]:
        try:
            out["eps_surprise"] = round(
                (out["eps_actual"] - out["eps_estimate"]) / abs(out["eps_estimate"]) * 100.0, 2)
        except Exception:
            pass
    if out["revenue_actual"] is not None and out["revenue_estimate"]:
        try:
            out["revenue_surprise"] = round(
                (out["revenue_actual"] - out["revenue_estimate"]) / abs(out["revenue_estimate"]) * 100.0, 2)
        except Exception:
            pass
    return out


@_ttl_memoize(12 * 3600)
def _symbol_profile(symbol: str) -> dict:
    """company / sector / industry / market cap from yfinance .info, cached
    12h. Used to backfill a candidate's profile when the watchlist board's
    fundamentals came back incomplete (e.g. a None sector)."""
    out = {"company": None, "sector": None, "industry": None, "market_cap": None}
    try:
        info = yf.Ticker(symbol).info or {}
        out["company"] = info.get("longName") or info.get("shortName")
        out["sector"] = info.get("sector")
        out["industry"] = info.get("industry")
        out["market_cap"] = _mc_float(info.get("marketCap"))
    except Exception:
        pass
    if not out["company"]:
        out["error"] = "no answer"         # not kept for 12 hours (v5.51)
    return out


@_ttl_memoize(12 * 3600)
def _symbol_listing(symbol: str) -> dict:
    """company + listing exchange from Yahoo's LIGHT chart endpoint.

    yfinance's `.info` (Yahoo quoteSummary) is rate-limited far more
    aggressively than the chart endpoint and frequently returns nothing —
    which is exactly what left the Simply Wall St link permanently greyed
    out (v3.72). The chart `meta` block carries fullExchangeName, shortName
    and longName for a fraction of the cost, so it is tried FIRST and
    `.info` is only used to fill gaps."""
    out = {"company": None, "exchange": None, "sector": None, "industry": None,
           "_source": "yahoo light endpoints"}
    hdr = {"User-Agent": "Mozilla/5.0"}
    try:
        import requests as _rq
    except Exception:  # pragma: no cover
        return out
    # (a) chart meta — company + listing exchange.
    try:
        r = _rq.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
                    params={"range": "1d", "interval": "1d"}, headers=hdr, timeout=12)
        if r.ok:
            meta = ((r.json().get("chart") or {}).get("result") or [{}])[0].get("meta") or {}
            out["company"] = meta.get("longName") or meta.get("shortName")
            out["exchange"] = meta.get("fullExchangeName") or meta.get("exchangeName")
    except Exception as exc:  # noqa: BLE001
        print(f"[site_link] chart meta failed for {symbol}: {exc}", file=sys.stderr)
    # (b) search — the only LIGHT Yahoo endpoint that carries sector +
    # industry. quoteSummary (what .info uses) answers 401 "Invalid Crumb"
    # without a session crumb, which is why .info keeps coming back empty.
    try:
        r = _rq.get("https://query1.finance.yahoo.com/v1/finance/search",
                    params={"q": symbol, "quotesCount": 6, "newsCount": 0},
                    headers=hdr, timeout=12)
        if r.ok:
            for q in (r.json().get("quotes") or []):
                if str(q.get("symbol") or "").upper() != symbol.upper():
                    continue
                out["quote_type"] = q.get("quoteType")
                if q.get("quoteType") and q["quoteType"] != "EQUITY":
                    break
                out["sector"] = out["sector"] or q.get("sector")
                out["industry"] = out["industry"] or q.get("industry")
                out["company"] = out["company"] or q.get("longname") or q.get("shortname")
                out["exchange"] = out["exchange"] or q.get("exchDisp")
                break
    except Exception as exc:  # noqa: BLE001
        print(f"[site_link] search lookup failed for {symbol}: {exc}", file=sys.stderr)
    # (c) .info last — richest but the most rate-limited.
    if not out["company"] or not out["exchange"]:
        try:
            info = yf.Ticker(symbol).info or {}
            out["company"] = out["company"] or info.get("longName") or info.get("shortName")
            out["exchange"] = out["exchange"] or info.get("fullExchangeName") or info.get("exchange")
            out["sector"] = out["sector"] or info.get("sector")
            out["industry"] = out["industry"] or info.get("industry")
        except Exception:
            pass
    if not out["company"]:
        out["error"] = "no answer"         # not kept for 12 hours (v5.51)
    return out


@_ttl_memoize(5 * 60)      # a refused or partial answer lasts this long (v5.51)
def _bulk_earnings_map(days: int) -> dict:
    """_bulk_earnings_pages' map. A refusal gives what came before it, or {}."""
    return _bulk_earnings_pages(days)["map"]


@_ttl_memoize(30 * 60)     # a whole one lasts this long; one with "error" is not kept
def _bulk_earnings_pages(days: int) -> dict:
    """{"map": symbol -> {date, timing(BMO/AMC), eps_estimate, eps_actual,
    eps_surprise, company, market_cap}} for every company reporting in the
    next `days`, from yfinance's bulk (Reuters-sourced) earnings calendar.
    This is the AUTHORITATIVE earnings-date source — independent of the
    watchlist board scan, whose per-symbol earnings field can come back
    empty.

    Paginated (YF caps each page at 100), so a cold call costs up to 40
    sequential upstream requests — which is what made the Earnings Calendar
    take seconds to populate. The docstring claimed a 15-minute cache but
    NO decorator was ever applied (v3.70 fix), so every miss re-paginated
    the whole feed. Scheduled earnings dates barely move intraday, so the
    expensive bulk fetch is now cached 30 min while the calling builder
    keeps its own 10-minute cache for the fresher enrichment layer."""
    out, err = {}, None
    try:
        cals = yf.Calendars()
        today = date.today()
        end = today + timedelta(days=days)
        off = 0
        for _ in range(40):  # safety cap (~4000 names)
            df = cals.get_earnings_calendar(
                start=str(today), end=str(end), limit=100, offset=off,
                filter_most_active=False)
            if df is None or df.empty:
                err = "an empty page"      # after a full one, or first: a throttle
                break
            for sym, row in df.iterrows():
                s = str(sym).upper().strip()
                if not s or s in out:
                    continue
                try:
                    dstr = str(pd.Timestamp(row.get("Event Start Date")).date())
                except Exception:
                    dstr = str(row.get("Event Start Date"))[:10]
                tim = row.get("Timing")
                tim = str(tim).upper().strip() if (tim is not None and tim == tim) else None
                if tim not in ("BMO", "AMC"):
                    tim = None
                comp = row.get("Company")
                out[s] = {
                    "date": dstr,
                    "timing": tim,
                    "eps_estimate": _mc_float(row.get("EPS Estimate")),
                    "eps_actual": _mc_float(row.get("Reported EPS")),
                    "eps_surprise": _mc_float(row.get("Surprise(%)")),
                    "company": (str(comp) if (comp is not None and comp == comp) else None),
                    "market_cap": _mc_float(row.get("Marketcap")),
                }
            if len(df) < 100:
                break
            off += 100
    except Exception as exc:  # noqa: BLE001
        err = str(exc) or type(exc).__name__
        print(f"[earnings] bulk calendar failed: {exc}", file=sys.stderr)
    return {"map": out, "error": err} if err else {"map": out}


@_ttl_memoize(10 * 60)
def build_watchlist_earnings(days: int = 14) -> dict:
    """Every watchlist symbol reporting inside `days` (plus a 2-day look-back
    so just-reported names still show). Earnings dates/times/EPS come from the
    authoritative bulk earnings calendar; the watchlist board only supplies
    enrichment (price, returns, sector/industry); revenue detail is a
    per-symbol fetch."""
    today = date.today()
    days = max(1, min(45, days))
    horizon = today + timedelta(days=days)

    # Full watchlist symbol list (NOT just the scanned board, which may lag).
    syms = []
    try:
        wl = _load_watchlist()
        for s in (wl.get("symbols") or []):
            sym = (s.get("symbol") if isinstance(s, dict) else str(s)) or ""
            sym = sym.upper().strip()
            if sym and sym not in syms:
                syms.append(sym)
    except Exception:
        syms = []

    # Board rows for enrichment only, keyed by symbol.
    brow, status = {}, {}
    if _WLTABLE_AVAILABLE and _wltable is not None:
        try:
            board = _wltable.get_board() or {}
            status = board.get("status") or {}
            for r in (board.get("rows") or []):
                if r.get("symbol"):
                    brow[str(r["symbol"]).upper()] = r
        except Exception:
            pass

    bulk = dict(_bulk_earnings_map(days) or {})      # added to below; the cached one is shared (v5.51)
    # ALWAYS merge the board's per-symbol next_earnings dates for watchlist
    # names the bulk feed missed. The bulk Calendars() feed can come back
    # empty OR non-empty-but-with-zero-watchlist-overlap (it's a global list),
    # and either way the calendar was blank even though per-symbol dates were
    # fine — they power the header countdown (e.g. "DAL 7-10-2026 in 8d").
    merged_from_board = 0
    for sym, r in brow.items():
        if sym in bulk:
            continue
        ne = r.get("next_earnings")
        if not ne:
            continue
        try:
            nd = datetime.strptime(str(ne)[:10], "%Y-%m-%d").date()
        except Exception:
            continue
        if today - timedelta(days=2) <= nd <= horizon:
            bulk[sym] = {"date": str(nd), "timing": None, "eps_estimate": None,
                         "eps_actual": None, "eps_surprise": None,
                         "company": r.get("company"), "market_cap": r.get("market_cap")}
            merged_from_board += 1

    cands = []
    for sym in syms:
        info = bulk.get(sym)
        if not info or not info.get("date"):
            continue
        try:
            ned = datetime.strptime(info["date"], "%Y-%m-%d").date()
        except Exception:
            continue
        if ned < today - timedelta(days=2) or ned > horizon:
            continue
        cands.append((sym, ned, info))

    def _entry_for(item):
        sym, ned, info = item
        r = brow.get(sym, {})
        d = _earnings_detail(sym, ned.strftime("%Y-%m-%d"))
        # Bulk calendar is authoritative for the matched event; per-symbol
        # detail backfills anything the bulk feed left blank.
        eps_est = info.get("eps_estimate")
        eps_est = eps_est if eps_est is not None else d.get("eps_estimate")
        eps_act = info.get("eps_actual")
        eps_act = eps_act if eps_act is not None else d.get("eps_actual")
        eps_sur = info.get("eps_surprise")
        eps_sur = eps_sur if eps_sur is not None else d.get("eps_surprise")
        # Profile (company/sector/industry/cap) — prefer the board, then the
        # bulk feed, then a per-symbol .info backfill so no card is missing a
        # sector/industry tag just because the board's scan was incomplete.
        company = r.get("company") or info.get("company")
        sector = r.get("sector")
        industry = r.get("industry")
        market_cap = r.get("market_cap") or info.get("market_cap")
        if not (company and sector and industry and market_cap):
            prof = _symbol_profile(sym)
            company = company or prof.get("company")
            sector = sector or prof.get("sector")
            industry = industry or prof.get("industry")
            market_cap = market_cap or prof.get("market_cap")
        return {
            "symbol": sym,
            "company": company,
            "earnings_date": ned.strftime("%Y-%m-%d"),
            "days_to_earnings": (ned - today).days,
            "report_time": info.get("timing") or d.get("report_time"),
            "eps_estimate": eps_est,
            "eps_actual": eps_act,
            "eps_surprise": eps_sur,
            "revenue_estimate": d.get("revenue_estimate"),
            "revenue_actual": d.get("revenue_actual"),
            "revenue_surprise": d.get("revenue_surprise"),
            "market_cap": market_cap,
            "sector": sector,
            "industry": industry,
            "last": r.get("last"),
            "open": r.get("open"),
            "change": r.get("change"),
            "wtd": r.get("wtd"), "mtd": r.get("mtd"),
            "qtd": r.get("qtd"), "ytd": r.get("ytd"),
            "reported": (eps_act is not None) or (ned < today),
        }

    entries, sectors, industries = [], set(), set()
    if cands:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(12, len(cands))) as ex:
            for e in ex.map(_entry_for, cands):
                if not e:
                    continue
                entries.append(e)
                if e.get("sector"):
                    sectors.add(e["sector"])
                if e.get("industry"):
                    industries.add(e["industry"])
    entries.sort(key=lambda e: (e["earnings_date"], -(e.get("market_cap") or 0)))
    return {
        "as_of": (datetime.now(_ET).isoformat() if _ET else datetime.utcnow().isoformat()),
        "days": days,
        "count": len(entries),
        "entries": entries,
        "sectors": sorted(sectors),
        "industries": sorted(industries),
        "board_status": status,
        # Diagnostics: how many dates each source contributed. If entries is
        # empty AND board_dates is 0, the scanned board itself has no
        # next_earnings values (needs a rescan) — not a calendar bug.
        "debug_sources": {
            "bulk_feed": len(bulk) - merged_from_board,
            "board_merged": merged_from_board,
            "board_rows_with_dates": sum(1 for r in brow.values() if r.get("next_earnings")),
        },
    }



@_ttl_memoize(3 * 3600)
def build_earnings_extra(symbol: str) -> dict:
    """Heavy per-symbol earnings extras computed lazily (on card expand):
    implied move (ATM straddle), average realized post-earnings move, and
    total options volume. Cached 3h; each field degrades to None."""
    out = {"implied_move_pct": None, "avg_post_earnings_move_pct": None,
           "options_volume": None}
    try:
        wr = build_weekly_range(symbol)
        if isinstance(wr, dict):
            out["implied_move_pct"] = wr.get("implied_move_pct")
    except Exception:
        pass
    try:
        lad = build_earnings_ladder(symbol)
        if isinstance(lad, dict):
            out["avg_post_earnings_move_pct"] = (lad.get("summary") or {}).get("avg_realized")
    except Exception:
        pass
    try:
        if _UW_AVAILABLE and _uw_client is not None:
            uw = _uw_client.get_client()
            if uw is not None:
                out["options_volume"] = _uw_options_day(uw.ticker_options_volume(symbol))["total_volume"]
    except Exception:
        pass
    return out


# Economic-event classification: first matching rule wins. Importance tiers
# drive color-coding and the default "hide low-importance noise" filter.
_ECON_RULES = [
    (("fomc", "fed funds", "interest rate decision", "rate decision", "fed interest"),
     "high", "Fed policy decision — the single biggest scheduled macro event; sets the rate path."),
    (("non-farm payroll", "nonfarm payroll", "private payrolls", "unemployment rate",
      "average earnings", "manufacturing payrolls", "government payrolls"),
     "high", "Monthly jobs report — top-tier mover; shapes rate-cut odds and risk sentiment."),
    (("core pce", "pce price"),
     "high", "Fed's preferred inflation gauge — pivotal for the rate path."),
    (("cpi", "consumer price"),
     "high", "Consumer inflation — major rates and equities catalyst."),
    (("ppi", "producer price"),
     "high", "Wholesale inflation — leads CPI; bond-market sensitive."),
    (("gdp",),
     "high", "Headline growth — broad risk-sentiment driver."),
    (("ism n-mfg", "ism non-mfg", "ism services", "ism n-mfg pmi"),
     "high", "Services-sector health — the largest slice of the economy."),
    (("ism manufacturing", "ism mfg", "ism manuf"),
     "high", "Factory-sector health — a leading growth indicator."),
    (("retail sales",),
     "high", "Consumer-spending pulse — a key growth signal."),
    (("fomc minutes", "fed minutes"),
     "medium", "Detail behind the last Fed decision — can reset rate expectations."),
    (("powell", "fed chair", "fed speak", "fed's ", "speaks", "speech"),
     "medium", "Fed commentary — can shift rate expectations intraday."),
    (("initial jobless", "continuing jobless", "jobless clm", "continued claims", "cont jobless"),
     "medium", "Weekly labor read — watched for trend shifts."),
    (("adp",),
     "medium", "Private-payrolls preview ahead of the jobs report."),
    (("consumer confidence", "u mich sentiment", "michigan sentiment", "consumer sentiment",
      "u mich expectations", "u mich conditions"),
     "medium", "Sentiment gauge — signals future spending."),
    (("durable goods",),
     "medium", "Business-investment proxy."),
    (("housing starts", "building permits"),
     "medium", "Housing-sector activity."),
    (("new home sales",),
     "medium", "New-home demand."),
    (("existing home sales",),
     "medium", "Resale-housing demand."),
    (("treasury", "auction", "note auction", "bond auction", "bill auction"),
     "medium", "Treasury auction — gauges demand for U.S. debt; moves yields."),
    (("chicago pmi", "empire state", "philly fed", "philadelphia fed", "dallas fed",
      "kc fed", "richmond fed", "national activity"),
     "medium", "Regional Fed survey — an early read on national PMIs."),
    (("factory orders", "construction spending", "wholesale", "international trade",
      "trade balance", "consumer credit"),
     "low", "Secondary activity gauge."),
    (("case shiller", "caseshiller", "home price"),
     "low", "Home-price trend."),
]


def _classify_econ(name: str):
    """Return (importance, note) for an economic event name."""
    n = (name or "").lower()
    for subs, imp, note in _ECON_RULES:
        if any(s in n for s in subs):
            return imp, note
    return "low", ""


def _us_economic_events(start: date, end: date):
    """Every U.S. event from `start` to `end`, a page of 100 at a time.
    Yahoo returns the LATEST events first, all countries together, and caps a
    page at 100: asked for three weeks it answered with the last day of them,
    China's CPI included (v5.51). The country filter is a field of the same
    query; if yfinance changes under it, whole days are paged instead and
    the other countries dropped here."""
    cals = yf.Calendars()
    pages = []
    try:
        from yfinance.calendars import CalendarQuery
        q = cals._get_startdatetime_operators(str(start), str(end))   # noqa: SLF001
        q = CalendarQuery("and", list(q.operands) + [CalendarQuery("eq", ["country_code", "US"])])
        for i in range(6):
            page = cals._get_data("economic_event", q, limit=100, offset=100 * i, force=True)   # noqa: SLF001
            pages.append(page)
            if page is None or len(page) < 100:
                break
    except Exception as exc:  # noqa: BLE001
        print(f"[econ] filtered query failed, paging by day: {exc}", file=sys.stderr)
        pages = []
        for d in range((end - start).days + 1):
            day = str(start + timedelta(days=d))
            for i in range(3):
                page = cals.get_economic_events_calendar(start=day, end=day + " 23:59", limit=100,
                                                         offset=100 * i, force=True)
                pages.append(page)
                if page is None or len(page) < 100:
                    break
    pages = [p for p in pages if p is not None and not p.empty]
    if not pages:
        return None
    df = pd.concat(pages)
    return df[df["Region"] == "US"]


@_ttl_memoize(20 * 60)
def build_economic_calendar(days: int = 21) -> dict:
    """Upcoming U.S. economic events from yfinance (Reuters-sourced),
    classified into importance tiers with curated market-impact notes.
    Cached 20 min."""
    days = max(1, min(45, days))
    try:
        today = _et_today()
        df = _us_economic_events(today, today + timedelta(days=days))
    except Exception as exc:  # noqa: BLE001
        return {"events": [], "days": days, "error": str(exc)}
    if df is None or df.empty:
        return {"events": [], "days": days, "count": 0}

    events = []
    for name, row in df.iterrows():
        try:
            ts = pd.Timestamp(row.get("Event Time"))
            if ts.tzinfo is None:
                ts = ts.tz_localize("UTC")
            ts_et = ts.tz_convert(_ET) if _ET else ts
            imp, note = _classify_econ(str(name))
            period = row.get("For")
            events.append({
                "event": str(name).replace("*", "").strip(),
                "country": row.get("Region") or "US",
                "date": ts_et.strftime("%Y-%m-%d"),
                "time": ts_et.strftime("%-I:%M %p").lstrip("0"),
                "datetime": ts.isoformat(),
                "period": (str(period) if period == period and period is not None else None),
                "importance": imp,
                "note": note,
                "actual": _mc_float(row.get("Actual")),
                "forecast": _mc_float(row.get("Expected")),
                "previous": _mc_float(row.get("Last")),
                "revised": _mc_float(row.get("Revised")),
            })
        except Exception:
            continue
    events.sort(key=lambda e: e["datetime"])
    return {
        "as_of": (datetime.now(_ET).isoformat() if _ET else datetime.utcnow().isoformat()),
        "days": days,
        "count": len(events),
        "events": events,
        "us_only": True,
    }


# ── Watchlist analyst alerts — background scan (v3.18) ─────────────────────
# The full-watchlist analyst scan can take minutes on a cold cache, which
# blew past Cloudflare's 100-second origin timeout (HTTP 524) when it ran
# inline in the request handler. The handler now serves this snapshot
# instantly; a single daemon thread refreshes it at most every 10 minutes.

_WLA_LOCK = threading.Lock()
_WLA_STATE: dict = {"alerts": [], "scanned_count": 0, "scanned_at": None,
                    "ts": 0.0, "lookback": None, "scanning": False}
_WLA_FRESH_SECS = 600


def _wla_scan(lookback_days: int) -> None:
    """Full watchlist analyst-signal scan; stores results in _WLA_STATE.
    Runs on a daemon thread — never inside a request."""
    alerts = []
    symbols = []
    try:
        wl = _load_watchlist()
        if isinstance(wl, dict):
            raw_syms = wl.get("symbols") or wl.get("tickers") or []
            if isinstance(raw_syms, list):
                for s in raw_syms:
                    if isinstance(s, dict):
                        sym = (s.get("symbol") or s.get("ticker") or "").upper().strip()
                    else:
                        sym = str(s).upper().strip()
                    if sym and sym not in symbols:
                        symbols.append(sym)
        client = _analyst_client.get_client()
        cutoff = (datetime.now() - timedelta(days=lookback_days)).date()
        for sym in symbols:
            try:
                adata = client.get_analyst_data(sym)
                if not adata or not adata.get("data_available"):
                    continue
                v = adata.get("verdict") or {}
                history = adata.get("history") or []
                # Walk recent firm-level changes, not just today flags.
                for h in history[:5]:  # newest first
                    try:
                        hdate_str = h.get("date") or h.get("event_date")
                        if not hdate_str:
                            continue
                        hdate = datetime.fromisoformat(hdate_str.replace("Z", "")).date()
                    except Exception:
                        continue
                    if hdate < cutoff:
                        continue
                    action = (h.get("action") or h.get("event") or "").lower()
                    firm = h.get("firm") or h.get("company") or "an analyst"
                    kind = None
                    if "upgrade" in action or "raised" in action:
                        kind = "upgrade"
                    elif "downgrade" in action or "lowered" in action or "cut" in action:
                        kind = "downgrade"
                    elif "target" in action and ("raise" in action or "increase" in action):
                        kind = "target_raise"
                    elif "target" in action and ("cut" in action or "lower" in action):
                        kind = "target_cut"
                    if not kind:
                        continue
                    alerts.append({
                        "id": f"{sym}|{hdate.strftime('%Y-%m-%d')}|{kind}|{firm}",
                        "symbol": sym,
                        "kind": kind,
                        "date": hdate.strftime("%Y-%m-%d"),
                        "firm": firm,
                        "from_grade": h.get("from_grade") or h.get("from"),
                        "to_grade": h.get("to_grade") or h.get("to"),
                        "fresh": v.get("fresh_upgrade") or v.get("fresh_downgrade") or False,
                    })
            except Exception as exc:  # noqa: BLE001
                _log_warn(sym, "watchlist_alerts.symbol", exc)
        alerts.sort(key=lambda a: a["date"], reverse=True)
        with _WLA_LOCK:
            _WLA_STATE.update({
                "alerts": alerts, "scanned_count": len(symbols),
                "scanned_at": (datetime.now(_ET).isoformat() if _ET
                               else datetime.utcnow().isoformat()),
                "ts": time.time(), "lookback": lookback_days,
            })
    except Exception as exc:  # noqa: BLE001
        _log_warn("*", "watchlist_alerts.scan", exc)
    finally:
        with _WLA_LOCK:
            _WLA_STATE["scanning"] = False


def _watchlist_alerts_snapshot(lookback_days: int) -> dict:
    """Return the latest alert snapshot immediately; kick off a background
    rescan when it is stale (or was built with a different lookback)."""
    with _WLA_LOCK:
        stale = (time.time() - _WLA_STATE["ts"] > _WLA_FRESH_SECS
                 or _WLA_STATE["lookback"] != lookback_days)
        if stale and not _WLA_STATE["scanning"]:
            _WLA_STATE["scanning"] = True
            threading.Thread(target=_wla_scan, args=(lookback_days,),
                             name="wla-scan", daemon=True).start()
        return {"alerts": list(_WLA_STATE["alerts"]),
                "scanned_count": _WLA_STATE["scanned_count"],
                "scanned_at": _WLA_STATE["scanned_at"],
                "scanning": _WLA_STATE["scanning"]}


# ── Expected Move (v3.17) ──────────────────────────────────────────────────
# Options-implied expected move for the selected ticker, per expiration, with
# historical / previous-reading / earnings / day-range / support-resistance
# comparisons and a plain-English summary. Powers the Expected Move card on
# the Trade tab and the EM band drawn on the price chart.

_EM_HIST_PATH = _STABLE_DIR / "em_history.json"
_EM_HIST_LOCK = threading.Lock()

# ── Market Calendar server cache (v3.98) ────────────────────────────────────
# Stale-while-revalidate with a disk mirror: the tab always renders the last
# built calendar instantly (even right after a redeploy), and a background
# thread rebuilds when the copy is older than the freshness window. A
# yesterday-old calendar is perfectly useful — it looks 4-5 weeks out.

_MC_PATH = _STABLE_DIR / "market_calendar.json"
_MC_LOCK = threading.Lock()
_MC_FRESH = {"earnings": 15 * 60, "economic": 30 * 60}
_MC_STATE: dict = {
    "earnings": {"ts": 0.0, "days": None, "payload": None, "refreshing": False},
    "economic": {"ts": 0.0, "days": None, "payload": None, "refreshing": False},
}


def _mc_load_disk() -> None:
    try:
        if _MC_PATH.exists():
            saved = json.loads(_MC_PATH.read_text())
            with _MC_LOCK:
                for kind in ("earnings", "economic"):
                    s = saved.get(kind)
                    if kind == "economic" and not ((s or {}).get("payload") or {}).get("us_only"):
                        continue               # saved before v5.51: other countries' events
                    if s and s.get("payload"):
                        _MC_STATE[kind].update(
                            {"ts": s.get("ts") or 0.0, "days": s.get("days"),
                             "payload": s["payload"]})
    except Exception as exc:  # noqa: BLE001
        print(f"[market_calendar] cache restore failed: {exc}", file=sys.stderr)


def _mc_save_disk() -> None:
    try:
        with _MC_LOCK:
            payload = {k: {"ts": _MC_STATE[k]["ts"], "days": _MC_STATE[k]["days"],
                           "payload": _MC_STATE[k]["payload"]}
                       for k in ("earnings", "economic")}
        tmp = _MC_PATH.with_suffix(".tmp")
        tmp.write_text(_dumps(payload))
        tmp.replace(_MC_PATH)
    except Exception as exc:  # noqa: BLE001
        print(f"[market_calendar] cache persist failed: {exc}", file=sys.stderr)


def _mc_build(kind: str, days: int) -> dict | None:
    fn = build_watchlist_earnings if kind == "earnings" else build_economic_calendar
    res = fn(days)
    ok = isinstance(res, dict) and not res.get("error") and (
        res.get("entries") if kind == "earnings" else res.get("events"))
    if not ok:
        return None
    return res


def _mc_refresh_async(kind: str, days: int) -> None:
    with _MC_LOCK:
        if _MC_STATE[kind]["refreshing"]:
            return
        _MC_STATE[kind]["refreshing"] = True

    def work():
        try:
            res = _mc_build(kind, days)
            if res is not None:
                with _MC_LOCK:
                    _MC_STATE[kind].update({"ts": time.time(), "days": days,
                                            "payload": res})
                _mc_save_disk()
        except Exception as exc:  # noqa: BLE001
            _log_warn(None, f"market_calendar/{kind}.refresh", exc)
        finally:
            with _MC_LOCK:
                _MC_STATE[kind]["refreshing"] = False

    threading.Thread(target=work, daemon=True, name=f"mc-{kind}").start()


def _mc_snapshot(kind: str, days: int) -> dict:
    """Serve the cached calendar instantly; refresh in the background when
    stale (or the requested window grew). Only the very first request ever
    (no cache on disk either) builds synchronously."""
    with _MC_LOCK:
        st = dict(_MC_STATE[kind])
    fresh = _MC_FRESH[kind]
    age = time.time() - (st["ts"] or 0)
    if st["payload"] is not None:
        if age > fresh or (st["days"] or 0) < days:
            _mc_refresh_async(kind, days)
        out = dict(st["payload"])
        out["cache_age_sec"] = int(age)
        out["refreshing"] = bool(_MC_STATE[kind]["refreshing"])
        return out
    res = _mc_build(kind, days)
    if res is not None:
        with _MC_LOCK:
            _MC_STATE[kind].update({"ts": time.time(), "days": days,
                                    "payload": res})
        _mc_save_disk()
        out = dict(res)
        out["cache_age_sec"] = 0
        return out
    # build produced nothing usable — fall through to the raw builder result
    # so the handler's existing error envelope applies
    fn = build_watchlist_earnings if kind == "earnings" else build_economic_calendar
    return fn(days)


_mc_load_disk()

# ── Earnings vol crush (v5.51) ──────────────────────────────────────────────
# What option prices say volatility falls to once the report is out. The old
# card worked through the whole watchlist inside one request, and compared
# price swings before a report with swings after it, the earnings jump
# included: Delta "crushed" -121%. The board knows who reports when, so the
# soonest _CRUSH_MAX reporters are read, one chain each, on a background
# thread, and the answer is kept.

_CRUSH_MAX = 30
_CRUSH_TTL = 2 * 3600.0
_CRUSH_LOCK = threading.Lock()
_CRUSH: dict = {"key": None, "ts": 0.0, "rows": [], "running": False}


def _crush_from_chain(chain: dict, earn: date, today: date) -> dict | None:
    """The volatility left after the report, from two expiries that both span
    it. Each one's total variance is the everyday variance for its days plus
    the same earnings jump, so the difference between them is everyday
    variance alone. None when the quotes can't answer."""
    import premium_edge as _pe
    cfg = _pe.config()[0]
    und = (chain or {}).get("underlying") or {}
    spot = und.get("last") or und.get("bid")
    if not spot:
        return None
    marks = []
    for exp, sides in sorted((chain.get("chains") or {}).items()):
        d = date.fromisoformat(exp[:10])
        # On the report's own day an expiry may be over before the news.
        if d <= earn or (d - earn).days > 75:
            continue
        got = _pe.atm_iv_for_expiry(sides.get("calls"), sides.get("puts"), float(spot), cfg, market_open=False)
        if got:
            marks.append((d, (d - today).days / 365.0, got["iv"]))
    later = [m for m in marks if (m[0] - marks[0][0]).days >= 14] if marks else []
    if not later:
        return None
    (d1, t1, iv1), (_d2, t2, iv2) = marks[0], min(later, key=lambda m: abs((m[0] - marks[0][0]).days - 28))
    base_var = (t2 * iv2 ** 2 - t1 * iv1 ** 2) / (t2 - t1)
    if base_var <= 0:
        return None
    after = min(math.sqrt(base_var), iv1)          # no jump priced: nothing to crush
    jump = math.sqrt(max(0.0, t1 * (iv1 ** 2 - after ** 2)))
    return {"expiry": d1.isoformat(), "iv_now_pct": round(iv1 * 100, 1), "iv_after_pct": round(after * 100, 1),
            "crush_pct": round((1 - after / iv1) * 100, 1),
            "priced_move_pct": round(jump * math.sqrt(2 / math.pi) * 100, 1)}


def _earnings_crush_rows(horizon_days: int) -> list[dict]:
    today, sc = _et_today(), _schwab()
    if sc is None or not _WLTABLE_AVAILABLE:
        return []
    near = []
    for r in (_wltable.get_board() or {}).get("rows") or []:
        try:
            earn = date.fromisoformat(str(r.get("next_earnings"))[:10])
        except ValueError:
            continue
        if r.get("symbol") and 0 <= (earn - today).days <= horizon_days:
            near.append((earn, r["symbol"]))
    rows = []
    for earn, sym in sorted(near)[:_CRUSH_MAX]:
        try:
            chain = sc.get_option_chain(sym, earn.isoformat(), 10, (earn + timedelta(days=75)).isoformat())
            got = _crush_from_chain(chain, earn, today) if chain else None
            if got:
                rows.append({"symbol": sym, "next_earnings": earn.isoformat(),
                             "days_to_earnings": (earn - today).days, **got})
        except Exception as exc:  # noqa: BLE001
            _log_warn(sym, "earnings_iv_crush.symbol", exc)
    return rows


def _earnings_crush(horizon_days: int) -> dict:
    """The kept answer at once; a stale or missing one is rebuilt behind it."""
    key = horizon_days
    with _CRUSH_LOCK:
        same = _CRUSH["key"] == key
        due = not same or time.time() - _CRUSH["ts"] > _CRUSH_TTL
        start = due and not _CRUSH["running"] and not os.environ.get("JERRY_NO_NET")
        if start:
            _CRUSH["running"] = True
        out = {"rows": _CRUSH["rows"] if same else [], "horizon_days": horizon_days,
               "as_of": _CRUSH["ts"] if same else None, "building": _CRUSH["running"]}

    def work():
        try:
            rows = _earnings_crush_rows(horizon_days)
            with _CRUSH_LOCK:
                # Nothing at all is asked again in half an hour, and until
                # then the last good rows stand, less the reports now past.
                kept = [r for r in _CRUSH["rows"] if _CRUSH["key"] == key
                        and r["next_earnings"] >= _et_today().isoformat()]
                _CRUSH.update(key=key, rows=rows or kept,
                              ts=time.time() if rows else time.time() - _CRUSH_TTL + 1800)
        except Exception as exc:  # noqa: BLE001
            _log_warn("*", "earnings_iv_crush", exc)
        finally:
            with _CRUSH_LOCK:
                _CRUSH["running"] = False
    if start:
        threading.Thread(target=work, daemon=True, name="earnings-crush").start()
    return out


# ── "Scan all" orchestrator (v3.98) ─────────────────────────────────────────
# One button instead of five: runs the board scanners SEQUENTIALLY (one
# trigger at a time, waiting for each to finish) so there is never a burst
# of provider calls, and SKIPS any board whose last scan is still fresh —
# fewer API calls than clicking the buttons by hand, never more. Per-scan
# freshness windows: intraday movers go stale in minutes; daily-bar scans
# are good for hours; the ~15-minute analyst sweep already reruns itself
# every morning at 8 ET, so it only rescans here when a day has passed.

_SCANALL_LOCK = threading.Lock()
_SCANALL_STATE: dict = {"running": False, "queue": [], "started": None,
                        "finished": None}
_SCANALL_TTL = {"movers": 10 * 60, "range_scan": 6 * 3600,
                "trend": 6 * 3600, "ivrank": 6 * 3600,
                "analyst": 20 * 3600}


def _scanall_specs() -> list[dict]:
    """The board scanners this orchestrator drives, in run order (cheap and
    intraday-sensitive first, the long analyst sweep last)."""
    specs = []
    if _MOVERS_AVAILABLE and _movers is not None:
        specs.append({"key": "movers", "label": "Movers",
                      "trigger": lambda syms: _movers.trigger_scan(syms),
                      "status": lambda: (_movers.get_board() or {}).get("status") or {}})
    if _RANGESCAN_AVAILABLE and _rangescan is not None:
        specs.append({"key": "range_scan", "label": "Weekly range",
                      "trigger": lambda syms: _rangescan.trigger_scan(syms),
                      "status": lambda: (_rangescan.get_board() or {}).get("status") or {}})
    if _TREND_AVAILABLE and _trend is not None:
        specs.append({"key": "trend", "label": "Trend",
                      "trigger": lambda syms: _trend.trigger_scan(syms),
                      "status": lambda: (_trend.get_board() or {}).get("status") or {}})
    if _IVRANK_AVAILABLE and _ivrank is not None:
        specs.append({"key": "ivrank", "label": "HV Rank",
                      "trigger": lambda syms: _ivrank.trigger_scan(syms),
                      "status": lambda: (_ivrank.get_board() or {}).get("status") or {}})
    if _ANALYST_BOARD_AVAILABLE and _analyst_board is not None:
        specs.append({"key": "analyst", "label": "Analyst calls",
                      "trigger": lambda syms: _analyst_board.trigger_scan(syms, 2),
                      "status": lambda: (_analyst_board.get_board() or {}).get("status") or {}})
    return specs


def _scanall_age(status: dict) -> float | None:
    ls = status.get("last_scan")
    if not ls:
        return None
    try:
        dt = datetime.fromisoformat(str(ls).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds())
    except Exception:  # noqa: BLE001
        return None


def _scanall_worker(syms: list[str], force: bool) -> None:
    try:
        for spec in _scanall_specs():
            key = spec["key"]

            def set_state(state, extra=None):
                with _SCANALL_LOCK:
                    for q in _SCANALL_STATE["queue"]:
                        if q["key"] == key:
                            q["state"] = state
                            if extra:
                                q.update(extra)

            try:
                status = spec["status"]()
                age = _scanall_age(status)
                if status.get("scanning"):
                    set_state("running", {"note": "already scanning — waiting"})
                elif not force and age is not None and age < _SCANALL_TTL[key]:
                    set_state("skipped",
                              {"note": f"fresh ({int(age // 60)}m old)"})
                    continue
                else:
                    set_state("running")
                    res = spec["trigger"](syms)
                    if not (res or {}).get("started") and not spec["status"]().get("scanning"):
                        set_state("error", {"note": (res or {}).get("reason") or "did not start"})
                        continue
                # wait for this board to finish before the next one starts —
                # sequential by design, so provider budgets are never burst
                deadline = time.time() + 30 * 60
                while time.time() < deadline:
                    if not spec["status"]().get("scanning"):
                        break
                    time.sleep(2.0)
                set_state("done" if time.time() < deadline else "error",
                          None if time.time() < deadline else {"note": "timed out"})
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, f"scan_all/{key}", exc)
                set_state("error", {"note": str(exc)})
    finally:
        with _SCANALL_LOCK:
            _SCANALL_STATE["running"] = False
            _SCANALL_STATE["finished"] = datetime.now(timezone.utc).isoformat()


def scanall_start(syms: list[str], force: bool = False) -> dict:
    if os.environ.get("JERRY_NO_NET") == "1":
        return {"started": False, "reason": "network disabled (JERRY_NO_NET)"}
    claimed = False
    with _SCANALL_LOCK:
        if not _SCANALL_STATE["running"]:
            claimed = True
            _SCANALL_STATE.update({
                "running": True, "finished": None,
                "started": datetime.now(timezone.utc).isoformat(),
                "queue": [{"key": s["key"], "label": s["label"], "state": "pending"}
                          for s in _scanall_specs()],
            })
    # scanall_status() re-acquires the (non-reentrant) lock — call it only
    # after the with-block above has released it.
    if not claimed:
        return {"started": False, "reason": "already running",
                **scanall_status()}
    threading.Thread(target=_scanall_worker, args=(syms, force),
                     daemon=True, name="scan-all").start()
    return {"started": True, **scanall_status()}


def scanall_status() -> dict:
    # timestamps are *_at so they never collide with the boolean "started"
    # flag in scanall_start's response envelope
    with _SCANALL_LOCK:
        return {"running": _SCANALL_STATE["running"],
                "started_at": _SCANALL_STATE["started"],
                "finished_at": _SCANALL_STATE["finished"],
                "queue": [dict(q) for q in _SCANALL_STATE["queue"]]}


def _em_history_prev_and_save(symbol: str, expiry: str, snap: dict) -> dict | None:
    """Return the most recent stored EM snapshot for (symbol, expiry) and then
    persist the current one. Keeps the last 30 snapshots per key so the card
    can show how the market's pricing of the move is drifting. Best-effort —
    returns None on any storage problem."""
    key = f"{symbol}|{expiry}"
    prev = None
    try:
        with _EM_HIST_LOCK:
            data = {}
            try:
                if _EM_HIST_PATH.exists():
                    data = json.loads(_EM_HIST_PATH.read_text()) or {}
            except Exception:
                data = {}
            lst = data.get(key) or []
            # Previous reading = last snapshot at least 30 minutes older than
            # this one, so rapid refreshes don't compare a reading to itself.
            for r in reversed(lst):
                try:
                    if snap["ts"] - float(r.get("ts") or 0) >= 1800:
                        prev = r
                        break
                except (TypeError, ValueError):
                    continue
            lst.append(snap)
            data[key] = lst[-30:]
            # Age out keys for expired expirations to keep the file small.
            today = date.today().isoformat()
            data = {k: v for k, v in data.items()
                    if k.split("|")[-1] >= today or k == key}
            tmp = _EM_HIST_PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, separators=(",", ":")))
            tmp.replace(_EM_HIST_PATH)
    except Exception as exc:  # noqa: BLE001
        print(f"[expected_move] history store failed: {exc}", file=sys.stderr)
    return prev


def _em_pivot_levels(bars: list, spot: float) -> dict:
    """Support/resistance from daily-bar pivots: a pivot high/low is the
    extreme of a ±3-bar window; nearby pivots (within 1%) are clustered and
    counted as touches. Returns the 2 nearest levels above (resistance) and
    below (support) the current price."""
    out = {"support": [], "resistance": []}
    if not bars or not spot:
        return out
    win = bars[-180:]
    piv = []  # (price, date, kind)
    for i in range(3, len(win) - 3):
        hi = win[i].get("high")
        lo = win[i].get("low")
        if hi is not None and hi == max((win[j].get("high") or 0) for j in range(i - 3, i + 4)):
            piv.append((float(hi), str(win[i].get("date") or "")[:10], "R"))
        if lo is not None and lo == min((win[j].get("low") or float("inf")) for j in range(i - 3, i + 4)):
            piv.append((float(lo), str(win[i].get("date") or "")[:10], "S"))
    # Cluster within 1% — a level touched many times matters more.
    piv.sort(key=lambda p: p[0])
    clusters = []
    for price, d, _kind in piv:
        if clusters and abs(price - clusters[-1]["price"]) / clusters[-1]["price"] <= 0.01:
            c = clusters[-1]
            c["touches"] += 1
            c["price"] = (c["price"] * (c["touches"] - 1) + price) / c["touches"]
            c["last_date"] = max(c["last_date"], d)
        else:
            clusters.append({"price": price, "touches": 1, "last_date": d})
    res = sorted([c for c in clusters if c["price"] > spot * 1.002], key=lambda c: c["price"])
    sup = sorted([c for c in clusters if c["price"] < spot * 0.998], key=lambda c: -c["price"])
    fmt = lambda c: {"price": round(c["price"], 2), "touches": c["touches"], "last_date": c["last_date"]}
    out["resistance"] = [fmt(c) for c in res[:2]]
    out["support"] = [fmt(c) for c in sup[:2]]
    return out


def _third_friday(d: date) -> bool:
    """Is `d` a monthly expiry: the third Friday, or the Thursday before a
    holiday one (2027-06-17)?"""
    import market_calendar as _mktcal
    return _mktcal.is_weekly_expiry(d) and 15 <= _mktcal.expiry_friday(d).day <= 21


# Last GOOD payload per (symbol, expiry-param). Overnight and during upstream
# hiccups a single failed rebuild used to flash the card into an error state
# for a minute ("keeps disappearing") — now a failure serves the previous
# good payload marked stale instead.
_EM_LASTGOOD: dict = {}
_EM_LASTGOOD_LOCK = threading.Lock()


def _em_fail(symbol: str, expiry: str, reason: str) -> dict:
    with _EM_LASTGOOD_LOCK:
        prev = _EM_LASTGOOD.get((symbol, expiry))
    if prev:
        out = dict(prev)
        out["stale"] = True
        out["stale_reason"] = reason
        return out
    return {"symbol": symbol, "error": reason}


@_ttl_memoize(60)
def build_expected_move(symbol: str, expiry: str = "") -> dict:
    """Everything the Expected Move card needs in one payload: the implied
    move for the chosen expiration (ATM straddle, IV fallback), an expiration
    menu (weeklies / monthly / earnings), comparisons vs the stock's own
    realized behavior, and a summary a trader can act on in seconds."""
    symbol = symbol.upper().strip()
    out: dict = {"symbol": symbol}
    sc = _schwab()
    if sc is None:
        return _em_fail(symbol, expiry, "Schwab not connected")

    # ── Quote: spot + today's range ─────────────────────────────────────
    spot = day_high = day_low = prev_close = None
    try:
        q = sc.get_quote(symbol) or {}
        # Overnight the extended "last" can be missing — fall back through
        # the regular-session print and prior close so the card never dies.
        spot = q.get("last") or q.get("regular_last") or q.get("close_prev")
        day_high = q.get("high")
        day_low = q.get("low")
        prev_close = q.get("close_prev")
    except Exception:
        pass

    # ── Chain + expiration menu ─────────────────────────────────────────
    try:
        full = sc.get_option_chain(symbol) or {}
    except Exception:
        full = {}
    if not spot:
        spot = (full.get("underlying") or {}).get("last")
    if not spot:
        return _em_fail(symbol, expiry, "no quote available")
    spot = float(spot)

    today = date.today()
    exps = []
    for e in (full.get("expirations") or []):
        try:
            ed = date.fromisoformat(str(e)[:10])
        except (TypeError, ValueError):
            continue
        if today <= ed <= today + timedelta(days=75):
            exps.append(ed)
    exps.sort()
    if not exps:
        return _em_fail(symbol, expiry, "no listed expirations within 75 days")

    # Earnings date from the scanned watchlist board (free — already there).
    next_earnings = None
    try:
        if _WLTABLE_AVAILABLE and _wltable is not None:
            for r in ((_wltable.get_board() or {}).get("rows") or []):
                if str(r.get("symbol") or "").upper() == symbol:
                    next_earnings = r.get("next_earnings")
                    break
    except Exception:
        pass
    earn_date = None
    if next_earnings:
        try:
            ed = date.fromisoformat(str(next_earnings)[:10])
            if today <= ed <= today + timedelta(days=60):
                earn_date = ed
        except (TypeError, ValueError):
            pass

    monthly = next((e for e in exps if _third_friday(e)), None)
    earn_exp = next((e for e in exps if earn_date and e >= earn_date), None) if earn_date else None
    menu = []
    for i, e in enumerate(exps[:10]):
        menu.append({
            "date": e.isoformat(),
            "dte": (e - today).days,
            "nearest": i == 0,
            "next_weekly": i == 1,
            "monthly": e == monthly,
            "earnings": e == earn_exp,
        })

    # Selected expiry: explicit param if listed, else the nearest.
    sel = exps[0]
    if expiry:
        try:
            want = date.fromisoformat(str(expiry)[:10])
            if want in exps:
                sel = want
        except (TypeError, ValueError):
            pass
    sel_str = sel.isoformat()
    dte = max((sel - today).days, 0)

    # ── ATM straddle → expected move ────────────────────────────────────
    chain = (full.get("chains") or {}).get(sel_str) or {}
    calls = chain.get("calls") or []
    puts = chain.get("puts") or []

    def mid(row):
        b = float(row.get("bid") or 0)
        a = float(row.get("ask") or 0)
        if b > 0 and a > 0:
            return (b + a) / 2.0
        l = float(row.get("last") or 0)
        return l if l > 0 else 0.0

    # ── Two DISTINCT move measures (v3.64 vocabulary fix) ───────────────
    # "ATM straddle" = current call+put mid premium (≈1.25σ under BS) and
    # "1σ (IV)" = S·σ·√t are different quantities. Both are computed when
    # available and returned separately; the card's headline uses the
    # straddle when quotes exist, ALWAYS labeled with its method — never a
    # silent semantic substitution.
    straddle_d = None
    one_sigma_d = None
    atm_iv = None
    atm_strike = None
    if calls and puts:
        atm_call = min(calls, key=lambda r: abs((r.get("strike") or 0) - spot))
        atm_put = min(puts, key=lambda r: abs((r.get("strike") or 0) - spot))
        atm_strike = atm_call.get("strike")
        ivs = [float(r["iv"]) for r in (atm_call, atm_put) if r.get("iv")]
        atm_iv = sum(ivs) / len(ivs) if ivs else None
        c_px, p_px = mid(atm_call), mid(atm_put)
        if c_px > 0 and p_px > 0:
            straddle_d = c_px + p_px
    if atm_iv:
        one_sigma_d = one_sigma_move(spot, atm_iv, max(dte, 0.5))
    if straddle_d is not None:
        em_d, method, method_label = straddle_d, "atm_straddle", "ATM straddle"
    elif one_sigma_d is not None:
        em_d, method, method_label = one_sigma_d, "one_sigma_iv", "1σ (IV·√t)"
    else:
        return _em_fail(symbol, expiry, f"no usable option quotes for {sel_str}")
    em_pct = em_d / spot * 100.0
    upper, lower = spot + em_d, spot - em_d

    # ── History: avg actual move over the same horizon + realized vol ───
    avg_actual = None
    n_windows = 0
    hv20 = None
    hv_pctile = None
    try:
        bars = sc.get_price_history(symbol, days=400) or []
    except Exception:
        bars = []
    closes = [float(b["close"]) for b in bars if b.get("close")]
    if len(closes) >= 60:
        n_td = max(1, round(dte * 5 / 7))  # calendar DTE → trading days
        moves = []
        for i in range(max(0, len(closes) - 252 - n_td), len(closes) - n_td):
            c0, c1 = closes[i], closes[i + n_td]
            if c0 > 0:
                moves.append(abs(c1 / c0 - 1) * 100.0)
        if moves:
            avg_actual = sum(moves) / len(moves)
            n_windows = len(moves)
        # HV20 series → where does today's realized vol sit in its 1y range?
        rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes)) if closes[i - 1] > 0]
        hvs = []
        for i in range(20, len(rets) + 1):
            w = rets[i - 20:i]
            m = sum(w) / 20
            var = sum((x - m) ** 2 for x in w) / 19
            hvs.append(math.sqrt(var) * math.sqrt(252) * 100.0)
        if hvs:
            hv20 = hvs[-1]
            rk = rank_and_percentile(hvs[-252:], hv20)
            hv_pctile = rk["percentile"] if rk else None

    # ── Previous EM reading (persisted across restarts on /data) ────────
    now_ts = time.time()
    prev = _em_history_prev_and_save(symbol, sel_str, {
        "ts": now_ts, "date": today.isoformat(),
        "em_pct": round(em_pct, 2), "em_dollars": round(em_d, 2),
        "spot": round(spot, 2),
    })

    # ── Post-earnings average move (only when earnings are in play) ─────
    post_earn_avg = None
    days_to_earn = (earn_date - today).days if earn_date else None
    if earn_date and days_to_earn is not None and days_to_earn <= 45:
        try:
            lad = build_earnings_ladder(symbol)
            if isinstance(lad, dict):
                post_earn_avg = (lad.get("summary") or {}).get("avg_realized")
        except Exception:
            pass

    # ── Support / resistance pivots ─────────────────────────────────────
    levels = _em_pivot_levels(bars, spot)

    # ── IV rank vs the symbol's own stored IV30 history (true IV rank —
    # needs ≥20 stored daily snapshots; iv_rank_days says how many) ─────
    iv_rank = iv_pct = None
    iv_rank_days = 0
    try:
        rank = _iv30_rank(symbol)
        iv_rank, iv_pct = rank.get("iv_rank"), rank.get("iv_pct")
        iv_rank_days = rank.get("iv_rank_days") or 0
    except Exception:
        pass

    # ── Summary verdicts ────────────────────────────────────────────────
    remaining_up = upper - spot if spot < upper else 0.0
    remaining_down = spot - lower if spot > lower else 0.0
    band_pos = (spot - lower) / (upper - lower) * 100.0 if upper > lower else 50.0
    today_move = abs(spot - prev_close) if prev_close else None
    used_pct = (today_move / em_d * 100.0) if (today_move is not None and em_d > 0) else None
    em_vs_hist = (em_pct / avg_actual) if (avg_actual and avg_actual > 0) else None
    iv_vs_hv = (atm_iv * 100.0 / hv20) if (atm_iv and hv20 and hv20 > 0) else None
    rr_up = (remaining_up / remaining_down) if remaining_down > 0.01 else None

    if em_vs_hist is None:
        size_verdict = "unknown"
    elif em_vs_hist >= 1.35:
        size_verdict = "unusually large"
    elif em_vs_hist >= 1.15:
        size_verdict = "large"
    elif em_vs_hist <= 0.65:
        size_verdict = "unusually small"
    elif em_vs_hist <= 0.85:
        size_verdict = "small"
    else:
        size_verdict = "in line"

    if iv_vs_hv is None and iv_rank is None:
        vol_state = "unknown"
    elif (iv_vs_hv or 0) >= 1.25 or (iv_rank or 0) >= 70:
        vol_state = "elevated"
    elif (iv_vs_hv or 99) <= 0.85 and (iv_rank is None or iv_rank <= 35):
        vol_state = "subdued"
    else:
        vol_state = "normal"

    bits = [f"Options price a ±{em_pct:.1f}% move by {sel.strftime('%b %-d') if os.name != 'nt' else sel.strftime('%b %d')}"]
    if size_verdict not in ("unknown", "in line"):
        bits.append(f"{size_verdict} vs the stock's typical {dte}-day move")
    if used_pct is not None and used_pct >= 70:
        bits.append(f"today already used {used_pct:.0f}% of it")
    if vol_state == "elevated":
        bits.append("vol is priced rich — favors premium selling")
    elif vol_state == "subdued":
        bits.append("vol is priced cheap — favors buying options")
    headline = "; ".join(bits) + "."

    payload = {
        "symbol": symbol,
        "as_of": (datetime.now(_ET).isoformat() if _ET else datetime.utcnow().isoformat()),
        "spot": round(spot, 2),
        "prev_close": prev_close,
        "day_high": day_high,
        "day_low": day_low,
        "expiry": sel_str,
        "dte": dte,
        "expirations": menu,
        "em": {
            "dollars": round(em_d, 2),
            "pct": round(em_pct, 2),
            "upper": round(upper, 2),
            "lower": round(lower, 2),
            "iv": round(atm_iv, 4) if atm_iv else None,
            "atm_strike": atm_strike,
            "method": method,                 # "atm_straddle" | "one_sigma_iv"
            "method_label": method_label,     # display vocabulary (v3.64)
            # Both measures, separately named — never interchangeable:
            "straddle_dollars": round(straddle_d, 2) if straddle_d is not None else None,
            "straddle_pct": round(straddle_d / spot * 100.0, 2) if straddle_d is not None else None,
            "one_sigma_dollars": round(one_sigma_d, 2) if one_sigma_d is not None else None,
            "one_sigma_pct": round(one_sigma_d / spot * 100.0, 2) if one_sigma_d is not None else None,
        },
        "compare": {
            "avg_actual_pct": round(avg_actual, 2) if avg_actual is not None else None,
            "avg_actual_windows": n_windows,
            "em_vs_hist": round(em_vs_hist, 2) if em_vs_hist is not None else None,
            "prev": prev,
            "post_earnings_avg_pct": post_earn_avg,
            "next_earnings": earn_date.isoformat() if earn_date else None,
            "days_to_earnings": days_to_earn,
            "hv20": round(hv20, 1) if hv20 is not None else None,
            "hv_percentile": round(hv_pctile, 0) if hv_pctile is not None else None,
            "iv_vs_hv": round(iv_vs_hv, 2) if iv_vs_hv is not None else None,
            "iv_rank": iv_rank,
            "iv_pct": iv_pct,
            "iv_rank_days": iv_rank_days,
        },
        "levels": levels,
        "summary": {
            "size_verdict": size_verdict,
            "vol_state": vol_state,
            "used_pct": round(used_pct, 0) if used_pct is not None else None,
            "band_position_pct": round(band_pos, 0),
            "remaining_up": round(remaining_up, 2),
            "remaining_up_pct": round(remaining_up / spot * 100.0, 2),
            "remaining_down": round(remaining_down, 2),
            "remaining_down_pct": round(remaining_down / spot * 100.0, 2),
            "rr_up": round(rr_up, 2) if rr_up is not None else None,
            "headline": headline,
        },
    }
    # Remember the good payload under both the requested param and the
    # resolved date, so a later transient failure serves this instead of
    # flashing the card into an error state.
    with _EM_LASTGOOD_LOCK:
        _EM_LASTGOOD[(symbol, expiry)] = payload
        _EM_LASTGOOD[(symbol, sel_str)] = payload
    return payload


def build_watchlist_analyst() -> dict:
    """Fresh analyst actions (upgrades/downgrades/initiations/reiterations/
    PT changes) for watchlist symbols, drawn from the morning analyst-board
    scan. Returns the full action rows for the Watchlist tab's Analyst Action
    section plus a compact per-symbol summary for the in-table badge."""
    today = (datetime.now(_ET).date().isoformat() if _ET
             else datetime.utcnow().date().isoformat())

    # Watchlist symbol set.
    wlset = set()
    try:
        wl = _load_watchlist()
        for s in (wl.get("symbols") or []):
            sym = (s.get("symbol") if isinstance(s, dict) else str(s)) or ""
            sym = sym.upper().strip()
            if sym:
                wlset.add(sym)
    except Exception:
        pass

    # Analyst board (scored actions) + scan status.
    board = {}
    if _ANALYST_BOARD_AVAILABLE and _analyst_board is not None:
        try:
            board = _analyst_board.get_board() or {}
        except Exception:
            board = {}
    status = board.get("status") or {}
    detected_at = status.get("last_scan")
    all_actions = board.get("actions") or []

    # Current price + company from the watchlist board for upside math.
    px, comp = {}, {}
    if _WLTABLE_AVAILABLE and _wltable is not None:
        try:
            for r in ((_wltable.get_board() or {}).get("rows") or []):
                s = str(r.get("symbol") or "").upper()
                if s:
                    if r.get("last") is not None:
                        px[s] = r.get("last")
                    comp[s] = r.get("company")
        except Exception:
            pass

    # Schwab quote fallback for action symbols the board hasn't priced/named
    # yet (it scans incrementally, so price OR company would otherwise be blank
    # mid-scan). Schwab quotes carry the company name in "name" (reference
    # description), so this backfills both in one batched call.
    def _in_scope(sym):
        return sym and (not wlset or sym in wlset)

    need_meta = set()
    for a in all_actions:
        s = str(a.get("ticker") or "").upper()
        if not _in_scope(s):
            continue
        # Need a Schwab lookup if the price is missing, or the company name is
        # missing from BOTH the board cache and this action itself.
        if px.get(s) is None or (not comp.get(s) and not a.get("company")):
            need_meta.add(s)
    need_meta = sorted(need_meta)
    if need_meta:
        try:
            sc = _schwab()
            if sc is not None:
                for i in range(0, len(need_meta), 25):
                    quotes = sc.get_quotes(need_meta[i:i + 25]) or {}
                    for s, qq in quotes.items():
                        if not qq:
                            continue
                        su = str(s).upper()
                        if qq.get("last") is not None and px.get(su) is None:
                            px[su] = qq.get("last")
                        if qq.get("name") and not comp.get(su):
                            comp[su] = qq.get("name")
        except Exception:
            pass

    actions = []
    for a in all_actions:
        sym = str(a.get("ticker") or "").upper()
        if not sym or (wlset and sym not in wlset):
            continue
        adate = str(a.get("date") or "")[:10]
        new_t = a.get("new_target")
        cur = px.get(sym)
        upside = None
        try:
            if new_t and cur:
                upside = round((float(new_t) - float(cur)) / float(cur) * 100.0, 1)
        except (TypeError, ValueError, ZeroDivisionError):
            upside = None
        actions.append({
            "symbol": sym,
            "company": a.get("company") or comp.get(sym) or sym,
            "action_date": adate,
            "time_et": a.get("time_et"),
            "analyst": a.get("analyst"),
            "firm": a.get("firm") or "—",
            "action_type": a.get("action_class"),
            "direction": a.get("direction"),
            "rating_from": a.get("prior_grade"),
            "rating_to": a.get("new_grade"),
            "prev_target": a.get("prior_target"),
            "new_target": new_t,
            "target_change_pct": a.get("target_change_pct"),
            "current_price": cur,
            "upside_pct": upside,
            "impact_score": a.get("score"),
            "importance": a.get("importance"),
            "multi_count": a.get("multi_count", 1),
            "source": a.get("source") or "analyst",
            "reasons": a.get("reasons") or [],
            "fresh_today": adate == today,
        })

    # Sort: today's first, then by impact score.
    actions.sort(key=lambda r: (0 if r["fresh_today"] else 1, -(r["impact_score"] or 0)))

    # Compact per-symbol summary for the in-table badge (best action wins).
    by_symbol = {}
    for r in actions:
        s = r["symbol"]
        cur = by_symbol.get(s)
        if cur is None:
            by_symbol[s] = {
                "count": 1,
                "fresh_today": r["fresh_today"],
                "direction": r["direction"],
                "action_type": r["action_type"],
                "score": r["impact_score"],
                "importance": r["importance"],
            }
        else:
            cur["count"] += 1
            cur["fresh_today"] = cur["fresh_today"] or r["fresh_today"]
            if (r["impact_score"] or 0) > (cur["score"] or 0):
                cur.update({"direction": r["direction"], "action_type": r["action_type"],
                            "score": r["impact_score"], "importance": r["importance"]})

    return {
        "as_of": (datetime.now(_ET).isoformat() if _ET else datetime.utcnow().isoformat()),
        "detected_at": detected_at,
        "scanning": bool(status.get("scanning")),
        # The fast lane: when Unusual Whales was last folded in, so the
        # section can say "live · 11:30 ET" instead of only the 8 AM sweep.
        "fast_lane": status.get("fast_lane"),
        "count": len(actions),
        "actions": actions,
        "by_symbol": by_symbol,
    }


# Serialized-response cache for heavy, versioned endpoints (the watchlist
# board). Keyed by ETag; holds the encoded (and gzipped) body so a board that
# hasn't changed is serialized ONCE per scan-publish instead of once per poll
# per component. Tiny (few entries), evicted oldest-first.
_JSON_BODY_CACHE: dict = {}


class _CountingReader:
    """The connection's reader, counting what a request's body gave up."""

    def __init__(self, raw):
        self._raw = raw
        self.count = 0

    def read(self, *args):
        data = self._raw.read(*args)
        self.count += len(data)
        return data

    def __getattr__(self, name):
        return getattr(self._raw, name)


class DashboardHandler(SimpleHTTPRequestHandler):
    # HTTP/1.1 → connection keep-alive. Every JSON path sets Content-Length
    # (verified across all 28 raw writers), so persistent connections are safe.
    # The frontend polls a dozen endpoints on timers; reusing sockets removes a
    # TCP+TLS handshake from every single poll.
    protocol_version = "HTTP/1.1"
    weeks = 12
    friday_baseline = False

    # Register MIME types not in the default SimpleHTTPRequestHandler map.
    # .webmanifest must serve as application/manifest+json or browsers
    # will not parse it and PWA install prompts will be missing the icon
    # set. (v1.18)
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map,
                      ".webmanifest": "application/manifest+json"}

    def _allowed_origin(self):
        # v3.64 security default: NO cross-origin access unless an origin is
        # explicitly configured. The standard deployment is same-origin (the
        # same server serves both the page and the API), which needs no CORS
        # at all. Set ALLOWED_ORIGIN to a specific origin (or "*" if you
        # really mean it) to allow a separate frontend host.
        return os.environ.get("ALLOWED_ORIGIN", "").strip() or None

    def _cors_headers(self):
        origin = self._allowed_origin()
        if origin is None:
            return  # same-origin only — browsers block cross-origin reads
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Headers", "X-API-Key, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, PUT, OPTIONS")

    def handle_one_request(self):  # noqa: N802
        """Wrap every request with wall clock timing (v1.39). The log
        line lands in server.log via _request_log for /api paths only,
        so static asset noise stays out."""
        self._last_status = None
        self._body_len = 0
        super().handle_one_request()
        try:
            path = getattr(self, "path", "") or ""
            if path.startswith("/api/") and self._last_status is not None:
                _request_log(getattr(self, "command", "?"), path.split("?")[0],
                             self._last_status, (time.time() - self._t0) * 1000.0)
        except Exception:
            pass
        # A reply can go out before the body was read (wrong key, no such
        # route). Read past it, or the next request on this connection starts
        # in the middle of it (v5.51).
        left = self._body_left()
        while left > 0 and not self.close_connection:
            if not self.rfile.read(min(left, 65536)):
                self.close_connection = True
            left = self._body_left()

    # Nothing the app accepts is longer; past this the connection is closed.
    _BODY_SKIP_MAX = 2_000_000

    def setup(self):
        super().setup()
        self.rfile = _CountingReader(self.rfile)

    def _body_left(self) -> int:
        return getattr(self, "_body_len", 0) - self.rfile.count

    def send_response(self, code, message=None):  # noqa: N802
        self._last_status = code
        super().send_response(code, message)

    def _send_json(self, obj, status: int = 200, no_store: bool = False,
                   etag: str | None = None, **dump_kwargs):
        """Serialize obj and write a complete JSON response, replacing the
        hand rolled send_response boilerplate that was copy pasted across
        every endpoint (v1.38 cleanup).

        Perf additions (v3.07):
        - gzip when the client accepts it and the body clears ~1KB — the big
          boards compress ~10:1, which matters on mobile and cuts egress.
        - Optional etag: sets ETag + Cache-Control: no-cache, answers a
          matching If-None-Match with an empty 304 (the browser then serves
          its cached body transparently — zero frontend changes needed), and
          caches the encoded/gzipped body so an unchanged board is serialized
          once per version instead of once per poll per component."""
        if etag:
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-cache")
                self._cors_headers()
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            cached = _JSON_BODY_CACHE.get(etag)
            if cached is None:
                raw = _dumps(obj, **dump_kwargs).encode("utf-8")
                gz = _gzip.compress(raw, 5) if len(raw) > 1024 else None
                cached = (raw, gz)
                if len(_JSON_BODY_CACHE) >= 8:      # tiny LRU-ish eviction
                    _JSON_BODY_CACHE.pop(next(iter(_JSON_BODY_CACHE)))
                _JSON_BODY_CACHE[etag] = cached
            raw, gz = cached
        else:
            raw = _dumps(obj, **dump_kwargs).encode("utf-8")
            gz = _gzip.compress(raw, 5) if len(raw) > 1024 else None
        accepts_gz = "gzip" in (self.headers.get("Accept-Encoding") or "")
        body = gz if (gz is not None and accepts_gz) else raw
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if gz is not None:
            self.send_header("Vary", "Accept-Encoding")
        if gz is not None and accepts_gz:
            self.send_header("Content-Encoding", "gzip")
        if no_store:
            self.send_header("Cache-Control", "no-store")
        if etag:
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
        self._cors_headers()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ── The Railway back door (v5.49) ──────────────────────────────────
    # Cloudflare Access guards the dashboard's own domain, but the Railway
    # address served the page, and config.js with the API key in it, to
    # anyone who asked it directly. With ORIGIN_SECRET set, a request is
    # served only if it carries that value in X-Origin-Secret, which a
    # Cloudflare Transform Rule adds to the traffic it forwards (after
    # Access has let it through). Unset, nothing changes: local use and the
    # tests run without it. Checked in parse_request, so it comes before
    # every method, static file and API route alike. No exemption by client
    # address: behind Railway's proxy every request comes from the proxy,
    # and a forwarded-for header is whatever the sender wrote.
    # Comma-separated values are all accepted, so the secret can be rotated
    # without a gap (OPERATIONS.md).
    _ORIGIN_HEADER = "X-Origin-Secret"
    # Railway's health check cannot carry the secret. It gets "ok", and
    # nothing about the app, for GET or HEAD on exactly this path.
    _HEALTH_PATH = "/healthz"

    @staticmethod
    def _origin_secrets() -> list[bytes]:
        raw = os.environ.get("ORIGIN_SECRET", "")
        return [v.strip().encode("utf-8") for v in raw.split(",") if v.strip()]

    def _origin_ok(self) -> bool:
        secrets = self._origin_secrets()
        if not secrets:
            return True
        if (self.command in ("GET", "HEAD")
                and urllib.parse.urlsplit(self.path).path == self._HEALTH_PATH):
            return True
        got = (self.headers.get(self._ORIGIN_HEADER) or "").strip().encode("utf-8", "replace")
        # Every value is compared, so the time taken says nothing about
        # which one, or how much of it, matched.
        ok = False
        for want in secrets:
            ok = hmac.compare_digest(got, want) or ok
        return ok

    def parse_request(self):  # noqa: D401
        self._t0 = time.time()            # the request is here; idle time is not its own
        if not super().parse_request():
            return False
        self.rfile.count = 0
        try:
            self._body_len = max(0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            self._body_len = self._BODY_SKIP_MAX + 1
        if self.headers.get("Transfer-Encoding"):
            self._body_len = self._BODY_SKIP_MAX + 1      # length unknown
        if self._origin_ok():
            return True
        body = b"forbidden: origin check failed\n"
        self.close_connection = True      # any request body is left unread
        self.send_response(403)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except Exception:  # noqa: BLE001
                pass
        return False

    def _check_api_key(self) -> bool:
        # If API_KEY is unset (typical local dev) we don't enforce. In
        # production Jerry sets API_KEY on Railway and the page gets it
        # through config.js (v5.49). Both sides are trimmed, as config.js
        # trims it: a stray space or newline in the Railway variable must
        # not lock the page out of its own API (Codex, #434).
        expected = os.environ.get("API_KEY", "").strip()
        if not expected:
            return True
        provided = self.headers.get("X-API-Key", "").strip()
        return hmac.compare_digest(provided.encode("utf-8", "replace"), expected.encode("utf-8", "replace"))

    def _send_broker_down(self, what: str):
        """Schwab was asked and gave nothing back: an error, never an empty
        account (v5.51)."""
        self._send_json({"configured": True,
                         "error": f"Schwab did not answer when asked for {what}. "
                                  "Try again in a minute; if it goes on, sign in "
                                  "again under Manage."}, status=502)

    def _send_store_error(self, exc):
        # v5.51: a save that failed is the server's fault (500), a bad request
        # the caller's (400). Neither may read as saved.
        self._send_json({"ok": False, "error": str(exc)},
                        status=500 if isinstance(exc, StoreError) else 400)

    def _send_unauthorized(self):
        self._send_json({"error": "unauthorized"}, status=401)

    def do_OPTIONS(self):  # noqa: N802
        # CORS preflight. Browsers send OPTIONS before GET/PUT when
        # custom headers (like X-API-Key) are involved.
        self.send_response(204)
        self._cors_headers()
        self.end_headers()

    def do_PUT(self):  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/") and not self._check_api_key():
            self._send_unauthorized()
            return
        if parsed.path == "/api/watchlist":
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 1_000_000:
                    raise ValueError("invalid content length")
                raw = self.rfile.read(length)
                payload = json.loads(raw.decode("utf-8"))
                clean = _validate_watchlist_payload(payload)
                if clean is None:
                    raise ValueError("malformed watchlist payload")
                # Anti-clobber guard: a stale or freshly-reset client can PUT a
                # tiny list over a large saved one and wipe it (this is what
                # kept happening). Reject a destructive shrink — losing >50% of
                # a 20+ symbol list in one save — unless ?force=1 is set. Normal
                # adds/removes and any growth pass through untouched. This is the
                # server-side backstop the frontend guard alone can't provide.
                force = (parse_qs(parsed.query).get("force", ["0"])[0] == "1")
                new_n = len(clean.get("symbols", []))
                if not force:
                    try:
                        cur_n = len(_load_watchlist().get("symbols", []))
                    except Exception:
                        cur_n = 0
                    if cur_n >= 20 and new_n < cur_n * 0.5:
                        print(f"[watchlist] BLOCKED destructive shrink "
                              f"{cur_n} -> {new_n}", file=sys.stderr)
                        self._send_json({"ok": False, "rejected": "shrink_guard",
                                         "current": cur_n, "attempted": new_n,
                                         "hint": "re-send with ?force=1 to override"},
                                        status=409)
                        return
                ok = _save_watchlist(clean)
                if not ok:
                    raise RuntimeError("save failed")
                # Refresh the CSV source-of-truth overrides so the table
                # scanner immediately uses any newly imported/edited
                # tag/sector/industry/weekly values.
                _push_watchlist_overrides(clean)
                body = _dumps({"ok": True, "count": len(clean["symbols"])}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=400)
            return
        if parsed.path == "/api/hf/watchlist":
            # The user's overlay on the shipped watchlist. One bad entry
            # rejects the whole save; the list is never half-updated.
            if not _HF_AVAILABLE:
                self._send_json({"ok": False, "error": "hedge fund intelligence unavailable"}, status=503)
                return
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 500_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                out = _hfwatch.set_watchlist(payload)
                self._send_json(out, status=200 if out.get("ok") else 400)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(exc)}, status=400)
            return
        if parsed.path == "/api/prefs":
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 100_000:
                    raise ValueError("invalid content length")
                raw = self.rfile.read(length)
                payload = json.loads(raw.decode("utf-8"))
                with _file_lock(_PREFS_PATH):
                    clean = _validate_prefs_payload(payload)
                    if clean is None:
                        raise ValueError("malformed prefs payload")
                    if not _save_prefs(clean):
                        raise StoreError("settings not saved: the file could not be written")
                self._send_json({"ok": True})
            except Exception as exc:  # noqa: BLE001
                self._send_store_error(exc)
            return
        self._send_json({"error": "not found"}, status=404)

    def do_POST(self):  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/") and not self._check_api_key():
            self._send_unauthorized()
            return
        # ── Schwab in-app reconnect: exchange the pasted redirect URL ──
        if parsed.path == "/api/broker/schwab/exchange":
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 100_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                redirect_url = (payload.get("redirect_url") or "").strip()
                c = _get_schwab_client() if (_SCHWAB_AVAILABLE and _get_schwab_client) else None
                if c is None:
                    self._send_json({"ok": False, "error": "Schwab not configured"}, status=400)
                    return
                ok, err = c.exchange_code(redirect_url)
                self._send_json({"ok": ok, "error": err}, status=200 if ok else 400)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(exc)}, status=400)
            return
        if parsed.path == "/api/live/setups":
            # Save the Live Scanner's setup list, or put the defaults back.
            if not (_LIVE_AVAILABLE and _live is not None):
                self._send_json({"ok": False, "error": "live scanner unavailable"}, status=503)
                return
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 500_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                out = (_live.reset_setups() if payload.get("action") == "reset"
                       else _live.save_setups(payload.get("setups")))
                self._send_json(out, status=200 if out.get("ok") else 400)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(exc)}, status=400)
            return
        # ── Dismiss a watchlist alert (v1.15) ──────────────────────
        # ── Pattern watches (v3.44): pattern → live signal / alert ─────
        if parsed.path == "/api/patterns/watch":
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 200_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                if payload.get("action") == "remove":
                    self._send_json(_patterns.remove_watch(payload.get("id") or ""))
                else:
                    sym = (payload.get("symbol") or "").strip()
                    pat = payload.get("pattern") or {}
                    if not sym or not pat.get("id"):
                        raise ValueError("symbol and pattern required")
                    self._send_json(_patterns.add_watch(sym, pat))
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=400)
            return
        if parsed.path == "/api/patterns/ask":
            # NL research (v3.45): question → visible rules → event study.
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 100_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                self._send_json(_patterns.ask(payload.get("text") or "",
                                              payload.get("symbol") or ""), no_store=True)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=400)
            return
        if parsed.path == "/api/patterns/intraday":
            # Start an intraday sequence-mining job (v3.45).
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 10_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                sym = (payload.get("symbol") or "").strip()
                if not sym:
                    raise ValueError("symbol required")
                self._send_json(_patterns.start_intraday_job(sym))
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=400)
            return
        if parsed.path == "/api/patterns/scan":
            # Scan / compare a discovered pattern across the watchlist (v3.45).
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 200_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                self._send_json(_patterns.scan_pattern(payload.get("family") or "",
                                                       payload.get("params") or {},
                                                       payload.get("symbols")), no_store=True)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=400)
            return
        # ── Backtest lab (v3.43): English → rules, then run as a job ────
        if parsed.path == "/api/backtest/parse":
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 100_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                self._send_json(_backtest.parse_strategy(payload.get("text") or ""), no_store=True)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=400)
            return
        if parsed.path == "/api/backtest/run":
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 500_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                rules = payload.get("rules")
                if not isinstance(rules, dict):
                    raise ValueError("rules object required")
                self._send_json(_backtest.start_job(rules), no_store=True)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=400)
            return
        if parsed.path == "/api/nl/translate":
            # Ask AI (v4.00): plain English → validated rule JSON. Never
            # raises; degrades to the strict grammar without a key.
            try:
                if not _NL_AVAILABLE:
                    self._send_json({"error": "NL engine unavailable"}, status=503)
                    return
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 100_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                base = payload.get("base_rules")
                self._send_json(_nl.translate(payload.get("text") or "",
                                              base_rules=base if isinstance(base, dict) else None),
                                no_store=True)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=400)
            return
        if parsed.path == "/api/nl/scan":
            try:
                if not _NL_AVAILABLE:
                    self._send_json({"error": "NL engine unavailable"}, status=503)
                    return
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 200_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                sid = payload.get("strategy_id")
                rules = payload.get("rules")
                if sid and not isinstance(rules, dict):
                    item = _nl.get_strategy(str(sid))
                    if not item:
                        raise ValueError("strategy not found")
                    rules = item.get("rules")
                if not isinstance(rules, dict):
                    raise ValueError("rules object (or strategy_id) required")
                self._send_json(_nl.start_scan(rules, strategy_id=str(sid) if sid else None),
                                no_store=True)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=400)
            return
        if parsed.path == "/api/nl/strategies":
            try:
                if not _NL_AVAILABLE:
                    self._send_json({"error": "NL engine unavailable"}, status=503)
                    return
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 200_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                op = payload.get("op")
                if op == "save":
                    rules = payload.get("rules")
                    if not isinstance(rules, dict):
                        raise ValueError("rules object required")
                    self._send_json(_nl.save_strategy(
                        str(payload.get("name") or ""), str(payload.get("text") or ""),
                        rules, str(payload.get("intent") or "scan"),
                        restated=str(payload.get("restate") or ""),
                        alert=bool(payload.get("alert"))), no_store=True)
                elif op == "delete":
                    self._send_json(_nl.delete_strategy(str(payload.get("id") or "")),
                                    no_store=True)
                elif op == "update":
                    self._send_json(_nl.update_strategy(
                        str(payload.get("id") or ""),
                        name=payload.get("name"),
                        alert_enabled=payload.get("alert_enabled")), no_store=True)
                else:
                    raise ValueError("op must be save|delete|update")
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=400)
            return
        if parsed.path == "/api/nl/alerts/check":
            # Manual "check alerts now" — runs on a thread (a full-universe
            # scan can outlive a proxy timeout); the strategies list shows
            # last_checked when it lands.
            try:
                if not _NL_AVAILABLE:
                    self._send_json({"error": "NL engine unavailable"}, status=503)
                    return
                threading.Thread(target=lambda: _nl.check_alerts(force=True),
                                 name="nl-alerts-manual", daemon=True).start()
                self._send_json({"started": True}, no_store=True)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=400)
            return
        if parsed.path == "/api/plans":
            # Backtest v2 (B5): create a live trading plan from a completed,
            # validated result. A plan is a checklist — never automation.
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 2_000_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                result = payload.get("result")
                if not isinstance(result, dict) or not result.get("metrics"):
                    raise ValueError("a completed backtest result is required")
                plan = _bt_plans.create_plan(result,
                                             rules_text=str(payload.get("rules_text") or "")[:2000],
                                             account_size=payload.get("account_size"))
                self._send_json({"ok": True, "plan": plan}, no_store=True)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=400)
            return
        if parsed.path == "/api/plans/status":
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                ok = _bt_plans.set_status(str(payload.get("id") or ""),
                                          str(payload.get("status") or ""))
                self._send_json({"ok": ok}, no_store=True)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=400)
            return
        if parsed.path == "/api/watchlist_alerts/dismiss":
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 100_000:
                    raise ValueError("invalid content length")
                raw = self.rfile.read(length)
                payload = json.loads(raw.decode("utf-8"))
                alert_id = (payload.get("id") or "").strip()
                if not alert_id:
                    raise ValueError("id required")
                with _file_lock(_DISMISSED_ALERTS_PATH):
                    d = _load_dismissed_alerts(for_update=True)
                    d[alert_id] = datetime.now().date().strftime("%Y-%m-%d")
                    if not _save_dismissed_alerts(d):
                        raise StoreError("dismissal not saved: the file could not be written")
                self._send_json({"ok": True, "id": alert_id})
            except Exception as exc:  # noqa: BLE001
                self._send_store_error(exc)
            return
        # ── Append to trade journal (v1.15) ────────────────────────
        if parsed.path == "/api/trade_journal":
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 1_000_000:
                    raise ValueError("invalid content length")
                raw = self.rfile.read(length)
                payload = json.loads(raw.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("expected object")
                # Required fields. Reject anything malformed so the
                # journal stays clean for win-rate computation.
                req = ["ticker", "type", "entry_premium", "closed_premium", "qty", "opened_at", "closed_at"]
                for k in req:
                    if k not in payload:
                        raise ValueError(f"missing field: {k}")
                # Idempotency: the same trade posted twice (double-click on
                # close) updates the existing entry instead of duplicating.
                with _file_lock(_TRADE_JOURNAL_PATH):
                    journal = _load_trade_journal(for_update=True)
                    replaced = False
                    for i, entry in enumerate(journal):
                        if _same_closed_trade(entry, payload):
                            journal[i] = payload
                            replaced = True
                            break
                    if not replaced:
                        journal.append(payload)
                    if not _save_trade_journal(journal):
                        raise StoreError("trade not saved: the journal file could not be written")
                self._send_json({"ok": True, "count": len(journal),
                                   "replaced": replaced})
            except Exception as exc:  # noqa: BLE001
                self._send_store_error(exc)
            return
        # ── Whisper: user-supplied source-attributed entry (v3.68) ──
        if parsed.path == "/api/whisper/manual":
            try:
                if not _WHISPER_SOURCES_AVAILABLE:
                    raise ValueError("whisper sources unavailable")
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 20_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(payload, dict) or not payload.get("symbol"):
                    raise ValueError("expected object with symbol")
                sym = str(payload["symbol"]).upper().strip()
                ne = None
                if _PERFECTION_AVAILABLE:
                    try:
                        est = _perfection_data._estimates(sym, [])
                        ne = (est.get("next_event") or {}).get("date")
                    except Exception:
                        ne = None
                res = _whisper_sources.add_manual(
                    sym, payload.get("source"), eps=payload.get("eps"),
                    revenue=payload.get("revenue"), url=payload.get("url"),
                    note=payload.get("note"), next_earnings=ne)
                if not res.get("ok"):
                    raise ValueError(res.get("error") or "store failed")
                self._send_json({"ok": True, "entry": res["entry"],
                                 "next_earnings": ne})
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=400)
            return
        # ── Earnings Whispers: manual weekly-post URL fallback (v3.87) ──
        if parsed.path == "/api/ewhispers/manual":
            try:
                if not _EWHISPERS_AVAILABLE:
                    raise ValueError("ewhispers module unavailable")
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length < 0 or length > 4_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                if not isinstance(payload, dict):
                    raise ValueError("expected a JSON object")
                res = _ewhispers.set_manual(payload.get("url"))
                if not res.get("ok"):
                    raise ValueError(res.get("error") or "store failed")
                self._send_json(res)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=400)
            return
        # ── Pick journal: snapshot an early-mover suggestion (v3.02) ──
        if parsed.path == "/api/pick_journal":
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 200_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(payload, dict) or not payload.get("symbol"):
                    raise ValueError("expected object with symbol")
                # Stamp server time (the moment it was journaled) + an id.
                now = datetime.now(_ET) if _ET else datetime.utcnow()
                payload["saved_at"] = now.isoformat()
                payload["id"] = f"{payload['symbol']}-{int(now.timestamp())}"
                with _file_lock(_PICK_JOURNAL_PATH):
                    journal = _load_pick_journal(for_update=True)
                    journal.append(payload)
                    journal = journal[-1000:]           # cap
                    if not _save_pick_journal(journal):
                        raise StoreError("pick not saved: the file could not be written")
                self._send_json({"ok": True, "count": len(journal), "id": payload["id"]})
            except Exception as exc:  # noqa: BLE001
                self._send_store_error(exc)
            return
        if parsed.path == "/api/pick_journal/delete":
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                payload = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
                jid = payload.get("id")
                with _file_lock(_PICK_JOURNAL_PATH):
                    journal = _load_pick_journal(for_update=True)
                    journal = [e for e in journal if e.get("id") != jid] if jid else []
                    if not _save_pick_journal(journal):
                        raise StoreError("change not saved: the file could not be written")
                self._send_json({"ok": True, "count": len(journal)})
            except Exception as exc:  # noqa: BLE001
                self._send_store_error(exc)
            return
        # ── Level Reprice: project premium at target spots (v1.28) ──
        if parsed.path == "/api/reprice":
            try:
                if not _REPRICE_AVAILABLE:
                    raise ValueError("reprice module unavailable")
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 200_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("expected object")
                kind = "put" if str(payload.get("kind", "call")).lower() == "put" else "call"
                spot_now = float(payload["spot_now"])
                strike = float(payload["strike"])
                days_to_exp = max(int(payload["days_to_exp"]), 0)
                r = float(payload.get("r", 0.04))
                levels = payload.get("levels") or []
                if not isinstance(levels, list) or not levels:
                    raise ValueError("levels required")
                # Live mid from the same chain path the app uses, unless a
                # manual current_price is supplied for pure projection.
                live = None
                cur = payload.get("current_price")
                symbol = (payload.get("ticker") or "").strip().upper()
                if (cur is None or cur == "") and symbol:
                    live = _live_contract_mid(symbol, strike, kind, payload.get("expiration"))
                    if live and live.get("mid"):
                        cur = live["mid"]
                if cur is None or cur == "":
                    raise ValueError("no live quote available; supply current_price")
                current_price = float(cur)
                result = _reprice.reprice_at_levels(
                    current_price, spot_now, strike, days_to_exp,
                    levels, r=r, kind=kind)
                if isinstance(result, dict) and "error" in result:
                    raise ValueError(result["error"])
                # Attach live mid per level when the contract is on-chain.
                result["current_price_used"] = round(current_price, 4)
                if live:
                    result["live_quote"] = live
                self._send_json(result)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=400)
            return
        # ── Level Reprice: fade a high into a settle (v1.28) ────────
        if parsed.path == "/api/fade":
            try:
                if not _REPRICE_AVAILABLE:
                    raise ValueError("reprice module unavailable")
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 200_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("expected object")
                kind = "put" if str(payload.get("kind", "call")).lower() == "put" else "call"
                spot_now = float(payload["spot_now"])
                strike = float(payload["strike"])
                days_to_exp = max(int(payload["days_to_exp"]), 0)
                r = float(payload.get("r", 0.04))
                sell_spot = float(payload["sell_spot"])
                cover_spot = float(payload["cover_spot"])
                stop_spot = payload.get("stop_spot")
                hours_held = float(payload.get("hours_held", 0.0))
                iv_at_sell = float(payload.get("iv_at_sell", 0.0))
                iv_at_cover = float(payload.get("iv_at_cover", 0.0))
                contracts = int(payload.get("contracts", 1) or 1)
                live = None
                cur = payload.get("current_price")
                symbol = (payload.get("ticker") or "").strip().upper()
                if (cur is None or cur == "") and symbol:
                    live = _live_contract_mid(symbol, strike, kind, payload.get("expiration"))
                    if live and live.get("mid"):
                        cur = live["mid"]
                if cur is None or cur == "":
                    raise ValueError("no live quote available; supply current_price")
                current_price = float(cur)
                fade = _reprice.fade_trade(
                    current_price, spot_now, strike, days_to_exp,
                    sell_spot, cover_spot, r=r, kind=kind,
                    hours_held=hours_held, iv_at_sell=iv_at_sell,
                    iv_at_cover=iv_at_cover, contracts=contracts)
                if isinstance(fade, dict) and "error" in fade:
                    raise ValueError(fade["error"])
                # Loss case priced at the stop, using the same backed-out
                # IV via reprice_at_levels. Risk = stop price minus the
                # sell price (what it costs to cover at the stop).
                if stop_spot is not None and stop_spot != "":
                    stop_rows = _reprice.reprice_at_levels(
                        current_price, spot_now, strike, days_to_exp,
                        [{"label": "stop", "target_spot": float(stop_spot),
                          "hours_from_now": hours_held, "iv_shift": iv_at_cover}],
                        r=r, kind=kind)
                    if isinstance(stop_rows, dict) and "error" in stop_rows:
                        raise ValueError(stop_rows["error"])
                    stop_px = stop_rows["levels"][0]["price"]
                    risk_per = round((stop_px - fade["sell_price"]) * 100, 2)
                    risk_total = round(risk_per * contracts, 2)
                    cap_per = fade["capture_per_contract"]
                    rr = round(cap_per / risk_per, 2) if risk_per > 0 else None
                    fade["stop_price"] = stop_px
                    fade["max_risk_per_contract"] = risk_per
                    fade["max_risk_total"] = risk_total
                    fade["risk_reward"] = rr
                # IV sweep: capture across iv shifts at sell, -0.10..+0.05.
                sweep = []
                for sh in (-0.10, -0.05, 0.0, 0.05):
                    s = _reprice.fade_trade(
                        current_price, spot_now, strike, days_to_exp,
                        sell_spot, cover_spot, r=r, kind=kind,
                        hours_held=hours_held, iv_at_sell=sh,
                        iv_at_cover=iv_at_cover, contracts=contracts)
                    if isinstance(s, dict) and "error" not in s:
                        sweep.append({"iv_shift": sh,
                                      "capture_per_contract": s["capture_per_contract"],
                                      "capture_total": s["capture_total"]})
                fade["iv_sweep"] = sweep
                fade["contracts"] = contracts
                if live:
                    fade["live_quote"] = live
                self._send_json(fade)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=400)
            return
        # ── Level Reprice: save a staged fade (v1.28) ──────────────
        if parsed.path == "/api/fade/save":
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 200_000:
                    raise ValueError("invalid content length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("expected object")
                payload["saved_at"] = datetime.now().isoformat(timespec="seconds")
                with _file_lock(_FADE_STAGES_PATH):
                    stages = _load_fade_stages(for_update=True)
                    stages.append(payload)
                    if not _save_fade_stages(stages):
                        raise StoreError("fade not saved: the file could not be written")
                self._send_json({"ok": True, "count": len(stages)})
            except Exception as exc:  # noqa: BLE001
                self._send_store_error(exc)
            return
        # ── Push notifications: test + roll-flag (v1.16) ──────────
        if parsed.path == "/api/push/test":
            # Send a test push so the user can verify Pushover setup.
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length > 0 and length < 10_000:
                    raw = self.rfile.read(length)
                    payload = json.loads(raw.decode("utf-8")) if raw else {}
                else:
                    payload = {}
                msg = payload.get("message") or "Push notifications are working. This is a test from your dashboard."
                result = _push_notify(
                    title="Jerry Dashboard test",
                    message=msg,
                    priority=0,
                )
                self._send_json(result, status=200 if result.get("ok") else 500)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(exc)}, status=500)
            return
        if parsed.path == "/api/push/roll_flag":
            # Frontend POSTs here when a position trips the v109 roll
            # flag (DTE <= 7 and |delta| >= 0.40). Body includes the
            # alert key so we can dedupe. Returns ok plus skip=True
            # when the alert was sent recently.
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0 or length > 100_000:
                    raise ValueError("invalid content length")
                raw = self.rfile.read(length)
                payload = json.loads(raw.decode("utf-8"))
                ticker = (payload.get("ticker") or "").upper().strip()
                position_id = str(payload.get("position_id") or "")
                strike = payload.get("strike")
                expiration = payload.get("expiration")
                dte = payload.get("dte")
                delta = payload.get("delta")
                opt_type = (payload.get("type") or "").lower()
                if not ticker:
                    raise ValueError("ticker required")
                key = f"roll_flag|{ticker}|{position_id}|{expiration}|{strike}"
                # One request at a time from the check to the record (v5.51):
                # two open pages both found "not sent yet" and both pushed.
                with _file_lock(_SENT_ALERTS_PATH):
                    sent = _load_sent_alerts()
                    last = sent.get(key)
                    if last:
                        try:
                            last_dt = datetime.fromisoformat(last)
                            age_hours = (datetime.now() - last_dt).total_seconds() / 3600.0
                            if age_hours < _PUSH_RESEND_HOURS:
                                self._send_json({"ok": True, "skip": True,
                                                   "reason": f"sent {age_hours:.1f}h ago, resend in {_PUSH_RESEND_HOURS - age_hours:.1f}h"})
                                return
                        except Exception:
                            pass
                    # Compose the message.
                    title = f"Roll alert · {ticker}"
                    lines = [
                        f"{ticker} short {opt_type or 'option'} ${strike} exp {expiration}.",
                        f"DTE {dte}d, |delta| {delta}.",
                        "Roll, close, or accept assignment.",
                    ]
                    message = "\n".join(lines)
                    result = _push_notify(
                        title=title,
                        message=message,
                        priority=1,  # high — bypasses quiet hours
                        url="https://dashboard.jerrytrade.com/",
                        url_title="Open dashboard",
                    )
                    if result.get("ok"):
                        try:
                            sent = _load_sent_alerts(for_update=True)
                            sent[key] = datetime.now().isoformat()
                            _save_sent_alerts(sent)
                        except StoreError:
                            pass  # logged; the alert did go out, and may repeat
                    self._send_json({"ok": result.get("ok"), "skip": False,
                                       "configured": result.get("configured", False),
                                       "error": result.get("error")}, status=200 if result.get("ok") else 500)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(exc)}, status=400)
            return
        if parsed.path.startswith("/api/timing/"):
            if not _TIMING_AVAILABLE:
                self._send_json({"error": "timing engine unavailable"}, status=503)
                return
            section = parsed.path[len("/api/timing/"):]
            try:
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            except Exception:
                payload = {}
            try:
                if section == "candidates":
                    op = (payload.get("op") or "add").lower()
                    if op == "remove":
                        self._send_json(_timing.remove_candidate(payload.get("key") or ""))
                    else:
                        self._send_json(_timing.add_candidate(
                            payload.get("symbol") or "", payload.get("expiry") or "",
                            payload.get("kind") or "call",
                            float(payload.get("strike") or 0),
                            contracts=payload.get("contracts"),
                            intent=payload.get("intent")))
                elif section == "fill":
                    self._send_json(_timing.log_fill(payload))
                elif section == "intent":
                    self._send_json(_timing.set_intent(
                        payload.get("symbol") or "", payload.get("kind"),
                        payload.get("intent") or ""))
                elif section == "portfolio":
                    self._send_json(_timing.portfolio_rollup(payload.get("legs") or []),
                                    no_store=True)
                elif section == "manage":
                    out = [_timing.manage_position(p)
                           for p in (payload.get("positions") or [])[:20]]
                    self._send_json({"positions": out}, no_store=True)
                elif section == "replay_day":
                    day = (payload.get("day") or "").strip()
                    if not day:
                        self._send_json({"error": "day required (YYYY-MM-DD)"}, status=400)
                        return
                    self._send_json(_timing.replay_day(day, payload.get("trades")))
                elif section == "clock_check":
                    self._send_json(_timing.check_clock(force=True))
                else:
                    self._send_json({"error": f"unknown timing section {section}"},
                                    status=404)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/timing", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path.startswith("/api/edge/"):
            if not _EDGE_AVAILABLE:
                self._send_json({"error": "premium edge unavailable"}, status=503)
                return
            section = parsed.path[len("/api/edge/"):]
            try:
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            except Exception:
                payload = {}
            try:
                if section == "backtest":
                    syms = [str(s).upper() for s in (payload.get("symbols") or [])][:8]
                    if not syms:
                        self._send_json({"error": "symbols required"}, status=400)
                        return
                    self._send_json(_edge.start_backtest_job(
                        syms,
                        iv_history_fn=_iv_history_load,
                        earnings_fn=_backtest_earnings_dates,
                        vix_fn=_backtest_vix_closes,
                        thresholds=payload.get("thresholds")))
                elif section == "kelly":
                    self._send_json(_edge.kelly_guidance(
                        payload.get("pnls") or [],
                        float(payload.get("collateral") or 0)), no_store=True)
                else:
                    self._send_json({"error": f"unknown edge section {section}"},
                                    status=404)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/edge", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        self._send_json({"error": "not found"}, status=404)

    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        # Gate every /api/* path behind the API key when set. The Schwab OAuth
        # callback is hit by the browser redirect (no key header), and only
        # accepts a Schwab-issued code, so it's exempt.
        if (parsed.path.startswith("/api/")
                and parsed.path != "/api/broker/schwab/callback"
                and not self._check_api_key()):
            self._send_unauthorized()
            return
        # Top-level safety net: any uncaught exception in an /api/ handler
        # or static-file fall-through should become a JSON 500, not an
        # HTML error page. The frontend's apiFetch then sees JSON and the
        # error UI can render it. Without this, exceptions bubble up to
        # http.server which writes an HTML response — which crashes the
        # frontend's r.json() with "Unexpected token '<'".
        try:
            self._dispatch_get(parsed)
        except (KeyboardInterrupt, SystemExit) as exc:
            # SystemExit can be raised by legacy CLI-style code paths
            # (e.g. sys.exit on missing data). In server mode we MUST
            # convert these to a JSON 500 — uncaught SystemExit kills
            # the handler thread and leaves the client with an empty
            # reply or an HTML page from the static fallback handler.
            _log_warn(None, f"do_GET sysexit {parsed.path[:30]}", exc)
            try:
                self._send_json({"error": f"server error: {exc}", "path": parsed.path}, status=500)
            except Exception:
                pass
        except Exception as exc:  # noqa: BLE001
            _log_warn(None, f"do_GET {parsed.path[:30]}", exc)
            # If headers are already sent we can't send a fresh response —
            # silently drop. Otherwise return JSON 500 so the frontend's
            # error UI renders a proper message.
            try:
                self._send_json({"error": str(exc), "path": parsed.path}, status=500)
            except Exception:
                pass

    def _dispatch_get(self, parsed) -> None:
        """Route the request. All endpoint handlers below; unmatched
        /api/* paths return JSON 404 (not HTML)."""
        if parsed.path.startswith("/api/timing/"):
            if not _TIMING_AVAILABLE:
                self._send_json({"error": "timing engine unavailable"}, status=503)
                return
            section = parsed.path[len("/api/timing/"):]
            qs = parse_qs(parsed.query)
            try:
                if section == "status":
                    self._send_json(_timing.status(), no_store=True)
                elif section == "state":
                    symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
                    strike = float(qs.get("strike", ["0"])[0] or 0)
                    kind = (qs.get("kind", ["call"])[0] or "call").lower()
                    expiry = (qs.get("expiry", [""])[0] or "").strip()
                    n_ct = qs.get("contracts", [None])[0]
                    if not symbol or not strike or not expiry:
                        self._send_json({"error": "symbol, strike, expiry required"}, status=400)
                        return
                    if _otape is not None:
                        _otape.register_interest(symbol)   # §3 P1: on screen
                    st = _timing.evaluate(symbol, strike, kind, expiry,
                                          contracts=int(n_ct) if n_ct else None)
                    self._send_json(st, no_store=True)
                elif section == "contracts":
                    today = (datetime.now(_ET) if _ET else datetime.now()).date().isoformat()
                    self._send_json({"candidates": _timing.list_candidates(),
                                     "today": today,
                                     "juice": _juice_rows_passive()[:12]}, no_store=True)
                elif section == "config":
                    cfg, h = _timing.config()
                    self._send_json({"config": cfg, "hash": h}, no_store=True)
                elif section == "replay":
                    did = (qs.get("id", [""])[0] or "").strip()
                    self._send_json(_timing.replay(did), no_store=True)
                elif section == "post_trade":
                    day = (qs.get("day", [None])[0] or None)
                    self._send_json(_timing.post_trade_report(day), no_store=True)
                elif section == "replay_day":
                    day = (qs.get("day", [""])[0] or "").strip()
                    cached = _timing.cached_replay(day) if day else None
                    self._send_json(cached or {"day": day, "cached": False},
                                    no_store=True)
                elif section == "tape/status":
                    self._send_json(_otape.status() if _otape else
                                    {"error": "tape unavailable"}, no_store=True)
                elif section == "fills":
                    day = (qs.get("day", [None])[0] or None)
                    self._send_json({"fills": _timing.list_fills(day)}, no_store=True)
                else:
                    self._send_json({"error": f"unknown timing section {section}"},
                                    status=404)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/timing", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/edge" or parsed.path.startswith("/api/edge/"):
            if not _EDGE_AVAILABLE:
                self._send_json({"error": "premium edge unavailable", "rows": []},
                                status=503)
                return
            section = parsed.path[len("/api/edge"):].lstrip("/")
            qs = parse_qs(parsed.query)
            try:
                if section == "":
                    self._send_json(_edge.snapshot(), no_store=True)
                elif section == "scan":
                    self._send_json(_edge.trigger_scan(
                        force=(qs.get("force", ["0"])[0] or "0") in ("1", "true")),
                        no_store=True)
                elif section == "detail":
                    symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
                    intent = (qs.get("intent", ["premium_only"])[0] or "premium_only")
                    if not symbol:
                        self._send_json({"error": "symbol required"}, status=400)
                        return
                    if intent not in _pedge.INTENTS:
                        intent = "premium_only"
                    out = _edge.detail(symbol, intent=intent)
                    self._send_json(out or {"error": "no data"}, no_store=True)
                elif section == "history":
                    symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
                    if not symbol:
                        self._send_json({"error": "symbol required"}, status=400)
                        return
                    obs = _pedge.load_observations(symbol)
                    cfg_e, _h = _pedge.config()
                    cur = obs[-1].get("vrp_points") if obs else None
                    self._send_json({
                        "symbol": symbol, "observations": obs,
                        "stats": (_pedge.vrp_stats(obs, cur, cfg_e)
                                  if cur is not None else None),
                        "forecast": _edge._load_fcast(symbol),
                    }, no_store=True)
                elif section == "breach":
                    symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
                    if not symbol:
                        self._send_json({"error": "symbol required"}, status=400)
                        return
                    out = _edge.breach_for(symbol)
                    self._send_json(out, status=503 if out.get("error") else 200)
                elif section == "backtest":
                    job = (qs.get("job", [""])[0] or "").strip()
                    if not job:
                        self._send_json({"error": "job required"}, status=400)
                        return
                    self._send_json(_edge.backtest_job(job), no_store=True)
                elif section == "config":
                    cfg_e, h = _pedge.config()
                    self._send_json({"config": cfg_e, "hash": h,
                                     "engine": _pedge.ENGINE_VERSION}, no_store=True)
                else:
                    self._send_json({"error": f"unknown edge section {section}"},
                                    status=404)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/edge", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/sell" or parsed.path.startswith("/api/sell/"):
            if not _SELL_AVAILABLE:
                self._send_json({"error": "best sales unavailable", "rows": []},
                                status=503)
                return
            section = parsed.path[len("/api/sell"):].lstrip("/")
            qs = parse_qs(parsed.query)
            mode = (qs.get("mode", ["balanced"])[0] or "balanced").strip().lower()
            if mode not in _sell.MODES_ALL:
                mode = "balanced"
            try:
                if section == "":
                    strat = (qs.get("strategy", [""])[0] or "").strip().lower() or None
                    top = qs.get("top", [""])[0]
                    self._send_json(_sell.snapshot(
                        mode, strategy=strat, top_n=(int(top) if top.isdigit() else None),
                        record=(qs.get("record", ["1"])[0] or "1") in ("1", "true")),
                        no_store=True)
                elif section == "detail":
                    symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
                    if not symbol:
                        self._send_json({"error": "symbol required"}, status=400)
                        return
                    out = _sell.detail(symbol, mode)
                    self._send_json(out, status=404 if out.get("error") else 200, no_store=True)
                elif section == "scan":
                    if not _EDGE_AVAILABLE:
                        self._send_json({"error": "premium edge unavailable"}, status=503)
                        return
                    # The sell board rides the Premium Edge chain pass: one
                    # bounded chain per name feeds both engines.
                    self._send_json(_edge.trigger_scan(
                        force=(qs.get("force", ["0"])[0] or "0") in ("1", "true")),
                        no_store=True)
                elif section == "status":
                    st = _sell.status()
                    st["forward"] = _spfwd.status()
                    self._send_json(st, no_store=True)
                elif section == "config":
                    cfg_s, h = _sell.E.config()
                    self._send_json({"config": cfg_s, "hash": h, "engine": _sell.E.SP_ENGINE_VERSION,
                                     "probability": _sell.E.sp.SP_PROB_VERSION,
                                     "scanner": _sell.SELL_SCAN_VERSION}, no_store=True)
                elif section == "predictions":
                    days = qs.get("days", ["120"])[0]
                    self._send_json({"rows": _sell.predictions(int(days) if days.isdigit() else 120)},
                                    no_store=True)
                elif section == "calibration":
                    self._send_json(_spfwd.calibration(
                        refresh=(qs.get("refresh", ["0"])[0] or "0") in ("1", "true")),
                        no_store=True)
                elif section == "grade":
                    self._send_json(_spfwd.grade_pending(), no_store=True)
                else:
                    self._send_json({"error": f"unknown sell section {section}"},
                                    status=404)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/sell", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/gap" or parsed.path.startswith("/api/gap/"):
            if not _GAP_AVAILABLE:
                self._send_json({"error": "gap scanner unavailable", "rows": []},
                                status=503)
                return
            section = parsed.path[len("/api/gap"):].lstrip("/")
            qs = parse_qs(parsed.query)
            try:
                if section == "":
                    self._send_json(_gap.get_board(), no_store=True)
                elif section == "scan":
                    self._send_json(_gap.trigger_scan(
                        force=(qs.get("force", ["0"])[0] or "0") in ("1", "true")),
                        no_store=True)
                elif section == "live":
                    # cheap price-only refresh (one batched quote call) so the
                    # board never shows a stale price between full scans
                    self._send_json(_gap.refresh_quotes(), no_store=True)
                elif section == "detail":
                    symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
                    if not symbol or len(symbol) > 8:
                        self._send_json({"error": "symbol required"}, status=400)
                        return
                    self._send_json(_gap.detail(symbol), no_store=True)
                elif section == "events":
                    symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
                    if not symbol or len(symbol) > 8:
                        self._send_json({"error": "symbol required"}, status=400)
                        return
                    self._send_json(_gap.events_payload(symbol), no_store=True)
                elif section == "backtest":
                    symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
                    if not symbol or len(symbol) > 8:
                        self._send_json({"error": "symbol required"}, status=400)
                        return
                    self._send_json(_gap.backtest_grid(symbol), no_store=True)
                elif section == "config":
                    import gap_engine as _geng
                    cfg_g, h = _geng.config()
                    self._send_json({"config": cfg_g, "hash": h,
                                     "engine": _geng.ENGINE_VERSION}, no_store=True)
                else:
                    self._send_json({"error": f"unknown gap section {section}"},
                                    status=404)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/gap", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/korea_lead":
            # Overnight Korea context for the Gap Scan. One endpoint, one
            # target, one lookback; every statistic is already decided
            # server-side so the panel renders results rather than
            # reproducing the research.
            if not _KOREA_AVAILABLE:
                self._send_json({"error": "Korea Lead unavailable", "ok": False},
                                status=503)
                return
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
            window = (qs.get("window", ["1y"])[0] or "1y").strip().lower()
            force = (qs.get("force", ["0"])[0] or "0") in ("1", "true")
            if not symbol or len(symbol) > 8 or not symbol.replace(".", "").isalnum():
                self._send_json({"error": "symbol required", "ok": False},
                                status=400)
                return
            try:
                self._send_json(_korea.payload(symbol, window=window,
                                               force=force), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(symbol, "api/korea_lead", exc)
                self._send_json({"error": str(exc), "ok": False}, status=500)
            return
        if parsed.path.startswith("/api/korea_forward"):
            # The genuine point-in-time record: what this app said before
            # each open, and what happened afterwards. Read-only — nothing
            # here can rewrite an archived prediction, because the store
            # this reads has no update path at all.
            if not _KOREA_AVAILABLE or _korea_capture is None:
                self._send_json({"error": "Korea forward capture unavailable",
                                 "ok": False}, status=503)
                return
            section = parsed.path[len("/api/korea_forward"):].lstrip("/")
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").strip().upper() or None
            days = max(1, min(1200, int((qs.get("days", ["120"])[0] or "120")
                                        if (qs.get("days", ["120"])[0] or "120"
                                            ).isdigit() else 120)))
            if symbol and (len(symbol) > 8 or not symbol.isalnum()):
                self._send_json({"error": "symbol required", "ok": False},
                                status=400)
                return
            try:
                if section in ("", "coverage"):
                    self._send_json(_korea_capture.coverage(days=days),
                                    no_store=True)
                elif section == "scorecard":
                    self._send_json(_korea_capture.scorecard(symbol=symbol,
                                                             days=days),
                                    no_store=True)
                elif section == "status":
                    self._send_json(_korea_capture.status(), no_store=True)
                else:
                    self._send_json(
                        {"error": f"unknown korea forward section {section}"},
                        status=404)
            except Exception as exc:  # noqa: BLE001
                _log_warn(symbol or "-", "api/korea_forward", exc)
                self._send_json({"error": str(exc), "ok": False}, status=500)
            return
        if parsed.path.startswith("/api/korea_research"):
            # The research layer: expensive by design (walk-forward re-fits
            # every candidate model once per fold), so it has its own
            # endpoint and its own cache and never sits on the path that
            # renders the Gap Scan panel.
            if not _KOREA_AVAILABLE or _korea_research is None:
                self._send_json({"error": "Korea research unavailable",
                                 "ok": False}, status=503)
                return
            section = parsed.path[len("/api/korea_research"):].lstrip("/")
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", ["SMH"])[0] or "SMH").strip().upper()
            window = (qs.get("window", ["max"])[0] or "max").strip().lower()
            force = (qs.get("force", ["0"])[0] or "0") in ("1", "true")
            if not symbol or len(symbol) > 8 or not symbol.replace(".", "").isalnum():
                self._send_json({"error": "symbol required", "ok": False},
                                status=400)
                return
            try:
                if section == "":
                    self._send_json(_korea_research.report(
                        symbol, window=window, force=force), no_store=True)
                elif section == "matrix":
                    self._send_json(_korea_research.pair_matrix(
                        window=window, force=force), no_store=True)
                elif section == "validation":
                    self._send_json(_korea_research.validation(
                        window=window, force=force), no_store=True)
                elif section == "coverage":
                    self._send_json(_korea_research.minute_coverage(),
                                    no_store=True)
                else:
                    self._send_json(
                        {"error": f"unknown korea research section {section}"},
                        status=404)
            except Exception as exc:  # noqa: BLE001
                _log_warn(symbol, "api/korea_research", exc)
                self._send_json({"error": str(exc), "ok": False}, status=500)
            return
        if parsed.path == "/api/invest" or parsed.path.startswith("/api/invest/"):
            if not _INVEST_AVAILABLE:
                self._send_json({"error": "investment module unavailable"},
                                status=503)
                return
            section = parsed.path[len("/api/invest"):].lstrip("/")
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
            try:
                if section in ("", "history"):
                    if not symbol or len(symbol) > 8:
                        self._send_json({"error": "symbol required"}, status=400)
                        return
                    try:
                        years = int(qs.get("years", ["3"])[0] or "3")
                    except ValueError:
                        years = 3
                    force = (qs.get("force", ["0"])[0] or "0") in ("1", "true")
                    if section == "history":
                        self._send_json(_invest.history(symbol, years=years),
                                        no_store=True)
                    else:
                        self._send_json(_invest.payload(symbol, force=force,
                                                        years=years),
                                        no_store=True)
                elif section == "peers":
                    if not symbol or len(symbol) > 8:
                        self._send_json({"error": "symbol required"}, status=400)
                        return
                    self._send_json(
                        _peers_mod.get(symbol,
                                       refresh=(qs.get("force", ["0"])[0] or "0")
                                       in ("1", "true")),
                        no_store=True)
                elif section == "valuation":
                    if not symbol or len(symbol) > 8:
                        self._send_json({"error": "symbol required"}, status=400)
                        return
                    try:
                        yrs = int(qs.get("years", ["5"])[0] or "5")
                    except ValueError:
                        yrs = 5
                    self._send_json(_invest.valuation_history(symbol, years=yrs),
                                    no_store=True)
                elif section == "scan":
                    syms = [s.strip().upper() for s in
                            (qs.get("symbols", [""])[0] or "").split(",")
                            if s.strip()]
                    if not syms:
                        syms = _invest_starred()
                    try:
                        budget = int(qs.get("budget", ["4"])[0] or "4")
                    except ValueError:
                        budget = 4
                    self._send_json(
                        _invest.scan(syms[:120], build_budget=max(0, min(12, budget))),
                        no_store=True)
                elif section == "structures":
                    if not symbol or len(symbol) > 8:
                        self._send_json({"error": "symbol required"}, status=400)
                        return
                    pay = _invest.payload(symbol)
                    self._send_json({
                        "symbol": symbol,
                        "fair_value": pay.get("fair_value"),
                        "expected_return": pay.get("expected_return"),
                        "implied_expectations": pay.get("implied_expectations"),
                        "structures": pay.get("structures"),
                        "entry": pay.get("entry"), "plan": pay.get("plan"),
                        "scenario_probabilities": pay.get("scenario_probabilities"),
                    }, no_store=True)
                elif section == "covered_call":
                    if not symbol or len(symbol) > 8:
                        self._send_json({"error": "symbol required"}, status=400)
                        return
                    try:
                        yrs = int(qs.get("years", ["3"])[0] or "3")
                    except ValueError:
                        yrs = 3
                    self._send_json(
                        _invest.covered_call(symbol, years=max(1, min(10, yrs))),
                        no_store=True)
                elif section == "validation":
                    syms = [s.strip().upper() for s in
                            (qs.get("symbols", [""])[0] or "").split(",")
                            if s.strip()]
                    self._send_json(
                        _invest.validation(syms[:120] or None), no_store=True)
                elif section == "readiness":
                    syms = [s.strip().upper() for s in
                            (qs.get("symbols", [""])[0] or "").split(",")
                            if s.strip()]
                    self._send_json(
                        _invest.data_readiness(syms[:60] or None),
                        no_store=True)
                elif section == "day":
                    syms = [s.strip().upper() for s in
                            (qs.get("symbols", [""])[0] or "").split(",")
                            if s.strip()]
                    self._send_json(
                        _invest.day_report(syms[:60] or None,
                                           (qs.get("day", [""])[0] or "")
                                           [:10] or None),
                        no_store=True)
                elif section == "audit":
                    syms = [s.strip().upper() for s in
                            (qs.get("symbols", [""])[0] or "").split(",")
                            if s.strip()]
                    self._send_json(
                        _invest.production_audit(syms[:60] or None),
                        no_store=True)
                elif section == "config":
                    cfg_i, h = _invest.config()
                    self._send_json({"config": cfg_i, "hash": h,
                                     "engine": _invest.engine.ENGINE_VERSION,
                                     "scorecard": _invest.engine.SCORECARD_VERSION,
                                     "fair_value": _invest.fv.FAIR_VALUE_VERSION,
                                     "comparator": _invest._structs.COMPARATOR_VERSION,
                                     "bank": _invest._bank.BANK_MODEL_VERSION,
                                     "reit": _invest._reit.REIT_MODEL_VERSION,
                                     "covered_call": _invest._cc.COVERED_CALL_VERSION,
                                     "forward_test":
                                         _invest._forward.FORWARD_TEST_VERSION,
                                     "insurance":
                                         _invest._ins.INSURANCE_MODEL_VERSION,
                                     "broker": _invest._brk.BROKER_MODEL_VERSION,
                                     "chain_store": _invest.chain_store.SCHEMA,
                                     "routing":
                                         _invest._route.ROUTING_VERSION,
                                     "filing_reader":
                                         _invest._fund._reader.READER_VERSION,
                                     "filing_tables":
                                         _invest._tables.TABLES_VERSION,
                                     "filing_units":
                                         _invest._tables.units.UNITS_VERSION,
                                     "cross_check":
                                         _invest._xcheck.CROSS_CHECK_VERSION,
                                     "capture_health":
                                         _invest._health.CAPTURE_HEALTH_VERSION,
                                     "audit": _invest._audit.AUDIT_VERSION,
                                     "peer_index": _peers_mod.index_status()},
                                    no_store=True)
                else:
                    self._send_json({"error": f"unknown invest section {section}"},
                                    status=404)
            except Exception as exc:  # noqa: BLE001
                _log_warn(symbol or None, "api/invest", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/reprice/chain":
            # This week's expirations with normalized legs, NOT filtered
            # to Fridays, so the Level Reprice expiry picker can offer
            # Mon/Wed/Fri and 0DTE on names like AAPL and the index ETFs.
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").strip().upper()
            try:
                days = int(qs.get("days", ["8"])[0] or "8")
            except ValueError:
                days = 8
            days = max(1, min(days, 14))
            if not symbol or len(symbol) > 8:
                body = _dumps({"error": "symbol required"}).encode("utf-8")
                self.send_response(400)
            else:
                data = _reprice_week_chains(symbol, max_days=days)
                body = _dumps(data).encode("utf-8")
                self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self._cors_headers()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/search":
            qs = parse_qs(parsed.query)
            q = (qs.get("q", [""])[0] or "").strip()
            if not q or len(q) > 24:
                body = _dumps({"results": []}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            try:
                results = yahoo_search(q)
            except Exception as exc:  # noqa: BLE001
                results = []
                sys.stderr.write(f"search failed for {q!r}: {exc}\n")
            body = _dumps({"results": results}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self._cors_headers()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/scan":
            # Lightweight scan endpoint. Returns just the bits needed
            # for the watchlist scanner card to score strategies on the
            # frontend without paying for the full payload (no daily
            # bars, no full chain, no positions math). Comma-separated
            # symbols in `tickers`. Up to 25 symbols per request.
            qs = parse_qs(parsed.query)
            raw = (qs.get("tickers", [""])[0] or "").upper().strip()
            symbols = [s.strip() for s in raw.split(",") if s.strip()][:25]
            results = []
            for sym in symbols:
                try:
                    snap = build_scan_snapshot(sym)
                    results.append(snap)
                except Exception as exc:  # noqa: BLE001
                    results.append({"symbol": sym, "error": str(exc)})
            body = _dumps({"results": results}, default=str).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self._cors_headers()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/weekly_range":
            # Implied weekly range scanner. Returns ATM straddle-implied
            # range and 0.20 delta strike suggestions for each symbol.
            # Up to 25 symbols per request to bound runtime (~3s/symbol
            # on cold yfinance, ~0.5s on warm Schwab cache).
            qs = parse_qs(parsed.query)
            raw = (qs.get("tickers", [""])[0] or "").upper().strip()
            symbols = [s.strip() for s in raw.split(",") if s.strip()][:25]
            results = []
            for sym in symbols:
                try:
                    rng = build_weekly_range(sym)
                    results.append(rng)
                except Exception as exc:  # noqa: BLE001
                    results.append({"symbol": sym, "error": str(exc)})
            body = _dumps({"results": results}, default=str).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self._cors_headers()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/short_trend":
            # v5.40: the newest FINRA report's alerts, the recent ones, and
            # with ?symbol= that stock's short-interest trend.
            qs = parse_qs(parsed.query)
            if not (_STREND_AVAILABLE and _strend is not None):
                self._send_json({"error": "short-interest trend unavailable", "alerts": []}, status=503)
                return
            try:
                self._send_json(_strend.snapshot((qs.get("symbol", [""])[0] or "").strip() or None))
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)[:200], "alerts": []}, status=500)
            return
        if parsed.path == "/api/share_history":
            # v5.45: shares outstanding over time, the basis of market-cap
            # charts. "building" while a multi-class company's filings are
            # read for the first time.
            qs = parse_qs(parsed.query)
            if not _SHIST_AVAILABLE:
                self._send_json({"ok": False, "status": "error", "reason": "share history unavailable"},
                                status=503)
                return
            try:
                self._send_json(_shist.get(qs.get("symbol", [""])[0], wait=3.0), no_store=True)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "status": "error", "reason": str(exc)[:200]}, status=500)
            return
        if parsed.path == "/api/debt":
            # v5.39: the Debt & rates card for one stock.
            qs = parse_qs(parsed.query)
            try:
                self._send_json(build_debt_card(qs.get("symbol", [""])[0]))
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(exc)[:200]}, status=500)
            return
        if parsed.path == "/api/watchlist/diag":
            try:
                self._send_json(_watchlist_diag())
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/watchlist":
            try:
                data = _load_watchlist()
                # Surface the transient fallback flag as `seeded` so the client
                # won't let a fresh seed/default overwrite a richer local list.
                seeded = bool(data.pop("_seeded", False))
                data = {**data, "seeded": seeded}
                body = _dumps(data).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/prefs":
            try:
                self._send_json(_load_prefs())
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/data_source":
            # Status of the Schwab integration. Used by the frontend
            # status badge so Jerry can see at a glance whether data
            # is coming from Schwab (live) or yfinance (fallback).
            sc = None
            try:
                if _SCHWAB_AVAILABLE and _get_schwab_client is not None:
                    sc = _get_schwab_client()
            except Exception:
                sc = None
            payload = {
                "schwab": (sc.status() if sc else {"configured": False, "reason": "module_unavailable"}),
                "last_source": _LAST_SOURCE.get("source", "yfinance"),
            }
            body = _dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self._cors_headers()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/broker/schwab/authorize_url":
            try:
                c = _get_schwab_client() if (_SCHWAB_AVAILABLE and _get_schwab_client) else None
                url = c.authorize_url() if c else None
                if not url:
                    self._send_json({"error": "Schwab app key not configured"}, status=400)
                    return
                self._send_json({"url": url})
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/broker/schwab/callback":
            # One-click flow (when SCHWAB_REDIRECT_URI points here): Schwab
            # redirects the browser back with ?code=...; exchange + save.
            qs = parse_qs(parsed.query)
            code = (qs.get("code", [""])[0] or "").strip()
            ok, err = False, "Schwab not configured"
            try:
                c = _get_schwab_client() if (_SCHWAB_AVAILABLE and _get_schwab_client) else None
                if c is not None:
                    ok, err = c.exchange_code(code)
            except Exception as exc:  # noqa: BLE001
                ok, err = False, str(exc)
            page = ("<!doctype html><meta charset=utf-8><title>Schwab</title>"
                    "<body style='font-family:system-ui;background:#0f1115;color:#e8e8e8;"
                    "display:flex;align-items:center;justify-content:center;height:100vh;margin:0'>"
                    "<div style='text-align:center'>"
                    + ("<h2 style='color:#3ec78f'>Schwab reconnected ✓</h2>"
                       "<p>You can close this tab and return to the dashboard.</p>"
                       if ok else
                       f"<h2 style='color:#e06666'>Reconnect failed</h2><p>{(err or '')[:300]}</p>")
                    + "</div></body>")
            body = page.encode("utf-8")
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self._cors_headers()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path.startswith("/api/uw/"):
            # Unusual Whales endpoints. All return JSON. When UW_API_KEY
            # is missing the client returns None and we respond with
            # {configured: false} so the frontend can hide UW UI.
            uw = None
            try:
                if _UW_AVAILABLE and _uw_client is not None:
                    uw = _uw_client.get_client()
            except Exception:
                uw = None

            def _uw_send(payload: dict, status: int = 200) -> None:
                # Always include the rate snapshot so the UI status pill
                # can reflect remaining quota even on error responses.
                if uw is not None:
                    payload.setdefault("rate", uw.rate_snapshot())
                else:
                    payload.setdefault("rate", {})
                payload.setdefault("configured", uw is not None)
                body = _dumps(payload, default=str).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            if parsed.path == "/api/uw/health":
                # Sidebar pill calls this to know if UW is reachable.
                if uw is None:
                    _uw_send({"connected": False, "error": "UW_API_KEY not set"})
                    return
                hp = uw.health()
                _uw_send(hp)
                return

            if parsed.path == "/api/uw/flow_alerts":
                qs = parse_qs(parsed.query)
                symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
                if not symbol:
                    _uw_send({"error": "symbol required", "data": []}, status=400)
                    return
                try:
                    limit = int(qs.get("limit", ["50"])[0])
                except (TypeError, ValueError):
                    limit = 50
                try:
                    min_premium = int(qs.get("min_premium", ["0"])[0])
                except (TypeError, ValueError):
                    min_premium = 0
                limit = max(1, min(200, limit))
                if uw is None:
                    _uw_send({"data": []})
                    return
                data = uw.flow_alerts(symbol, limit=limit, min_premium=min_premium,
                                      newer_than=_flow_session().isoformat())
                if data is None:
                    _uw_send({"symbol": symbol, "error": _UW_DOWN}, status=502)
                    return
                _uw_send({"symbol": symbol, "data": data})
                return

            if parsed.path == "/api/uw/option_chains":
                qs = parse_qs(parsed.query)
                symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
                if not symbol:
                    _uw_send({"error": "symbol required", "data": []}, status=400)
                    return
                if uw is None:
                    _uw_send({"data": []})
                    return
                data = uw.option_chains(symbol)
                _uw_send({"symbol": symbol, "data": data or []})
                return

            if parsed.path == "/api/uw/greek_exposure":
                qs = parse_qs(parsed.query)
                symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
                if not symbol:
                    _uw_send({"error": "symbol required", "data": []}, status=400)
                    return
                if uw is None:
                    _uw_send({"data": None})
                    return
                data = uw.greek_exposure(symbol)
                _uw_send({"symbol": symbol, "data": data})
                return

            if parsed.path == "/api/uw/net_premium":
                qs = parse_qs(parsed.query)
                symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
                if not symbol:
                    _uw_send({"error": "symbol required", "data": []}, status=400)
                    return
                if uw is None:
                    _uw_send({"data": None})
                    return
                data = uw.net_premium(symbol)
                _uw_send({"symbol": symbol, "data": data})
                return

            if parsed.path == "/api/uw/market_tide":
                if uw is None:
                    _uw_send({"data": None})
                    return
                data = uw.market_tide()
                _uw_send({"data": data})
                return

            if parsed.path == "/api/uw/sector_flow":
                if uw is None:
                    _uw_send({"data": None})
                    return
                data = uw.sector_flow()
                _uw_send({"data": data})
                return

            if parsed.path == "/api/uw/friday_walls":
                # The walls into this Friday's expiry (v5.36, Codex #423):
                # one expiry's open interest and its own max pain.
                qs = parse_qs(parsed.query)
                symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
                try:
                    spot = float(qs.get("price", ["0"])[0]) or None
                except (TypeError, ValueError):
                    spot = None
                if not symbol:
                    _uw_send({"error": "symbol required"}, status=400)
                    return
                if uw is None:
                    _uw_send({"symbol": symbol, "data": None})
                    return
                try:
                    import money_map as _money_map
                    _today = datetime.now(_ET).date() if _ET is not None else date.today()
                    _uw_send({"symbol": symbol, "data": _money_map.friday_walls(uw, symbol, spot, _today)})
                except Exception as exc:  # noqa: BLE001
                    _uw_send({"error": str(exc)[:200], "symbol": symbol}, status=500)
                return

            if parsed.path == "/api/uw/hotlist":
                # Options Hotlist (v5.36): the market's hottest contracts
                # and its unusually rich and cheap volatility.
                if uw is None:
                    _uw_send({"data": None})
                    return
                try:
                    import hotlist as _hotlist
                    board = ((_wltable.get_board() if (_WLTABLE_AVAILABLE and _wltable is not None)
                              else {}) or {})
                    watch = [str(r.get("symbol") or r.get("ticker") or "") for r in (board.get("rows") or [])]
                    _uw_send({"data": _hotlist.build(uw, watch)})
                except Exception as exc:  # noqa: BLE001
                    _uw_send({"error": str(exc)[:200]}, status=500)
                return

            if parsed.path == "/api/uw/report_card":
                # Worth Selling Today graded in real dollars (v5.36): each
                # past pick priced with UW's daily history for its contracts.
                try:
                    import report_card as _report_card
                    _today = datetime.now(_ET).date() if _ET is not None else date.today()
                    hist = (lambda sym: uw.option_historic(sym)) if uw is not None else (lambda sym: None)
                    _uw_send({"data": _report_card.report(_STABLE_DIR, hist, _today)})
                except Exception as exc:  # noqa: BLE001
                    _uw_send({"error": str(exc)[:200]}, status=500)
                return

            if parsed.path == "/api/uw/buyers":
                # Insider & Congress buying (v5.34): the whole market's
                # open-market insider purchases and congressional buys,
                # grouped by stock, with Jerry's watchlist names marked.
                if uw is None:
                    _uw_send({"data": None})
                    return
                try:
                    import smart_buyers as _smart_buyers
                    board = ((_wltable.get_board() if (_WLTABLE_AVAILABLE and _wltable is not None)
                              else {}) or {})
                    watch = [str(r.get("symbol") or r.get("ticker") or "") for r in (board.get("rows") or [])]
                    _uw_send({"data": _smart_buyers.build(uw, watch)})
                except Exception as exc:  # noqa: BLE001
                    _uw_send({"error": str(exc)[:200]}, status=500)
                return

            if parsed.path == "/api/uw/money_map":
                # Big Money Map (v5.33): gamma levels, max pain, dark pool
                # levels, overnight OI, implied vs realized, insiders and
                # Congress for one ticker, in plain sentences.
                qs = parse_qs(parsed.query)
                symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
                try:
                    spot = float(qs.get("price", ["0"])[0]) or None
                except (TypeError, ValueError):
                    spot = None
                if not symbol:
                    _uw_send({"error": "symbol required"}, status=400)
                    return
                if uw is None:
                    _uw_send({"symbol": symbol, "data": None})
                    return
                try:
                    import money_map as _money_map
                    _uw_send({"symbol": symbol, "data": _money_map.build(uw, symbol, spot)})
                except Exception as exc:  # noqa: BLE001
                    _uw_send({"error": str(exc)[:200], "symbol": symbol}, status=500)
                return

            if parsed.path == "/api/uw/flow_score":
                # Decision-engine score for the active ticker. Pulls
                # today's unusual flow alerts and computes four
                # sub-scores plus an overall flow score, then
                # returns a verdict appropriate for covered-call
                # decision-making. See _compute_flow_score below.
                qs = parse_qs(parsed.query)
                symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
                try:
                    current_price = float(qs.get("price", ["0"])[0])
                except (TypeError, ValueError):
                    current_price = 0.0
                if not symbol:
                    _uw_send({"error": "symbol required"}, status=400)
                    return
                if uw is None:
                    _uw_send({"data": None})
                    return
                try:
                    payload = _compute_flow_score(uw, symbol, current_price)
                    _uw_send(payload)
                except Exception as exc:  # noqa: BLE001
                    _uw_send({"error": str(exc), "symbol": symbol}, status=500)
                return

            if parsed.path == "/api/uw/flow_trades":
                # Real-time trade-level flow for a ticker. Returns a
                # list of normalized alert dicts the frontend renders
                # as a feed. Reuses cached flow_alerts so it does not
                # cost extra UW quota on top of /api/uw/flow_score.
                qs = parse_qs(parsed.query)
                symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
                try:
                    limit = max(1, min(200, int(qs.get("limit", ["50"])[0])))
                except (TypeError, ValueError):
                    limit = 50
                if not symbol:
                    _uw_send({"error": "symbol required", "data": []}, status=400)
                    return
                if uw is None:
                    _uw_send({"data": []})
                    return
                alerts = uw.flow_alerts(symbol, limit=limit, min_premium=0,
                                        newer_than=_flow_session().isoformat())
                if alerts is None:
                    _uw_send({"symbol": symbol, "error": _UW_DOWN}, status=502)
                    return
                normalized = []
                for a in alerts:
                    try:
                        if isinstance(a, dict):
                            normalized.append(_normalize_flow_trade(a))
                    except Exception:  # noqa: BLE001
                        continue
                _uw_send({"symbol": symbol, "data": normalized})
                return

            if parsed.path == "/api/uw/strike_flow":
                # Per-strike flow snapshot for the active ticker's
                # nearest-DTE contracts. The frontend overlays this
                # on the Suggested Strikes card so Jerry sees today's
                # volume and ask-side share next to each candidate.
                qs = parse_qs(parsed.query)
                symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
                if not symbol:
                    _uw_send({"error": "symbol required", "data": []}, status=400)
                    return
                if uw is None:
                    _uw_send({"data": []})
                    return
                # Build per-strike aggregates from today's flow_alerts.
                # UW's option_chains endpoint returns full chain state
                # but is heavier; flow_alerts already covers what we
                # need for the strike card's "today's volume + ask
                # share" overlay and reuses the cache.
                alerts = uw.flow_alerts(symbol, limit=200, min_premium=0,
                                        newer_than=_flow_session().isoformat())
                if alerts is None:
                    _uw_send({"symbol": symbol, "error": _UW_DOWN}, status=502)
                    return
                buckets = {}  # (side, strike, expiry) -> aggregates
                for a in alerts:
                    if not isinstance(a, dict):
                        continue
                    try:
                        n = _normalize_flow_trade(a)
                    except Exception:  # noqa: BLE001
                        continue
                    side = n.get("side")
                    strike = n.get("strike")
                    expiry = n.get("expiry")
                    if side not in ("call", "put") or strike is None:
                        continue
                    key = (side, float(strike), str(expiry or ""))
                    b = buckets.setdefault(key, {
                        "side": side, "strike": float(strike), "expiry": expiry,
                        "volume": 0, "premium": 0.0, "ask_premium": 0.0,
                        "sweep_count": 0, "trade_count": 0,
                        "vol_oi_max": 0.0, "open_interest": None,
                    })
                    b["trade_count"] += 1
                    if n.get("size"):
                        b["volume"] += int(n["size"] or 0)
                    prem = float(n.get("premium") or 0)
                    b["premium"] += prem
                    b["ask_premium"] += prem * (n.get("ask_side_pct") or 0.0)
                    if n.get("is_sweep"):
                        b["sweep_count"] += 1
                    if n.get("vol_oi_ratio") and n["vol_oi_ratio"] > b["vol_oi_max"]:
                        b["vol_oi_max"] = n["vol_oi_ratio"]
                    if n.get("open_interest") is not None:
                        b["open_interest"] = n["open_interest"]
                rows = list(buckets.values())
                # Sort by total premium desc so the card can pick top N.
                rows.sort(key=lambda r: r["premium"], reverse=True)
                _uw_send({"symbol": symbol, "data": rows})
                return

            if parsed.path == "/api/uw/premium_richness":
                # Single-ticker premium richness — used by the
                # watchlist Premium Richness scanner. Lightweight:
                # one ticker_options_volume call plus one iv_rank.
                qs = parse_qs(parsed.query)
                symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
                if not symbol:
                    _uw_send({"error": "symbol required"}, status=400)
                    return
                if uw is None:
                    _uw_send({"data": None})
                    return
                try:
                    payload = _compute_premium_richness(uw, symbol)
                    _uw_send(payload)
                except Exception as exc:  # noqa: BLE001
                    _uw_send({"error": str(exc), "symbol": symbol}, status=500)
                return

            if parsed.path == "/api/uw/momentum":
                # Intraday momentum scoring: blends UW flow score with
                # session price action (gap, % from open, RVOL). Used
                # by the Momentum scanner card. One UW flow_alerts
                # call per ticker (cached).
                qs = parse_qs(parsed.query)
                symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
                if not symbol:
                    _uw_send({"error": "symbol required"}, status=400)
                    return
                try:
                    payload = _compute_momentum_score(uw, symbol)
                    _uw_send(payload)
                except Exception as exc:  # noqa: BLE001
                    _uw_send({"error": str(exc), "symbol": symbol}, status=500)
                return

            if parsed.path == "/api/uw/market_dashboard":
                # Market-wide flow snapshot. Aggregates market_tide,
                # sector_flow, and a small spike list into one payload.
                # Cached server-side (60s TTL on each underlying call).
                if uw is None:
                    _uw_send({"data": None})
                    return
                try:
                    tide = uw.market_tide() or None
                    sector = uw.sector_flow() or None
                    spike = uw.spike() or None
                    _uw_send({
                        "tide": tide,
                        "sector": sector,
                        "spike": spike,
                    })
                except Exception as exc:  # noqa: BLE001
                    _uw_send({"error": str(exc)}, status=500)
                return

            if parsed.path == "/api/uw/market_scan_candidates":
                # First step of the market-wide UW scanner. Pulls today's
                # market-wide unusual flow alerts (no ticker filter),
                # aggregates by symbol to find tickers with the most
                # unusual activity, and returns a deduped candidate list.
                # Frontend then iterates over candidates and calls
                # /api/uw/market_scan_score per ticker for the slow part
                # (flow score + earnings + IV rank) so progress can be
                # streamed.
                qs = parse_qs(parsed.query)
                try:
                    limit = max(10, min(100, int(qs.get("limit", ["50"])[0])))
                except (TypeError, ValueError):
                    limit = 50
                exclude_raw = (qs.get("exclude", [""])[0] or "").upper()
                exclude_set = {s.strip() for s in exclude_raw.split(",") if s.strip()}
                if uw is None:
                    _uw_send({"candidates": []})
                    return
                try:
                    alerts = uw.market_flow_alerts(limit=300, min_premium=50000,
                                                   newer_than=_flow_session().isoformat())
                    if alerts is None:
                        _uw_send({"error": _UW_DOWN}, status=502)
                        return
                    # Aggregate per-symbol: total premium, ask-side share, alert count.
                    by_sym: dict[str, dict] = {}
                    for a in alerts:
                        if not isinstance(a, dict):
                            continue
                        sym = a.get("ticker_symbol") or a.get("ticker") or a.get("symbol")
                        if not sym:
                            continue
                        sym = sym.upper().strip()
                        if not sym or sym in exclude_set:
                            continue
                        try:
                            prem = float(a.get("total_premium") or a.get("premium") or 0)
                        except (TypeError, ValueError):
                            prem = 0.0
                        if prem <= 0:
                            continue
                        ap = _uw_side_shares(a)[0] or 0.0
                        side = (a.get("type") or a.get("option_type") or "").lower()
                        is_call = side.startswith("c")
                        is_put = side.startswith("p")
                        b = by_sym.setdefault(sym, {
                            "symbol": sym, "total_premium": 0.0, "ask_premium": 0.0,
                            "alert_count": 0, "call_premium": 0.0, "put_premium": 0.0,
                        })
                        b["total_premium"] += prem
                        b["ask_premium"] += prem * ap
                        b["alert_count"] += 1
                        if is_call:
                            b["call_premium"] += prem
                        elif is_put:
                            b["put_premium"] += prem
                    # Rank by total premium magnitude — biggest "smart money" tickers first.
                    candidates = sorted(by_sym.values(),
                                        key=lambda r: r["total_premium"], reverse=True)[:limit]
                    _uw_send({"candidates": candidates})
                except Exception as exc:  # noqa: BLE001
                    _uw_send({"error": str(exc), "candidates": []}, status=500)
                return

            if parsed.path == "/api/uw/market_scan_score":
                # Per-ticker scoring for the market-wide scanner. Combines
                # the existing flow-score helper with a Schwab quote and a
                # next-earnings lookup. Earnings dates come from yfinance
                # (already cached) so they don't add UW load.
                qs = parse_qs(parsed.query)
                symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
                if not symbol:
                    _uw_send({"error": "symbol required"}, status=400)
                    return
                if uw is None:
                    _uw_send({"data": None})
                    return
                # Live quote (Schwab if available; falls back gracefully).
                last_price = None
                change_pct = None
                sc_for_quote = _schwab()
                if sc_for_quote is not None:
                    try:
                        q = sc_for_quote.get_quote(symbol)
                        if q:
                            last_price = q.get("last")
                            change_pct = q.get("change_pct")
                    except Exception:
                        pass
                # Next earnings — use the existing yfinance-backed helper.
                # Returns (within_week_bool, "YYYY-MM-DD" | None).
                next_earnings = None
                days_to_earnings = None
                earnings_class = "none"  # "imminent" | "soon" | "none"
                try:
                    _, ed_iso = check_earnings(symbol)
                    if ed_iso:
                        next_earnings = ed_iso
                        ed_date = datetime.strptime(ed_iso, "%Y-%m-%d").date()
                        days_to_earnings = (ed_date - date.today()).days
                        if 0 <= days_to_earnings <= 7:
                            earnings_class = "imminent"
                        elif 0 <= days_to_earnings <= 14:
                            earnings_class = "soon"
                except Exception:
                    pass
                # Flow score (uses cached UW data).
                flow_score = None
                try:
                    flow_score = _compute_flow_score(uw, symbol, float(last_price or 0))
                except Exception:
                    flow_score = None
                iv_rank = None
                try:
                    iv_rank = (_uw_iv_rank(uw, symbol) or {}).get("rank")
                except Exception as exc:  # noqa: BLE001
                    _log_warn(symbol, "scanner.iv_rank", exc)
                # Total options premium today across ALL trades (not just
                # unusual). UW's flow_alerts only captures unusual flow,
                # which can be a small slice of the day's total — e.g.
                # AKAM might have $10M+ total premium with only $112K
                # flagged as unusual. ticker_options_volume covers the
                # full-day picture and is what the UW website chart shows.
                try:
                    day = _uw_options_day(uw.ticker_options_volume(symbol))
                except Exception as exc:  # noqa: BLE001
                    _log_warn(symbol, "scanner.options_volume", exc)
                    day = _uw_options_day(None)
                # Net premium = call premium - put premium. The UW chart in
                # screenshot shows this as "Net Prem". When call_premium and
                # put_premium are available, compute it; otherwise leave None.
                net_premium_today = None
                if day["call_premium"] is not None and day["put_premium"] is not None:
                    net_premium_today = day["call_premium"] - day["put_premium"]

                # Analyst catalyst signals — lightweight subset of the full
                # analyst card. Only the fields the scanner ranks on:
                # fresh_upgrade / fresh_downgrade booleans and upside_pct.
                # The 30-min cache on the analyst client means a full scan
                # pays the cost once per ticker per session.
                analyst_signal = {
                    "fresh_upgrade": False,
                    "fresh_downgrade": False,
                    "upside_pct": None,
                    "above_high_target": False,
                }
                if _ANALYST_AVAILABLE:
                    try:
                        analyst_client = _analyst_client.get_client()
                        adata = analyst_client.get_analyst_data(symbol, current_price=last_price)
                        if adata and adata.get("data_available"):
                            v = adata.get("verdict") or {}
                            t = adata.get("targets") or {}
                            analyst_signal["fresh_upgrade"] = bool(v.get("fresh_upgrade"))
                            analyst_signal["fresh_downgrade"] = bool(v.get("fresh_downgrade"))
                            analyst_signal["upside_pct"] = t.get("upside_pct")
                            # "above highest target" = upside_to_high_pct < -5
                            uth = t.get("upside_to_high_pct")
                            if uth is not None and uth < -5:
                                analyst_signal["above_high_target"] = True
                    except Exception as exc:
                        _log_warn(symbol, "scanner.analyst", exc)

                _uw_send({
                    "symbol": symbol,
                    "last_price": last_price,
                    "change_pct": change_pct,
                    "next_earnings": next_earnings,
                    "days_to_earnings": days_to_earnings,
                    "earnings_class": earnings_class,
                    "iv_rank": iv_rank,
                    "flow_score": flow_score,
                    "total_premium_today": day["total_premium"],
                    "total_volume_today": day["total_volume"],
                    "call_premium_today": day["call_premium"],
                    "put_premium_today": day["put_premium"],
                    "call_volume_today": day["call_volume"],
                    "put_volume_today": day["put_volume"],
                    "net_premium_today": net_premium_today,
                    "put_call_ratio": day["put_call_ratio"],
                    "avg_volume_30d": day["avg_volume"],
                    "analyst": analyst_signal,
                })
                return

            if parsed.path == "/api/uw/debug":
                # Diagnostic endpoint — dumps the raw response from any UW
                # method by name. Useful for verifying field shapes when
                # adding new columns. Example: /api/uw/debug?method=ticker_options_volume&symbol=ALAB
                qs = parse_qs(parsed.query)
                method = (qs.get("method", [""])[0] or "").strip()
                symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
                allowed = {
                    "ticker_options_volume", "stock_state", "flow_alerts", "iv_rank",
                    "option_chains", "greek_exposure", "net_premium",
                    "market_tide", "sector_flow", "spike",
                }
                if method not in allowed or uw is None:
                    _uw_send({"error": f"unknown method or UW off; allowed: {sorted(allowed)}"}, status=400)
                    return
                try:
                    fn = getattr(uw, method, None)
                    if fn is None:
                        _uw_send({"error": f"method {method} not on client"}, status=400)
                        return
                    if method in {"market_tide", "sector_flow", "spike"}:
                        result = fn()
                    elif method == "flow_alerts":
                        result = fn(symbol or "AAPL")
                    else:
                        result = fn(symbol or "AAPL")
                    _uw_send({"method": method, "symbol": symbol, "result": result})
                except Exception as exc:  # noqa: BLE001
                    _uw_send({"error": str(exc)}, status=500)
                return

            # Unknown UW subpath — explicit 404 so client knows.
            _uw_send({"error": f"unknown UW endpoint {parsed.path}"}, status=404)
            return
        if parsed.path == "/api/basing":
            # Mean-reversion / intraday basing tool. Returns:
            #   today_pct        — % from yesterday's close
            #   typical_dow      — { median, p10, p90, samples } same weekday
            #                      close-vs-prior-close stats from lookback
            #   stretched        — bool, |today_pct| > 1.5 * max(|p10|,|p90|)
            #   poc_price        — Point of Control (highest volume bin)
            #   tpo_price        — Time Price Opportunity (most-time-spent bin)
            #   bins             — list of {price, time_min, volume} buckets
            #   value_area       — {high, low} 70% volume range around POC
            #   holding_base     — bool, last 30 min within 0.5% of POC
            #   bounce_signal    — bool, stretched AND holding_base
            #   bin_width        — width per bucket
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", ["AAPL"])[0] or "AAPL").upper().strip()
            try:
                lookback_weeks = int(qs.get("weeks", ["12"])[0])
            except (TypeError, ValueError):
                lookback_weeks = 12
            try:
                payload = build_basing_profile(symbol, lookback_weeks)
                body = _dumps(payload, default=str).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/juice":
            # Premium Juice snapshot — instant serve, lazy background scan.
            try:
                self._send_json(_juice.snapshot(), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/juice", exc)
                self._send_json({"error": str(exc), "rows": []}, status=500)
            return
        if parsed.path == "/api/live" or parsed.path.startswith("/api/live/"):
            # The Live Scanner (v5.29): snapshot, one symbol's Setup Check,
            # and the setup list with the vocabulary the editor needs.
            if not (_LIVE_AVAILABLE and _live is not None):
                self._send_json({"error": "live scanner unavailable"}, status=503)
                return
            section = parsed.path[len("/api/live"):].lstrip("/")
            qs = parse_qs(parsed.query)
            try:
                if section == "":
                    since = qs.get("since", [""])[0]
                    try:
                        since_ts = float(since) if since else None
                    except ValueError:
                        since_ts = None
                    snap = _live.snapshot(since_ts=since_ts)
                    # v5.41: high-debt stocks being shorted, with today's move.
                    # The screen polls every 10 seconds; the list is rebuilt
                    # at most once a minute.
                    if _STREND_AVAILABLE and _strend is not None:
                        hit = _SHORT_DEBT_CACHE.get("v")
                        if hit and time.time() - hit[0] < 60:
                            snap["short_debt"] = hit[1]
                        else:
                            try:
                                # the last finished scan's rows, not half a board mid-scan (Codex, #428)
                                board_rows = _scanner_board_rows()
                                snap["short_debt"] = _strend.shorted_debt(board_rows, _live.prices())
                                _SHORT_DEBT_CACHE["v"] = (time.time(), snap["short_debt"])
                            except Exception as exc:  # noqa: BLE001
                                snap["short_debt"] = {"rows": [], "error": str(exc)[:160]}
                    self._send_json(snap, no_store=True)
                elif section == "check":
                    self._send_json(_live.check(qs.get("symbol", [""])[0]), no_store=True)
                elif section == "setups":
                    self._send_json({"setups": _live.setups(), "meta": _live.meta()}, no_store=True)
                else:
                    self._send_json({"error": f"unknown live section {section}"}, status=404)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/live", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/week_extremes":
            sym = (parse_qs(parsed.query).get("symbol", [""])[0] or "").strip().upper()
            if not sym:
                self._send_json({"ok": False, "error": "symbol required"}, status=400)
                return
            try:
                self._send_json(week_extremes_for(sym), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(sym, "api/week_extremes", exc)
                self._send_json({"ok": False, "error": str(exc)}, status=500)
            return
        if parsed.path == "/api/stretch" or parsed.path.startswith("/api/stretch/"):
            if not _STRETCH_AVAILABLE:
                self._send_json({"error": "at the line unavailable", "rows": []}, status=503)
                return
            section = parsed.path[len("/api/stretch"):].lstrip("/")
            qs = parse_qs(parsed.query)
            try:
                if section == "":
                    self._send_json(_stretch.snapshot(), no_store=True)
                elif section in ("detail", "profile"):
                    sym = (qs.get("symbol", [""])[0] or "").strip().upper()
                    if not sym:
                        self._send_json({"error": "symbol required"}, status=400)
                        return
                    out = _stretch.detail(sym) if section == "detail" else _stretch.profile_for(sym)
                    self._send_json(out, status=404 if not out.get("ok") else 200, no_store=True)
                elif section == "status":
                    self._send_json(_stretch.status(), no_store=True)
                elif section == "alerts":
                    days = qs.get("days", [""])[0]
                    self._send_json({"rows": _stretch.alerts_log(int(days) if days.isdigit() else 30)},
                                    no_store=True)
                elif section == "config":
                    self._send_json({"config": _stretch.config(),
                                     "version": _stretch.STRETCH_SCAN_VERSION,
                                     "evidence": _stretchev.SCHEMA}, no_store=True)
                else:
                    self._send_json({"error": f"unknown stretch section {section}"}, status=404)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/stretch", exc)
                self._send_json({"error": str(exc), "rows": []}, status=500)
            return
        if parsed.path == "/api/daily-edge" or parsed.path.startswith("/api/daily-edge/"):
            if not _DEDGE_AVAILABLE:
                self._send_json({"error": "daily edge unavailable", "rows": []}, status=503)
                return
            section = parsed.path[len("/api/daily-edge"):].lstrip("/")
            try:
                if section == "":
                    self._send_json(_dedge.snapshot(), no_store=True)
                elif section == "forward":
                    self._send_json(_dedge.forward(), no_store=True)
                elif section == "status":
                    self._send_json(_dedge.status(), no_store=True)
                else:
                    self._send_json({"error": f"unknown daily-edge section {section}"}, status=404)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/daily-edge", exc)
                self._send_json({"error": str(exc), "rows": []}, status=500)
            return
        if parsed.path == "/api/spike" or parsed.path.startswith("/api/spike/"):
            if not _SPIKE_AVAILABLE:
                self._send_json({"error": "sold into strength unavailable", "rows": []},
                                status=503)
                return
            section = parsed.path[len("/api/spike"):].lstrip("/")
            qs = parse_qs(parsed.query)
            try:
                if section == "":
                    top = qs.get("top", [""])[0]
                    self._send_json(_spike.snapshot(int(top) if top.isdigit() else None),
                                    no_store=True)
                elif section == "detail":
                    sym = (qs.get("symbol", [""])[0] or "").strip().upper()
                    if not sym:
                        self._send_json({"error": "symbol required"}, status=400)
                        return
                    out = _spike.detail(sym)
                    self._send_json(out, status=404 if not out.get("ok") else 200,
                                    no_store=True)
                elif section == "status":
                    self._send_json(_spike.status(), no_store=True)
                elif section == "config":
                    self._send_json({"config": _spike.config(),
                                     "version": _spike.SPIKE_SCAN_VERSION,
                                     "evidence": _spikeev.SPIKE_EVIDENCE_VERSION,
                                     "measured": {k: v for k, v in _spikeev.left_model().items()
                                                  if k != "study"}}, no_store=True)
                else:
                    self._send_json({"error": f"unknown spike section {section}"},
                                    status=404)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/spike", exc)
                self._send_json({"error": str(exc), "rows": []}, status=500)
            return
        if parsed.path == "/api/hf" or parsed.path.startswith("/api/hf/"):
            # Hedge Fund Intelligence (HEDGE_FUND_INTEL.md). Phase 1: the
            # Named Fund Watch. Offline it still answers 200 with what is
            # stored and NOT READ YET for the rest.
            if not _HF_AVAILABLE:
                self._send_json({"error": "hedge fund intelligence unavailable", "managers": []},
                                status=503)
                return
            section = parsed.path[len("/api/hf"):].lstrip("/")
            qs = parse_qs(parsed.query)
            try:
                # Every hedge branch now lives in hf_routes. This handler keeps
                # what it owns — the socket, the headers, the cache directive
                # and the log line — and nothing else.
                payload, status = _hfroutes.handle(section, qs)
                self._send_json(payload, status=status, no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/hf", exc)
                self._send_json({"error": str(exc), "managers": []}, status=500)
            return
        if parsed.path == "/api/patterns":
            # Per-stock pattern discovery (v3.44) — cached 6h per symbol.
            try:
                q = parse_qs(parsed.query)
                sym = (q.get("symbol") or [""])[0]
                self._send_json(_patterns.discover_cached(sym), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/patterns", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/patterns/watches":
            try:
                _patterns.ensure_pinger()
                self._send_json(_patterns.check_watches(), no_store=True)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc), "watches": []}, status=500)
            return
        if parsed.path == "/api/patterns/intraday":
            # Cached intraday-sequence result and/or job status (v3.45).
            try:
                q = parse_qs(parsed.query)
                job = (q.get("job") or [""])[0]
                if job:
                    self._send_json(_patterns.intraday_status(job), no_store=True)
                else:
                    self._send_json(_patterns.intraday_cached((q.get("symbol") or [""])[0]), no_store=True)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/backtest/status":
            # Poll a running backtest job (v3.43).
            try:
                q = parse_qs(parsed.query)
                self._send_json(_backtest.job_status((q.get("job") or [""])[0]), no_store=True)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/plans":
            try:
                self._send_json({"plans": _bt_plans.list_plans(),
                                 "adherence": _bt_plans.adherence(_load_trade_journal()),
                                 "not_automation": _bt_plans.NOT_AUTOMATION}, no_store=True)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/backtest/last":
            # Last completed backtest (persisted) — survives reloads/restarts.
            try:
                self._send_json(_backtest.last_result(), no_store=True)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/radar":
            # Reversal Radar snapshot — served instantly; the background
            # worker (re)starts lazily while the market is open.
            try:
                self._send_json(_intraday.radar_snapshot(), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/radar", exc)
                self._send_json({"error": str(exc), "long": [], "short": []}, status=500)
            return
        if parsed.path == "/api/radar/report":
            try:
                self._send_json(_intraday.radar_report(), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/radar/report", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/intraday":
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
            if not symbol:
                self._send_json({"error": "symbol required"}, status=400)
                return
            try:
                self._send_json(_intraday.intraday_chart_payload(symbol), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(symbol, "api/intraday", exc)
                self._send_json({"error": str(exc), "symbol": symbol}, status=500)
            return
        if parsed.path == "/api/expected_move":
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
            expiry = (qs.get("expiry", [""])[0] or "").strip()
            if not symbol:
                self._send_json({"error": "symbol required"}, status=400)
                return
            try:
                self._send_json(build_expected_move(symbol, expiry), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/expected_move", exc)
                self._send_json({"error": str(exc), "symbol": symbol}, status=500)
            return
        if parsed.path == "/api/earnings_ladder":
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", ["AAPL"])[0] or "AAPL").upper().strip()
            try:
                n = int(qs.get("n", ["8"])[0])
            except (TypeError, ValueError):
                n = 8
            n = max(1, min(20, n))
            try:
                payload = build_earnings_ladder(symbol, n)
                body = _dumps(payload, default=str).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc), "symbol": symbol}, status=500)
            return
        if parsed.path == "/api/market_calendar/earnings":
            qs = parse_qs(parsed.query)
            try:
                days = int(qs.get("days", ["14"])[0])
            except (TypeError, ValueError):
                days = 14
            days = max(1, min(45, days))
            try:
                self._send_json(_mc_snapshot("earnings", days))
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/market_calendar/earnings", exc)
                self._send_json({"error": str(exc), "entries": []}, status=500)
            return
        if parsed.path == "/api/market_calendar/earnings_extra":
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
            if not symbol:
                self._send_json({"error": "symbol required"}, status=400)
                return
            try:
                self._send_json(build_earnings_extra(symbol))
            except Exception as exc:  # noqa: BLE001
                _log_warn(symbol, "api/market_calendar/earnings_extra", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/market_calendar/economic":
            qs = parse_qs(parsed.query)
            try:
                days = int(qs.get("days", ["21"])[0])
            except (TypeError, ValueError):
                days = 21
            days = max(1, min(45, days))
            try:
                self._send_json(_mc_snapshot("economic", days))
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/market_calendar/economic", exc)
                self._send_json({"error": str(exc), "events": []}, status=500)
            return
        if parsed.path == "/api/strategy/ema_pullback":
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", ["AAPL"])[0] or "AAPL").upper().strip()
            direction = (qs.get("direction", ["long"])[0] or "long").lower().strip()
            try:
                lookback = max(120, min(1825, int(qs.get("lookback", ["365"])[0])))
            except (TypeError, ValueError):
                lookback = 365
            def _qint(name, default):
                try:
                    return int(qs.get(name, [str(default)])[0])
                except (TypeError, ValueError):
                    return default
            ema_fast = _qint("ema_fast", 9)
            ema_med = _qint("ema_med", 21)
            ema_slow = _qint("ema_slow", 50)
            slope_bars = _qint("slope_bars", 10)
            try:
                payload = backtest_ema_pullback(symbol, direction=direction,
                                                lookback_days=lookback,
                                                ema_fast=ema_fast, ema_med=ema_med,
                                                ema_slow=ema_slow, slope_bars=slope_bars)
                body = _dumps(payload, default=str).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc), "symbol": symbol}, status=500)
            return
        if parsed.path == "/api/strategy/ema_pullback_state":
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
            direction = (qs.get("direction", ["long"])[0] or "long").lower().strip()
            def _qint(name, default):
                try:
                    return int(qs.get(name, [str(default)])[0])
                except (TypeError, ValueError):
                    return default
            ema_fast = _qint("ema_fast", 9)
            ema_med = _qint("ema_med", 21)
            ema_slow = _qint("ema_slow", 50)
            slope_bars = _qint("slope_bars", 10)
            if not symbol:
                self._send_json({"error": "symbol required"}, status=400)
                return
            try:
                payload = ema_pullback_setup_state(symbol, direction=direction,
                                                   ema_fast=ema_fast, ema_med=ema_med,
                                                   ema_slow=ema_slow, slope_bars=slope_bars)
                body = _dumps(payload, default=str).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc), "symbol": symbol}, status=500)
            return
        if parsed.path == "/api/trade_builder/multi_exp":
            # Cross-expiration Trade Builder data.
            #
            # For each available expiration up to N weeks out, load the
            # chain, pick the call closest to target_delta and the put
            # closest to -target_delta, compute the trade math, and
            # return one row per expiration. Frontend renders the rows
            # as a comparison table and re-uses the same scoring logic
            # used for the single-expiration TradeBuilderCard.
            #
            # Sequential yfinance/Schwab calls — typically 5-7
            # expirations × ~0.5-1.5s each = 3-10s for a fresh fetch.
            # Each chain call hits its own cache after that, so a
            # second request is fast.
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
            try:
                target_delta = float(qs.get("delta", ["0.20"])[0])
            except (TypeError, ValueError):
                target_delta = 0.20
            try:
                max_weeks = int(qs.get("max_weeks", ["8"])[0])
            except (TypeError, ValueError):
                max_weeks = 8
            max_weeks = max(1, min(max_weeks, 13))

            if not symbol:
                self._send_json({"error": "symbol required"}, status=400)
                return

            try:
                # Get the available expirations list first
                target_fri = next_friday()
                _, _, _, expirations = load_option_chain(symbol, target_fri, None)
                if not expirations:
                    self._send_json({"symbol": symbol, "expirations": [], "rows": []})
                    return

                # Get current spot — use Schwab if available, else fall
                # back to a single yfinance .info lookup
                spot = None
                sc = _schwab()
                if sc is not None:
                    try:
                        q = sc.get_quote(symbol)
                        if q:
                            spot = q.get("last")
                    except Exception:
                        pass
                if spot is None:
                    try:
                        spot = float(yf.Ticker(symbol).fast_info.last_price)
                    except Exception:
                        spot = None

                rows = []
                for exp_str in expirations[:max_weeks]:
                    try:
                        calls, puts, _exp, _exps = load_option_chain(symbol, target_fri, exp_str)
                    except Exception as exc:
                        _log_warn(symbol, f"trade_builder.{exp_str}", exc)
                        continue

                    # Pick call closest to +target_delta, put closest to -target_delta
                    def mid(o):
                        b = o.get("bid") or 0
                        a = o.get("ask") or 0
                        if b > 0:
                            return b
                        if a > 0:
                            return (b + a) / 2
                        return o.get("last") or 0

                    call_pool = [c for c in calls if c.get("delta") is not None
                                 and 0.02 < c["delta"] < 0.50]
                    put_pool  = [p for p in puts  if p.get("delta") is not None
                                 and -0.50 < p["delta"] < -0.02]

                    call_pick = None
                    put_pick = None
                    if call_pool:
                        call_pick = min(call_pool, key=lambda c: abs(c["delta"] - target_delta))
                    if put_pool:
                        put_pick = min(put_pool, key=lambda p: abs(p["delta"] + target_delta))

                    # Compute DTE
                    try:
                        exp_date = datetime.strptime(exp_str, "%Y-%m-%d").date()
                        dte = max(1, (exp_date - date.today()).days)
                    except Exception:
                        dte = None

                    row: dict = {
                        "expiration": exp_str,
                        "dte": dte,
                        "call": None,
                        "put": None,
                    }
                    if call_pick and spot:
                        cm = mid(call_pick)
                        row["call"] = {
                            "strike": call_pick.get("strike"),
                            "delta": call_pick.get("delta"),
                            "iv": call_pick.get("iv"),
                            "mid": cm,
                            "bid": call_pick.get("bid"),
                            "ask": call_pick.get("ask"),
                            "open_interest": call_pick.get("openInterest"),
                            "volume": call_pick.get("volume"),
                            "premium_pct_of_stock": (cm / spot * 100) if spot > 0 else None,
                            "annualized_pct": (cm / spot * 365 / dte * 100) if (spot > 0 and dte) else None,
                            "pop_pct": (1 - abs(call_pick.get("delta") or 0)) * 100,
                            "breakeven": (call_pick.get("strike") or 0) + cm,
                            "max_profit_per_contract": cm * 100,
                        }
                    if put_pick and spot:
                        pm = mid(put_pick)
                        ps = put_pick.get("strike") or 0
                        row["put"] = {
                            "strike": ps,
                            "delta": put_pick.get("delta"),
                            "iv": put_pick.get("iv"),
                            "mid": pm,
                            "bid": put_pick.get("bid"),
                            "ask": put_pick.get("ask"),
                            "open_interest": put_pick.get("openInterest"),
                            "volume": put_pick.get("volume"),
                            "premium_pct_of_strike": (pm / ps * 100) if ps > 0 else None,
                            "annualized_pct": (pm / ps * 365 / dte * 100) if (ps > 0 and dte) else None,
                            "pop_pct": (1 - abs(put_pick.get("delta") or 0)) * 100,
                            "if_assigned_at": ps - pm,
                            "discount_pct": ((spot - (ps - pm)) / spot * 100) if spot > 0 else None,
                            "capital_required": ps * 100,
                            "max_profit_per_contract": pm * 100,
                        }
                    rows.append(row)

                payload = {
                    "symbol": symbol,
                    "spot": spot,
                    "target_delta": target_delta,
                    "expirations": expirations,
                    "rows": rows,
                    "as_of": datetime.now().isoformat(),
                }
                body = _dumps(payload, default=str).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:
                _log_warn(symbol, "api/trade_builder/multi_exp", exc)
                self._send_json({"error": str(exc), "symbol": symbol}, status=500)
            return
        if parsed.path == "/api/swings":
            if not _SWINGS_AVAILABLE:
                self._send_json({"error": "swings unavailable"}, status=503)
                return
            # (helper defined once, cached 60s: the swing_projection section
            # of thresholds.json, repo defaults + data-dir overlay — the same
            # discipline every other engine's tunables follow.)
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
            if not symbol:
                self._send_json({"error": "symbol required"}, status=400)
                return
            # Sensitivity is a NAME now (v4.54): the threshold is scaled to
            # each stock's own travel, so "Standard" means the same thing
            # about a stock rather than the same number on every stock. An
            # explicit pct= still wins, for callers that want one.
            sens = (qs.get("sens", ["standard"])[0] or "standard").lower()
            if sens not in ("sensitive", "standard", "major"):
                sens = "standard"
            try:
                raw = qs.get("pct", [None])[0]
                pct = float(raw) if raw not in (None, "", "auto") else None
            except (TypeError, ValueError):
                pct = None
            try:
                rawmin = qs.get("min", [None])[0]
                mm = float(rawmin) if rawmin not in (None, "", "auto") else None
            except (TypeError, ValueError):
                mm = None
            period = qs.get("period", ["1y"])[0]
            pctc = max(0.03, min(0.30, pct)) if pct else None
            mmc = max(1.0, min(60.0, mm)) if mm else None
            # Optional what-if race (target % vs stop % from the current
            # swing's depth) — part of the cache identity because it lands
            # inside the payload.
            def _qf(name):
                try:
                    v = qs.get(name, [None])[0]
                    return None if v in (None, "") else max(0.5, min(80.0, float(v)))
                except (TypeError, ValueError):
                    return None
            wt, ws = _qf("wt"), _qf("ws")
            skey = (symbol, period, round(pctc, 4) if pctc else sens,
                    round(mmc, 2) if mmc else "auto", wt, ws)
            now = time.time()
            with _SWINGS_LOCK:
                hit = _SWINGS_CACHE.get(skey)
            if hit is not None and (now - hit[0]) < _SWINGS_TTL:
                self._send_json(hit[1])
                return
            # Best-effort UW options-flow read, folded into the swing scores.
            # One cached per-ticker call; degrades silently if UW is off.
            flow = None
            try:
                if _UW_AVAILABLE and _uw_client is not None:
                    uw = _uw_client.get_client()
                    if uw is not None:
                        flow = _compute_flow_score(uw, symbol, 0.0)
            except Exception as exc:  # noqa: BLE001
                _log_warn(symbol, "api/swings.flow", exc)
                flow = None
            try:
                # Reuse the app's Schwab-first, cached daily history (already
                # warm from loading the symbol on Trade) instead of letting
                # swings do a fresh yfinance download — the slow part of
                # opening Patterns. 10y (v4.50) so the reversal projection's
                # survival cohorts have real membership: a 12% zigzag over
                # 2 years yields perhaps five completed swings per
                # direction, and nothing honest is conditional on five.
                bars = None
                depth = {"1y": 260, "2y": 520, "5y": 1260, "10y": 2600}.get(period)
                if depth:
                    try:
                        bars = load_daily(symbol, depth)
                    except Exception:
                        bars = None
                # Declared split dates guard the historical legs; empty
                # offline — the engine's single-day credibility check still
                # stands behind it.
                try:
                    splits = _gap_actions(symbol).get("splits") or set()
                except Exception:
                    splits = set()
                # The deepest earnings history the app has (v4.51). A ten-year
                # swing card with four years of report dates would score every
                # older episode "clean" purely because nobody looked.
                try:
                    deep_earn = _deep_earn_hist(symbol)
                except Exception:
                    deep_earn = None
                res = _swings.analyze(symbol, period=period, pct=pctc,
                                      sensitivity=sens,
                                      min_move_pct=mmc, flow=flow, bars=bars,
                                      split_dates=splits,
                                      projection_cfg=_swing_projection_cfg(),
                                      what_if_target_pct=wt,
                                      what_if_stop_pct=ws,
                                      deep_earnings=deep_earn)
                with _SWINGS_LOCK:
                    _SWINGS_CACHE[skey] = (time.time(), res)
                    if len(_SWINGS_CACHE) > 128:
                        _SWINGS_CACHE.pop(min(_SWINGS_CACHE,
                                             key=lambda k: _SWINGS_CACHE[k][0]), None)
                self._send_json(res)
            except Exception as exc:  # noqa: BLE001
                _log_warn(symbol, "api/swings", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/news":
            if not _NEWS_AVAILABLE:
                self._send_json({"error": "news unavailable", "items": []}, status=503)
                return
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
            name = (qs.get("name", [""])[0] or "").strip()
            if not symbol:
                self._send_json({"error": "symbol required", "items": []}, status=400)
                return
            try:
                self._send_json(_news.get_news(symbol, name=name or None, limit=40))
            except Exception as exc:  # noqa: BLE001
                _log_warn(symbol, "api/news", exc)
                self._send_json({"error": str(exc), "items": []}, status=500)
            return
        if parsed.path == "/api/profile":
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
            if not symbol:
                self._send_json({"error": "symbol required"}, status=400)
                return
            try:
                self._send_json(build_profile(symbol))
            except Exception as exc:  # noqa: BLE001
                _log_warn(symbol, "api/profile", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/finviz_news":
            if not _FINVIZ_NEWS_AVAILABLE:
                self._send_json({"configured": False, "error": "finviz news unavailable", "items": []})
                return
            qs = parse_qs(parsed.query)
            try:
                limit = int(qs.get("limit", ["60"])[0])
            except (TypeError, ValueError):
                limit = 60
            try:
                self._send_json(_finviz_news.get_news(limit=max(1, min(120, limit))))
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/finviz_news", exc)
                self._send_json({"configured": True, "error": str(exc), "items": []}, status=500)
            return
        if parsed.path == "/api/watchlist_table":
            if not _WLTABLE_AVAILABLE:
                self._send_json({"error": "watchlist table unavailable", "rows": []}, status=503)
                return
            try:
                board = _wltable.get_board()
                # v5.40: each row's short-interest trend (FINRA), and the
                # newest report in the version stamp so a new report shows.
                si = None
                if _STREND_AVAILABLE and _strend is not None:
                    board["rows"] = _strend.board_fields(board.get("rows") or [])
                    si = _strend.latest_settlement()
                # Version stamp: changes when a scan chunk publishes (scanned
                # advances) or a scan completes (last_scan). Unchanged board →
                # 304 for pollers + the body is serialized once per version.
                st = board.get("status") or {}
                tag = f'W/"wlt-{st.get("last_scan")}-{st.get("scanned")}-{board.get("count")}-{si}"'
                self._send_json(board, etag=tag)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/watchlist_table", exc)
                self._send_json({"error": str(exc), "rows": []}, status=500)
            return
        if parsed.path == "/api/watchlist_table/scan":
            if not _WLTABLE_AVAILABLE:
                self._send_json({"error": "watchlist table unavailable"}, status=503)
                return
            try:
                wl = _load_watchlist()
                syms = [s.get("symbol") for s in (wl.get("symbols") or []) if s.get("symbol")]
                force = parse_qs(parsed.query).get("force", ["0"])[0] in ("1", "true")
                self._send_json(_wltable.trigger_scan(
                    syms, force=force, overrides=_watchlist_overrides(wl)))
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/watchlist_table/scan", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path.startswith("/api/treasury/"):
            if not _TREASURY_AVAILABLE:
                self._send_json({"error": "treasury module unavailable", "ok": False}, status=503)
                return
            section = parsed.path[len("/api/treasury/"):]
            try:
                if section == "core":
                    self._send_json(_treasury.get_core())
                elif section == "inflation":
                    self._send_json(_treasury.get_inflation())
                elif section == "markets":
                    self._send_json(_treasury.get_markets())
                elif section == "auctions":
                    self._send_json(_treasury.get_auctions())
                elif section == "fed":
                    self._send_json(_treasury.get_fed())
                elif section == "cot":
                    self._send_json(_treasury.get_cot())
                elif section == "sense":
                    self._send_json(_treasury.get_sense())
                elif section == "sense/scan":
                    qs = parse_qs(parsed.query)
                    force = qs.get("force", ["0"])[0] in ("1", "true")
                    try:
                        wl = _load_watchlist()
                        syms = [s.get("symbol") for s in (wl.get("symbols") or []) if s.get("symbol")]
                    except Exception:
                        syms = []
                    self._send_json(_treasury.trigger_sense(syms, force=force))
                else:
                    self._send_json({"error": f"unknown treasury section '{section}'"}, status=404)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, f"api/treasury/{section}", exc)
                self._send_json({"error": str(exc), "ok": False}, status=500)
            return
        if parsed.path == "/api/earnings_scan":
            if not _EARNSCAN_AVAILABLE:
                self._send_json({"error": "earnings scan unavailable", "rows": []}, status=503)
                return
            try:
                self._send_json(_earnscan.get_board())
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/earnings_scan", exc)
                self._send_json({"error": str(exc), "rows": []}, status=500)
            return
        if parsed.path == "/api/earnings_scan/scan":
            if not _EARNSCAN_AVAILABLE:
                self._send_json({"error": "earnings scan unavailable"}, status=503)
                return
            try:
                force = parse_qs(parsed.query).get("force", ["0"])[0] in ("1", "true")
                self._send_json(_earnscan.trigger_scan(force=force))
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/earnings_scan/scan", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        # ── Earnings Whispers weekly X calendar (v3.87). Cache-only read:
        # the response is instant and a stale cache kicks ONE background
        # check — the page never waits on X. ──
        if parsed.path == "/api/ewhispers/weekly":
            if not _EWHISPERS_AVAILABLE:
                self._send_json({"available": False,
                                 "error": "ewhispers module unavailable"}, status=503)
                return
            try:
                week = parse_qs(parsed.query).get("week", [None])[0]
                self._send_json(_ewhispers.get_weekly(week=week), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/ewhispers/weekly", exc)
                self._send_json({"available": False, "error": str(exc)}, status=500)
            return
        if parsed.path == "/api/ewhispers/image":
            # Binary: the weekly calendar image, downloaded from X's CDN once
            # and served from the app's own disk cache from then on. The card
            # fetches it with apiFetch (headers intact), so the key gate holds.
            if not _EWHISPERS_AVAILABLE:
                self._send_json({"error": "ewhispers module unavailable"}, status=503)
                return
            qs = parse_qs(parsed.query)
            data, ct = _ewhispers.get_image(
                (qs.get("id", [""])[0] or "").strip(),
                (qs.get("size", ["large"])[0] or "large").strip())
            if data is None:
                self._send_json({"error": ct}, status=404)
                return
            self.send_response(200)
            self.send_header("Content-Type", ct)
            # The image for a given post id never changes — let the browser
            # keep it for a day so repeat opens don't refetch.
            self.send_header("Cache-Control", "public, max-age=86400")
            self._cors_headers()
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if parsed.path == "/api/ewhispers/refresh":
            if not _EWHISPERS_AVAILABLE:
                self._send_json({"error": "ewhispers module unavailable"}, status=503)
                return
            try:
                force = parse_qs(parsed.query).get("force", ["0"])[0] in ("1", "true")
                self._send_json(_ewhispers.trigger_refresh(force=force))
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/ewhispers/refresh", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/range_scan":
            if not _RANGESCAN_AVAILABLE:
                self._send_json({"error": "range scan unavailable", "rows": []}, status=503)
                return
            try:
                self._send_json(_rangescan.get_board())
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/range_scan", exc)
                self._send_json({"error": str(exc), "rows": []}, status=500)
            return
        if parsed.path == "/api/range_scan/scan":
            if not _RANGESCAN_AVAILABLE:
                self._send_json({"error": "range scan unavailable"}, status=503)
                return
            qs = parse_qs(parsed.query)
            force = qs.get("force", ["0"])[0] in ("1", "true", "yes")
            try:
                weeks = int(qs.get("weeks", ["16"])[0])
            except (TypeError, ValueError):
                weeks = 16
            baseline_q = (qs.get("baseline", [""])[0] or "").lower().strip()
            if baseline_q in ("monday", "friday"):
                friday_baseline = baseline_q == "friday"
            else:
                friday_baseline = self.friday_baseline
            try:
                wl = _load_watchlist()
                syms = [s.get("symbol") for s in (wl.get("symbols") or []) if s.get("symbol")]
            except Exception:
                syms = []
            try:
                self._send_json(_rangescan.trigger_scan(
                    syms, weeks=weeks, friday_baseline=friday_baseline, force=force))
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/range_scan/scan", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/nl/status":
            if not _NL_AVAILABLE:
                self._send_json({"error": "NL engine unavailable", "ai": False}, status=503)
                return
            try:
                self._send_json(_nl.status(), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/nl/status", exc)
                self._send_json({"error": str(exc), "ai": False}, status=500)
            return
        if parsed.path == "/api/nl/board":
            if not _NL_AVAILABLE:
                self._send_json({"error": "NL engine unavailable"}, status=503)
                return
            try:
                qs = parse_qs(parsed.query)
                sid = (qs.get("strategy_id", [""])[0] or "").strip() or None
                self._send_json(_nl.get_board(sid), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/nl/board", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/nl/strategies":
            if not _NL_AVAILABLE:
                self._send_json({"error": "NL engine unavailable", "items": []}, status=503)
                return
            try:
                self._send_json(_nl.list_strategies(), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/nl/strategies", exc)
                self._send_json({"error": str(exc), "items": []}, status=500)
            return
        if parsed.path == "/api/recovery":
            if not _RECOVERY_AVAILABLE:
                self._send_json({"error": "recovery unavailable", "rows": []}, status=503)
                return
            try:
                board = _recovery.get_board()
                st = board.get("status") or {}
                tag = f'W/"rcv-{st.get("last_scan")}-{st.get("scanned")}-{board.get("count")}"'
                self._send_json(board, etag=tag)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/recovery", exc)
                self._send_json({"error": str(exc), "rows": []}, status=500)
            return
        if parsed.path == "/api/recovery/scan":
            if not _RECOVERY_AVAILABLE:
                self._send_json({"error": "recovery unavailable"}, status=503)
                return
            qs = parse_qs(parsed.query)
            force = qs.get("force", ["0"])[0] in ("1", "true", "yes")
            try:
                wl = _load_watchlist()
                syms = [s.get("symbol") for s in (wl.get("symbols") or []) if s.get("symbol")]
            except Exception:  # noqa: BLE001
                syms = []
            try:
                self._send_json(_recovery.trigger_scan(syms, force=force))
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/recovery/scan", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/recovery/research":
            if not _RECOVERY_AVAILABLE:
                self._send_json({"error": "recovery unavailable"}, status=503)
                return
            try:
                self._send_json(_recovery.research())
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/recovery/research", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/recovery/detail":
            if not _RECOVERY_AVAILABLE:
                self._send_json({"error": "recovery unavailable"}, status=503)
                return
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
            if not symbol or len(symbol) > 8:
                self._send_json({"error": "symbol required"}, status=400)
                return
            try:
                self._send_json(_recovery.detail(symbol), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(symbol, "api/recovery/detail", exc)
                self._send_json({"error": str(exc), "symbol": symbol}, status=500)
            return
        if parsed.path == "/api/credit_risk":
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", ["AAPL"])[0] or "AAPL").upper().strip()
            try:
                self._send_json(build_credit_risk(symbol), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(symbol, "api/credit_risk", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/perfection":
            # Priced-for-Perfection pre-earnings model (v3.67). Assumption
            # query params make the reverse-DCF inputs user-configurable:
            #   horizon (3-7y), discount (0.06-0.18), terminal (0-0.04),
            #   margin_target (0-0.6 decimal).
            if not _PERFECTION_AVAILABLE:
                self._send_json({"error": "perfection module unavailable"}, status=503)
                return
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", ["AAPL"])[0] or "AAPL").upper().strip()

            def _qnum(name, lo, hi, cast=float):
                raw = qs.get(name, [""])[0]
                if not raw:
                    return None
                try:
                    return max(lo, min(hi, cast(raw)))
                except (TypeError, ValueError):
                    return None
            assumptions = {
                "horizon_years": _qnum("horizon", 3, 7, int),
                "discount_rate": _qnum("discount", 0.06, 0.18),
                "terminal_growth": _qnum("terminal", 0.0, 0.04),
                "margin_target": _qnum("margin_target", 0.0, 0.6),
            }
            try:
                self._send_json(_perfection_data.build(symbol, assumptions), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(symbol, "api/perfection", exc)
                self._send_json({"error": str(exc), "symbol": symbol}, status=500)
            return
        if parsed.path == "/api/site_link":
            # Ticker-synced deep link to an external research site (v3.70).
            # Currently Simply Wall St; the URL is built from the cached
            # profile (exchange + company + sector), never guessed blind.
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
            site = (qs.get("site", ["simplywallst"])[0] or "simplywallst").lower().strip()
            if not symbol:
                self._send_json({"error": "symbol required"}, status=400)
                return
            if site != "simplywallst":
                self._send_json({"error": f"unknown site '{site}'"}, status=400)
                return
            try:
                import site_links as _site_links
                # Layered sources so one flaky upstream cannot blank the link:
                #   1. light Yahoo chart meta — company + exchange (reliable)
                #   2. cached .info profile   — sector + industry (flaky)
                #   3. watchlist board row    — sector + industry, no network
                listing = _symbol_listing(symbol)
                # Only pay for the slow/rate-limited .info call when the light
                # endpoints left a gap — it is the one that stalls requests.
                if listing.get("company") and listing.get("exchange") \
                        and (listing.get("sector") or listing.get("industry")):
                    prof = {"_source": "skipped (.info not needed)"}
                else:
                    prof = dict(_symbol_profile(symbol) or {})
                    prof["_source"] = "yfinance .info"
                board_row = {"_source": "watchlist board"}
                if _WLTABLE_AVAILABLE and _wltable is not None:
                    try:
                        for r in ((_wltable.get_board() or {}).get("rows") or []):
                            if str(r.get("symbol") or "").upper() == symbol:
                                board_row.update({"company": r.get("company"),
                                                  "sector": r.get("sector"),
                                                  "industry": r.get("industry")})
                                break
                    except Exception:
                        pass
                merged = _site_links.merge_profile(listing, prof, board_row)
                qt = listing.get("quote_type")
                if qt and qt != "EQUITY":
                    # Simply Wall St's /stocks/ space covers listed COMPANIES.
                    # ETFs/funds/indices live elsewhere and their slug scheme
                    # is not derivable, so say so instead of building a URL
                    # that would 404 (the panel then offers Browse stocks).
                    out = {"url": None, "quote_type": qt,
                           "reason": f"{symbol} is a {str(qt).lower()}, not a listed company — "
                                     f"Simply Wall St's company pages don't cover it"}
                else:
                    out = _site_links.simplywallst_url(symbol, merged)
                    out["quote_type"] = qt
                self._send_json({"symbol": symbol, "site": site, **out})
            except Exception as exc:  # noqa: BLE001
                _log_warn(symbol, "api/site_link", exc)
                self._send_json({"error": str(exc), "symbol": symbol}, status=500)
            return
        if parsed.path == "/api/whisper":
            # Whisper/expectation sources view (v3.68): per-provider values +
            # statuses + quick-open links + stored manual entries.
            if not _WHISPER_SOURCES_AVAILABLE:
                self._send_json({"error": "whisper sources unavailable"}, status=503)
                return
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
            if not symbol:
                self._send_json({"error": "symbol required"}, status=400)
                return
            try:
                ce = cr = ne = None
                if _PERFECTION_AVAILABLE:
                    try:
                        est = _perfection_data._estimates(symbol, [])
                        ce, cr = est.get("consensus_eps"), est.get("consensus_revenue")
                        ne = (est.get("next_event") or {}).get("date")
                    except Exception:
                        pass
                out = _whisper_sources.collect(symbol, consensus_eps=ce,
                                               consensus_revenue=cr, next_earnings=ne)
                self._send_json({"symbol": symbol, "next_earnings": ne,
                                 "consensus_eps": ce, "consensus_revenue": cr,
                                 **out}, no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(symbol, "api/whisper", exc)
                self._send_json({"error": str(exc), "symbol": symbol}, status=500)
            return
        if parsed.path == "/api/ivrank":
            if not _IVRANK_AVAILABLE:
                self._send_json({"error": "ivrank unavailable"}, status=503)
                return
            try:
                self._send_json(_ivrank.get_board())
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/ivrank", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/ivrank/scan":
            if not _IVRANK_AVAILABLE:
                self._send_json({"error": "ivrank unavailable"}, status=503)
                return
            qs = parse_qs(parsed.query)
            force = qs.get("force", ["0"])[0] in ("1", "true", "yes")
            try:
                wl = _load_watchlist()
                syms = [s.get("symbol") for s in (wl.get("symbols") or []) if s.get("symbol")]
            except Exception:
                syms = []
            try:
                self._send_json(_ivrank.trigger_scan(syms, force=force))
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/ivrank/scan", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/trend":
            if not _TREND_AVAILABLE:
                self._send_json({"error": "trend unavailable"}, status=503)
                return
            try:
                self._send_json(_trend.get_board())
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/trend", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/trend/scan":
            if not _TREND_AVAILABLE:
                self._send_json({"error": "trend unavailable"}, status=503)
                return
            qs = parse_qs(parsed.query)
            force = qs.get("force", ["0"])[0] in ("1", "true", "yes")
            try:
                wl = _load_watchlist()
                syms = [s.get("symbol") for s in (wl.get("symbols") or []) if s.get("symbol")]
            except Exception:
                syms = []
            try:
                self._send_json(_trend.trigger_scan(syms, force=force))
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/trend/scan", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/playbook":
            # Pure read: joins the cached trend + HV-rank (+ watchlist) boards.
            # Never starts a worker — /api/playbook/scan is the explicit trigger.
            if not (_PLAYBOOK_AVAILABLE and _TREND_AVAILABLE and _IVRANK_AVAILABLE):
                self._send_json({"error": "playbook unavailable", "rows": []}, status=503)
                return
            try:
                wb = _wltable.get_board() if _WLTABLE_AVAILABLE else None
                board = _playbook.assemble(_trend.get_board(), _ivrank.get_board(), wb)
                s = board.get("sources") or {}
                t, v = (s.get("trend") or {}), (s.get("ivrank") or {})
                # Tag includes scan progress so pollers see the progress bar
                # move during a scan, and the joined count once rows publish.
                tag = (f'W/"pb-{t.get("last_scan")}-{t.get("scanned")}-'
                       f'{v.get("last_scan")}-{v.get("scanned")}-{board.get("count")}"')
                self._send_json(board, etag=tag)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/playbook", exc)
                self._send_json({"error": str(exc), "rows": []}, status=500)
            return
        if parsed.path == "/api/playbook/scan":
            # Convenience trigger: kicks BOTH source scans. Their workers share
            # HEAVY_SCAN_LOCK, so they serialize — trend first, then HV rank.
            if not (_TREND_AVAILABLE and _IVRANK_AVAILABLE):
                self._send_json({"error": "playbook scanners unavailable"}, status=503)
                return
            qs = parse_qs(parsed.query)
            force = qs.get("force", ["0"])[0] in ("1", "true", "yes")
            try:
                wl = _load_watchlist()
                syms = [s.get("symbol") for s in (wl.get("symbols") or []) if s.get("symbol")]
            except Exception:
                syms = []
            try:
                self._send_json({
                    "trend": _trend.trigger_scan(syms, force=force),
                    "ivrank": _ivrank.trigger_scan(syms, force=force),
                })
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/playbook/scan", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/scan_all":
            qs = parse_qs(parsed.query)
            force = qs.get("force", ["0"])[0] in ("1", "true", "yes")
            try:
                wl = _load_watchlist()
                syms = [s.get("symbol") for s in (wl.get("symbols") or []) if s.get("symbol")]
            except Exception:  # noqa: BLE001
                syms = []
            try:
                self._send_json(scanall_start(syms, force=force), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/scan_all", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/scan_all/status":
            try:
                self._send_json(scanall_status(), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/scan_all/status", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/movers":
            if not _MOVERS_AVAILABLE:
                self._send_json({"error": "movers unavailable"}, status=503)
                return
            try:
                self._send_json(_movers.get_board())
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/movers", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/movers/scan":
            if not _MOVERS_AVAILABLE:
                self._send_json({"error": "movers unavailable"}, status=503)
                return
            qs = parse_qs(parsed.query)
            force = qs.get("force", ["0"])[0] in ("1", "true", "yes")
            try:
                wl = _load_watchlist()
                syms = [s.get("symbol") for s in (wl.get("symbols") or []) if s.get("symbol")]
            except Exception:
                syms = []
            try:
                self._send_json(_movers.trigger_scan(syms, force=force))
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/movers/scan", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/watchlist_analyst":
            # Fresh analyst actions filtered to the watchlist, for the
            # Watchlist tab's Analyst Action section + in-table badge.
            try:
                self._send_json(build_watchlist_analyst())
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/watchlist_analyst", exc)
                self._send_json({"error": str(exc), "actions": [], "by_symbol": {}}, status=500)
            return
        if parsed.path == "/api/analyst_board":
            # Morning analyst board: ranked actions + game-plan summary.
            if not _ANALYST_BOARD_AVAILABLE:
                self._send_json({"error": "analyst board unavailable"}, status=503)
                return
            try:
                self._send_json(_analyst_board.get_board())
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/analyst_board", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/analyst_board/scan":
            # Kick off a background universe scan (merges in the watchlist).
            if not _ANALYST_BOARD_AVAILABLE:
                self._send_json({"error": "analyst board unavailable"}, status=503)
                return
            qs = parse_qs(parsed.query)
            try:
                days = int(qs.get("days", ["2"])[0])
            except (TypeError, ValueError):
                days = 2
            force = qs.get("force", ["0"])[0] in ("1", "true", "yes")
            try:
                wl = _load_watchlist()
                syms = [s.get("symbol") for s in (wl.get("symbols") or []) if s.get("symbol")]
            except Exception:
                syms = []
            try:
                res = _analyst_board.trigger_scan(syms, recent_days=max(1, min(7, days)), force=force)
                self._send_json(res)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/analyst_board/scan", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/analyst":
            # Analyst price targets + rating change history.
            # Combines Finnhub aggregates with yfinance per-firm history.
            # Optional `price` query param lets the frontend pass the
            # current live price so upside/downside calculations match
            # exactly what the user sees on the dashboard.
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
            try:
                price = float(qs.get("price", [""])[0]) if qs.get("price", [""])[0] else None
            except (TypeError, ValueError):
                price = None
            force = qs.get("force", ["0"])[0] in ("1", "true", "yes")
            if not symbol:
                self._send_json({"error": "symbol required"}, status=400)
                return
            if not _ANALYST_AVAILABLE:
                self._send_json({
                    "symbol": symbol,
                    "data_available": False,
                    "source": "none",
                    "error": "analyst module not available",
                })
                return
            try:
                client = _analyst_client.get_client()
                payload = client.get_analyst_data(symbol, current_price=price, force_refresh=force)
                body = _dumps(payload, default=str).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:  # noqa: BLE001
                _log_warn(symbol, "api/analyst", exc)
                self._send_json({"error": str(exc), "symbol": symbol}, status=500)
            return
        if parsed.path == "/api/watchlist_alerts":
            # Fresh analyst signals across the watchlist. The scan walks
            # every ticker (1,285 names) through the analyst client, which
            # can take minutes on a cold cache — far past Cloudflare's 100s
            # origin timeout (the HTTP 524 the banner was showing). So the
            # request NEVER scans inline: it serves the latest snapshot
            # instantly and refreshes it on a background thread. Dismissals
            # are applied at serve time so dismissing works immediately even
            # against a cached snapshot.
            qs = parse_qs(parsed.query)
            try:
                lookback_days = int(qs.get("lookback", ["7"])[0])
            except (TypeError, ValueError):
                lookback_days = 7
            lookback_days = max(1, min(30, lookback_days))
            include_dismissed = qs.get("include_dismissed", ["0"])[0] in ("1", "true", "yes")
            if not _ANALYST_AVAILABLE:
                self._send_json({"alerts": [], "data_available": False,
                                   "error": "analyst module not available"})
                return
            try:
                snap = _watchlist_alerts_snapshot(lookback_days)
                alerts = snap.get("alerts") or []
                if not include_dismissed:
                    dismissed = _load_dismissed_alerts()
                    alerts = [a for a in alerts if a["id"] not in dismissed]
                self._send_json({
                    "alerts": alerts,
                    "lookback_days": lookback_days,
                    "scanned_count": snap.get("scanned_count", 0),
                    "scanning": bool(snap.get("scanning")),
                    "scanned_at": snap.get("scanned_at"),
                    "data_available": True,
                }, no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", "api/watchlist_alerts", exc)
                self._send_json({"error": str(exc), "alerts": []}, status=500)
            return
        if parsed.path == "/api/trade_journal":
            # GET returns full journal sorted newest-first. Frontend
            # win-rate tracker reads this and computes stats client-side.
            try:
                journal = _load_trade_journal()
                journal.sort(key=lambda e: e.get("closed_at", ""), reverse=True)
                body = _dumps({"trades": journal,
                                   "count": len(journal)}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc), "trades": []}, status=500)
            return
        if parsed.path == "/api/pick_journal":
            # Journaled early-mover picks, newest-first, each enriched with the
            # LIVE price + % move since it was journaled — so you can see how
            # accurate the pick was without any extra work.
            try:
                journal = _load_pick_journal()
                syms = list({e.get("symbol") for e in journal if e.get("symbol")})
                quotes = {}
                sc = _schwab()
                if sc is not None and syms:
                    for i in range(0, len(syms), 250):
                        try:
                            quotes.update(sc.get_quotes(syms[i:i + 250]) or {})
                        except Exception:
                            continue
                out = []
                for e in journal:
                    row = dict(e)
                    q = quotes.get(e.get("symbol")) or quotes.get(str(e.get("symbol")).upper())
                    now_px = _num(q.get("last")) if q else None
                    row["now_price"] = round(now_px, 2) if now_px is not None else None
                    p0 = _num(e.get("price"))
                    if now_px is not None and p0 and p0 > 0:
                        # Signed toward the trade thesis: long → up is good, short → down is good.
                        raw = (now_px / p0 - 1.0) * 100.0
                        row["pct_since"] = round(raw, 2)
                        # Radar picks saved before v5.51 say the way in `side` only.
                        way = e.get("dir") or e.get("side")
                        row["pct_toward"] = round(raw if way != "short" else -raw, 2)
                    else:
                        row["pct_since"] = None
                        row["pct_toward"] = None
                    out.append(row)
                out.sort(key=lambda e: e.get("saved_at", ""), reverse=True)
                self._send_json({"picks": out, "count": len(out)})
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", "api/pick_journal", exc)
                self._send_json({"error": str(exc), "picks": []}, status=500)
            return
        if parsed.path == "/api/earnings_iv_crush":
            # How far option prices say volatility falls after the report, for
            # watchlist names reporting inside the next N days (v5.51).
            try:
                horizon = max(1, min(45, int(parse_qs(parsed.query).get("horizon", ["14"])[0])))
            except (TypeError, ValueError):
                horizon = 14
            self._send_json(_earnings_crush(horizon))
            return
        if parsed.path == "/api/push/status":
            # Lightweight status check so the frontend can show a
            # "Push not configured" hint when env vars are missing.
            self._send_json({
                "configured": _push_configured(),
                "provider": "ntfy" if _ntfy_configured() else ("pushover" if _pushover_configured() else "none"),
                "ntfy_configured": _ntfy_configured(),
                "pushover_configured": _pushover_configured(),
                "user_key_set": bool(os.environ.get("PUSHOVER_USER_KEY")),
                "app_token_set": bool(os.environ.get("PUSHOVER_APP_TOKEN")),
                # v5.51: is anything watching whether the site can be reached?
                "site_alarm": _front_door.status(_push_configured()) if _front_door else None,
            })
            return
        if parsed.path == "/api/broker/accounts":
            # v1.17: Schwab broker import phase 1 — list accounts.
            try:
                sc = _schwab()
                if sc is None or not sc.is_configured():
                    self._send_json({
                        "configured": False,
                        "accounts": [],
                        "reason": "Schwab not configured. Run 'jerry auth' to authenticate.",
                    })
                    return
                accounts = sc.get_account_numbers()
                if accounts is None:
                    self._send_broker_down("your account list")
                    return
                # Strip raw account numbers from the response. We only
                # send the hashValue and a masked last-4 derived from
                # the account number for display.
                safe_accounts = []
                for a in accounts:
                    raw = (a.get("accountNumber") or "")
                    masked = "****" + raw[-4:] if len(raw) >= 4 else "****"
                    safe_accounts.append({
                        "hash": a.get("hashValue"),
                        "masked": masked,
                    })
                body = _dumps({
                    "configured": True,
                    "accounts": safe_accounts,
                    "count": len(safe_accounts),
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", "api/broker/accounts", exc)
                self._send_json({"error": str(exc), "accounts": []}, status=500)
            return
        if parsed.path == "/api/broker/positions":
            # v1.17: Schwab broker import phase 1 — read positions for
            # an account hash. Returns positions normalized into the
            # dashboard's internal format. Frontend can choose to
            # merge these with the local positions list.
            qs = parse_qs(parsed.query)
            account_hash = (qs.get("account_hash", [""])[0] or "").strip()
            if not account_hash:
                self._send_json({"error": "account_hash required"}, status=400)
                return
            try:
                sc = _schwab()
                if sc is None or not sc.is_configured():
                    self._send_json({
                        "configured": False,
                        "positions": [],
                        "reason": "Schwab not configured.",
                    })
                    return
                payload = sc.get_account_positions(account_hash)
                if payload is None:
                    self._send_broker_down("this account's positions")
                    return
                from schwab_client import SchwabClient
                positions = SchwabClient.normalize_positions(payload)
                body = _dumps({
                    "configured": True,
                    "positions": positions,
                    "count": len(positions),
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", "api/broker/positions", exc)
                self._send_json({"error": str(exc), "positions": []}, status=500)
            return
        if parsed.path == "/api/broker/owned":
            # Aggregate the set of owned underlying symbols across all Schwab
            # accounts (equities + option underlyings), cached ~5 min. Used to
            # highlight owned names in the UI (e.g. the 52W rail). Exposes only
            # the symbol set — no account hashes, sizes, or P/L.
            try:
                global _OWNED_CACHE
                now = time.time()
                with _OWNED_LOCK:
                    cached = _OWNED_CACHE
                # Serve a non-empty result for 5 min, but an empty one for only
                # 45s — a transient miss right after a deploy/token refresh must
                # not blank out the owned-highlight for the next five minutes.
                if cached and (now - cached[0]) < (300 if cached[1] else 45):
                    self._send_json({"configured": True, "symbols": cached[1]})
                    return
                sc = _schwab()
                if sc is None or not sc.is_configured():
                    self._send_json({"configured": False, "symbols": []})
                    return
                from schwab_client import SchwabClient
                owned = set()
                accounts = sc.get_account_numbers()
                payloads = [sc.get_account_positions(a["hashValue"])
                            for a in (accounts or []) if a.get("hashValue")]
                # Half an answer is not the list of what is owned (v5.51).
                if accounts is None or None in payloads:
                    self._send_broker_down("what you own")
                    return
                for payload in payloads:
                    for pos in SchwabClient.normalize_positions(payload):
                        t = (pos.get("ticker") or "").upper().strip()
                        if t:
                            owned.add(t)
                syms = sorted(owned)
                with _OWNED_LOCK:
                    _OWNED_CACHE = (now, syms)
                self._send_json({"configured": True, "symbols": syms})
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", "api/broker/owned", exc)
                self._send_json({"error": str(exc), "symbols": []}, status=500)
            return
        if parsed.path == "/api/broker/diag":
            # Non-PII diagnostic for why the owned-highlight may be empty:
            # reports whether Schwab is configured and what the account-list
            # call returns (status/shape/error) — no account numbers leaked.
            try:
                sc = _schwab()
                if sc is None:
                    self._send_json({"configured": False,
                                     "reason": "Schwab not configured / no valid token"})
                    return
                self._send_json({"configured": True, "accounts": sc.diag_accounts()})
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/daily_highs":
            # Watchlist stocks AT or near today's session high (the intraday
            # twin of the 52W rail). Live quotes for the whole watchlist are
            # batched through the Schwab quote cache, then ranked by how close
            # the live price is to today's high. Tag/company are merged from
            # the scan board. Result cached ~20s.
            try:
                global _DHIGH_CACHE
                now = time.time()
                with _DHIGH_LOCK:
                    cached = _DHIGH_CACHE
                if cached and (now - cached[0]) < 20:
                    self._send_json({"rows": cached[1]})
                    return
                wl = _load_watchlist()
                wsyms = wl.get("symbols") or []
                syms = [s.get("symbol") for s in wsyms if s.get("symbol")]
                # Tag is read straight from the watchlist item (CSV import is the
                # source of truth) so it matches the rest of the app exactly.
                tag_map = {s.get("symbol"): (s.get("tag") or "") for s in wsyms if s.get("symbol")}
                quotes = {}
                sc = _schwab()
                if sc is not None and syms:
                    for i in range(0, len(syms), 250):
                        part = syms[i:i + 250]
                        try:
                            q = sc.get_quotes(part) or {}
                            quotes.update(q)
                        except Exception:
                            continue
                # Company name from the scan board (best-effort).
                cmap = {}
                if _WLTABLE_AVAILABLE:
                    try:
                        for r in ((_wltable.get_board() or {}).get("rows") or []):
                            if r.get("symbol"):
                                cmap[r["symbol"]] = r.get("company") or ""
                    except Exception:
                        pass
                rows = []
                for sym in syms:
                    q = quotes.get(sym) or quotes.get(sym.upper())
                    if not q:
                        continue
                    last = q.get("last")
                    high = q.get("high")
                    try:
                        last = float(last) if last is not None else None
                        high = float(high) if high is not None else None
                    except (TypeError, ValueError):
                        continue
                    if last is None or high is None or high <= 0:
                        continue
                    from_high = round((last / high - 1.0) * 100.0, 2)
                    # Within ~1% of today's high counts as "near the daily high".
                    if from_high < -1.0:
                        continue
                    # Stamp the last time this name touched today's high: when the
                    # session high advances, when the price is sitting on the high
                    # now, or on first sight / a new session (high reset lower).
                    prev = _DHIGH_SEEN.get(sym)
                    at_high = (last / high) >= 0.999
                    if prev is None:
                        ts = now
                    elif high > prev["high"] * 1.0001:
                        ts = now            # new session high just printed
                    elif high < prev["high"] * 0.9:
                        ts = now            # high reset (new trading day)
                    elif at_high:
                        ts = now            # still riding the high
                    else:
                        ts = prev["ts"]
                    _DHIGH_SEEN[sym] = {"high": high, "ts": ts}
                    rows.append({
                        "symbol": sym,
                        "last": last,
                        "change": q.get("change_pct"),
                        "day_high": high,
                        "from_high": from_high,
                        "tag": tag_map.get(sym) or "",
                        "company": q.get("name") or cmap.get(sym) or "",
                        "hit_ts": ts,
                    })
                rows.sort(key=lambda r: -r["from_high"])
                rows = rows[:60]
                with _DHIGH_LOCK:
                    _DHIGH_CACHE = (now, rows)
                self._send_json({"rows": rows})
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", "api/daily_highs", exc)
                self._send_json({"error": str(exc), "rows": []}, status=500)
            return
        if parsed.path == "/api/daily_lows":
            # Mirror of /api/daily_highs for the right-side rail: watchlist
            # stocks AT or near today's session LOW. `from_low` is how far ABOVE
            # the day's low the live price is (>=0; 0 = sitting on the low).
            try:
                global _DLOW_CACHE
                now = time.time()
                with _DLOW_LOCK:
                    cached = _DLOW_CACHE
                if cached and (now - cached[0]) < 20:
                    self._send_json({"rows": cached[1]})
                    return
                wl = _load_watchlist()
                wsyms = wl.get("symbols") or []
                syms = [s.get("symbol") for s in wsyms if s.get("symbol")]
                tag_map = {s.get("symbol"): (s.get("tag") or "") for s in wsyms if s.get("symbol")}
                quotes = {}
                sc = _schwab()
                if sc is not None and syms:
                    for i in range(0, len(syms), 250):
                        part = syms[i:i + 250]
                        try:
                            q = sc.get_quotes(part) or {}
                            quotes.update(q)
                        except Exception:
                            continue
                cmap = {}
                if _WLTABLE_AVAILABLE:
                    try:
                        for r in ((_wltable.get_board() or {}).get("rows") or []):
                            if r.get("symbol"):
                                cmap[r["symbol"]] = r.get("company") or ""
                    except Exception:
                        pass
                rows = []
                for sym in syms:
                    q = quotes.get(sym) or quotes.get(sym.upper())
                    if not q:
                        continue
                    last = q.get("last")
                    low = q.get("low")
                    try:
                        last = float(last) if last is not None else None
                        low = float(low) if low is not None else None
                    except (TypeError, ValueError):
                        continue
                    if last is None or low is None or low <= 0:
                        continue
                    from_low = round((last / low - 1.0) * 100.0, 2)
                    # Within ~1% above today's low counts as "near the daily low".
                    if from_low > 1.0:
                        continue
                    prev = _DLOW_SEEN.get(sym)
                    at_low = (last / low) <= 1.001
                    if prev is None:
                        ts = now
                    elif low < prev["low"] * 0.9999:
                        ts = now            # new session low just printed
                    elif low > prev["low"] * 1.1:
                        ts = now            # low reset (new trading day)
                    elif at_low:
                        ts = now            # still riding the low
                    else:
                        ts = prev["ts"]
                    _DLOW_SEEN[sym] = {"low": low, "ts": ts}
                    rows.append({
                        "symbol": sym,
                        "last": last,
                        "change": q.get("change_pct"),
                        "day_low": low,
                        "from_low": from_low,
                        "tag": tag_map.get(sym) or "",
                        "company": q.get("name") or cmap.get(sym) or "",
                        "hit_ts": ts,
                    })
                rows.sort(key=lambda r: r["from_low"])
                rows = rows[:60]
                with _DLOW_LOCK:
                    _DLOW_CACHE = (now, rows)
                self._send_json({"rows": rows})
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", "api/daily_lows", exc)
                self._send_json({"error": str(exc), "rows": []}, status=500)
            return
        if parsed.path == "/api/market_breadth":
            # Per-symbol snapshot for the grouped HOD/LOD breadth scanner. Merges
            # the cached watchlist board (sector/industry/tag/market-cap/name and
            # 52-week extremes) with a live Schwab quote batch (price + today's
            # session high/low + day change). The frontend does all the grouping
            # and aggregation — this endpoint only assembles livePrices+stockMeta.
            # Cached ~20s so the full-watchlist quote batch stays cheap.
            try:
                global _BREADTH_CACHE
                now = time.time()
                with _BREADTH_LOCK:
                    cached = _BREADTH_CACHE
                if cached and (now - cached[0]) < 20:
                    self._send_json({"stocks": cached[1]})
                    return
                wl = _load_watchlist()
                wsyms = wl.get("symbols") or []
                syms = [s.get("symbol") for s in wsyms if s.get("symbol")]
                tag_map = {s.get("symbol"): (s.get("tag") or "") for s in wsyms if s.get("symbol")}
                # Board = sector/industry/company/market-cap/52w (best-effort).
                board = {}
                if _WLTABLE_AVAILABLE:
                    try:
                        for r in ((_wltable.get_board() or {}).get("rows") or []):
                            if r.get("symbol"):
                                board[r["symbol"]] = r
                    except Exception:
                        pass
                # Live quotes (price + day high/low + change) in batches of 250.
                quotes = {}
                sc = _schwab()
                if sc is not None and syms:
                    for i in range(0, len(syms), 250):
                        try:
                            quotes.update(sc.get_quotes(syms[i:i + 250]) or {})
                        except Exception:
                            continue
                stocks = {}
                for sym in syms:
                    q = quotes.get(sym) or quotes.get(sym.upper())
                    b = board.get(sym) or {}
                    price = _num(q.get("last")) if q else None
                    if price is None:
                        price = _num(b.get("last"))
                    if price is None or price <= 0:
                        continue
                    stocks[sym] = {
                        "price": round(price, 2),
                        "dayHigh": _num(q.get("high")) if q else None,
                        "dayLow": _num(q.get("low")) if q else None,
                        "high52": _num(b.get("high_52w")),
                        "low52": _num(b.get("low_52w")),
                        "changePct": (_num(q.get("change_pct")) if q else None)
                                     if (q and q.get("change_pct") is not None) else _num(b.get("change")),
                        "marketCap": _num(b.get("market_cap")),
                        "name": (q.get("name") if q else None) or b.get("company") or "",
                        "sector": b.get("sector") or "",
                        "industry": b.get("industry") or "",
                        "tag": tag_map.get(sym) or b.get("tag") or "",
                    }
                with _BREADTH_LOCK:
                    _BREADTH_CACHE = (now, stocks)
                self._send_json({"stocks": stocks})
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", "api/market_breadth", exc)
                self._send_json({"error": str(exc), "stocks": {}}, status=500)
            return
        if parsed.path == "/api/valuation":
            # Valuation vs history & peers for one symbol:
            #  - current trailing + forward P/E (board row, .info fallback)
            #  - 5y average TRAILING P/E from annual EPS × that year's average
            #    close (no feed carries forward-P/E history — this is the
            #    honest computable version), and current-vs-average %.
            #  - peers: forward-P/E median across watchlist names in the same
            #    industry (fallback sector), plus this name's percentile.
            # Cached 6h per symbol — fundamentals move slowly.
            try:
                qs = parse_qs(parsed.query)
                symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
                if not symbol:
                    self._send_json({"error": "symbol required"}, status=400)
                    return
                now = time.time()
                with _VAL_LOCK:
                    hit = _VAL_CACHE.get(symbol)
                if hit and (now - hit[0]) < 6 * 3600:
                    self._send_json(hit[1])
                    return
                # Current multiples + peer group from the scanned board.
                cur_pe = cur_fpe = None
                industry = sector = None
                rows = []
                if _WLTABLE_AVAILABLE:
                    try:
                        rows = (_wltable.get_board() or {}).get("rows") or []
                    except Exception:
                        rows = []
                me = next((r for r in rows if str(r.get("symbol", "")).upper() == symbol), None)
                if me:
                    cur_pe, cur_fpe = _num(me.get("pe")), _num(me.get("forward_pe"))
                    industry, sector = me.get("industry"), me.get("sector")
                if cur_fpe is None:
                    try:
                        info = yf.Ticker(symbol).info or {}
                        cur_fpe = _num(info.get("forwardPE"))
                        cur_pe = cur_pe if cur_pe is not None else _num(info.get("trailingPE"))
                        industry = industry or info.get("industry")
                        sector = sector or info.get("sector")
                    except Exception:
                        pass
                # Peer forward-P/E distribution (same industry, else sector).
                peers = {"basis": None, "median": None, "count": 0, "percentile": None}
                for basis_key, basis_val in (("industry", industry), ("sector", sector)):
                    if not basis_val:
                        continue
                    vals = sorted(v for v in (
                        _num(r.get("forward_pe")) for r in rows
                        if r.get(basis_key) == basis_val) if v is not None and 0 < v < 300)
                    if len(vals) >= 4:
                        peers["basis"] = f"{basis_val}"
                        peers["count"] = len(vals)
                        peers["median"] = round(vals[len(vals) // 2], 1)
                        if cur_fpe is not None:
                            below = sum(1 for v in vals if v < cur_fpe)
                            peers["percentile"] = int(round(below / len(vals) * 100))
                        break
                years = _valuation_history(symbol)
                avg_pe = round(sum(y["pe"] for y in years) / len(years), 1) if years else None
                vs_avg = (round((cur_pe / avg_pe - 1) * 100, 1)
                          if (cur_pe is not None and avg_pe) else None)
                vs_peers = (round((cur_fpe / peers["median"] - 1) * 100, 1)
                            if (cur_fpe is not None and peers["median"]) else None)
                # Verdict: own history is the anchor; peers refine it.
                verdict = None
                if vs_avg is not None:
                    if vs_avg <= -15: verdict = "cheap"
                    elif vs_avg >= 15: verdict = "rich"
                    else: verdict = "fair"
                elif vs_peers is not None:
                    verdict = "cheap" if vs_peers <= -15 else "rich" if vs_peers >= 15 else "fair"
                payload = {"symbol": symbol,
                           "current": {"pe": cur_pe, "forward_pe": cur_fpe},
                           "history": {"years": years, "avg_pe": avg_pe, "vs_avg_pct": vs_avg},
                           "peers": {**peers, "vs_median_pct": vs_peers},
                           "verdict": verdict}
                with _VAL_LOCK:
                    if len(_VAL_CACHE) > 300:
                        _VAL_CACHE.pop(next(iter(_VAL_CACHE)))
                    # No history is often a read that failed: asked again in ten
                    # minutes, not in six hours (v5.51).
                    _VAL_CACHE[symbol] = (now if years else now - 6 * 3600 + 600, payload)
                self._send_json(payload)
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", "api/valuation", exc)
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/scan/open_reversal":
            # Intraday open-reversal scanner: the stock dropped >= dip% below
            # its REGULAR-SESSION open, then reclaimed the open. Detection is
            # quote-only for the whole watchlist (session low <= open*(1-dip)
            # AND last > open — since price is above the open NOW, the dip
            # necessarily came first), then 1-minute bars for just the hits to
            # pin the reversal time (first bar after the low that closed back
            # above the open). Cached ~60s.
            try:
                global _OPENREV_CACHE
                qs = parse_qs(parsed.query)
                try:
                    dip = max(0.5, min(15.0, float(qs.get("dip", ["2"])[0])))
                except (TypeError, ValueError):
                    dip = 2.0
                now = time.time()
                cache_key = f"rev-{dip}"
                with _OPENREV_LOCK:
                    cached = _OPENREV_CACHE
                if cached and cached[0] == cache_key and (now - cached[1]) < 60:
                    self._send_json({"rows": cached[2], "dip": dip})
                    return
                wl = _load_watchlist()
                syms = [s.get("symbol") for s in (wl.get("symbols") or []) if s.get("symbol")]
                tag_map = {s.get("symbol"): (s.get("tag") or "") for s in (wl.get("symbols") or []) if s.get("symbol")}
                quotes = {}
                sc = _schwab()
                if sc is not None and syms:
                    for i in range(0, len(syms), 250):
                        try:
                            quotes.update(sc.get_quotes(syms[i:i + 250]) or {})
                        except Exception:
                            continue
                hits = []
                for sym in syms:
                    q = quotes.get(sym) or quotes.get(sym.upper())
                    if not q:
                        continue
                    o, lo, last = _num(q.get("open")), _num(q.get("low")), _num(q.get("last"))
                    if not o or not lo or not last or o <= 0 or lo <= 0:
                        continue
                    drop_pct = (lo / o - 1.0) * 100.0
                    if drop_pct <= -dip and last > o:
                        hits.append({
                            "symbol": sym, "open": round(o, 2), "low": round(lo, 2),
                            "drop_pct": round(drop_pct, 2), "last": round(last, 2),
                            "above_pct": round((last / o - 1.0) * 100.0, 2),
                            "volume": q.get("volume"),
                            "company": q.get("name") or "",
                            "tag": tag_map.get(sym) or "",
                            "reversal_time": None,
                        })
                # Stage 2: reversal timestamp = first minute bar after the
                # session low whose close is back above the open. SCHWAB
                # intraday minute bars are the primary source (yfinance's
                # intraday feed fails on datacenter hosts even when its daily
                # feed works — that's why the column was blank); yfinance 5m
                # stays as a last-ditch fallback. Times are memoized per
                # (day, symbol): one Schwab call per symbol per day, total.
                global _OPENREV_TIMES, _OPENREV_TIMES_DAY
                stage2_err = None
                day_iso = date.today().isoformat()
                if _OPENREV_TIMES_DAY != day_iso:
                    _OPENREV_TIMES = {}
                    _OPENREV_TIMES_DAY = day_iso
                for h in hits:
                    if h["symbol"] in _OPENREV_TIMES:
                        h["reversal_time"] = _OPENREV_TIMES[h["symbol"]]
                pending = [h for h in hits[:40] if not h.get("reversal_time")]
                if pending and sc is not None:
                    for h in pending:
                        try:
                            bars = sc.get_intraday(h["symbol"]) or []
                            if not bars:
                                continue
                            li = min(range(len(bars)),
                                     key=lambda i: bars[i]["low"] if bars[i].get("low") is not None else float("inf"))
                            for b in bars[li:]:
                                c = b.get("close")
                                if c is not None and c > h["open"]:
                                    ts_et = (datetime.fromtimestamp(b["ts"] / 1000, _ET) if _ET
                                             else datetime.fromtimestamp(b["ts"] / 1000))
                                    h["reversal_time"] = ts_et.strftime("%-I:%M %p")
                                    _OPENREV_TIMES[h["symbol"]] = h["reversal_time"]
                                    break
                        except Exception as exc:  # noqa: BLE001
                            stage2_err = f"schwab intraday {h['symbol']}: {exc}"
                            continue
                # Last-ditch: yfinance 5m batch for anything Schwab couldn't fill.
                pending = [h for h in hits[:40] if not h.get("reversal_time")]
                if pending:
                    try:
                        df = yf.download(" ".join(h["symbol"] for h in pending),
                                         period="1d", interval="5m", prepost=False,
                                         progress=False, group_by="ticker", threads=False)
                        if df is not None and not df.empty:
                            multi = isinstance(df.columns, pd.MultiIndex)
                            for h in pending:
                                try:
                                    sub = df[h["symbol"]] if multi else df
                                    sub = sub[["Low", "Close"]].dropna()
                                    if not len(sub):
                                        continue
                                    li = int(sub["Low"].values.argmin())
                                    rev = sub["Close"].iloc[li:][sub["Close"].iloc[li:] > h["open"]]
                                    if len(rev):
                                        ts = rev.index[0]
                                        ts_et = ts.tz_convert(_ET) if (_ET and getattr(ts, "tzinfo", None)) else ts
                                        h["reversal_time"] = ts_et.strftime("%-I:%M %p") + " ~"
                                        _OPENREV_TIMES[h["symbol"]] = h["reversal_time"]
                                except Exception:
                                    continue
                        elif stage2_err is None:
                            stage2_err = "yfinance 5m: empty download"
                    except Exception as exc:  # noqa: BLE001
                        if stage2_err is None:
                            stage2_err = f"yfinance 5m: {exc}"
                hits.sort(key=lambda h: -h["above_pct"])
                with _OPENREV_LOCK:
                    _OPENREV_CACHE = (cache_key, now, hits)
                self._send_json({"rows": hits, "dip": dip, "stage2_error": stage2_err})
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", "api/scan/open_reversal", exc)
                self._send_json({"error": str(exc), "rows": []}, status=500)
            return
        if parsed.path == "/api/pick_ticket":
            # Snap a posture-card suggestion to a REAL listed contract: nearest
            # listed expiration to the target DTE (buys round UP for theta
            # cushion, sells round DOWN to harvest), nearest listed strike, and
            # the live bid/ask so the ticket shows what it actually costs.
            # The Schwab chain fetch is TTL-cached in the client, so three
            # picks per posture refresh stay cheap.
            try:
                qs = parse_qs(parsed.query)
                symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
                right = (qs.get("right", ["C"])[0] or "C").upper()[:1]
                buy = qs.get("buy", ["1"])[0] not in ("0", "false")
                want_strike = _num(qs.get("strike", [None])[0])
                want_dte = _num(qs.get("dte", [None])[0]) or 14
                if not symbol:
                    self._send_json({"error": "symbol required"}, status=400)
                    return
                sc = _schwab()
                if sc is None:
                    self._send_json({"ticket": None})
                    return
                chain = sc.get_option_chain(symbol, strike_count=40)
                if not chain or not chain.get("expirations"):
                    self._send_json({"ticket": None})
                    return
                today = date.today()
                exps = []
                for e in chain["expirations"]:
                    try:
                        d = (datetime.strptime(e, "%Y-%m-%d").date() - today).days
                    except Exception:
                        continue
                    if d >= 1:
                        exps.append((e, d))
                if not exps:
                    self._send_json({"ticket": None})
                    return
                exps.sort(key=lambda x: x[1])
                if buy:   # first expiry AT/after target, else the furthest out
                    pick = next((x for x in exps if x[1] >= want_dte), exps[-1])
                else:     # last expiry AT/before target (min 2d), else nearest
                    at_or_before = [x for x in exps if x[1] <= max(2, want_dte)]
                    pick = at_or_before[-1] if at_or_before else exps[0]
                exp, dte = pick
                leg = (chain["chains"].get(exp) or {}).get("calls" if right == "C" else "puts") or []
                if not leg:
                    self._send_json({"ticket": None})
                    return
                tgt = want_strike if want_strike else _num((chain.get("underlying") or {}).get("last")) or 0
                c = min(leg, key=lambda x: abs((x.get("strike") or 0) - tgt))
                bid, ask = _num(c.get("bid")), _num(c.get("ask"))
                mid = round((bid + ask) / 2, 2) if (bid is not None and ask is not None and ask > 0) else None
                self._send_json({"ticket": {
                    "symbol": symbol, "right": right, "buy": buy,
                    "strike": c.get("strike"), "expiration": exp, "dte": dte,
                    "bid": bid, "ask": ask, "mid": mid,
                    "delta": c.get("delta"), "oi": c.get("openInterest"),
                }})
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", "api/pick_ticket", exc)
                self._send_json({"error": str(exc), "ticket": None}, status=500)
            return
        if parsed.path == "/api/market_context":
            # Always-on context bar: SPY gamma regime (is premium safe today?),
            # today's high-impact macro events, and watchlist names with earnings
            # inside a week (don't sell premium / enter into a known vol event).
            # Cached ~2 min — the SPY chain fetch for gamma is the heavy part.
            try:
                global _CTX_CACHE
                now = time.time()
                with _CTX_LOCK:
                    cached = _CTX_CACHE
                if cached and (now - cached[0]) < 120:
                    self._send_json(cached[1])
                    return
                gamma = _spy_gamma_regime()
                # Today / next-day high-impact macro events.
                macro = []
                try:
                    today_iso = _et_today().isoformat()
                    tom_iso = (_et_today() + timedelta(days=1)).isoformat()
                    cal = build_economic_calendar(3)
                    if cal.get("error"):
                        raise RuntimeError(cal["error"])
                    for e in cal.get("events") or []:
                        if str(e.get("importance")).lower() != "high":
                            continue
                        if e.get("date") not in (today_iso, tom_iso):
                            continue
                        macro.append({"event": e.get("event"), "date": e.get("date"),
                                      "time": e.get("time"), "today": e.get("date") == today_iso})
                    macro = macro[:4]
                except Exception as exc:  # noqa: BLE001
                    _log_warn("*", "market_context macro", exc)
                    macro = None              # not read, which is not "none today" (v5.51)
                # Watchlist names reporting earnings within 7 days (from the board).
                earnings = []
                if _WLTABLE_AVAILABLE:
                    try:
                        for r in ((_wltable.get_board() or {}).get("rows") or []):
                            d = r.get("days_to_earnings")
                            if d is not None and 0 <= d <= 7 and r.get("symbol"):
                                earnings.append({"sym": r["symbol"], "days": d})
                        earnings.sort(key=lambda x: x["days"])
                        earnings = earnings[:8]
                    except Exception:
                        earnings = []
                payload = {"gamma": gamma, "macro": macro, "earnings_soon": earnings}
                with _CTX_LOCK:
                    _CTX_CACHE = (now, payload)
                self._send_json(payload)
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", "api/market_context", exc)
                self._send_json({"error": str(exc), "gamma": None, "macro": [], "earnings_soon": []}, status=500)
            return
        if parsed.path.startswith("/api/strat/"):
            # Candle states (1 / 2U / 2D / 3) across daily through yearly, for
            # the Sectors and Market Context tabs. Every section is built from
            # ONE cached read of the watchlist board plus one batched quote
            # pass — market_state.py owns the caching, so a dashboard polling
            # four panels costs one quote batch, not four.
            if not (_MSTATE_AVAILABLE and _mstate is not None):
                self._send_json({"ok": False,
                                 "error": "candle-state module unavailable"}, status=503)
                return
            section = parsed.path[len("/api/strat/"):]
            try:
                if section == "sectors":
                    self._send_json(_mstate.sectors())
                elif section == "sector":
                    name = (parse_qs(parsed.query).get("name", [""])[0] or "").strip()
                    if not name:
                        self._send_json({"ok": False, "error": "name required"},
                                        status=400)
                        return
                    out = _mstate.sector_detail(name)
                    self._send_json(out, status=200 if out.get("ok") else 404)
                elif section == "context":
                    self._send_json(_mstate.context())
                elif section == "indices":
                    self._send_json(_mstate.indices())
                elif section == "status":
                    self._send_json(_mstate.market_status())
                else:
                    self._send_json({"ok": False,
                                     "error": f"unknown section '{section}'"}, status=404)
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", f"api/strat/{section}", exc)
                self._send_json({"ok": False, "error": str(exc)}, status=500)
            return
        if parsed.path == "/api/setup_board":
            # What is worth SELLING today, ranked by how rich the premium is
            # against what each stock itself realizes.
            #
            # This reads the Premium Edge scan's existing rows rather than
            # fetching anything: that scan already computes implied
            # volatility, expected realized volatility and the premium's
            # richness for its candidates, and re-deriving them here would
            # cost a chain fetch per symbol to arrive at the same numbers.
            # setup_board only gates and ranks — see its module docstring
            # for why its earnings rule is the OPPOSITE sign to that scan's.
            if not (_SBOARD_AVAILABLE and _sboard is not None):
                self._send_json({"ok": False, "rows": [],
                                 "error": "setup-board module unavailable"},
                                status=503)
                return
            try:
                qs = parse_qs(parsed.query)
                try:
                    limit = max(1, min(50, int(qs.get("limit", ["10"])[0])))
                except (TypeError, ValueError):
                    limit = 10
                snap = _edge.snapshot() if _EDGE_AVAILABLE else {}
                rows = (snap or {}).get("rows") or []
                # Every qualifier, so UW's second opinion (v5.34) can lift a
                # name from below the cut; the cut is taken after it.
                out = _sboard.build(rows, limit=50)
                uw = None
                try:
                    if _UW_AVAILABLE and _uw_client is not None:
                        uw = _uw_client.get_client()
                except Exception:  # noqa: BLE001
                    uw = None
                out["uw_checked"] = False
                if uw is not None and out.get("rows"):
                    try:
                        import money_map as _money_map
                        checks = _money_map.premium_checks(uw, [r["symbol"] for r in out["rows"]])
                        out["rows"] = _sboard.second_opinion(out["rows"], checks)
                        out["uw_checked"] = any(v is not None for v in checks.values())
                    except Exception as exc:  # noqa: BLE001
                        _log_warn("*", "api/setup_board uw", exc)
                    # v5.36: FDA dates inside the option's life, and squeeze
                    # risk on trades with a short call.
                    try:
                        import money_map as _money_map
                        out["rows"] = _sboard.attach_risks(out["rows"], _money_map.board_risks(uw, out["rows"]))
                    except Exception as exc:  # noqa: BLE001
                        _log_warn("*", "api/setup_board risks", exc)
                out["rows"] = out["rows"][:limit]
                out["shown"] = len(out["rows"])
                # Stage 1 over the WHOLE watchlist, so the payload can say
                # how many names were ranked versus how many were actually
                # measured. Without it the board silently implies the scan
                # looked at everything.
                board = ((_wltable.get_board()
                          if (_WLTABLE_AVAILABLE and _wltable is not None)
                          else {}) or {})
                out["universe"] = _sboard.stage1(board.get("rows") or [])
                out["ok"] = True
                out["as_of"] = (snap or {}).get("as_of")
                out["scanning"] = bool((snap or {}).get("scanning"))
                out["measured"] = len(rows)
                # v5.36: write down today's picks for the report card, but
                # only from a scan that is today's. A board read off a
                # days-old scan is not a pick anyone could have made today.
                try:
                    import report_card as _report_card
                    _today = datetime.now(_ET).date() if _ET is not None else date.today()
                    _asof = str(out.get("as_of") or "")[:10]
                    if out.get("rows") and _asof == _today.isoformat():
                        _report_card.record(_STABLE_DIR, out["rows"], _today)
                except Exception as exc:  # noqa: BLE001
                    _log_warn("*", "report_card record", exc)
                self._send_json(out, no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", "api/setup_board", exc)
                self._send_json({"ok": False, "rows": [], "error": str(exc)},
                                status=500)
            return
        if parsed.path == "/api/setup":
            # Best Setup: one explained recommendation for one symbol, built
            # from the layers every other tab already renders. The engine
            # refuses to sell nearer the money than the default band unless
            # the measured evidence supports it — see setup_engine.py.
            if not (_SETUP_AVAILABLE and _setup is not None):
                self._send_json({"ok": False,
                                 "error": "best-setup module unavailable"}, status=503)
                return
            try:
                qs = parse_qs(parsed.query)
                symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
                if not symbol:
                    self._send_json({"ok": False, "error": "symbol required"},
                                    status=400)
                    return
                force = (qs.get("force", ["0"])[0] or "0") in ("1", "true")
                self._send_json(_setup.get(symbol, force=force), no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", "api/setup", exc)
                self._send_json({"ok": False, "error": str(exc)}, status=500)
            return
        if parsed.path == "/api/market_map":
            # Sector-grouped treemap rows: market cap for the size, today's
            # percent change for the colour. Same cached read as /api/strat/*.
            if not (_MSTATE_AVAILABLE and _mstate is not None):
                self._send_json({"ok": False, "sectors": [],
                                 "error": "candle-state module unavailable"}, status=503)
                return
            try:
                qs = parse_qs(parsed.query)
                try:
                    limit = max(5, min(200, int(qs.get("limit", ["40"])[0])))
                except (TypeError, ValueError):
                    limit = 40
                self._send_json(_mstate.market_map(limit_per_sector=limit))
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", "api/market_map", exc)
                self._send_json({"ok": False, "sectors": [], "error": str(exc)},
                                status=500)
            return
        if parsed.path == "/api/gex":
            # Gamma exposure for one underlying. `expiration` takes one date,
            # a comma-separated list, or "all"; omit it for the nearest
            # expiry. The sign and multiplier assumptions ride along in the
            # payload's `convention` field — they are a model, not a
            # measurement, and the view says so on screen.
            if not (_GEX_AVAILABLE and _gex is not None):
                self._send_json({"ok": False,
                                 "error": "gamma-exposure module unavailable"}, status=503)
                return
            try:
                qs = parse_qs(parsed.query)
                symbol = (qs.get("symbol", ["SPY"])[0] or "SPY").upper().strip()
                want = (qs.get("expiration", [""])[0] or "").strip()
                chain, source, fetched_at, available, chosen = _gex_chain(symbol, want)
                if not chain or not (chain.get("chains") or {}):
                    self._send_json({
                        "ok": False, "symbol": symbol, "source": source,
                        "available_expirations": available,
                        "error": (
                            "No option chain came back for this symbol. If the "
                            "broker is connected under Manage, the symbol may "
                            "have no listed options."
                            if not available else
                            "The broker listed expirations for this symbol but "
                            "returned no contracts for the one selected."),
                    }, status=200)
                    return
                spot = None
                sc = _schwab()
                if sc is not None:
                    try:
                        q = sc.get_quote(symbol)
                        spot = _num((q or {}).get("last"))
                    except Exception:  # noqa: BLE001
                        spot = None
                gcfg = _threshold_section("gex")
                out = _gex.build(
                    chain, chosen, date.today(), spot=spot,
                    rate=_num(gcfg.get("risk_free_rate")) or _gex.DEFAULT_RATE,
                    contract_size=int(gcfg.get("contract_size") or _gex.CONTRACT_SIZE),
                    strike_window_pct=_num(gcfg.get("strike_window_pct")) or 25.0)
                out["symbol"] = symbol
                out["source"] = source
                out["fetched_at"] = fetched_at
                out["available_expirations"] = available
                out["selected_expirations"] = chosen
                out["max_expirations"] = _GEX_MAX_EXPIRATIONS
                self._send_json(out)
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", "api/gex", exc)
                self._send_json({"ok": False, "error": str(exc)}, status=500)
            return
        if parsed.path == "/api/market_overview":
            # Macro strip at the top of the page: futures, VIX, 10Y, gold, oil,
            # bitcoin. Cached ~45s so the 8-symbol batch stays cheap.
            try:
                global _MKT_CACHE
                qs = parse_qs(parsed.query)
                if qs.get("debug", ["0"])[0] not in ("0", "", "false"):
                    # Bypass cache; return raw Schwab keys for symbol diagnosis.
                    self._send_json(_market_overview(debug=True))
                    return
                now = time.time()
                with _MKT_LOCK:
                    cached = _MKT_CACHE
                if cached and (now - cached[0]) < 15:
                    self._send_json({"instruments": cached[1]})
                    return
                data = _market_overview()
                # Only cache a result that actually has prices (avoid pinning an
                # all-null batch from a transient yfinance miss).
                if any(d.get("last") is not None for d in data):
                    with _MKT_LOCK:
                        _MKT_CACHE = (now, data)
                self._send_json({"instruments": data})
            except Exception as exc:  # noqa: BLE001
                _log_warn("*", "api/market_overview", exc)
                self._send_json({"error": str(exc), "instruments": []}, status=500)
            return
        if parsed.path == "/api/backtest":
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", ["AAPL"])[0] or "AAPL").upper().strip()
            strategy = (qs.get("strategy", ["short_strangle"])[0] or "short_strangle").strip()
            try:
                weeks = int(qs.get("weeks", ["52"])[0])
            except (TypeError, ValueError):
                weeks = 52
            weeks = max(4, min(208, weeks))  # 1 month .. 4 years
            try:
                target_delta = float(qs.get("delta", ["0.20"])[0])
            except (TypeError, ValueError):
                target_delta = 0.20
            target_delta = max(0.05, min(0.45, target_delta))
            try:
                payload = backtest_strategy(symbol, strategy, weeks, target_delta)
                body = _dumps(payload, default=str).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc), "symbol": symbol}, status=500)
            return
        if parsed.path == "/api/pullback_backtest":
            # Backtest the open-to-low (short) or open-to-high (long)
            # thesis at a user-specified target percentage. Counts how
            # many historical days reached the target intraday — the
            # "touch" win condition. No stop-loss simulation; that
            # requires minute-level data which is out of scope here.
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
            try:
                lookback_days = int(qs.get("days", ["180"])[0])
            except (TypeError, ValueError):
                lookback_days = 180
            # Allow short lookbacks (down to 5 days). The user may want
            # to see only the most recent week or two. Stats become
            # noisy below ~20 — frontend warns when that happens.
            lookback_days = max(5, min(500, lookback_days))
            try:
                target_pct = float(qs.get("target", ["1.0"])[0])
            except (TypeError, ValueError):
                target_pct = 1.0
            target_pct = max(0.05, min(20.0, target_pct))
            direction = (qs.get("direction", ["short"])[0] or "short").lower()
            if direction not in ("short", "long"):
                direction = "short"
            # Optional gap filter: only count days where today's open gapped
            # by at least N% in the relevant direction.
            try:
                min_gap_abs = float(qs.get("min_gap", ["0"])[0])
            except (TypeError, ValueError):
                min_gap_abs = 0.0
            min_gap_abs = max(0.0, min(20.0, min_gap_abs))
            payload = {
                "symbol": symbol,
                "direction": direction,
                "target_pct": target_pct,
                "min_gap_pct": min_gap_abs,
                "lookback_days": lookback_days,
            }
            try:
                bars = load_daily(symbol, lookback_days)
                rows = []
                for i, b in enumerate(bars):
                    o = b.get("open"); h = b.get("high"); l = b.get("low")
                    c = b.get("close")
                    if not (o and h and l and c) or o <= 0:
                        continue
                    prev_c = bars[i - 1].get("close") if i > 0 else None
                    gap_pct = ((o - prev_c) / prev_c * 100.0) if (prev_c and prev_c > 0) else 0.0
                    pullback_pct = max(0.0, ((o - l) / o) * 100.0)
                    pop_pct = max(0.0, ((h - o) / o) * 100.0)
                    # Weekday for day-of-week breakdown. Date may be a
                    # datetime object or a string — handle both.
                    bar_date = b.get("date")
                    weekday_idx = None
                    try:
                        if hasattr(bar_date, "weekday"):
                            weekday_idx = bar_date.weekday()
                        elif isinstance(bar_date, str):
                            d = datetime.fromisoformat(bar_date.split("T")[0])
                            weekday_idx = d.weekday()
                    except Exception:
                        weekday_idx = None
                    rows.append({
                        "date": bar_date,
                        "open": o, "high": h, "low": l, "close": c,
                        "prev_close": prev_c,
                        "gap_pct": gap_pct,
                        "pullback_pct": pullback_pct,
                        "pop_pct": pop_pct,
                        "weekday": weekday_idx,
                    })
                if not rows:
                    payload["error"] = "no historical bars available"
                    payload["samples"] = 0
                else:
                    # Apply gap filter — direction-specific
                    if direction == "short":
                        # Short-the-open requires a strong upward gap
                        qualified = [r for r in rows if r["gap_pct"] >= min_gap_abs]
                    else:
                        # Long-the-open: positive gap (buy strength)
                        # OR gap-down (recovery). Use gap magnitude.
                        qualified = [r for r in rows if abs(r["gap_pct"]) >= min_gap_abs]
                    n_qualified = len(qualified)
                    if n_qualified == 0:
                        payload.update({
                            "samples": 0,
                            "qualified_days": 0,
                            "hits": 0,
                            "misses": 0,
                            "hit_rate": None,
                            "results": [],
                        })
                    else:
                        # Win: did intraday low (or high) touch target %?
                        hits = []
                        misses = []
                        for r in qualified:
                            move = r["pullback_pct"] if direction == "short" else r["pop_pct"]
                            if move >= target_pct:
                                hits.append(r)
                            else:
                                misses.append(r)
                        n_hits = len(hits)
                        n_misses = len(misses)
                        hit_rate = (n_hits / n_qualified) * 100.0
                        # Stats on the WIN size
                        if hits:
                            move_field = "pullback_pct" if direction == "short" else "pop_pct"
                            win_moves = [r[move_field] for r in hits]
                            win_moves.sort()
                            avg_win = sum(win_moves) / len(win_moves)
                            median_win = win_moves[len(win_moves) // 2]
                            max_win = max(win_moves)
                        else:
                            avg_win = median_win = max_win = None
                        # Average miss (how close did misses get?)
                        if misses:
                            move_field = "pullback_pct" if direction == "short" else "pop_pct"
                            miss_moves = [r[move_field] for r in misses]
                            avg_miss = sum(miss_moves) / len(miss_moves)
                            max_miss = max(miss_moves)
                        else:
                            avg_miss = max_miss = None
                        # Recent 30 days timeline for visualization.
                        # Most recent at the END of the array.
                        recent = qualified[-30:] if len(qualified) > 30 else qualified
                        recent_out = []
                        move_field = "pullback_pct" if direction == "short" else "pop_pct"
                        for r in recent:
                            recent_out.append({
                                "date": r["date"],
                                "gap_pct": round(r["gap_pct"], 2),
                                "move_pct": round(r[move_field], 2),
                                "hit": r[move_field] >= target_pct,
                            })
                        # Per-weekday breakdown — same gap filter, same
                        # target. Helps identify day-of-week patterns
                        # (e.g. Mondays gap-and-go more, Fridays fade).
                        weekday_breakdown = []
                        WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri"]
                        for wd_idx in range(5):
                            wd_rows = [r for r in qualified if r.get("weekday") == wd_idx]
                            wd_n = len(wd_rows)
                            if wd_n == 0:
                                weekday_breakdown.append({
                                    "weekday": WEEKDAYS[wd_idx],
                                    "n": 0,
                                    "hits": 0,
                                    "hit_rate": None,
                                    "avg_move": None,
                                })
                                continue
                            move_f = "pullback_pct" if direction == "short" else "pop_pct"
                            wd_hits = sum(1 for r in wd_rows if r[move_f] >= target_pct)
                            wd_moves = [r[move_f] for r in wd_rows]
                            avg_move = sum(wd_moves) / wd_n
                            weekday_breakdown.append({
                                "weekday": WEEKDAYS[wd_idx],
                                "n": wd_n,
                                "hits": wd_hits,
                                "hit_rate": round((wd_hits / wd_n) * 100.0, 2),
                                "avg_move": round(avg_move, 2),
                            })
                        payload.update({
                            "samples": len(rows),
                            "qualified_days": n_qualified,
                            "hits": n_hits,
                            "misses": n_misses,
                            "hit_rate": round(hit_rate, 2),
                            "avg_win_size": round(avg_win, 2) if avg_win is not None else None,
                            "median_win_size": round(median_win, 2) if median_win is not None else None,
                            "max_win_size": round(max_win, 2) if max_win is not None else None,
                            "avg_miss_size": round(avg_miss, 2) if avg_miss is not None else None,
                            "max_miss_size": round(max_miss, 2) if max_miss is not None else None,
                            "recent": recent_out,
                            "weekday_breakdown": weekday_breakdown,
                        })
            except Exception as exc:  # noqa: BLE001
                payload["error"] = str(exc)
            try:
                body = _dumps(payload, default=str).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/pullback_scan":
            # Batch version of /api/pullback_profile. Accepts up to 25
            # comma-separated tickers and returns a compact summary per
            # symbol focused on gap-up behavior. Used by the watchlist
            # scanner to rank symbols by short-the-open attractiveness.
            qs = parse_qs(parsed.query)
            raw = (qs.get("tickers", [""])[0] or "").upper().strip()
            symbols = [s.strip() for s in raw.split(",") if s.strip()][:25]
            try:
                lookback_days = int(qs.get("days", ["180"])[0])
            except (TypeError, ValueError):
                lookback_days = 180
            lookback_days = max(60, min(500, lookback_days))
            results = []
            for symbol in symbols:
                try:
                    bars = load_daily(symbol, lookback_days)
                    rows = []
                    for i, b in enumerate(bars):
                        o = b.get("open"); h = b.get("high"); l = b.get("low")
                        c = b.get("close")
                        if not (o and h and l and c) or o <= 0:
                            continue
                        prev_c = bars[i - 1].get("close") if i > 0 else None
                        gap_pct = ((o - prev_c) / prev_c * 100.0) if (prev_c and prev_c > 0) else 0.0
                        pullback_pct = max(0.0, ((o - l) / o) * 100.0)
                        pop_pct = max(0.0, ((h - o) / o) * 100.0)
                        open_was_low = (l >= o - 0.005)
                        open_was_high = (h <= o + 0.005)
                        rows.append({
                            "open_pct_pullback": pullback_pct,
                            "open_pct_pop": pop_pct,
                            "open_was_low": open_was_low,
                            "open_was_high": open_was_high,
                            "gap_pct": gap_pct,
                            "open": o, "close": c,
                        })
                    if not rows:
                        results.append({"symbol": symbol, "error": "no data"})
                        continue
                    n = len(rows)
                    def _pct_of(values, p):
                        s = sorted(values)
                        if not s: return None
                        if len(s) == 1: return s[0]
                        k = (len(s) - 1) * (p / 100.0)
                        f = int(k); c = min(f + 1, len(s) - 1)
                        return s[f] + (s[c] - s[f]) * (k - f)
                    # Short side (overall): median pullback + open-eq-low
                    pulls = [r["open_pct_pullback"] for r in rows]
                    median_pullback = _pct_of(pulls, 50)
                    p75_pullback = _pct_of(pulls, 75)
                    open_eq_low_pct = (sum(1 for r in rows if r["open_was_low"]) / n) * 100.0
                    # Long side (overall): median pop + open-eq-high
                    pops = [r["open_pct_pop"] for r in rows]
                    median_pop = _pct_of(pops, 50)
                    p75_pop = _pct_of(pops, 75)
                    open_eq_high_pct = (sum(1 for r in rows if r["open_was_high"]) / n) * 100.0
                    # Gap-up subset (used for short verdict)
                    gap_rows = [r for r in rows if r["gap_pct"] >= 1.0]
                    gap_summary = None
                    if gap_rows:
                        g_pulls = [r["open_pct_pullback"] for r in gap_rows]
                        g_pops = [r["open_pct_pop"] for r in gap_rows]
                        gap_g_and_go = sum(1 for r in gap_rows if r["open_was_low"])
                        gap_summary = {
                            "n": len(gap_rows),
                            "median_pullback": _pct_of(g_pulls, 50),
                            "p75_pullback": _pct_of(g_pulls, 75),
                            "median_pop": _pct_of(g_pops, 50),
                            "p75_pop": _pct_of(g_pops, 75),
                            "gap_and_go_pct": (gap_g_and_go / len(gap_rows)) * 100.0,
                        }
                    # Gap-down subset (useful for long verdict)
                    gd_rows = [r for r in rows if r["gap_pct"] <= -1.0]
                    gap_down_summary = None
                    if gd_rows:
                        gd_pops = [r["open_pct_pop"] for r in gd_rows]
                        gd_eq_high = sum(1 for r in gd_rows if r["open_was_high"])
                        gap_down_summary = {
                            "n": len(gd_rows),
                            "median_pop": _pct_of(gd_pops, 50),
                            "p75_pop": _pct_of(gd_pops, 75),
                            "open_eq_high_pct": (gd_eq_high / len(gd_rows)) * 100.0,
                        }
                    results.append({
                        "symbol": symbol,
                        "samples": n,
                        "median_pullback": median_pullback,
                        "p75_pullback": p75_pullback,
                        "open_eq_low_pct": open_eq_low_pct,
                        "median_pop": median_pop,
                        "p75_pop": p75_pop,
                        "open_eq_high_pct": open_eq_high_pct,
                        "gap_up": gap_summary,
                        "gap_down": gap_down_summary,
                    })
                except Exception as exc:  # noqa: BLE001
                    results.append({"symbol": symbol, "error": str(exc)})
            try:
                body = _dumps({"results": results, "lookback_days": lookback_days}, default=str).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/pullback_profile":
            # Open-to-low pullback statistics for a ticker. Computes how
            # far below the opening price the stock typically trades
            # before making its intraday low. Used by the "Short the open"
            # decision card to gauge whether a strong-opening day is
            # likely to give a tradable pullback or run as gap-and-go.
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
            try:
                lookback_days = int(qs.get("days", ["180"])[0])
            except (TypeError, ValueError):
                lookback_days = 180
            lookback_days = max(60, min(500, lookback_days))
            payload = {"symbol": symbol, "samples": 0}
            try:
                bars = load_daily(symbol, lookback_days)
                # Each bar: open, high, low, close, volume, plus prev_close
                # we can derive from the previous bar's close.
                rows = []
                for i, b in enumerate(bars):
                    o = b.get("open"); h = b.get("high"); l = b.get("low")
                    c = b.get("close"); v = b.get("volume")
                    if not (o and h and l and c) or o <= 0:
                        continue
                    prev_c = bars[i - 1].get("close") if i > 0 else None
                    gap_pct = ((o - prev_c) / prev_c * 100.0) if (prev_c and prev_c > 0) else 0.0
                    # Pullback from open to intraday low, expressed as a
                    # POSITIVE percentage (so 1.5 means price dropped 1.5%
                    # below open at some point during the day).
                    pullback_pct = max(0.0, ((o - l) / o) * 100.0)
                    # Pop from open to intraday high, also POSITIVE percent.
                    # Mirror of pullback for the buy-the-open thesis.
                    pop_pct = max(0.0, ((h - o) / o) * 100.0)
                    open_was_low = (l >= o - 0.005)  # within 0.5 cents of open
                    open_was_high = (h <= o + 0.005)  # within 0.5 cents of open
                    rows.append({
                        "open_pct_pullback": pullback_pct,
                        "open_pct_pop": pop_pct,
                        "open_was_low": open_was_low,
                        "open_was_high": open_was_high,
                        "gap_pct": gap_pct,
                        "volume": v,
                        "open": o,
                        "close": c,
                        "high": h,
                        "low": l,
                        "date": b.get("date"),
                    })
                if not rows:
                    payload["error"] = "no historical bars available"
                else:
                    def _pct_stats(values: list[float]) -> dict:
                        n = len(values)
                        if n == 0:
                            return {"n": 0}
                        s = sorted(values)
                        def pct(p):
                            if n == 1:
                                return s[0]
                            k = (n - 1) * (p / 100.0)
                            f = int(k)
                            c = min(f + 1, n - 1)
                            return s[f] + (s[c] - s[f]) * (k - f)
                        return {
                            "n": n,
                            "mean": sum(values) / n,
                            "median": pct(50),
                            "p25": pct(25),
                            "p75": pct(75),
                            "p90": pct(90),
                            "max": s[-1],
                            "min": s[0],
                        }
                    def _threshold_freq(values, thresholds):
                        n = len(values)
                        if n == 0:
                            return {}
                        out = {}
                        for t in thresholds:
                            cnt = sum(1 for v in values if v >= t)
                            out[str(t)] = {
                                "count": cnt,
                                "pct": (cnt / n) * 100.0,
                            }
                        return out

                    THRESHOLDS = [0.25, 0.50, 0.75, 1.00, 1.50, 2.00, 3.00]

                    # Helper: build a full stat block for a subset of rows.
                    # Includes BOTH directions (short = open→low pullback,
                    # long = open→high pop) so the same payload can drive
                    # either trade thesis.
                    def _build_block(subset: list[dict]) -> dict:
                        if not subset:
                            return {"n": 0}
                        n = len(subset)
                        pulls = [r["open_pct_pullback"] for r in subset]
                        pops = [r["open_pct_pop"] for r in subset]
                        block = {"n": n}
                        block["short"] = _pct_stats(pulls)
                        block["short"]["open_eq_low_pct"] = (sum(1 for r in subset if r["open_was_low"]) / n) * 100.0
                        block["short"]["thresholds"] = _threshold_freq(pulls, THRESHOLDS)
                        block["long"] = _pct_stats(pops)
                        block["long"]["open_eq_high_pct"] = (sum(1 for r in subset if r["open_was_high"]) / n) * 100.0
                        block["long"]["thresholds"] = _threshold_freq(pops, THRESHOLDS)
                        return block

                    # Overall stats (all days)
                    overall = _build_block(rows)

                    # Gap-up days: prior close < open by ≥ 1%. Strong-open
                    # behavior is what we want to characterize for the
                    # short-the-open use case.
                    gap_rows = [r for r in rows if r["gap_pct"] >= 1.0]
                    gap_up = _build_block(gap_rows)
                    if gap_rows:
                        # Gap-and-go vs gap-fade vs normal pullback split
                        gap_and_go = sum(1 for r in gap_rows if r["open_was_low"])
                        gap_fade = sum(1 for r in gap_rows if (r["close"] / r["open"] - 1) * 100 <= -0.5)
                        normal_pullback = len(gap_rows) - gap_and_go - gap_fade
                        gap_up["gap_and_go_pct"] = (gap_and_go / len(gap_rows)) * 100.0
                        gap_up["gap_fade_pct"] = (gap_fade / len(gap_rows)) * 100.0
                        gap_up["normal_pullback_pct"] = (normal_pullback / len(gap_rows)) * 100.0

                    # Gap-down days for the long-the-open thesis (mirror).
                    # Stocks that gap down ≥ 1% — useful for buying weakness.
                    gap_down_rows = [r for r in rows if r["gap_pct"] <= -1.0]
                    gap_down = _build_block(gap_down_rows)

                    # Strong-gap (≥ 3%)
                    strong_gap_rows = [r for r in rows if r["gap_pct"] >= 3.0]
                    strong_gap = _build_block(strong_gap_rows) if len(strong_gap_rows) >= 10 else None

                    # High relative-volume days (top 25% of recent volume)
                    vols = [r["volume"] for r in rows if r["volume"]]
                    high_rvol = None
                    if len(vols) >= 30:
                        sorted_vols = sorted(vols)
                        vol_p75 = sorted_vols[int(len(sorted_vols) * 0.75)]
                        hr_rows = [r for r in rows if (r["volume"] or 0) >= vol_p75]
                        if len(hr_rows) >= 15:
                            high_rvol = _build_block(hr_rows)

                    payload = {
                        "symbol": symbol,
                        "samples": len(rows),
                        "lookback_days": lookback_days,
                        "overall": overall,
                        "gap_up": gap_up,
                        "gap_down": gap_down,
                        "strong_gap": strong_gap,
                        "high_rvol": high_rvol,
                    }
            except Exception as exc:  # noqa: BLE001
                payload = {"symbol": symbol, "error": str(exc)}
            try:
                body = _dumps(payload, default=str).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/option_quote":
            # Lookup current mid + greeks for a specific contract. Used by
            # the Roll Manager to value open short calls and price roll
            # candidates. Cached behind the standard chain TTL (30s).
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", [""])[0] or "").upper().strip()
            exp = qs.get("exp", [""])[0]
            try:
                strike = float(qs.get("strike", ["0"])[0])
            except (TypeError, ValueError):
                strike = 0.0
            opt_type = (qs.get("type", ["call"])[0] or "call").lower()
            results = {"found": False}
            if symbol and exp and strike > 0:
                sc = _schwab()
                chain_data = None
                if sc is not None:
                    try:
                        chain_data = sc.get_option_chain(symbol)
                    except Exception:
                        chain_data = None
                if chain_data and chain_data.get("chains"):
                    legs = chain_data["chains"].get(exp)
                    if legs:
                        rows = legs.get("calls" if opt_type == "call" else "puts") or []
                        # Find closest strike
                        if rows:
                            row = min(rows, key=lambda r: abs((r.get("strike") or 0) - strike))
                            if abs((row.get("strike") or 0) - strike) <= 0.01:
                                bid = float(row.get("bid") or 0)
                                ask = float(row.get("ask") or 0)
                                mid = (bid + ask) / 2 if (bid > 0 and ask > 0) else (bid or ask or 0)
                                results = {
                                    "found": True,
                                    "strike": float(row.get("strike") or 0),
                                    "exp": exp,
                                    "type": opt_type,
                                    "bid": bid,
                                    "ask": ask,
                                    "mid": round(mid, 2),
                                    "delta": row.get("delta"),
                                    "theta": row.get("theta"),
                                    "iv": row.get("iv"),
                                    "open_interest": row.get("openInterest"),
                                    "volume": row.get("volume"),
                                }
            try:
                body = _dumps(results, default=str).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/viewport":
            # v5.22 — what this phone actually gives the page.
            #
            # Jerry's iPhone 16 Pro Max leaves a band of background below the
            # frame. Two readings of his screenshot fit its TOP equally well
            # (a viewport that starts at y=0 and is short, or one that starts
            # below the island and is full height) and they need opposite
            # fixes, so this page reports the numbers instead of inferring
            # them. It is a plain page with no build step and no data: it has
            # to work when the app's own layout is the thing in question.
            #
            # The magenta outline is the point. It is drawn at the edges of
            # the viewport, so a screenshot shows exactly where the viewport
            # ends and the unreachable part of the screen begins.
            page = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<title>Screen check</title>
<style>
  html, body { margin: 0; height: 100%; background: #0e1014; color: #e9e9ea;
               font: 15px/1.45 ui-monospace, Menlo, monospace; }
  .edge { position: fixed; inset: 0; border: 2px solid #ff3ea5; pointer-events: none; z-index: 9; }
  .pad { padding: calc(14px + env(safe-area-inset-top, 0px)) 16px
                 calc(14px + env(safe-area-inset-bottom, 0px)); }
  h1 { font-size: 17px; margin: 0 0 4px; color: #3ec78f; }
  p.sub { margin: 0 0 14px; color: #9aa0aa; font-size: 12.5px; }
  table { border-collapse: collapse; width: 100%; }
  td { padding: 5px 0; border-bottom: 1px solid #22252d; vertical-align: top; }
  td.k { color: #9aa0aa; padding-right: 10px; }
  td.v { text-align: right; font-weight: 700; }
  .big { color: #ffd166; }
  a { display: inline-block; margin-top: 16px; color: #0e1014; background: #3ec78f;
      padding: 11px 18px; border-radius: 10px; text-decoration: none; font-weight: 700; }
</style></head>
<body><div class="edge"></div><div class="pad">
<h1>Screen check</h1>
<p class="sub">The pink outline is the edge of the page area. Screenshot this
whole screen and send it back.</p>
<table id="t"></table>
<a href="/">Back to the dashboard</a>
</div>
<script>
(function () {
  function inset(side) {
    var d = document.createElement('div');
    d.style.cssText = 'position:fixed;top:0;left:0;width:1px;height:env(safe-area-inset-' + side + ',0px)';
    document.body.appendChild(d);
    var h = Math.round(d.getBoundingClientRect().height);
    d.remove();
    return h;
  }
  function unit(u) {
    var d = document.createElement('div');
    d.style.cssText = 'position:absolute;top:0;left:0;width:1px;height:100' + u;
    document.body.appendChild(d);
    var h = Math.round(d.getBoundingClientRect().height);
    d.remove();
    return h;
  }
  var vv = window.visualViewport;
  var standalone = !!(window.navigator.standalone ||
      (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches));
  var rows = [
    ['screen', screen.width + ' x ' + screen.height, true],
    ['window inner', window.innerWidth + ' x ' + window.innerHeight, true],
    ['visual viewport', vv ? Math.round(vv.width) + ' x ' + Math.round(vv.height) : '-', false],
    ['visual offset top', vv ? Math.round(vv.offsetTop) + ' / pageTop ' + Math.round(vv.pageTop) : '-', false],
    ['document client', document.documentElement.clientWidth + ' x ' +
       document.documentElement.clientHeight, false],
    ['100vh / 100dvh / 100lvh', unit('vh') + ' / ' + unit('dvh') + ' / ' + unit('lvh'), true],
    ['inset top / bottom', inset('top') + ' / ' + inset('bottom'), true],
    ['inset left / right', inset('left') + ' / ' + inset('right'), false],
    ['home screen app', standalone ? 'yes' : 'no (browser)', true],
    ['pixel ratio', String(window.devicePixelRatio), false]
  ];
  document.getElementById('t').innerHTML = rows.map(function (r) {
    return '<tr><td class="k">' + r[0] + '</td><td class="v' + (r[2] ? ' big' : '') +
           '">' + r[1] + '</td></tr>';
  }).join('');
})();
</script></body></html>"""
            body = page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/ytd_base":
            # The year-start close for a handful of chips. The sidebar
            # divides the LIVE price by it, so this answers with the anchor
            # and the latest close (the fallback outside market hours),
            # never with a percentage of its own.
            qs = parse_qs(parsed.query)
            raw = (qs.get("tickers", [""])[0] or "").upper().strip()
            symbols = [s.strip() for s in raw.split(",") if s.strip()]
            if not _YTD_AVAILABLE:
                self._send_json({"results": {}}, no_store=True)
                return
            try:
                self._send_json({"results": _ytd.bases(symbols)}, no_store=True)
            except Exception as exc:  # noqa: BLE001
                _log_warn(None, "api/ytd_base", exc)
                self._send_json({"results": {}}, status=500)
            return
        if parsed.path == "/api/quote":
            # Lightweight quote endpoint for live-price polling. Accepts
            # comma-separated tickers, returns just last price + change.
            # Hits Schwab quote cache (25s TTL) so frequent polling stays
            # well under rate limits.
            qs = parse_qs(parsed.query)
            raw = (qs.get("tickers", [""])[0] or "").upper().strip()
            symbols = [s.strip() for s in raw.split(",") if s.strip()][:25]
            results = {}
            sc = _schwab()
            try:
                if sc is not None and symbols:
                    quotes = sc.get_quotes(symbols)
                    if quotes:
                        for sym, q in quotes.items():
                            if q and q.get("last"):
                                results[sym] = {
                                    "last": float(q["last"]),
                                    "open": q.get("open"),   # today's open — for "% From Open"
                                    "change_pct": q.get("change_pct"),
                                    "session": q.get("session", "regular"),
                                    "source": "schwab",
                                    # Stale-quote labeling for illiquid
                                    # tickers / halts / session boundaries
                                    "stale_seconds": q.get("stale_seconds"),
                                    "trade_time_ms": q.get("trade_time_ms"),
                                }
                # Fallback for any missing symbols
                for sym in symbols:
                    if sym in results:
                        continue
                    try:
                        stock = yf.Ticker(sym)
                        h = stock.history(period="2d", auto_adjust=False)
                        if not h.empty:
                            last = float(h["Close"].iloc[-1])
                            prev = float(h["Close"].iloc[-2]) if len(h) >= 2 else last
                            try:
                                opn = float(h["Open"].iloc[-1])
                            except Exception:
                                opn = None
                            results[sym] = {
                                "last": last,
                                "open": opn,   # today's open — for "% From Open"
                                "change_pct": ((last - prev) / prev) * 100.0 if prev else 0.0,
                                "source": "yfinance",
                            }
                    except Exception:
                        continue
                body = _dumps({"results": results}, default=str).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self._cors_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=500)
            return
        if parsed.path == "/api/daily_history":
            # v5.44: the Trade chart's 2Y/5Y/10Y ranges.
            qs = parse_qs(parsed.query)
            try:
                years = int((qs.get("years", ["0"])[0] or "0"))
            except ValueError:
                years = 0
            try:
                res = build_daily_history(qs.get("symbol", [""])[0], years)
                self._send_json(res, status=200 if res.get("ok") or res.get("daily") is not None else 400)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(exc)[:200]}, status=500)
            return
        if parsed.path == "/api/ticker":
            qs = parse_qs(parsed.query)
            symbol = (qs.get("symbol", ["AAPL"])[0] or "AAPL").upper().strip()
            try:
                weeks = int(qs.get("weeks", [str(self.weeks)])[0])
            except (TypeError, ValueError):
                weeks = self.weeks
            baseline_q = (qs.get("baseline", [""])[0] or "").lower().strip()
            if baseline_q in ("monday", "friday"):
                friday_baseline = (baseline_q == "friday")
            else:
                friday_baseline = self.friday_baseline
            target_exp = (qs.get("expiration", [""])[0] or "").strip() or None
            cache_key = (symbol, weeks, friday_baseline, target_exp)
            try:
                payload = _ticker_payload(
                    cache_key,
                    lambda: build_payload(symbol, weeks, friday_baseline, target_exp))
                self._send_json(payload, no_store=True, default=str)
            except Exception as exc:  # noqa: BLE001
                # Serve the last good payload with a stale flag rather
                # than a hard error, so one upstream hiccup does not
                # blank the dashboard (v1.39).
                with _TICKER_LG_LOCK:
                    stale = _TICKER_LAST_GOOD.get(cache_key)
                if stale is not None:
                    out = dict(stale)
                    out["stale"] = True
                    out["stale_error"] = str(exc)
                    self._send_json(out, no_store=True, default=str)
                else:
                    self._send_json({"error": str(exc), "symbol": symbol}, status=500)
            return
        # Unmatched /api/* path — return JSON 404 instead of letting
        # SimpleHTTPRequestHandler serve an HTML error page (which would
        # crash the frontend's r.json() call with "Unexpected token '<'").
        if parsed.path.startswith("/api/"):
            self._send_json({"error": "endpoint not found", "path": parsed.path}, status=404)
            return
        self._serve_static(parsed)

    # ── Static file serving (v3.64) ─────────────────────────────────────
    # The old fallthrough to SimpleHTTPRequestHandler served the ENTIRE
    # working directory — every .py source, seed data, Procfile — with
    # Cache-Control: no-store on everything (a 2 MB re-download per visit).
    # This replacement is an explicit allowlist: only the files the page
    # actually references are reachable; versioned assets get immutable
    # year-long caching; HTML/config stay no-cache so deploys apply
    # immediately; dist/* is served pre-gzipped.
    _STATIC_EXACT = {
        # url -> (relative file, content-type, cache policy)
        "/config.js": ("config.js", "application/javascript", "no-cache"),
        "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json", "public, max-age=86400"),
        "/favicon.ico": ("assets/favicon.ico", "image/x-icon", "public, max-age=86400"),
        "/finviz-helper.zip": ("finviz-helper.zip", "application/zip", "no-cache"),
    }
    _STATIC_DIRS = {
        # url-prefix -> (fs-subdir, allowed extensions, cache policy)
        "/dist/": ("dist", {".js", ".css"}, "public, max-age=31536000, immutable"),
        "/assets/": ("assets", {".png", ".ico", ".svg", ".jpg", ".jpeg", ".webp"},
                     "public, max-age=31536000, immutable"),
    }
    _HTML_ROUTES = {"/", "/index", "/index.html"}

    def do_HEAD(self):  # noqa: N802
        # Route HEAD through the same allowlist as GET (v3.64). The inherited
        # SimpleHTTPRequestHandler.do_HEAD served headers for ANY file in the
        # working directory — an existence/size leak that also bypassed the
        # cache-policy logic.
        from urllib.parse import urlparse
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/"):
            self.send_response(405)
            self.send_header("Allow", "GET, PUT, OPTIONS")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._serve_static(parsed)

    def _serve_static(self, parsed):
        p = parsed.path
        if p == self._HEALTH_PATH:
            # Railway's health check (v5.49): alive, and nothing more.
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", "2")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(b"ok")
            return
        # HTML shell — always revalidated so a new deploy applies at once.
        if p in self._HTML_ROUTES:
            baked = HERE / "options_dashboard.html"
            target = baked if baked.exists() else (HERE / "index.html")
            return self._send_file(target, "text/html; charset=utf-8", "no-cache")
        if p == "/config.js" and os.environ.get("API_KEY", "").strip():
            return self._send_config_js()
        if p in self._STATIC_EXACT:
            rel, ctype, cache = self._STATIC_EXACT[p]
            return self._send_file(HERE / rel, ctype, cache)
        for prefix, (sub, exts, cache) in self._STATIC_DIRS.items():
            if p.startswith(prefix):
                name = p[len(prefix):]
                # One path segment only; extension must be allowlisted.
                if "/" in name or "\\" in name or name.startswith("."):
                    break
                suffix = Path(name).suffix.lower()
                # Allow the double-suffix ".min.js" form; suffix is ".js".
                if suffix not in exts:
                    break
                base = (HERE / sub).resolve()
                target = (base / name).resolve()
                if not str(target).startswith(str(base) + os.sep):
                    break  # traversal attempt
                ctype = {".js": "application/javascript", ".css": "text/css",
                         ".png": "image/png", ".ico": "image/x-icon",
                         ".svg": "image/svg+xml", ".jpg": "image/jpeg",
                         ".jpeg": "image/jpeg", ".webp": "image/webp"}[suffix]
                return self._send_file(target, ctype, cache)
        self.send_response(404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", "9")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            if self.command != "HEAD":
                self.wfile.write(b"not found")
        except Exception:
            pass

    def _send_config_js(self):
        """config.js with Railway's API_KEY put in as it is served (v5.49).
        The committed file holds no key, so the key never goes into the
        repo and rotating it is one change on Railway. A line is added
        after the file rather than the file edited, so it holds whatever
        the file looks like; json.dumps makes the key a JS string literal
        whatever it contains."""
        try:
            text = (HERE / "config.js").read_text(encoding="utf-8")
        except OSError:
            text = "window.__APP_CONFIG = {};\n"
        key = os.environ.get("API_KEY", "").strip()
        text += ("\n// API_KEY from the server's environment (v5.49).\n"
                 "(window.__APP_CONFIG = window.__APP_CONFIG || {}).apiKey = "
                 + json.dumps(key) + ";\n")
        body = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/javascript")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_file(self, path: Path, ctype: str, cache: str):
        try:
            path = path.resolve()
            if not str(path).startswith(str(HERE.resolve()) + os.sep) or not path.is_file():
                raise FileNotFoundError(path)
            accepts_gz = "gzip" in (self.headers.get("Accept-Encoding") or "")
            gz_path = Path(str(path) + ".gz")
            body = None
            encoding = None
            if accepts_gz and gz_path.is_file():
                body = gz_path.read_bytes()          # pre-compressed at build
                encoding = "gzip"
            else:
                body = path.read_bytes()
                if accepts_gz and len(body) > 1024 and ctype.startswith(("text/", "application/")):
                    body = _gzip.compress(body, 5)
                    encoding = "gzip"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", cache)
            if encoding:
                self.send_header("Content-Encoding", encoding)
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except FileNotFoundError:
            self.send_response(404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "9")
            self.end_headers()
            try:
                if self.command != "HEAD":
                    self.wfile.write(b"not found")
            except Exception:
                pass
        except Exception:
            try:
                self.send_response(500)
                self.send_header("Content-Length", "0")
                self.end_headers()
            except Exception:
                pass

    def send_header(self, keyword, value):  # noqa: N802
        if keyword.lower() == "cache-control":
            self._cc_sent = True
        super().send_header(keyword, value)

    def end_headers(self):  # noqa: N802
        # Default: anything that didn't set its own Cache-Control (older
        # hand-rolled JSON writers) stays uncached. Static/HTML/JSON paths
        # that DID set a policy above are left alone (v3.64 — previously
        # this override forced no-store onto every response including the
        # 2 MB of JS/CSS, defeating the browser cache entirely).
        if not getattr(self, "_cc_sent", False):
            self.send_header("Cache-Control", "no-store")
        self._cc_sent = False
        if self._body_left() > self._BODY_SKIP_MAX and not self.close_connection:
            self.send_header("Connection", "close")
        super().end_headers()

    def log_message(self, format, *args):  # noqa: A002
        # quieter logs
        sys.stderr.write("· %s %s\n" % (self.address_string(), format % args))


def check_deploy_security(host: str) -> list[str]:
    """Refuse plainly-unsafe production configs (v3.64). Returns a list of
    fatal problems; empty means safe to start. Loopback binds are always
    fine (local dev). A non-loopback bind exposes the API — including
    Schwab position endpoints — to the network, so it REQUIRES API_KEY
    unless explicitly overridden with DANGEROUSLY_DISABLE_AUTH=1."""
    problems: list[str] = []
    loopback = host in ("127.0.0.1", "localhost", "::1", "")
    if not loopback and not os.environ.get("API_KEY", "").strip() \
            and os.environ.get("DANGEROUSLY_DISABLE_AUTH", "") != "1":
        problems.append(
            f"Refusing to bind {host} without auth: the API (including broker/"
            "position endpoints) would be open to the network. Set API_KEY "
            "(the page gets it through config.js), or set "
            "DANGEROUSLY_DISABLE_AUTH=1 if you truly want an open server.")
    if os.environ.get("ALLOWED_ORIGIN", "").strip() == "*" and not loopback:
        problems.append(
            "ALLOWED_ORIGIN='*' on a non-loopback bind lets any website call "
            "the API from a browser. Set it to your exact frontend origin, "
            "or unset it for same-origin-only (recommended).")
    return problems


def serve(host: str, port: int, weeks: int, friday_baseline: bool) -> None:
    problems = check_deploy_security(host)
    if problems:
        for p in problems:
            print(f"🛑  SECURITY: {p}", file=sys.stderr)
        sys.exit(2)
    # Said once at start, so Railway's log shows whether the back door is
    # shut (v5.49). The secret itself is never printed.
    n_secrets = len(DashboardHandler._origin_secrets())
    print(f"Origin check: {'ON, X-Origin-Secret required' if n_secrets else 'off (ORIGIN_SECRET not set)'}"
          + (f" ({n_secrets} values accepted)" if n_secrets > 1 else ""), file=sys.stderr)
    DashboardHandler.weeks = weeks
    DashboardHandler.friday_baseline = friday_baseline
    # Prewarm the ticker autocomplete index in the background. Doing this off
    # thread keeps server startup snappy while ensuring the first /api/search
    # call is instant.
    import threading
    threading.Thread(target=load_ticker_index, daemon=True).start()
    # Auto-build the analyst board each weekday at 8:00 AM ET so the
    # morning game plan is ready before the open.
    if _ANALYST_BOARD_AVAILABLE:
        try:
            def _wl_syms():
                try:
                    wl = _load_watchlist()
                    return [s.get("symbol") for s in (wl.get("symbols") or []) if s.get("symbol")]
                except Exception:
                    return []

            def _morning_push(title, message):
                # What the provider answered, read by phone_push: None with
                # no provider set up (nothing queues), a refusal is tried
                # again on the next poll (v5.51).
                return _push_notify(title, message, priority=0) if _push_configured() else None

            _analyst_board.start_scheduler(
                get_watchlist_fn=_wl_syms, notify_fn=_morning_push,
                hour=8, minute=0)
        except Exception as exc:  # noqa: BLE001
            print(f"[analyst_board] scheduler start failed: {exc}", file=sys.stderr)
    # Auto-refresh the watchlist metrics table at 9 AM and 6 PM ET each
    # weekday so the board is current without a manual scan. Results are
    # cached to /data (survives restarts) and shared across all devices.
    if _WLTABLE_AVAILABLE:
        try:
            def _wlt_syms():
                try:
                    wl = _load_watchlist()
                    return [s.get("symbol") for s in (wl.get("symbols") or []) if s.get("symbol")]
                except Exception:
                    return []

            # Inject the UW options-flow scorer so the watchlist table can
            # show flow agreement per symbol. Degrades silently when UW is
            # off; the UW client self-throttles to stay within the budget.
            def _wlt_flow(symbol, price=0.0):
                try:
                    if _UW_AVAILABLE and _uw_client is not None:
                        uw = _uw_client.get_client()
                        if uw is not None:
                            return _compute_flow_score(uw, symbol, float(price or 0.0))
                except Exception:
                    return None
                return None

            _wltable.set_flow_provider(_wlt_flow)

            def _wlt_notify(title, message):
                # Morning Prime-setup push; no-op unless a provider is set up.
                if _push_configured():
                    try:
                        _push_notify(title, message, priority=0)
                    except Exception as e:  # noqa: BLE001
                        print(f"[watchlist_table] push failed: {e}", file=sys.stderr)

            _wltable.set_notify_provider(_wlt_notify)
            # v5.39: the 10-year yield (FRED DGS10) for each stock's rate move.
            _wltable.set_yield_provider(_ten_year_series)
            # Seed the CSV source-of-truth overrides at startup so the first
            # scheduled scan already honors imported tag/sector/industry.
            _push_watchlist_overrides()
            _wltable.start_scheduler(_wlt_syms)
        except Exception as exc:  # noqa: BLE001
            print(f"[watchlist_table] scheduler start failed: {exc}", file=sys.stderr)
    # Ask-AI saved-strategy alerts: one pass after the close each weekday.
    # Costs nothing while no alerts are enabled (the loop checks and skips
    # without fetching any data).
    if _NL_AVAILABLE:
        try:
            _nl.start_scheduler()
        except Exception as exc:  # noqa: BLE001
            print(f"[nl_engine] scheduler start failed: {exc}", file=sys.stderr)
    # Friday 0DTE timing engine: tape collector (the asset — a missed
    # Friday of tape can never be recovered) + headless candidate
    # evaluation/alerts + a boot clock-drift measurement (Step 0.5).
    if _front_door is not None:
        try:
            # v5.51: the app asks for its own public address every ten
            # minutes and pushes when the road to it is broken (Error 526).
            _front_door.start(lambda t, m: bool((_push_notify(t, m, priority=1) or {}).get("ok")))
        except Exception as exc:  # noqa: BLE001
            print(f"[front_door] start failed: {exc}", file=sys.stderr)
    if _TIMING_AVAILABLE:
        try:
            _otape.start_scheduler()
            _timing.start_engine_scheduler()
            threading.Thread(target=lambda: _timing.check_clock(force=True),
                             daemon=True).start()
        except Exception as exc:  # noqa: BLE001
            print(f"[timing_engine] scheduler start failed: {exc}", file=sys.stderr)
    if _EDGE_AVAILABLE:
        try:
            _edge.start_scheduler()
        except Exception as exc:  # noqa: BLE001
            print(f"[premium_edge] scheduler start failed: {exc}", file=sys.stderr)
    if _GAP_AVAILABLE:
        try:
            _gap.start_scheduler()
        except Exception as exc:  # noqa: BLE001
            print(f"[gap_scan] scheduler start failed: {exc}", file=sys.stderr)
    if _STRETCH_AVAILABLE:
        try:
            # watches the whole board for names at their usual high or low,
            # independent of whether anyone has the tab open
            if _stretch.config()["scan"].get("background", True):
                _stretch.start_scheduler()
        except Exception as exc:  # noqa: BLE001
            print(f"[stretch_scan] scheduler start failed: {exc}", file=sys.stderr)
    if _DEDGE_AVAILABLE and not os.environ.get("JERRY_NO_NET"):
        try:
            # six ETFs, one quote call a minute while the market is open, so
            # the push reaches the phone with the tab closed
            if _dedge.config()["scan"].get("background", True):
                _dedge.start_scheduler()
        except Exception as exc:  # noqa: BLE001
            print(f"[daily_edge] scheduler start failed: {exc}", file=sys.stderr)
    if _LIVE_AVAILABLE and not os.environ.get("JERRY_NO_NET"):
        try:
            # sweeps the watchlist every 30 seconds while the market is open
            # (60 before it), so alerts reach the phone with the tab closed
            _live.start_scheduler()
        except Exception as exc:  # noqa: BLE001
            print(f"[live_scan] scheduler start failed: {exc}", file=sys.stderr)
    if _STREND_AVAILABLE and _strend is not None and not os.environ.get("JERRY_NO_NET"):
        try:
            # v5.40: checks for a new FINRA short-interest report every 3 hours
            _strend.start_scheduler()
        except Exception as exc:  # noqa: BLE001
            print(f"[short_trend] scheduler start failed: {exc}", file=sys.stderr)
    if _HF_AVAILABLE and _hfscan is not None:
        try:
            # v5.51: looks for fund filings and crowding changes every half
            # hour in the day, so their alerts come with the tab closed
            _hfscan.start_scheduler()
        except Exception as exc:  # noqa: BLE001
            print(f"[hf_scan] scheduler start failed: {exc}", file=sys.stderr)
    if _SELL_AVAILABLE:
        try:
            # grades every recorded Best Sales recommendation after its expiry
            # from daily bars, and rebuilds the calibration tables nightly
            _spfwd.start_scheduler()
        except Exception as exc:  # noqa: BLE001
            print(f"[sell_scan] forward-test scheduler start failed: {exc}", file=sys.stderr)
    if not os.environ.get("JERRY_NO_NET"):
        try:
            # v5.51: pushes for the watched patterns; they used to start only
            # when somebody opened the Patterns tab after a deploy
            _patterns.ensure_pinger()
        except Exception as exc:  # noqa: BLE001
            print(f"[patterns] watch pusher start failed: {exc}", file=sys.stderr)
    if _INVEST_AVAILABLE:
        try:
            _invest.start_scheduler(
                starred_fn=lambda: (_backtest_universe() or {}).get("starred") or [])
        except Exception as exc:  # noqa: BLE001
            print(f"[invest_scan] scheduler start failed: {exc}", file=sys.stderr)
    # The Korean forward-capture loop. One daemon thread, started once, that
    # sleeps between checkpoints. It belongs here rather than at import time
    # — see the wiring block above for what that cost.
    if _KOREA_AVAILABLE and _korea_capture is not None:
        try:
            _korea_capture.start()
        except Exception as exc:  # noqa: BLE001
            print(f"[korea_capture] start failed: {exc}", file=sys.stderr)
    # A stalled upstream socket (yfinance has no timeout of its own) can
    # otherwise hang a request thread indefinitely. 15s applies per
    # blocking socket operation, so slow but flowing transfers are fine;
    # only a dead connection aborts (v1.39).
    socket.setdefaulttimeout(15.0)
    httpd = ThreadingHTTPServer((host, port), DashboardHandler)
    url = f"http://{host if host != '0.0.0.0' else 'localhost'}:{port}/options_dashboard.html"
    print(f"🌐  Serving {HERE}")
    print(f"    Open: {url}")
    print(f"    API:  /api/ticker?symbol=TSLA")
    print(f"    Press Ctrl+C to stop.\n")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n👋  Stopped.")


# ═══════════════════════════════════════════════════════════════════════════
#  Main
# ═══════════════════════════════════════════════════════════════════════════
def main() -> None:
    ap = argparse.ArgumentParser(description="Live options dashboard (bake or serve).")
    ap.add_argument("ticker", nargs="?", default="AAPL")
    ap.add_argument("--weeks", type=int, default=12)
    ap.add_argument("--baseline", choices=["monday", "friday"], default="monday",
                    help="monday = Monday Open (default); friday = previous Friday Close")
    ap.add_argument("--buffer", type=float, default=2.0,
                    help="Strike buffer %% (UI default; the dashboard slider overrides this live)")
    ap.add_argument("--open", action="store_true", help="Open the dashboard in your browser (off by default)")
    ap.add_argument("--no-open", action="store_true", help="(deprecated, kept for back-compat)")
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--serve", action="store_true",
                    help="Run as a website: serve index.html + a /api/ticker endpoint that pulls live Yahoo data.")
    ap.add_argument("--bake", action="store_true",
                    help="With --serve, also bake a static options_dashboard.html on startup. Default: skip.")
    # Host and port can be overridden by env vars HOST/PORT, which is how
    # Railway (and most PaaS hosts) communicate the bind config. CLI flags
    # win if both are present so local dev is unaffected.
    default_host = os.environ.get("HOST", "127.0.0.1")
    default_port = int(os.environ.get("PORT", "8765"))
    ap.add_argument("--host", default=default_host)
    ap.add_argument("--port", type=int, default=default_port)
    args = ap.parse_args()

    # JERRY_NO_NET is a property of the process, not a promise each module
    # keeps for itself: /api/ticker never checked it and went to Yahoo from
    # inside the render suite. Here and not at import, because test files
    # import this module and clear the flag for the tests that need it.
    import no_net
    if no_net.install():
        # Flushed: stdout is a file under a test harness, block-buffered,
        # and the render suite reads this line to know the process is sealed.
        print(f"    {no_net.ENV} set — outbound network refused for this process", flush=True)

    ticker = args.ticker.upper().strip()

    # ── Serve mode: act as a website. Don't bake unless --bake. The frontend
    #    auto-fetches /api/ticker?symbol=… on load.
    if args.serve:
        # Remove a stale baked HTML so / serves the live index.html.
        if not args.bake:
            stale = Path(args.out)
            if stale.exists():
                try: stale.unlink()
                except OSError: pass
        else:
            print(f"📈  Baking {ticker} (weeks={args.weeks}, baseline={args.baseline})…")
            payload = build_payload(ticker, args.weeks, args.baseline == "friday")
            html = bake(payload)
            Path(args.out).resolve().write_text(html, encoding="utf-8")
            print(f"✅  Wrote {args.out}")
        serve(args.host, args.port, args.weeks, args.baseline == "friday")
        return

    # ── Bake mode (default when --serve is not passed)
    print(f"📈  Fetching {ticker} (weeks={args.weeks}, baseline={args.baseline})…")
    payload = build_payload(ticker, args.weeks, args.baseline == "friday")
    print(f"    {len(payload['rows'])} weeks · {len(payload['daily'])} daily bars · "
          f"{len(payload['chain']['calls'])} call strikes · expiration {payload['expiration']}")
    if payload["current"].get("earnings"):
        print(f"    ⚠ Earnings this week ({payload['current'].get('earningsDate')})")

    html = bake(payload)
    out_path = Path(args.out).resolve()
    out_path.write_text(html, encoding="utf-8")
    print(f"✅  Wrote {out_path}")
    if args.open and not args.no_open:
        webbrowser.open(out_path.as_uri(), new=0)


if __name__ == "__main__":
    main()
