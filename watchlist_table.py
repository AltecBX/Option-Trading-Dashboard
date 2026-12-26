"""watchlist_table.py — full-metric table for the user's tracked watchlist.

One row per watchlist symbol with: price, market cap, P/E, forward P/E,
sector, industry, RSI(14), relative volume, next earnings date, period
returns (WTD/MTD/QTD/YTD), and distance from the 20/50/200-day moving
averages. Background scan (chunked, cached, shared heavy-scan lock + gc)
mirroring movers/trend/ivrank so it stays light on the free tier.

OHLC comes from one batched yf.download per chunk (cheap); fundamentals +
earnings come from a per-symbol yfinance .info / earnings call (the slow
part), so a big watchlist takes a few minutes to fully populate — same as
the other screeners.
"""
from __future__ import annotations

import gc
import json
import math
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Per-symbol enrichment (fundamentals + UW flow) within a scan chunk runs
# concurrently with a bounded pool. The UW client is thread-safe and rate-limit
# aware, and _fundamentals is cached + retried, so this is safe. Tune/disable
# via WLT_SCAN_CONCURRENCY (set 1 to fall back to fully serial).
try:
    _SCAN_CONCURRENCY = max(1, int(os.environ.get("WLT_SCAN_CONCURRENCY", "6")))
except Exception:
    _SCAN_CONCURRENCY = 6

# Flow budget: how many (priority-ordered) names get a FRESH Unusual Whales flow
# lookup per scan. The rest reuse their most recent cached flow from the prior
# board — real data, just not re-fetched — so a scan stays fast and UW usage is
# bounded/predictable instead of one call per name × 1,285. 0 = unlimited (fresh
# flow for everyone, the old behavior). Tune via WLT_FLOW_BUDGET.
try:
    _FLOW_BUDGET = max(0, int(os.environ.get("WLT_FLOW_BUDGET", "600")))
except Exception:
    _FLOW_BUDGET = 600

# The flow-derived columns on a row — carried over verbatim when a name reuses
# cached flow this scan (see _scan_one).
_FLOW_KEYS = (
    "flow_score", "flow_net", "flow_dir", "flow_agree", "flow_available",
    "call_prem", "put_prem", "net_prem", "pc_ratio", "ask_call_prem",
    "ask_put_prem", "call_sweeps", "put_sweeps", "flow_alerts", "flow_bull",
    "flow_bear", "flow_quality", "flow_cc_risk", "flow_verdict",
)

try:
    import yfinance as yf
    import pandas as pd
    import numpy as np
    _OK = True
except Exception:
    _OK = False

import analyst_board
import market_calendar as _mktcal
try:
    import sector_map as _sector_map    # SEC SIC → sector, the floor under Yahoo (v4.76)
except Exception:                       # pragma: no cover
    _sector_map = None

# Reuse the Patterns-tab swing math so the watchlist's swing/timing read
# agrees with the swing chart. Pure functions, no network — they run on the
# OHLC each row already downloaded. Guarded so a swings import problem never
# takes the watchlist scan down.
try:
    from swings import _zigzag as _sw_zigzag, _rhythm as _sw_rhythm, _maturity as _sw_maturity
    _SWINGS_OK = True
except Exception as _exc:  # noqa: BLE001
    print(f"[watchlist_table] swings helpers unavailable: {_exc}", file=sys.stderr)
    _SWINGS_OK = False
try:
    import swing_projection as _sproj
except Exception as _exc:  # noqa: BLE001
    print(f"[watchlist_table] swing_projection unavailable: {_exc}", file=sys.stderr)
    _sproj = None
try:
    import strat_states as _strat
except Exception as _exc:  # noqa: BLE001
    print(f"[watchlist_table] strat_states unavailable: {_exc}", file=sys.stderr)
    _strat = None
try:
    import debt_risk as _debt           # v5.39: Debt & rates, from the same profile and bars
except Exception as _exc:  # noqa: BLE001
    print(f"[watchlist_table] debt_risk unavailable: {_exc}", file=sys.stderr)
    _debt = None

CHUNK = 40

# ── Persistence ─────────────────────────────────────────────────────
# The scanned board is cached to the stable data dir (the persistent
# /data volume on Railway) so it survives restarts and redeploys, and
# every device reads the same server-side cache. Atomic write (tmp +
# replace) so a crash mid-write can't corrupt the file.
try:
    from storage import _stable_data_dir
    _CACHE_PATH: Path | None = _stable_data_dir() / "watchlist_table.json"
except Exception as _exc:  # noqa: BLE001
    print(f"[watchlist_table] cache path unavailable: {_exc}", file=sys.stderr)
    _CACHE_PATH = None

_LOCK = threading.RLock()
_STATE: dict[str, Any] = {
    "scanning": False, "scanned": 0, "total": 0, "last_scan": None,
    "rows": [], "error": None, "auto_fired": [], "last_auto": None,
    # The board a scan started from, kept until a scan finishes: see settled_rows().
    "settled": None,
}
_THREAD: threading.Thread | None = None
_SCHED_THREAD: threading.Thread | None = None

# Auto-refresh slots, in ET (market timezone): 9 AM pre-open and 6 PM
# post-close, every weekday. Each slot has a catch-up window so a server
# that boots a little late still runs the missed refresh.
_AUTO_SLOTS = (9, 18)
_CATCHUP_HOURS = 3


def _persist() -> None:
    if not _CACHE_PATH:
        return
    with _LOCK:
        held = _STATE.get("settled")
        payload = {
            "rows": _STATE["rows"],
            # the board held for settled_rows(), without the bulk: rows a
            # lossy scan filled in survive a restart (Codex, #428)
            "settled": ([{k: v for k, v in r.items() if k != "strat"} for r in held]
                        if held is not None else None),
            "last_scan": _STATE["last_scan"],
            "auto_fired": _STATE.get("auto_fired", [])[-20:],
            "last_auto": _STATE.get("last_auto"),
        }
    try:
        tmp = _CACHE_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload))
        tmp.replace(_CACHE_PATH)
    except Exception as exc:  # noqa: BLE001
        print(f"[watchlist_table] persist failed: {exc}", file=sys.stderr)


