#!/usr/bin/env python3
"""
unusual_whales_client.py

Lightweight Unusual Whales API wrapper. Stdlib-only so it never breaks
the dashboard's import chain. Reads UW_API_KEY from the environment.

Design goals:
- Adaptive rate limit awareness via UW response headers
  (x-uw-req-per-minute-remaining, x-uw-req-per-minute-reset,
   x-uw-daily-req-count, x-uw-token-req-limit, x-uw-minute-req-counter).
- Per-endpoint TTL cache so polling doesn't burn quota.
- Single source of truth for endpoint URLs (avoid the
  hallucinated-endpoint problem documented in UW's own substack).
- Graceful degradation: when key missing, when network fails, when
  rate-limited — return None and let the caller fall back.

NOTE on endpoint paths:
The endpoints below were verified against the published UW skill
documentation (https://unusualwhales.com/skill.md and
api.unusualwhales.com/api/openapi) at build time. If UW changes a path,
add the new one to ENDPOINTS rather than scattering URLs through code.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Optional


def _load_env_file() -> None:
    """Load ~/.jerry-dashboard/.env into os.environ if present.
    The jerry launcher does not export .env vars to the Python process,
    so each module that needs env-stored secrets has to load the file
    itself. This matches the pattern schwab_client uses via python-dotenv,
    but stdlib-only so this module's import never fails.
    Only sets keys that are not already in the environment.
    """
    candidates = [
        Path.home() / ".jerry-dashboard" / ".env",
        Path.cwd() / ".env",
    ]
    for path in candidates:
        try:
            if not path.is_file():
                continue
            with open(path, "r", encoding="utf-8") as f:
                for raw in f:
                    line = raw.strip()
                    if not line or line.startswith("#"):
                        continue
                    if "=" not in line:
                        continue
                    key, _, value = line.partition("=")
                    key = key.strip()
                    value = value.strip()
                    # Strip surrounding quotes if present.
                    if (len(value) >= 2 and
                        ((value[0] == value[-1] == '"') or
                         (value[0] == value[-1] == "'"))):
                        value = value[1:-1]
                    if key and key not in os.environ:
                        os.environ[key] = value
            # Only load the first .env we find.
            return
        except Exception as exc:  # noqa: BLE001
            print(f"[uw] .env load skip {path}: {exc}", file=sys.stderr)


# Load on import so get_client() picks up UW_API_KEY without relying
# on the launcher to export it.
_load_env_file()


# Endpoint catalog. Path templates use {ticker} where applicable.
# Keep this as the only place we name UW paths.
ENDPOINTS = {
    # Flow alerts — unusual options activity firehose. Filterable by
    # ticker_symbol (single ticker), min_premium, is_otm, etc.
    "flow_alerts": "/api/option-trades/flow-alerts",
    # Option chains for a ticker — per-strike snapshot with volume, OI,
    # premium, ask/bid side execution counts, IV, greeks.
    "option_chains": "/api/stock/{ticker}/option-chains",
    # Greek exposure for a ticker — aggregate gamma/delta exposure.
    "greek_exposure": "/api/stock/{ticker}/greek-exposure",
    # Net premium per ticker — running call/put premium imbalance.
    "net_premium": "/api/stock/{ticker}/net-prem-ticks",
    # Stock state — last price, daily stats, share volume.
    "stock_state": "/api/stock/{ticker}/stock-state",
    # Market tide — broad-market call/put premium flow over the session.
    "market_tide": "/api/market/market-tide",
    # Sector flow — net premium broken down by sector.
    "sector_flow": "/api/market/sector-etfs",
    # Spike detection — sudden volume/premium spikes across the market.
    "spike": "/api/market/spike",
    # Total options volume by ticker, today.
    "ticker_options_volume": "/api/stock/{ticker}/options-volume",
    # Implied volatility and its rank, one row a day.
    "iv_rank": "/api/stock/{ticker}/iv-rank",
    # OHLC candles. `candle_size` 1w returns one row per ISO week whose
    # `date` is that week's Monday, which is the key the hedge fund board
    # already files its readings under. Used by the outcome grader.
    "ohlc": "/api/stock/{ticker}/ohlc/{candle_size}",
    "etf_in_outflow": "/api/etfs/{ticker}/in-outflow",
    # 13F institutions (Hedge Fund Intelligence). `name` accepts a CIK,
    # which is what the dashboard passes — a partial name can match the
    # wrong manager. Cross-check against EDGAR, not a replacement for it.
    "institution_holdings": "/api/institution/{name}/holdings",
    "institution_activity": "/api/institution/{name}/activity/v2",
    "institution_sectors": "/api/institution/{name}/sectors",
    "institutions_latest_filings": "/api/institutions/latest_filings",
    # Sector options tide (Hedge Fund Pulse) — net call and put premium
    # through the session for one GICS sector. Anonymous institutional flow.
    "sector_tide": "/api/market/{sector}/sector-tide",
    # Analyst ratings screener — the latest upgrades, downgrades, initiations
    # and price-target changes across the market, or for one ticker. This is
    # the fast leg of the analyst feed: Yahoo's per-firm history can trail a
    # note by a session, which is the whole session Jerry trades on it.
    "analyst_ratings": "/api/screener/analysts",
    # ── Big Money Map (v5.33) — what the API Basic plan unlocked ──
    # Gamma levels dealers hedge around: call wall, put wall, gamma
    # flip, gamma magnet. Built from directionalized volume by default.
    "gex_levels": "/api/stock/{ticker}/gex-levels",
    # Max pain for every expiry of the last 120 days.
    "max_pain": "/api/stock/{ticker}/max-pain",
    # Dark pool vs lit volume bucketed by price for one session.
    "darkpool_levels": "/api/darkpool/{ticker}/price-levels",
    # Contracts ordered by the size of yesterday-to-today OI change,
    # with how the prior session's volume printed (ask/bid/mid).
    "oi_change": "/api/stock/{ticker}/oi-change",
    # Form 4 / 144 rows, filterable by ticker_symbol.
    "insider_transactions": "/api/insider/transactions",
    # Congressional trades, filterable by ticker.
    "congress_trades": "/api/congress/recent-trades",
    # 30-day implied vs 21-day realized volatility, and the gap.
    "variance_risk_premium": "/api/stock/{ticker}/volatility/variance-risk-premium",
    # ── v5.36: warnings before selling, better strikes, the report card ──
    # FDA decision dates (PDUFA, advisory committees, trial readouts).
    "fda_calendar": "/api/market/fda-calendar",
    # FINRA short interest, float and days to cover (twice a month).
    "short_interest": "/api/shorts/{ticker}/interest-float/v2",
    # Every past report: the move options expected and the move it made.
    "earnings_history": "/api/earnings/{ticker}",
    # Open interest per strike, calls and puts, across expiries.
    "oi_per_strike": "/api/stock/{ticker}/oi-per-strike",
    # Average, median, best and worst return for each calendar month.
    "seasonality_monthly": "/api/seasonality/{ticker}/monthly",
    # One option contract's daily history. Rows come under `chains`.
    "option_historic": "/api/option-contract/{id}/historic",
    # The market's hottest option contracts today.
    "hottest_chains": "/api/screener/option-contracts",
    # Tickers whose volatility is unusually rich (short_vol) or cheap (long_vol).
    "vol_anomaly_top": "/api/volatility/anomaly/top",
    # Every contract for one ticker, filterable by expiry, with its OI.
    # The Friday walls read ONE expiry from here (Codex, #423): the
    # per-strike endpoint above adds every expiry together.
    "option_contracts": "/api/stock/{ticker}/option-contracts",
}
# Most answers carry their rows under `data`; these do not.
PEEL_KEY = {"option_historic": "chains"}


# Per-endpoint cache TTLs in seconds. Tuned for "as fast as UW allows
# without hitting the limit" — flow alerts refresh aggressively for
# the active ticker, broad-market panels poll less often.
TTL_BY_KEY = {
    "flow_alerts": 5,
    "option_chains": 15,
    "greek_exposure": 30,
    "net_premium": 10,
    "stock_state": 5,
    "market_tide": 30,
    "sector_flow": 60,
    "spike": 15,
    "ticker_options_volume": 30,
    "iv_rank": 900,
    # A 13F cannot change between filings; six hours is already generous.
    "institution_holdings": 6 * 3600,
    "institution_activity": 6 * 3600,
    "institution_sectors": 6 * 3600,
    "institutions_latest_filings": 3600,
    # A weekly candle closes once a week. The grader reads three years of
    # them for a dozen symbols, so caching this hard is the difference
    # between a handful of calls and a few hundred.
    "ohlc": 6 * 3600,
    "etf_in_outflow": 6 * 3600,
    "sector_tide": 900,
    # A rating change is worth the most in the first minutes after it prints.
    # Two minutes is the refresh cadence the board and the card both use.
    "analyst_ratings": 120,
    # Gamma levels move with the day's volume; a minute is fresh enough.
    "gex_levels": 60,
    "max_pain": 900,
    "darkpool_levels": 300,
    # OI settles once a day overnight, and so do filings.
    "oi_change": 3600,
    # Filings land through the day; the v5.34 buying feed reads the whole
    # market's in one call, so a quarter hour costs almost nothing.
    "insider_transactions": 900,
    "congress_trades": 900,
    "variance_risk_premium": 3600,
    "fda_calendar": 3600,
    "short_interest": 6 * 3600,
    "earnings_history": 6 * 3600,
    "oi_per_strike": 900,
    "seasonality_monthly": 24 * 3600,
    # A past day's option prices never change; today's row does, hourly is plenty.
    "option_historic": 3600,
    "hottest_chains": 120,
    "vol_anomaly_top": 900,
    "option_contracts": 900,
    "_default": 15,
}


_BASE_URL = "https://api.unusualwhales.com"
_TIMEOUT_SEC = 8.0
# Safety margin — when remaining minute requests drops to/below this,
# we throttle until the reset header says we can resume.
_MIN_REMAINING_MARGIN = 3


class UWClient:
    """Small thread-safe singleton-ish UW client with caching and rate
    limit awareness. Initialize once via get_client().
    """

    # Past this many answers, drop what has expired, then what expires soonest.
    _CACHE_MAX = 2000

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key
        self._cache: dict[str, tuple[float, Any]] = {}  # key -> (expiry_ts, payload)
        self._cache_lock = threading.Lock()
        # Latest rate limit picture, populated from response headers.
        self._rate: dict[str, Any] = {
            "req_per_minute_remaining": None,
            "req_per_minute_reset": None,  # seconds until reset
            "minute_req_counter": None,
            "daily_req_count": None,
            "token_req_limit": None,
            "last_status": None,
            "last_error": None,
            "last_call_ts": None,
        }
        self._rate_lock = threading.Lock()
        # Cooperative throttle window. When set in the future, calls block.
        self._block_until_ts = 0.0

    # ── public ──

    def health(self) -> dict[str, Any]:
        """Quick liveness check — pings stock_state for SPY (cheap call)
        so we can populate rate-limit info even on app start. Returns
        dict with configured/connected flags + rate snapshot.
        """
        out = {
            "configured": bool(self._api_key),
            "connected": False,
            "error": None,
            "rate": dict(self._rate),
        }
        if not self._api_key:
            out["error"] = "UW_API_KEY not set"
            return out
        try:
            data = self._get("stock_state", {"ticker": "SPY"})
            out["connected"] = data is not None
            if data is None:
                out["error"] = self._rate.get("last_error") or "unknown"
            out["rate"] = dict(self._rate)
        except Exception as exc:  # noqa: BLE001
            out["error"] = str(exc)
        return out

    def flow_alerts(self, ticker: str, *, limit: int = 50, min_premium: int = 0,
                    newer_than: str | None = None) -> Optional[list[dict]]:
        """Recent unusual options trades for a ticker. Without `newer_than`
        (an ISO date will do) UW answers with the last seven days."""
        params = {
            "ticker_symbol": ticker.upper(),
            "limit": str(limit),
        }
        if min_premium > 0:
            params["min_premium"] = str(min_premium)
        if newer_than:
            params["newer_than"] = str(newer_than)
        return self._get("flow_alerts", params)

    def market_flow_alerts(self, *, limit: int = 200,
                           min_premium: int = 50000,
                           newer_than: str | None = None) -> Optional[list[dict]]:
        """Market-wide unusual options activity. No ticker filter — returns
        the latest unusual flow alerts across all tickers, sorted by UW's
        own ranking. Used to surface tickers NOT on the user's watchlist
        that have setups in play right now.
        """
        params = {"limit": str(limit)}
        if min_premium > 0:
            params["min_premium"] = str(min_premium)
        if newer_than:
            params["newer_than"] = str(newer_than)
        return self._get("flow_alerts", params)

    def option_chains(self, ticker: str) -> Optional[dict]:
        return self._get("option_chains", {"ticker": ticker.upper()})

    def greek_exposure(self, ticker: str) -> Optional[dict]:
        return self._get("greek_exposure", {"ticker": ticker.upper()})

    def net_premium(self, ticker: str) -> Optional[dict]:
        return self._get("net_premium", {"ticker": ticker.upper()})

    def stock_state(self, ticker: str) -> Optional[dict]:
        return self._get("stock_state", {"ticker": ticker.upper()})

    def market_tide(self) -> Optional[dict]:
        return self._get("market_tide", {})

    def sector_flow(self) -> Optional[dict]:
        return self._get("sector_flow", {})

    def spike(self) -> Optional[dict]:
        return self._get("spike", {})

    def ticker_options_volume(self, ticker: str) -> Optional[list[dict]]:
        return self._get("ticker_options_volume", {"ticker": ticker.upper()})

    def iv_rank(self, ticker: str) -> Optional[list[dict]]:
        """A year of daily implied `volatility`, oldest first."""
        return self._get("iv_rank", {"ticker": str(ticker).upper(), "timespan": "1y"})

    # ── 13F institutions (Hedge Fund Intelligence) ──
    def institution_holdings(self, name_or_cik: str, date: str | None = None,
                             limit: int = 500) -> Optional[dict]:
        p = {"name": str(name_or_cik), "limit": str(limit)}
        if date:
            p["date"] = date
        return self._get("institution_holdings", p)

    def institution_activity(self, name_or_cik: str, limit: int = 200) -> Optional[dict]:
        return self._get("institution_activity", {"name": str(name_or_cik), "limit": str(limit)})

    def institution_sectors(self, name_or_cik: str, date: str | None = None) -> Optional[dict]:
        p = {"name": str(name_or_cik)}
        if date:
            p["date"] = date
        return self._get("institution_sectors", p)

    def institutions_latest_filings(self, limit: int = 50) -> Optional[dict]:
        return self._get("institutions_latest_filings", {"limit": str(limit)})

    def sector_tide(self, sector: str, date: str | None = None) -> Optional[dict]:
        """Net call/put premium for one GICS sector through the session.

        `sector` is UW's own vocabulary (e.g. "Consumer Cyclical"). Path
        parameters are substituted verbatim by _get, and these names contain
        spaces, so the escaping has to happen here."""
        p = {"sector": urllib.parse.quote(str(sector), safe="")}
        if date:
            p["date"] = date
        return self._get("sector_tide", p)

    def ohlc(self, ticker: str, candle_size: str = "1w",
             timeframe: str = "3Y") -> Optional[dict]:
        """Candles for one ticker. Weekly candles carry the ISO week's Monday
        as their `date`, so they line up with the hedge fund board's week
        keys without any date arithmetic on this side."""
        return self._get("ohlc", {"ticker": str(ticker).upper(),
                                  "candle_size": str(candle_size),
                                  "timeframe": str(timeframe)})

    def etf_in_outflow(self, ticker: str, start_date: str | None = None,
                       end_date: str | None = None) -> Optional[dict]:
        """Creations and redemptions for one ETF, optionally over a date range.

        The sector-ETF endpoint the board reads every day has no date
        parameter, so it can only ever say what happened recently. This one
        takes start_date and end_date, which is what lets a past week be
        rebuilt with the flow figure that week actually had."""
        p: dict[str, Any] = {"ticker": str(ticker).upper()}
        if start_date:
            p["start_date"] = str(start_date)
        if end_date:
            p["end_date"] = str(end_date)
        return self._get("etf_in_outflow", p)

    def analyst_ratings(self, ticker: str | None = None, *, limit: int = 500,
                        newer_than: str | None = None,
                        older_than: str | None = None,
                        action: str | None = None) -> Optional[list[dict]]:
        """Latest analyst actions, newest first. With `ticker` it is that
        stock's per-firm history; without it, the whole market's tape, which
        is what the board polls so one call covers every name at once.

        `newer_than` / `older_than` take an ISO date, an RFC 3339 datetime or
        a unix timestamp, and page by time. Rows carry `timestamp` (UTC),
        `ticker`, `firm`, `analyst_name`, `action` (upgraded / downgraded /
        initiated / reiterated / maintained), `recommendation` (buy / hold /
        sell), `target` (a string) and `sector`."""
        p: dict[str, str] = {"limit": str(max(1, min(500, int(limit))))}
        if ticker:
            p["ticker"] = str(ticker).upper()
        if newer_than:
            p["newer_than"] = str(newer_than)
        if older_than:
            p["older_than"] = str(older_than)
        if action:
            p["action"] = str(action)
        return self._get("analyst_ratings", p)

    # ── Big Money Map (v5.33) ──
    def gex_levels(self, ticker: str) -> Optional[dict]:
        return self._get("gex_levels", {"ticker": str(ticker).upper()})

    def max_pain(self, ticker: str) -> Optional[list[dict]]:
        return self._get("max_pain", {"ticker": str(ticker).upper()})

    def darkpool_levels(self, ticker: str) -> Optional[list[dict]]:
        return self._get("darkpool_levels", {"ticker": str(ticker).upper()})

    def oi_change(self, ticker: str, limit: int = 25) -> Optional[list[dict]]:
        return self._get("oi_change", {"ticker": str(ticker).upper(),
                                       "limit": str(max(1, min(100, int(limit))))})

    def insider_transactions(self, ticker: str, start_date: str | None = None,
                             limit: int = 100) -> Optional[list[dict]]:
        p = {"ticker_symbol": str(ticker).upper(), "limit": str(max(1, min(500, int(limit))))}
        if start_date:
            p["start_date"] = str(start_date)
        return self._get("insider_transactions", p)

    def congress_trades(self, ticker: str, limit: int = 50) -> Optional[list[dict]]:
        return self._get("congress_trades", {"ticker": str(ticker).upper(),
                                             "limit": str(max(1, min(200, int(limit))))})

    def insider_buys(self, start_date: str, limit: int = 500,
                     min_value: int = 0, page: int = 0) -> Optional[list[dict]]:
        """Open-market insider PURCHASES (code P) across the whole market
        since `start_date`, common stock only (v5.34 buying feed). `page`
        starts at 0, per UW's spec."""
        p = {"transaction_codes[]": "P", "common_stock_only": "true",
             "start_date": str(start_date), "limit": str(max(1, min(500, int(limit))))}
        if min_value > 0:
            p["min_value"] = str(int(min_value))
        if page > 0:
            p["page"] = str(int(page))
        return self._get("insider_transactions", p)

    def congress_recent(self, limit: int = 200, date: str | None = None) -> Optional[list[dict]]:
        """The latest congressional trades across all tickers. With `date`,
        only trades transacted on or before it: that is how UW pages back."""
        p = {"limit": str(max(1, min(200, int(limit))))}
        if date:
            p["date"] = str(date)
        return self._get("congress_trades", p)

    # ── v5.36 ──
    def fda_calendar(self, ticker: str | None = None, target_date_min: str | None = None,
                     target_date_max: str | None = None, limit: int = 500) -> Optional[list[dict]]:
        p = {"limit": str(max(1, min(500, int(limit))))}
        if ticker:
            p["ticker"] = str(ticker).upper()
        if target_date_min:
            p["target_date_min"] = str(target_date_min)
        if target_date_max:
            p["target_date_max"] = str(target_date_max)
        return self._get("fda_calendar", p)

    def short_interest(self, ticker: str) -> Any:
        return self._get("short_interest", {"ticker": str(ticker).upper()})

    def earnings_history(self, ticker: str) -> Optional[list[dict]]:
        return self._get("earnings_history", {"ticker": str(ticker).upper()})

    def oi_per_strike(self, ticker: str) -> Optional[list[dict]]:
        return self._get("oi_per_strike", {"ticker": str(ticker).upper()})

    def seasonality_monthly(self, ticker: str) -> Optional[list[dict]]:
        return self._get("seasonality_monthly", {"ticker": str(ticker).upper()})

    def option_historic(self, option_symbol: str, limit: int = 120) -> Optional[list[dict]]:
        return self._get("option_historic", {"id": str(option_symbol).upper(),
                                             "limit": str(max(1, min(500, int(limit))))})

    def hottest_chains(self, limit: int = 50, min_premium: int = 0,
                       order: str | None = None) -> Optional[list[dict]]:
        p = {"limit": str(max(1, min(250, int(limit))))}
        if min_premium > 0:
            p["min_premium"] = str(int(min_premium))
        if order:
            p["order"] = str(order)
            p["order_direction"] = "desc"
        return self._get("hottest_chains", p)

    def vol_anomaly_top(self, direction: str = "short_vol", limit: int = 50) -> Any:
        return self._get("vol_anomaly_top", {"direction": "long_vol" if direction == "long_vol" else "short_vol",
                                             "limit": str(max(1, min(200, int(limit))))})

    def option_contracts(self, ticker: str, expiry: str, limit: int = 500) -> Optional[list[dict]]:
        """One expiry's contracts that carry open interest."""
        return self._get("option_contracts", {"ticker": str(ticker).upper(), "expiry": str(expiry),
                                              "exclude_zero_oi_chains": "true",
                                              "limit": str(max(1, min(500, int(limit))))})

    def variance_risk_premium(self, ticker: str) -> Any:
        return self._get("variance_risk_premium", {"ticker": str(ticker).upper()})

    def rate_snapshot(self) -> dict[str, Any]:
        """Read-only copy of the latest rate-limit info."""
        with self._rate_lock:
            return dict(self._rate)

    # ── internals ──

    def _get(self, key: str, params: dict[str, str]) -> Any:
        """Fetch with TTL caching and rate-limit aware throttling.
        Returns parsed JSON 'data' field (or None on error/missing).
        """
        if not self._api_key:
            return None
        path_tmpl = ENDPOINTS.get(key)
        if path_tmpl is None:
            return None
        # Substitute {ticker} into the path. Remaining params go into
        # the query string. If a {ticker} placeholder exists but no
        # ticker is supplied, the call is malformed.
        path_params = {k: v for k, v in params.items() if "{" + k + "}" in path_tmpl}
        query_params = {k: v for k, v in params.items() if k not in path_params}
        try:
            path = path_tmpl.format(**path_params)
        except KeyError as exc:
            with self._rate_lock:
                self._rate["last_error"] = f"missing path param {exc}"
            return None
        # Build cache key from path + sorted query string. Identical
        # requests within TTL return cached payload.
        qs = urllib.parse.urlencode(sorted(query_params.items()))
        cache_key = f"{path}?{qs}"
        ttl = TTL_BY_KEY.get(key, TTL_BY_KEY["_default"])
        now = time.time()
        with self._cache_lock:
            entry = self._cache.get(cache_key)
            if entry and entry[0] > now:
                return entry[1]
        # Cooperative throttle — if we know we're near the limit, wait.
        if self._block_until_ts > now:
            wait = self._block_until_ts - now
            time.sleep(min(wait, 5.0))  # cap so caller never hangs forever
        url = _BASE_URL + path + ("?" + qs if qs else "")
        req = urllib.request.Request(url, headers={
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
            "User-Agent": "JerryDashboard/0.80",
        })
        try:
            with urllib.request.urlopen(req, timeout=_TIMEOUT_SEC) as resp:
                self._read_rate_headers(resp.headers, status=resp.status)
                raw = resp.read()
                payload = json.loads(raw.decode("utf-8"))
        except urllib.request.HTTPError as exc:
            self._read_rate_headers(getattr(exc, "headers", {}), status=exc.code)
            with self._rate_lock:
                self._rate["last_error"] = f"HTTP {exc.code}"
            print(f"[uw] {key} {exc.code} {url}", file=sys.stderr)
            return None
        except Exception as exc:  # noqa: BLE001
            with self._rate_lock:
                self._rate["last_error"] = str(exc)[:120]
            print(f"[uw] {key} error: {exc}", file=sys.stderr)
            return None
        # UW returns {"data": [...]} or {"data": {...}} — peel data. A few
        # endpoints use another key (PEEL_KEY).
        data = payload.get(PEEL_KEY.get(key, "data")) if isinstance(payload, dict) else payload
        with self._cache_lock:
            self._cache[cache_key] = (now + ttl, data)
            # Calls that carry a time make a new key each poll, and nothing
            # ever took the old ones out (v5.51).
            if len(self._cache) > self._CACHE_MAX:
                for k in [k for k, (exp, _) in self._cache.items() if exp <= now]:
                    del self._cache[k]
                while len(self._cache) > self._CACHE_MAX:
                    del self._cache[min(self._cache, key=lambda k: self._cache[k][0])]
        return data

    def _read_rate_headers(self, headers: Any, *, status: int | None = None) -> None:
        """Pull UW's rate-limit signals out of the response headers and
        update self._rate + the cooperative throttle window.
        """
        def _h(name: str) -> Optional[str]:
            try:
                return headers.get(name) if hasattr(headers, "get") else None
            except Exception:  # noqa: BLE001
                return None
        try:
            remaining = _h("x-uw-req-per-minute-remaining")
            reset = _h("x-uw-req-per-minute-reset")
            minute_counter = _h("x-uw-minute-req-counter")
            daily = _h("x-uw-daily-req-count")
            token_limit = _h("x-uw-token-req-limit")
        except Exception:  # noqa: BLE001
            remaining = reset = minute_counter = daily = token_limit = None
        with self._rate_lock:
            if remaining is not None:
                try:
                    self._rate["req_per_minute_remaining"] = int(remaining)
                except (TypeError, ValueError):
                    pass
            if reset is not None:
                try:
                    self._rate["req_per_minute_reset"] = int(reset)
                except (TypeError, ValueError):
                    pass
            if minute_counter is not None:
                try:
                    self._rate["minute_req_counter"] = int(minute_counter)
                except (TypeError, ValueError):
                    pass
            if daily is not None:
                try:
                    self._rate["daily_req_count"] = int(daily)
                except (TypeError, ValueError):
                    pass
            if token_limit is not None:
                try:
                    self._rate["token_req_limit"] = int(token_limit)
                except (TypeError, ValueError):
                    pass
            if status is not None:
                self._rate["last_status"] = status
            self._rate["last_call_ts"] = time.time()
            self._rate["last_error"] = None if status and 200 <= status < 300 else self._rate.get("last_error")
            # Set throttle window if we're at or near the minute limit.
            rem = self._rate.get("req_per_minute_remaining")
            rst = self._rate.get("req_per_minute_reset")
            if isinstance(rem, int) and isinstance(rst, int):
                if rem <= _MIN_REMAINING_MARGIN:
                    self._block_until_ts = time.time() + max(rst, 1)
                else:
                    self._block_until_ts = 0.0


_SINGLETON: Optional[UWClient] = None
_SINGLETON_LOCK = threading.Lock()


def get_client() -> Optional[UWClient]:
    """Return the process-wide UW client, or None if no key configured.
    Safe to call repeatedly; lazy init.
    """
    global _SINGLETON
    if _SINGLETON is not None:
        return _SINGLETON
    with _SINGLETON_LOCK:
        if _SINGLETON is not None:
            return _SINGLETON
        api_key = os.environ.get("UW_API_KEY", "").strip()
        if not api_key:
            return None
        _SINGLETON = UWClient(api_key)
        return _SINGLETON


def is_configured() -> bool:
    return bool(os.environ.get("UW_API_KEY", "").strip())