def _load_persisted() -> None:
    if not _CACHE_PATH or not _CACHE_PATH.exists():
        return
    try:
        data = json.loads(_CACHE_PATH.read_text())
        if not isinstance(data, dict):
            return
        with _LOCK:
            _STATE["rows"] = data.get("rows") or []
            _STATE["settled"] = data.get("settled")
            _STATE["last_scan"] = data.get("last_scan")
            _STATE["auto_fired"] = data.get("auto_fired") or []
            _STATE["last_auto"] = data.get("last_auto")
        print(f"[watchlist_table] loaded {len(_STATE['rows'])} cached rows "
              f"(last scan {_STATE['last_scan']})", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001
        print(f"[watchlist_table] cache load failed: {exc}", file=sys.stderr)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _rsi(closes, n: int = 14):
    if len(closes) < n + 1:
        return None
    d = np.diff(closes)
    up = np.where(d > 0, d, 0.0)
    dn = np.where(d < 0, -d, 0.0)
    ru = float(up[:n].mean()); rd = float(dn[:n].mean())
    for i in range(n, len(d)):
        ru = (ru * (n - 1) + up[i]) / n
        rd = (rd * (n - 1) + dn[i]) / n
    if rd == 0:
        return 100.0
    return float(100.0 - 100.0 / (1.0 + ru / rd))


def _period_ret(close: "pd.Series", start: date):
    try:
        prior = close[close.index.date < start]
        if len(prior) == 0:
            return None
        base = float(prior.iloc[-1]); last = float(close.iloc[-1])
        return round((last - base) / base * 100.0, 2) if base > 0 else None
    except Exception:
        return None


def _streak_metrics(closes: list) -> dict:
    """Consecutive up/down-day streak analysis vs the symbol's OWN history.
    Current streak (direction + length), the longest up/down runs ever seen
    in the window, and — for prior runs that reached the current length —
    how often it happened and the forward 1/3/5-day returns + win rate. Lets
    the UI flag streaks that are extreme relative to the stock's own record."""
    out = {
        "streak_dir": None, "streak_count": 0, "longest_up": 0, "longest_down": 0,
        "streak_times_before": None, "streak_fwd1": None, "streak_fwd3": None,
        "streak_fwd5": None, "streak_winrate": None,
    }
    n = len(closes)
    if n < 30:
        return out
    sign = [0] * n
    for i in range(1, n):
        if closes[i] > closes[i - 1]:
            sign[i] = 1
        elif closes[i] < closes[i - 1]:
            sign[i] = -1
    run = [0] * n
    rdir = [0] * n
    for i in range(1, n):
        s = sign[i]
        if s == 0:
            run[i], rdir[i] = 0, 0
        elif sign[i - 1] == s:
            run[i], rdir[i] = run[i - 1] + 1, s
        else:
            run[i], rdir[i] = 1, s
    cur_dir, cur_count = rdir[n - 1], run[n - 1]
    out["streak_dir"] = {1: "up", -1: "down", 0: "flat"}[cur_dir]
    out["streak_count"] = cur_count
    out["longest_up"] = max([run[i] for i in range(n) if rdir[i] == 1] or [0])
    out["longest_down"] = max([run[i] for i in range(n) if rdir[i] == -1] or [0])
    if cur_dir != 0 and cur_count > 0:
        f1, f3, f5, wins5, tot5, times = [], [], [], 0, 0, 0
        # Each prior run that reached >= cur_count passes through run==cur_count
        # exactly once — count/measure forward returns from that day.
        for i in range(1, n - 1):
            if rdir[i] == cur_dir and run[i] == cur_count:
                times += 1
                base = closes[i]
                if not base:
                    continue
                if i + 1 < n:
                    f1.append((closes[i + 1] / base - 1) * 100.0)
                if i + 3 < n:
                    f3.append((closes[i + 3] / base - 1) * 100.0)
                if i + 5 < n:
                    f5.append((closes[i + 5] / base - 1) * 100.0)
                    tot5 += 1
                    if closes[i + 5] > base:
                        wins5 += 1
        out["streak_times_before"] = times
        if f1:
            out["streak_fwd1"] = round(sum(f1) / len(f1), 2)
        if f3:
            out["streak_fwd3"] = round(sum(f3) / len(f3), 2)
        if f5:
            out["streak_fwd5"] = round(sum(f5) / len(f5), 2)
        if tot5:
            out["streak_winrate"] = round(wins5 / tot5 * 100.0)
    return out


_BIG_MOVE = 0.35        # a one-day move past this is checked before it is believed


def _volume_confirms(closes: list, vols: list, i: int) -> bool:
    """Did bar i trade at least twice its usual SHARES and twice its usual
    DOLLARS (20 bars before it)? A real 35% day always does. A stray 10x
    print has the dollars but not the shares; a split the history has not
    caught up with has the shares but not the dollars."""
    past = [(c, v) for c, v in zip(closes[max(0, i - 20):i], vols[max(0, i - 20):i])
            if c > 0 and v == v and v > 0]
    if len(past) < 5 or not vols[i] == vols[i] or closes[i] <= 0:
        return False
    shares = sum(v for _c, v in past) / len(past)
    dollars = sum(c * v for c, v in past) / len(past)
    return vols[i] >= 2 * shares and vols[i] * closes[i] >= 2 * dollars


def _despike(closes: list, vols: list | None = None) -> list:
    """Remove isolated bad prints from a daily close series. yfinance
    occasionally returns a single bar that is wildly off (a stray 10x print,
    a 0, a duplicated row) which then poisons 52-week-high / % moves.
    A point is replaced by the average of its neighbors only when it deviates
    >35% from BOTH neighbors in the SAME direction (a spike that reverts) and
    its volume does not say it really traded there. The last bar has no right
    neighbor to judge it by: that one is _settle_last_bar's (v5.51)."""
    if len(closes) < 5:
        return closes
    out = list(closes)
    for i in range(1, len(out) - 1):
        a, b, c = out[i - 1], out[i], out[i + 1]
        if a <= 0 or c <= 0 or b <= 0:
            continue
        up = b / a - 1.0
        dn = b / c - 1.0
        # spike: jumps >35% vs prev AND falls back >35% vs next (same sign)
        if abs(up) > _BIG_MOVE and abs(dn) > _BIG_MOVE and (up > 0) == (dn > 0) \
                and not (vols and _volume_confirms(closes, vols, i)):
            out[i] = (a + c) / 2.0
    return out


def _yahoo_quote(sym: str) -> tuple | None:
    """(price, previous close) from Yahoo's quote service, which is separate
    from the daily bars the scan downloads."""
    try:
        info = yf.Ticker(sym).info or {}
    except Exception:
        return None
    px = _num(info.get("regularMarketPrice") or info.get("currentPrice"))
    pc = _num(info.get("regularMarketPreviousClose") or info.get("previousClose"))
    return (px, pc) if px and pc and px > 0 and pc > 0 else None


def _settle_last_bar(sym: str, sub) -> tuple:
    """(the frame to read, is its last price known?) — v5.51.

    A last close more than 35% from the one before is either the biggest day
    this stock has had or a bad print, and the bar alone cannot say which. It
    used to be overwritten with the old price, so a -45% earnings day read
    as flat and the day after as "+83%".

    Asked in order: Yahoo's quote (same price AND its own day move is that
    big: real; a price near yesterday's: the bar was bad, use the quote),
    then the bar's volume. If neither can vouch for it the bar is left out
    and the row shows no price rather than a guess."""
    vol = sub["Volume"] if "Volume" in sub else None
    close = sub["Close"].dropna()
    if len(close) < 5:
        return sub, True
    closes = [float(x) for x in close]
    vols = [float(x) for x in vol.reindex(close.index)] if vol is not None else None
    last, prev = closes[-1], _despike(closes, vols)[-2]
    if prev <= 0 or abs(last / prev - 1.0) <= _BIG_MOVE:
        return sub, True
    quote = _yahoo_quote(sym)
    if quote:
        px, before = quote
        if last > 0 and abs(px / last - 1.0) <= 0.10 and abs(px / before - 1.0) > 0.30 \
                and (px > before) == (last > prev):
            return sub, True
        if abs(px / prev - 1.0) <= _BIG_MOVE:
            sub = sub.copy()
            cols = [c for c in ("Open", "High", "Low", "Close") if c in sub]
            sub[cols] = sub[cols].astype(float)
            sub.loc[close.index[-1], cols] = px
            return sub, True
    elif vols and _volume_confirms(closes, vols, len(closes) - 1):
        return sub, True
    return sub.loc[sub.index < close.index[-1]], False


def _price_metrics(close: "pd.Series", vol: "pd.Series") -> dict | None:
    close = close.dropna()
    closes = [float(x) for x in close.tolist()]
    if len(closes) < 20:
        return None
    closes = _despike(closes, [float(x) for x in vol.reindex(close.index)] if vol is not None else None)
    close = pd.Series(closes, index=close.index)    # the week and month returns read the same bars
    last = closes[-1]
    sma = lambda n: float(np.mean(closes[-n:])) if len(closes) >= n else None
    ma20, ma50, ma200 = sma(20), sma(50), sma(200)
    vols = [float(x) for x in vol.dropna().tolist()] if vol is not None else []
    avgvol = float(np.mean(vols[-20:])) if len(vols) >= 5 else None
    today = date.today()
    wk = today.toordinal() - today.weekday()       # Monday of this week
    wk_start = date.fromordinal(wk)
    mo_start = today.replace(day=1)
    q = (today.month - 1) // 3 * 3 + 1
    qt_start = today.replace(month=q, day=1)
    yr_start = today.replace(month=1, day=1)
    rsi = _rsi(closes)
    chg = (round((closes[-1] - closes[-2]) / closes[-2] * 100.0, 2)
           if len(closes) >= 2 and closes[-2] else None)
    # 52-week high (≈252 trading days) and how far below it we are now (<=0).
    hi52 = max(closes[-252:]) if len(closes) >= 30 else None
    from_52wh = round((last / hi52 - 1) * 100.0, 2) if hi52 else None
    # 52-week low and how far ABOVE it we are now (>=0; 0 = at a new low).
    lo52 = min(closes[-252:]) if len(closes) >= 30 else None
    from_52wl = round((last / lo52 - 1) * 100.0, 2) if lo52 else None
    # Realized-volatility regime: 20d annualized vol, ranked 0-100 vs its own
    # 1y history. High = elevated vol (option premium likely rich → favor
    # selling); low = calm/cheap (favor buying / directional). Free from OHLC.
    rvol = rvol_rank = None
    if len(closes) >= 45:
        try:
            arr = np.array(closes, dtype=float)
            rets = np.diff(np.log(arr))
            win = 20
            series = [float(np.std(rets[i - win:i], ddof=1) * np.sqrt(252) * 100.0)
                      for i in range(win, len(rets) + 1)]
            series = [s for s in series if s == s]   # drop NaN
            if series:
                cur = series[-1]
                lo, hi = min(series), max(series)
                rvol = round(cur, 1)
                rvol_rank = int(round((cur - lo) / (hi - lo) * 100.0)) if hi > lo else 50
        except Exception:
            rvol = rvol_rank = None
    return {
        "last": round(last, 2),
        "change": chg,
        "rvol": rvol,
        "rvol_rank": rvol_rank,
        "rsi": round(rsi, 1) if rsi is not None else None,
        "rel_vol": round(vols[-1] / avgvol, 2) if (avgvol and vols and vols[-1]) else None,
        "volume": int(vols[-1]) if (vols and vols[-1] == vols[-1]) else None,
        # 20-day average volume — the Reversal Radar's stage-1 screen needs it
        # for time-adjusted relative volume (v3.19).
        "avg_volume": int(avgvol) if avgvol else None,
        "from_ma20": round((last - ma20) / ma20 * 100.0, 1) if ma20 else None,
        "from_ma50": round((last - ma50) / ma50 * 100.0, 1) if ma50 else None,
        "from_ma200": round((last - ma200) / ma200 * 100.0, 1) if ma200 else None,
        "high_52w": round(hi52, 2) if hi52 else None,
        "from_52wh": from_52wh,
        "low_52w": round(lo52, 2) if lo52 else None,
        "from_52wl": from_52wl,
        "wtd": _period_ret(close, wk_start),
        "mtd": _period_ret(close, mo_start),
        "qtd": _period_ret(close, qt_start),
        "ytd": _period_ret(close, yr_start),
        **_streak_metrics(closes),
    }


def _num(v):
    """Coerce to a finite float or None (handles NaN, strings, etc.)."""
    try:
        f = float(v)
        return f if f == f and f not in (float("inf"), float("-inf")) else None
    except (TypeError, ValueError):
        return None


_FUND_CACHE: dict = {}
_FUND_TTL = 12 * 3600  # 12h — sector/industry/cap/PE/earnings change slowly

# CSV-import overrides: {SYMBOL: {tag, sector, industry, weekly}}. When set,
# these are the source of truth for tag/sector/industry/weekly on each row —
# the scan still fetches company/market-cap/P/E/earnings, but no longer trusts
# yfinance for sector/industry when the imported list supplies them.
_OVERRIDES: dict = {}
_OVERRIDES_LOCK = threading.Lock()


def set_overrides(overrides: dict) -> None:
    global _OVERRIDES
    clean = {}
    if isinstance(overrides, dict):
        for sym, ov in overrides.items():
            if isinstance(sym, str) and isinstance(ov, dict):
                clean[sym.upper().strip()] = ov
    with _OVERRIDES_LOCK:
        _OVERRIDES = clean


def _roll_earnings(row: dict) -> dict:
    """Bring a row's earnings fields up to today, New York time (v5.51). The
    board is rebuilt twice a day, so a report that has passed since then is
    no longer the next one: it becomes the last."""
    try:
        days = (date.fromisoformat(row["next_earnings"]) - _now_et().date()).days
    except (KeyError, TypeError, ValueError):
        return row
    if days < 0:
        row["last_earnings"], row["next_earnings"], days = row["next_earnings"], None, None
    row["days_to_earnings"] = days
    return row


def _fundamentals(symbol: str) -> dict:
    # Cache the slow yfinance .info + earnings lookup per symbol. This is the
    # dominant per-symbol cost of a full watchlist scan (with retries/backoff on
    # throttle), so caching it turns a repeat "Scan now" from minutes into a
    # quick refresh. Only GOOD results are cached (a thin/throttled blank is not
    # pinned), and the earnings countdown is recomputed on every hit so it never
    # drifts.
    now = time.time()
    hit = _FUND_CACHE.get(symbol)
    if hit is not None and (now - hit[0]) < _FUND_TTL:
        return _roll_earnings(dict(hit[1]))
    out = {"company": None, "market_cap": None, "pe": None, "forward_pe": None,
           "sector": None, "industry": None, "next_earnings": None, "days_to_earnings": None,
           "last_earnings": None}
    try:
        t = yf.Ticker(symbol)
    except Exception:
        return out

    # .info is the rich source (name / sector / industry / P/E) but Yahoo
    # throttles it hard during a big scan, returning an empty dict on a
    # 429. Retry a few times with backoff so a transient throttle doesn't
    # leave the whole row blank — the user needs every field populated.
    info = {}
    for attempt in range(4):
        try:
            info = t.info or {}
        except Exception:
            info = {}
        if info.get("shortName") or info.get("longName") or info.get("marketCap"):
            break
        time.sleep(0.5 * (attempt + 1))

    try:
        out["company"] = info.get("shortName") or info.get("longName")
        out["market_cap"] = info.get("marketCap")
        pe = _num(info.get("trailingPE")); fpe = _num(info.get("forwardPE"))
        out["pe"] = round(pe, 1) if pe is not None else None
        out["forward_pe"] = round(fpe, 1) if fpe is not None else None
        out["sector"] = info.get("sector")
        out["industry"] = info.get("industry")

        # fast_info is a lighter endpoint that survives throttling better —
        # backfill market cap (and infer P/E from price/EPS) when .info
        # came back thin.
        if out["market_cap"] is None:
            try:
                mc = getattr(t.fast_info, "market_cap", None)
                if mc:
                    out["market_cap"] = mc
            except Exception:
                pass
        # v5.39: debt, cash, EBITDA, free cash flow and short interest ride
        # on the same .info call: no extra request per symbol. Worked out
        # after the market-cap fallback, so a value recovered from
        # fast_info still counts against the debt (Codex, #428).
        if _debt is not None:
            out.update(_debt.screen_fields(
                dict(info, marketCap=info.get("marketCap") or out["market_cap"])))
        if out["pe"] is None:
            eps = _num(info.get("trailingEps") or info.get("epsTrailingTwelveMonths"))
            price = _num(info.get("currentPrice") or info.get("regularMarketPrice"))
            if eps and price and eps > 0:
                out["pe"] = round(price / eps, 1)

        # Next earnings date — best-effort.
        try:
            ed = t.get_earnings_dates(limit=12)
            if ed is not None and len(ed):
                today = _now_et().date()
                upcoming = [d.date() for d in ed.index if d.date() >= today]
                if upcoming:
                    nd = min(upcoming)
                    out["next_earnings"] = nd.strftime("%Y-%m-%d")
                    out["days_to_earnings"] = (nd - today).days
                # the report just past: Earnings Opportunities follows a
                # stock for four days after it (v5.51)
                gone = [d.date() for d in ed.index if d.date() < today]
                if gone:
                    out["last_earnings"] = max(gone).isoformat()
        except Exception:
            pass
    except Exception:
        pass
    # Only cache a result that actually resolved (name present) so a transient
    # throttle doesn't pin a blank row for 12h.
    if out.get("company"):
        _FUND_CACHE[symbol] = (now, dict(out))
        if len(_FUND_CACHE) > 4000:
            _FUND_CACHE.pop(next(iter(_FUND_CACHE)))
    return out


def _flow_metrics(flow: dict | None, price_dir: str | None) -> dict:
    """Distil a UW flow score into watchlist columns. Everything here comes
    from the single flow_alerts call already made per symbol — no extra UW
    cost: directional net + agreement, the raw bullish/bearish premium,
    ask-side premium, sweeps, alert count, the 0-100 sub-scores, the
    covered-call risk read, and the plain-English verdict."""
    out = {"flow_score": None, "flow_net": None, "flow_dir": None,
           "flow_agree": None, "flow_available": False,
           "call_prem": None, "put_prem": None, "net_prem": None, "pc_ratio": None,
           "ask_call_prem": None, "ask_put_prem": None,
           "call_sweeps": None, "put_sweeps": None, "flow_alerts": None,
           "flow_bull": None, "flow_bear": None, "flow_quality": None,
           "flow_cc_risk": None, "flow_verdict": None}
    if not flow or not flow.get("data_available"):
        return out
    bull = float(flow.get("bullish") or 0)
    bear = float(flow.get("bearish") or 0)
    net = round(bull - bear)
    label = "bull" if net > 8 else "bear" if net < -8 else "mixed"
    out["flow_available"] = True
    out["flow_score"] = int(round(float(flow.get("overall") or 50)))
    out["flow_net"] = net
    out["flow_dir"] = label
    if label == "mixed" or not price_dir:
        out["flow_agree"] = "neutral"
    else:
        agrees = ((price_dir == "up" and label == "bull") or
                  (price_dir == "down" and label == "bear"))
        out["flow_agree"] = "agrees" if agrees else "disagrees"

    # Raw premium / activity (from the same alerts call).
    st = flow.get("stats") or {}
    cp = float(st.get("total_call_premium") or 0)
    pp = float(st.get("total_put_premium") or 0)
    out["call_prem"] = round(cp)
    out["put_prem"] = round(pp)
    out["net_prem"] = round(cp - pp)
    out["pc_ratio"] = round(pp / cp, 2) if cp > 0 else None
    out["ask_call_prem"] = round(float(st.get("ask_side_call_premium") or 0))
    out["ask_put_prem"] = round(float(st.get("ask_side_put_premium") or 0))
    out["call_sweeps"] = int(st.get("call_sweeps") or 0)
    out["put_sweeps"] = int(st.get("put_sweeps") or 0)
    out["flow_alerts"] = int(st.get("alert_count") or 0)

    # Sub-scores + covered-call read + verdict.
    out["flow_bull"] = int(round(bull))
    out["flow_bear"] = int(round(bear))
    out["flow_quality"] = int(round(float(flow.get("quality") or 0)))
    out["flow_cc_risk"] = int(round(float(flow.get("cc_risk") or 0)))
    out["flow_verdict"] = flow.get("verdict")
    return out


def _swing_read(highs: list, lows: list, closes: list, pct: float | None = None,
                dates: list | None = None, opens: list | None = None) -> dict:
    """Lightweight active-swing read from the OHLC already downloaded for the
    row — no extra network. Returns the current swing direction (long/short
    bias) and how far along the move is vs the stock's OWN past swings
    (early/mid/late), so the watchlist can be scanned for fresh entries
    instead of opening each name on the Patterns tab. Mirrors that tab's
    zig-zag so the two agree."""
    if not _SWINGS_OK:
        return {}
    n = len(closes)
    if n < 40 or len(highs) != n or len(lows) != n:
        return {}
    # The threshold is scaled to this stock's own travel (v4.54), the same
    # way the Patterns card resolves it, so the scan and the card cut the
    # history into the same swings. A fixed percentage meant a utility got
    # two swings a year and a small-cap rocket thirty-eight.
    if pct is None and _sproj is not None:
        try:
            pct = _sproj.resolve_zigzag_pct(closes).get("pct")
        except Exception:
            pct = None
    pct = float(pct or 0.12)
    try:
        pivots = _sw_zigzag(highs, lows, pct)
    except Exception:
        return {}
    if len(pivots) < 3:
        return {}
    last = pivots[-1]
    cur_price = closes[-1]
    last_i = n - 1
    if last[2] == "high":
        direction, kind = "long", "up"     # rising from a prior low → long bias
        start = next((p for p in reversed(pivots[:-1]) if p[2] == "low"), None)
    else:
        direction, kind = "short", "down"  # falling from a prior high → short bias
        start = next((p for p in reversed(pivots[:-1]) if p[2] == "high"), None)
    if not start or not start[1]:
        return {}
    from_i, from_p = start[0], start[1]
    cur_move = abs((cur_price - from_p) / from_p * 100.0)
    days = last_i - from_i

    # Completed legs in this direction (exclude the in-progress final leg) →
    # rhythm → maturity bucket → early/mid/late.
    comp = []
    for a, b in zip(pivots[:-1], pivots[1:]):
        if a[1] and ((kind == "up" and a[2] == "low" and b[2] == "high")
                     or (kind == "down" and a[2] == "high" and b[2] == "low")):
            comp.append({"pct_change": (b[1] - a[1]) / a[1] * 100.0,
                         "trading_days": b[0] - a[0]})
    if comp:
        comp = comp[:-1]                   # drop the active leg
    stage = None
    med_pct = None
    med_days = None
    winrate = None
    if len(comp) >= 2:
        try:
            r = _sw_rhythm(comp)
            if r:
                stage = {"early": "early", "developing": "early", "mature": "mid",
                         "extended": "late", "exhausted": "late"}[_sw_maturity(cur_move, r)]
                med_pct = r["pct_median"]
                med_days = r.get("days_median")             # typical DURATION of a move
                # Win-rate = share of past moves that ran at least the median
                # (the normal target). Drives the EV / trade-ticket math.
                mags = [abs(s["pct_change"]) for s in comp]
                if mags:
                    winrate = round(sum(1 for x in mags if x >= med_pct) / len(mags), 2)
        except Exception:
            stage = None
    out = {"swing_dir": direction, "swing_stage": stage,
           "swing_pct": round(float(cur_move), 1), "swing_days": int(days),
           "swing_from": round(float(from_p), 2),          # stop reference (swing origin)
           "swing_med_pct": med_pct,                        # typical full move %
           "swing_med_days": med_days,                      # typical days a move takes
           "swing_winrate": winrate}                        # P(reach the median target)

    # Reversal-zone read (v4.50): where swings that got THIS far have
    # historically ended, so the scan can surface names approaching their
    # normal bottom (long candidates) or top (short candidates). Same
    # engine as the Patterns card; the scan's shorter history means smaller
    # cohorts, so the sample size travels with every zone number and the
    # card remains the full read.
    if _sproj is not None:
        try:
            dts = dates if dates and len(dates) == n else [""] * n
            rev = _sproj.project(pivots, dts, highs, lows, closes,
                                 opens=(opens if opens and len(opens) == n
                                        else None),
                                 min_move_pct=15.0,   # display rhythm only —
                                 # the cohort is every completed leg (v4.51)
                                 zigzag_pct=pct * 100.0)
            ok = bool(rev.get("ok"))
            zone = rev.get("zone") if ok else None
            rem = rev.get("remaining") if ok else None
            nxt = rev.get("next") if ok else None
            st = (rev.get("status") or {}) if ok else {}
            cur = (rev.get("current") or {}) if ok else {}
            cohort = rev.get("cohort") or {}
            if ok:
                # The status is the scan's organising idea (v4.51): a stock
                # whose LOW already entered its historical bottom zone and has
                # since traded up off it is a different candidate from one
                # still falling into that zone, and ranking on distance from
                # the current close alone cannot tell them apart.
                out.update({
                    "rz_status": st.get("code"),
                    "rz_extreme_price": cur.get("extreme_price"),
                    "rz_extreme_pct": cur.get("extreme_abs_pct"),
                    "rz_cur_pct": cur.get("abs_pct"),
                    "rz_off_extreme_pct": st.get("off_extreme_pct"),
                    "rz_zone_touched": st.get("zone_touched"),
                    "rz_in_zone": st.get("current_in_zone"),
                    "rz_extreme_in_zone": st.get("extreme_in_zone"),
                    # How far INTO the band the extreme travelled, and
                    # whether the move is deep enough for the conditional
                    # projection to be worth reading (v4.52). Both are
                    # displayed and filterable; neither reorders the scan,
                    # because ordering by them was tested and rejected.
                    "rz_penetration": st.get("band_penetration_pct"),
                    "rz_stage": (rev.get("maturity") or {}).get("code"),
                    "rz_stage_ratio": (rev.get("maturity") or {}).get("ratio_pct"),
                    "rz_share_exceeded": cohort.get(
                        "share_of_history_already_exceeded_pct"),
                })
            if zone and rem:
                out.update({
                    "rz_n": cohort.get("n"),
                    "rz_median_price": zone.get("median_price"),
                    "rz_band_low": zone["band_low_price"],
                    "rz_band_high": zone["band_high_price"],
                    "rz_dist_median_pct": rem.get("to_median_pct"),
                    "rz_more_move_pct": rem.get("more_move_median_pct"),
                    "rz_days_median": rem.get("days_median"),
                })
            if nxt:
                out.update({
                    "rz_next_pct": nxt.get("pct_median"),
                    "rz_next_days": nxt.get("days_median"),
                    "rz_next_target": nxt.get("target_median_price"),
                    "rz_next_paired": bool(nxt.get("target_is_paired")),
                    "rz_next_n": nxt.get("n"),
                })
        except Exception:
            pass
    return out


# Options-flow provider, injected once at startup by options_dashboard
# (so this module doesn't import the UW client directly). Signature:
# fn(symbol) -> flow dict (the _compute_flow_score payload) or None.
_FLOW_FN = None


_NOTIFY_FN = None
_ALERT_PENDING = False


def set_notify_provider(fn) -> None:
    """Injected by options_dashboard: fn(title, message) sends a push. Used to
    fire the morning Prime-setup alert after the 9 AM auto-scan."""
    global _NOTIFY_FN
    _NOTIFY_FN = fn


def _prime_alert(rows: list) -> tuple | None:
    """Build the morning push from the scanned rows: names where the options
    flow and the price-swing agree on direction AND the move is just starting
    (early) — the same Prime confluence the watchlist ★ shows."""
    longs, shorts = [], []
    for r in rows:
        if r.get("swing_stage") != "early":
            continue
        sd, fd = r.get("swing_dir"), r.get("flow_dir")
        conv = abs(r.get("flow_net") or 0)
        if sd == "long" and fd == "bull":
            longs.append((conv, r.get("symbol")))
        elif sd == "short" and fd == "bear":
            shorts.append((conv, r.get("symbol")))
    longs.sort(reverse=True)
    shorts.sort(reverse=True)
    n = len(longs) + len(shorts)
    if n == 0:
        return None
    parts = []
    if longs:
        parts.append("Long: " + ", ".join(s for _, s in longs[:6] if s))
    if shorts:
        parts.append("Short: " + ", ".join(s for _, s in shorts[:6] if s))
    return (f"{n} Prime setup{'s' if n != 1 else ''} today", " · ".join(parts))


def set_flow_provider(fn) -> None:
    global _FLOW_FN
    _FLOW_FN = fn


# v5.39: the 10-year Treasury yield, read once per scan, for each stock's
# rate move (how it has moved per +0.10% in the yield).
_YIELD_FN = None        # () -> [(iso_date, yield_pct), ...]
_SCAN_YIELDS: dict = {}


def set_yield_provider(fn) -> None:
    global _YIELD_FN
    _YIELD_FN = fn


def _load_yields() -> dict:
    if _YIELD_FN is None:
        return {}
    try:
        return {str(d)[:10]: float(v) for d, v in (_YIELD_FN() or [])}
    except Exception as exc:  # noqa: BLE001
        print(f"[watchlist_table] 10-year yield unavailable: {exc}", file=sys.stderr)
        return {}


def _debt_fields(row: dict, close) -> None:
    """The rate move and the debt assessment, on the row in hand."""
    if _debt is None:
        return
    rb = None
    if _SCAN_YIELDS:
        try:
            tail = close.dropna().iloc[-(_debt.BETA_SESSIONS + 40):]
            closes = {str(ix)[:10]: float(v) for ix, v in tail.items()}
            rb = _debt.rate_beta(closes, _SCAN_YIELDS)
        except Exception:  # noqa: BLE001
            rb = None
    row["rate_move"] = rb["move_per_10bp"] if rb else None
    row["rate_r"] = rb["r"] if rb else None
    a = _debt.assess(row)
    row.update({"debt_risk": a["level"], "debt_score": a["score"], "debt_reasons": a["reasons"]})


def _fill_sector(row: dict, sym: str, prior_row: dict | None) -> None:
    """Give the row a sector when Yahoo did not.

    The Sectors view groups by this field, and Yahoo's `.info` — its only
    source until v4.76 — answers a 1,300-name sweep with empty dicts once
    it starts throttling. A row with no sector is not a stock with no
    sector; it is a source that went quiet. So: keep the label the row
    carried last scan (Yahoo's own word, remembered), and failing that take
    the SEC's classification, which never throttles and never changes.
    The CSV and a live Yahoo answer always win; this only fills a blank.
    """
    if row.get("sector"):
        return
    prior_sector = (prior_row or {}).get("sector")
    if prior_sector:
        row["sector"] = prior_sector
        row["sector_source"] = "prior"
        if not row.get("industry") and (prior_row or {}).get("industry"):
            row["industry"] = prior_row["industry"]
        return
    if _sector_map is None:
        return
    try:
        hint = _sector_map.sector_hint(sym)
    except Exception:
        return
    if hint.get("sector"):
        row["sector"] = hint["sector"]
        row["sector_source"] = "sec"
        if not row.get("industry") and hint.get("industry"):
            row["industry"] = hint["industry"]


def _scan_one(sym: str, sub, flow_fn, do_flow: bool = True, prior_row: dict | None = None) -> dict | None:
    """Build one watchlist row from its slice of the batched OHLC download.
    Pure per-symbol work (price metrics + fundamentals + swing read + optional
    UW flow) — safe to run concurrently.

    do_flow=False means this name is outside the per-scan flow budget: instead of
    a fresh (rate-limited) UW call, carry its flow columns over from prior_row
    (its last scan) so the board stays populated and the scan stays fast."""
    try:
        sub, known = _settle_last_bar(sym, sub)
        close = sub["Close"].dropna()
        vol = sub["Volume"] if "Volume" in sub else None
    except Exception:
        return None
    pm = _price_metrics(close, vol)
    if not pm:
        return None
    if not known:                    # the rest of the row is as of the session before
        pm["last"] = pm["change"] = None
    row = {"symbol": sym}
    row.update(pm)
    # Today's open (last daily bar's open) for the "% From Open" column. During
    # market hours the last bar is today; the value is fixed intraday so the
    # frontend rebases it against the live price. Pre-open scans carry the prior
    # session's open until a during-/after-hours scan supersedes them.
    try:
        o = sub["Open"].dropna()
        row["open"] = round(float(o.iloc[-1]), 4) if known and len(o) else None
    except Exception:
        row["open"] = None
    row.update(_fundamentals(sym))
    _debt_fields(row, close)
    # CSV import is the source of truth for tag/sector/industry/weekly. Override
    # whatever yfinance returned (and fill it in even when .info came back blank).
    with _OVERRIDES_LOCK:
        ov = _OVERRIDES.get(sym)
    row["tag"] = (ov or {}).get("tag") or ""
    row["weekly"] = (ov or {}).get("weekly") if ov else None
    row["sector_source"] = "yahoo" if row.get("sector") else None
    if ov:
        if ov.get("sector"):
            row["sector"] = ov["sector"]
            row["sector_source"] = "csv"
        if ov.get("industry"):
            row["industry"] = ov["industry"]
    _fill_sector(row, sym, prior_row)
    # Active swing direction + entry timing (free — runs on the OHLC in hand).
    try:
        H, L, C, D, O = [], [], [], [], []
        idx = list(sub.index)
        try:
            op_col = sub["Open"].tolist()
        except Exception:
            op_col = [float("nan")] * len(idx)
        for k, (hi, lo, cl) in enumerate(zip(sub["High"].tolist(),
                                             sub["Low"].tolist(),
                                             sub["Close"].tolist())):
            if hi == hi and lo == lo and cl == cl:   # drop NaN rows
                H.append(float(hi)); L.append(float(lo)); C.append(float(cl))
                op = op_col[k] if k < len(op_col) else float("nan")
                # A missing open falls back to the close: the gap check then
                # simply never fires for that bar, which is the honest
                # no-information answer.
                O.append(float(op) if op == op else float(cl))
                try:
                    D.append(str(idx[k])[:10])
                except Exception:
                    D.append("")
        sw = _swing_read(H, L, C, dates=D, opens=O)
        if sw:
            row.update(sw)
        # Candle states across daily/weekly/monthly/quarterly/yearly. Free:
        # it collapses the five years of bars already in hand into about
        # twenty numbers (the current and prior period's high/low on each
        # timeframe) that market_state.py re-reads against a live quote
        # forever without touching a bar again. Storing the extremes rather
        # than the state is the point — a stored STATE goes stale the moment
        # price makes a new high; stored extremes never do.
        if _strat is not None and D and H and L:
            try:
                row["strat"] = _strat.read(D, H, L)
            except Exception:
                pass
    except Exception:
        pass
    # Options-flow (best-effort; UW client is thread-safe + throttled).
    base = pm.get("wtd")
    if base is None:
        base = pm.get("change")
    pdir = ("up" if (base or 0) > 0 else "down" if (base or 0) < 0 else None)
    if flow_fn is not None and do_flow:
        try:
            fl = flow_fn(sym, pm.get("last") or 0.0)
        except Exception:
            fl = None
        row.update(_flow_metrics(fl, pdir))
        if row.get("flow_available"):
            row["flow_ts"] = _now_iso()            # flow fetched just now
    elif prior_row and prior_row.get("flow_available"):
        # Outside the flow budget → reuse last scan's flow (no UW call), but
        # re-judge agreement against TODAY's price direction, and flag it stale.
        for k in _FLOW_KEYS:
            if k in prior_row:
                row[k] = prior_row[k]
        fd = prior_row.get("flow_dir")
        row["flow_agree"] = ("neutral" if (fd == "mixed" or not pdir)
                             else "agrees" if ((pdir == "up" and fd == "bull") or (pdir == "down" and fd == "bear"))
                             else "disagrees")
        row["flow_cached"] = True
        row["flow_ts"] = prior_row.get("flow_ts")  # keep the ORIGINAL fetch time
    return row


def _scan_worker(symbols: list[str]) -> None:
    # Scan the most relevant names FIRST. The board is published + persisted
    # after every chunk, so a slow or interrupted scan (e.g. a redeploy wipes
    # the cache and it restarts) should surface the names that matter — the
    # big, actively-traded ones — instead of a wall of alphabetical A-names.
    # Priority comes from the PRIOR board: strong prior options-flow conviction
    # and market cap go first; never-before-scanned names go last.
    with _LOCK:
        prior = {r.get("symbol"): r for r in _STATE.get("rows", []) if r.get("symbol")}
    if prior:
        def _prio(s):
            r = prior.get(s)
            if not r:
                return -1.0                      # unscanned → back of the line
            return (r.get("market_cap") or 0) + abs(r.get("flow_net") or 0) * 5e9
        symbols = sorted(symbols, key=_prio, reverse=True)
    # Flow budget: the first _FLOW_BUDGET priority names get a FRESH flow lookup;
    # the rest reuse cached flow from `prior` (bounds UW usage, keeps it fast).
    # A cold start (no prior board — first run, or a redeploy wiped the cache with
    # no persistent volume) does a FULL flow pass ONCE to build a complete
    # baseline; every rescan after that is fast + bounded. 0 = always unlimited.
    cold = not prior
    flow_syms = set(symbols) if (cold or _FLOW_BUDGET <= 0) else set(symbols[:_FLOW_BUDGET])
    global _SCAN_YIELDS
    _SCAN_YIELDS = _load_yields()
    flow_fn = _FLOW_FN
    analyst_board.HEAVY_SCAN_LOCK.acquire()
    try:
        if not _OK:
            raise RuntimeError("yfinance/pandas unavailable")
        rows = []
        done = 0
        for i in range(0, len(symbols), CHUNK):
            part = symbols[i:i + CHUNK]
            df = None
            try:
                # 5y (v4.50): the reversal-zone read conditions on swings
                # that reached at least the current depth, and a 2-year
                # frame holds too few completed swings for that cohort to
                # mean anything. Every other consumer of this frame works
                # on trailing windows (tail slices), so the extra depth
                # changes nothing for them. The Patterns card itself reads
                # 10 years; the scan's numbers are the pointer, the card is
                # the full read.
                df = yf.download(" ".join(part), period="5y", interval="1d",
                                 progress=False, group_by="ticker", threads=False)
                multi = isinstance(df.columns, pd.MultiIndex)
                # Slice each symbol's OHLC from the batch, then enrich the chunk
                # concurrently with a bounded pool. The per-symbol work is the
                # slow part (fundamentals + UW flow); fanning it out cuts a full
                # scan from ~30 min toward the UW rate-limit floor. The download
                # above stays batched; only enrichment is parallelized.
                subs = []
                for sym in part:
                    try:
                        sub = df[sym] if multi else df
                    except Exception:
                        sub = None
                    subs.append((sym, sub))
                with ThreadPoolExecutor(max_workers=_SCAN_CONCURRENCY) as ex:
                    futs = {}
                    for sym, sub in subs:
                        if sub is None:
                            done += 1
                            continue
                        futs[ex.submit(_scan_one, sym, sub, flow_fn, sym in flow_syms, prior.get(sym))] = sym
                    for fut in as_completed(futs):
                        done += 1
                        with _LOCK:
                            _STATE["scanned"] = done
                        try:
                            row = fut.result()
                        except Exception:
                            row = None
                        if row:
                            rows.append(row)
            except Exception:
                done = min(len(symbols), i + CHUNK)
            finally:
                del df
                gc.collect()
            with _LOCK:
                _STATE["scanned"] = min(len(symbols), max(done, i + len(part)))
            # Publish + persist partial progress after every chunk. A full scan
            # is minutes long; without this, a restart/redeploy mid-scan threw
            # away everything and the board reverted to a tiny stale snapshot.
            # Now the board fills in live AND survives interruption. (_persist
            # saves only rows/last_scan, never the scanning flag.)
            with _LOCK:
                _STATE["rows"] = sorted(rows, key=lambda r: -(r.get("market_cap") or 0))
            _persist()
        rows.sort(key=lambda r: -(r.get("market_cap") or 0))
        with _LOCK:
            _STATE["rows"] = rows
            _STATE["last_scan"] = _now_iso()
            _STATE["error"] = None
            # A chunk whose download failed, or a stock that failed on its
            # own, is left off the table; the board held for settled_rows()
            # keeps it as the last good scan had it (Codex, #428). A scan
            # that got every stock needs nothing held.
            got = {r.get("symbol") for r in rows}
            wanted = set(symbols)
            lost = [r for r in (_STATE.get("settled") or [])
                    if r.get("symbol") in wanted and r.get("symbol") not in got]
            _STATE["settled"] = (sorted(rows + lost, key=lambda r: -(r.get("market_cap") or 0))
                                 if lost else None)
        _persist()  # cache to /data so the board survives restarts/redeploys
        # Morning Prime-setup push (only after the 9 AM auto-scan fired it).
        global _ALERT_PENDING
        if _ALERT_PENDING:
            _ALERT_PENDING = False
            try:
                msg = _prime_alert(rows)
                if msg and _NOTIFY_FN:
                    _NOTIFY_FN(msg[0], msg[1])
                    print(f"[watchlist_table] prime alert sent: {msg[0]}", file=sys.stderr)
            except Exception as exc:  # noqa: BLE001
                print(f"[watchlist_table] prime alert failed: {exc}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001
        with _LOCK:
            _STATE["error"] = str(exc)
    finally:
        with _LOCK:
            _STATE["scanning"] = False
        gc.collect()
        analyst_board.HEAVY_SCAN_LOCK.release()


def trigger_scan(symbols: list[str], force: bool = False, overrides: dict | None = None) -> dict:
    global _THREAD
    if overrides is not None:
        set_overrides(overrides)
    syms = list(dict.fromkeys([s.upper().strip() for s in (symbols or []) if s]))
    with _LOCK:
        if _STATE["scanning"] and not force:
            return {"started": False, "reason": "already scanning"}
        if _STATE.get("settled") is None:
            # A scan that failed part way left its partial board published
            # and this still holding the last good one: that stays.
            _STATE["settled"] = _STATE["rows"]
        _STATE.update({"scanning": True, "scanned": 0, "total": len(syms)})
    _THREAD = threading.Thread(target=_scan_worker, args=(syms,), daemon=True)
    _THREAD.start()
    return {"started": True, "total": len(syms)}


def settled_rows() -> list[dict]:
    """The board as of the last finished scan. A scan publishes after every
    chunk, so while one runs the board holds only the stocks done so far:
    this keeps the board the scan started from (the saved one at boot)
    until a scan finishes, and through a scan that failed part way; a
    finished scan that lost a chunk or a stock has the last good row for
    it filled in. For
    readers that need every stock rather than the freshest numbers: the
    Live Scanner's quotes and its Shorted high-debt list (Codex, #428)."""
    with _LOCK:
        held = _STATE.get("settled")
        rows = list(held if held is not None else _STATE["rows"])
    return [_roll_earnings({k: v for k, v in r.items() if k != "strat"}) for r in rows]


def get_board(with_strat: bool = False) -> dict:
    """The scanned board. `with_strat` keeps the per-symbol candle-state
    extremes on each row.

    They are off by default because they are bulk, not information: about
    forty numbers per symbol across 1,285 symbols, which is roughly a
    megabyte of JSON that only `market_state.py` can do anything with. Every
    other consumer — the watchlist table the browser downloads included —
    reads named columns and would carry that payload for nothing.
    """
    with _LOCK:
        rows = list(_STATE["rows"])
    rows = [_roll_earnings({k: v for k, v in r.items() if with_strat or k != "strat"}) for r in rows]
    with _LOCK:
        status = {
            "scanning": _STATE["scanning"], "scanned": _STATE["scanned"],
            "total": _STATE["total"], "last_scan": _STATE["last_scan"],
            "error": _STATE["error"], "last_auto": _STATE.get("last_auto"),
            "auto_slots_et": list(_AUTO_SLOTS),
        }
    sectors = sorted({r["sector"] for r in rows if r.get("sector")})
    industries = sorted({r["industry"] for r in rows if r.get("industry")})
    tags = sorted({r["tag"] for r in rows if r.get("tag")})
    return {"as_of": _now_iso(), "status": status, "count": len(rows),
            "rows": rows, "sectors": sectors, "industries": industries, "tags": tags}


# ── Auto-refresh scheduler ──────────────────────────────────────────
def _now_et() -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/New_York"))
    except Exception:
        # Fallback if the tz database is unavailable: approximate ET as
        # UTC-4. DST-unaware, but only shifts the trigger by an hour.
        return datetime.now(timezone.utc) - timedelta(hours=4)


def _maybe_auto_scan(get_symbols) -> None:
    now = _now_et()
    if not _mktcal.is_session(now):  # weekend or holiday — markets closed
        return
    for hour in _AUTO_SLOTS:
        slot = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if now < slot:
            continue
        if (now - slot) > timedelta(hours=_CATCHUP_HOURS):
            continue  # window passed; wait for the next slot
        key = f"{now.date().isoformat()}:{hour:02d}"
        with _LOCK:
            if key in _STATE.get("auto_fired", []):
                continue
            if _STATE["scanning"]:
                return
        syms = []
        try:
            syms = get_symbols() or []
        except Exception:
            syms = []
        if not syms:
            return
        # Record the slot BEFORE firing and persist immediately, so a
        # restart inside the window can't re-trigger the heavy scan.
        with _LOCK:
            fired = _STATE.setdefault("auto_fired", [])
            fired.append(key)
            _STATE["auto_fired"] = fired[-20:]
            _STATE["last_auto"] = {"slot": key, "at": _now_iso()}
        _persist()
        # Arm the Prime-setup push for the morning slot only (not the 6 PM run).
        if hour == 9:
            global _ALERT_PENDING
            _ALERT_PENDING = True
        res = trigger_scan(syms)
        print(f"[watchlist_table] auto-scan {key} ET "
              f"({res.get('total')} names): {res}", file=sys.stderr)
        return


def start_scheduler(get_symbols) -> None:
    """Run a watchlist-table refresh at 9 AM and 6 PM ET each weekday.
    Idempotent; checks once a minute so a restart within a slot's catch-up
    window still runs the missed refresh. Slot stamps are persisted to
    /data so a restart can't re-trigger the same heavy scan."""
    global _SCHED_THREAD
    if _SCHED_THREAD is not None and _SCHED_THREAD.is_alive():
        return

    def loop():
        while True:
            try:
                _maybe_auto_scan(get_symbols)
            except Exception as exc:  # noqa: BLE001
                print(f"[watchlist_table] scheduler error: {exc}", file=sys.stderr)
            time.sleep(60)

    _SCHED_THREAD = threading.Thread(target=loop, daemon=True)
    _SCHED_THREAD.start()


# Load any cached board at import so the table is populated immediately
# after a restart/redeploy, before the first scan or scheduler tick.
_load_persisted()
