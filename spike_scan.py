"""spike_scan.py — SOLD INTO STRENGTH: today's runs, priced (v4.82).

The workflow this replaces, done by hand: sort the day's biggest movers,
judge how extreme each move is, open the chain, find today's expiry, read
the premium, and decide whether the odds justify it — by which time the
volatility premium has usually collapsed.

What it does instead, every couple of minutes while the market is open:

  Stage 1  free    rank the watchlist board by how big today's move is IN
                   THE STOCK'S OWN SIGMA. Percent is the wrong ruler: 3.6%
                   on a name running at 81% annualised volatility is an
                   ordinary session, 16.4% on a 51%-vol name is a 4.7-sigma
                   event, and sorting on percent puts those two backwards.
  Stage 2  chains  one bounded chain call per candidate, SAME-DAY expiries
                   only, and every call strike above the current price is
                   priced against the measured record in spike_evidence.
  Stage 3  free    rank by the only number that decides the trade —
                   the credit on the screen MINUS what the measured history
                   says that call settles for. No volatility model is
                   involved in the verdict.

The ranking figure is dollars of expected edge per contract, not a
probability and not a score, because a probability cannot price a sale and a
score cannot be checked against a fill.

Two refusals are absolute here. A stock spiking on a takeover or merger
headline is never listed: that is the one move that does not come back, and
it is also the move that quietly leaves a survivorship hole in any history
measured on names that still exist. And a call with no bid is not a trade.
"""
from __future__ import annotations

import json
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

import market_calendar as _cal
import spike_evidence as sev
from move_forecast import reaction_days

SPIKE_SCAN_VERSION = "spike-scan-2.0.0"

# Providers, wired by options_dashboard
_SCHWAB = None
_BOARD_FN = None
_BARS_FN = None
_MARKET_OPEN_FN = None
_NOW_FN = None
_CATALYST_FN = None
_REPORTS_FN = None
_QUOTES_FN = None
_DATA_DIR: Path | None = None
QUOTE_BATCH = 100

_LOCK = threading.RLock()
_STATE: dict = {
    "rows": [], "as_of": None, "scanning": False, "thread": None, "error": None,
    "universe": 0, "scanned": 0, "candidates": [], "refused": [], "last_req": 0.0,
    "by_symbol": {}, "warming": 0,
}
_SIGMAS: dict = {}           # symbol -> (day, daily sigma)

WORKER_IDLE_SECS = 300       # stop the loop when nobody is looking
CYCLE_SECS = 120             # a spike's premium decays fast; so does this board
SESSION_OPEN = dtime(9, 30)
SESSION_CLOSE = dtime(16, 0)

DEFAULTS = {
    "_doc": ("Sold into strength (spike_scan.py, SPIKE_FADE.md). Which of today's "
             "runs pay enough to sell a same-day call above them. The move and the "
             "strike are measured in the stock's own daily sigma."),
    "select": {"min_move_sigma": 1.5, "min_price": 5.0, "max_candidates": 14,
               "max_dte": 0, "strike_count": 40, "min_beyond_sigma": 0.0,
               "max_rows_per_symbol": 3, "top_n": 25},
    "liquidity": {"min_bid": 0.05, "max_spread_pct": 25.0, "min_oi": 50,
                  "min_volume": 0, "min_underlying_dollar_volume": 2e7},
    "edge": {"min_edge_per_contract": 5.0, "min_credit": 0.10},
    "events": {"refuse_kinds": ["BUYOUT", "MERGER DEAL", "MERGER VOTE", "DEAL CLOSED"]},
    "scan": {"cycle_seconds": CYCLE_SECS,
             "cold_fetches_per_pass": 40, "sigma_ttl_days": 4},
}


def configure(schwab_getter=None, board_getter=None, bars_fn=None, market_open_fn=None,
              now_fn=None, catalyst_fn=None, reports_fn=None, data_dir=None,
              quotes_fn=None) -> None:
    global _SCHWAB, _BOARD_FN, _BARS_FN, _MARKET_OPEN_FN, _NOW_FN, _CATALYST_FN
    global _REPORTS_FN, _DATA_DIR, _QUOTES_FN
    _SCHWAB, _BOARD_FN, _BARS_FN = schwab_getter, board_getter, bars_fn
    _MARKET_OPEN_FN, _NOW_FN, _CATALYST_FN = market_open_fn, now_fn, catalyst_fn
    _REPORTS_FN, _QUOTES_FN = reports_fn, quotes_fn
    _DATA_DIR = Path(data_dir) if data_dir else None


def config() -> dict:
    """DEFAULTS overlaid by thresholds.json → spike, so every floor here is
    a number the reader can see and change."""
    cfg = json.loads(json.dumps(DEFAULTS))
    try:
        import premium_edge as pe
        full = json.loads((Path(__file__).resolve().parent / "thresholds.json").read_text())
        cfg = pe._deep_merge(cfg, full.get("spike") or {})  # noqa: SLF001
        dd = getattr(pe, "_DATA_DIR", None)
        if dd:
            p = Path(dd) / "thresholds.json"
            if p.exists():
                cfg = pe._deep_merge(cfg, (json.loads(p.read_text()).get("spike") or {}))  # noqa: SLF001
    except Exception:  # noqa: BLE001
        pass
    return cfg


def _num(v):
    try:
        f = float(v)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def _now() -> datetime:
    if _NOW_FN:
        try:
            n = _NOW_FN()
            if isinstance(n, datetime):
                return n if n.tzinfo else n.astimezone()
        except Exception:  # noqa: BLE001
            pass
    return datetime.now().astimezone()


def _market_open() -> bool:
    if _MARKET_OPEN_FN:
        try:
            return bool(_MARKET_OPEN_FN())
        except Exception:  # noqa: BLE001
            return False
    return False


# ── the session clock ───────────────────────────────────────────────────────
def elapsed_fraction(now: datetime | None = None) -> float:
    """How much of THIS session has already gone. Before the open it is 0;
    after the bell, 1.

    The bell comes from the calendar, not from a constant. On a half day the
    session is 3.5 hours, so 12:30 is 86% gone, not 46% — and since this
    trade is priced almost entirely on how much of the day is left, a 4:00
    assumption on a 1:00 day would tell Jerry there is three times more risk
    ahead than there really is, and hide the best sales of the year."""
    n = now or _now()
    close = _cal.close_time(n.date())
    o = n.replace(hour=SESSION_OPEN.hour, minute=SESSION_OPEN.minute, second=0, microsecond=0)
    c = n.replace(hour=close.hour, minute=close.minute, second=0, microsecond=0)
    if n <= o:
        return 0.0
    if n >= c:
        return 1.0
    return (n - o).total_seconds() / (c - o).total_seconds()


def _long_date(d) -> str:
    """Month Day, Year — never the ISO form on screen."""
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def _chain_expiries(chain) -> list:
    """Which expiry dates a chain payload actually carries.

    Two shapes reach here: the Schwab normalizer fills `expirations` AND
    `chains`, while a fixture or another provider may fill only `chains`.
    Reading both means an empty answer always means the payload really is
    empty — never that it arrived in the other shape."""
    if not isinstance(chain, dict):
        return []
    return list(chain.get("expirations") or (chain.get("chains") or {}).keys())


def _why_nothing(cands: list, refused: list, window_words: str) -> str:
    """The headline when the board is empty, and it must name the RIGHT
    reason.

    It used to say "no same-day call on them clears the floors" whatever had
    happened — including when the real answer was "these stocks have no option
    expiring today" (the calendar, and the common case on any day but Friday)
    or "the data never arrived" (a fault). Those three deserve three
    sentences. A board that reports a broken feed in the same words as a quiet
    Tuesday teaches its reader to ignore it."""
    if not cands:
        return ("Nothing has run far enough today to be worth selling into. Most "
                "sessions are like this; a board that always has something on it "
                "is not measuring anything.")
    gates = [r.get("gate") for r in (refused or [])]
    n_data = sum(1 for g in gates if g == "data")
    n_expiry = sum(1 for g in gates if g == "expiry")
    n = len(cands)
    if n_data:
        # Loudest, because it is the only one that means something is wrong.
        return (f"{n_data} of {n} names could not be checked at all — the data for "
                "them did not arrive. That is a fault rather than a quiet market, "
                "and the reason for each one is listed below.")
    if n_expiry and n_expiry == len(gates):
        return (f"All {n} names that ran have no options expiring {window_words}. "
                "Most stocks list options only on Fridays, so on any other day "
                "there is nothing to sell — that is the calendar, not the scanner.")
    if n_expiry:
        return (f"{n_expiry} of {n} names have no options expiring {window_words}; "
                "on the rest, no call cleared the floors. Each reason is listed "
                "below.")
    return ("Names have run, and options on them do expire " + window_words
            + ", but no call cleared the floors — see what was refused and why.")


def _expiry_window_words(cfg: dict | None = None) -> str:
    """The window the scanner asks its provider for, spelled out."""
    cfg = cfg or config()
    try:
        dte = int((cfg.get("select") or {}).get("max_dte") or 0)
    except (TypeError, ValueError):
        dte = 0
    d0 = _now().date()
    return (f"on {_long_date(d0)}" if dte <= 0
            else f"between {_long_date(d0)} and {_long_date(d0 + timedelta(days=dte))}")


def _calendar_note() -> dict:
    """What today is, in the calendar's terms, for the card to show."""
    d = _now().date()
    return {
        "date": _long_date(d),
        "is_session": _cal.is_session(d),
        "early_close": _cal.is_early_close(d),
        "closes_at": "1:00 PM Eastern" if _cal.is_early_close(d) else "4:00 PM Eastern",
        "note": _cal.describe(d),
        "next_session": _long_date(_cal.next_session(d)),
    }


def _closed_reason() -> str:
    """Why the board is empty when the market is shut — by name, so a
    holiday never looks like a broken scanner.

    "Shut" has three shapes on the clock and they are not the same news. At
    7:26 AM on a trading day this used to say "the market is closed FOR THE
    DAY" while the app bar two inches above it said "Pre-market" — the app
    contradicting itself, and the half that was wrong was this one. Before
    the bell the day has not happened yet; after it, it has. A reader who is
    told the day is over at breakfast learns to stop reading the sentence."""
    n = _now()
    d = n.date()
    if not _cal.is_session(d):
        return (f"{_cal.describe(d)} This board only means anything while a move "
                f"is live. Next session is {_long_date(_cal.next_session(d))}.")
    o = n.replace(hour=SESSION_OPEN.hour, minute=SESSION_OPEN.minute,
                  second=0, microsecond=0)
    if n < o:
        return ("Pre-market — the session has not opened yet. This board reads "
                "moves that have already happened today, so it fills in after "
                f"{o.strftime('%-I:%M')} AM Eastern.")
    return ("The market is closed for the day — this board only means anything "
            "while a move is live.")


def market_phase(now: datetime | None = None) -> str:
    """Which of the four the clock is in: holiday, pre, open, post. One
    answer, so the app bar and every board that mentions the session agree."""
    n = now or _now()
    d = n.date()
    if not _cal.is_session(d):
        return "holiday"
    o = n.replace(hour=SESSION_OPEN.hour, minute=SESSION_OPEN.minute,
                  second=0, microsecond=0)
    close = _cal.close_time(d)
    c = n.replace(hour=close.hour, minute=close.minute, second=0, microsecond=0)
    return "pre" if n < o else ("open" if n < c else "post")


# ── per-symbol caches ───────────────────────────────────────────────────────
def _bars_with_reason(sym: str) -> tuple[list | None, str | None]:
    """The bars, and — when there are none — WHY there are none.

    Three different facts used to arrive as the same bare None: no price
    history wired up at all, a provider that raised, and a provider that
    answered with nothing. Only the last is ordinary, and a reader who is told
    "no bars" cannot tell which one happened."""
    if not _BARS_FN:
        return None, "price history is not wired up on this deployment"
    try:
        bars = _BARS_FN(sym)
    except Exception as exc:  # noqa: BLE001
        return None, f"price history could not be read: {exc}"
    if not bars:
        return None, "no price history for this name yet"
    return bars, None


def _bars(sym: str) -> list | None:
    return _bars_with_reason(sym)[0]


SIGMA_TTL_DAYS = 4               # a 20-day sigma barely moves in a day
COLD_FETCHES_PER_PASS = 40       # how many new names may cost bars in one pass


def _sigma_path() -> Path | None:
    return None if _DATA_DIR is None else _DATA_DIR / "spike" / "sigmas.json"


def _load_sigmas() -> None:
    """Warm the volatility cache from disk. Without this every restart pays
    for a full sweep of the watchlist again."""
    p = _sigma_path()
    if p is None or not p.exists() or _SIGMAS:
        return
    try:
        for sym, v in (json.loads(p.read_text()) or {}).items():
            _SIGMAS[sym] = (v["day"], float(v["sigma"]))
    except Exception:  # noqa: BLE001
        pass


def _save_sigmas() -> None:
    p = _sigma_path()
    if p is None:
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({k: {"day": d, "sigma": s}
                                   for k, (d, s) in _SIGMAS.items()},
                                  separators=(",", ":")))
        tmp.replace(p)
    except Exception:  # noqa: BLE001
        pass


def _cached_sigma(sym: str) -> float | None:
    """The stock's daily sigma if it is already known and still fresh —
    never a fetch. Volatility moves slowly, so a value from a few days ago
    is a fine answer and a free one."""
    hit = _SIGMAS.get(sym)
    if not hit:
        return None
    try:
        age = (_now().date() - date.fromisoformat(hit[0])).days
    except (TypeError, ValueError):
        return None
    return hit[1] if 0 <= age <= SIGMA_TTL_DAYS else None


def _sigma_for(sym: str, bars: list) -> float | None:
    today = _now().date().isoformat()
    cached = _cached_sigma(sym)
    if cached is not None:
        return cached
    s = sev.daily_sigma(bars)
    if s:
        _SIGMAS[sym] = (today, s)
    return s


# ── stage 1: which names have actually run, in their own terms ──────────────
def live_quotes(symbols: list) -> dict:
    """Where every name is RIGHT NOW. The watchlist board is rebuilt twice a
    day (9 AM and 6 PM), so its `last` and `change` are hours old by
    mid-morning and a run that started after the rebuild was invisible to
    this board. One quote call per hundred names, every pass; a name a call
    cannot answer falls back to the board."""
    out: dict = {}
    if not _QUOTES_FN:
        return out
    for i in range(0, len(symbols), QUOTE_BATCH):
        try:
            got = _QUOTES_FN(symbols[i:i + QUOTE_BATCH]) or {}
        except Exception:  # noqa: BLE001
            continue
        for sym, q in got.items():
            last, chg = _num((q or {}).get("last")), _num((q or {}).get("change_pct"))
            if last and last > 0 and chg is not None:
                out[str(sym).upper()] = (last, chg)
    return out


def stage1(cfg: dict | None = None) -> tuple[list, int]:
    """Rank the board by the size of today's move IN SIGMA. Cheap: the board
    the app already keeps gives the universe, one live-quote call per
    hundred names gives the move, and the bars are already cached."""
    cfg = cfg or config()
    st = cfg["select"]
    _load_sigmas()
    board = {}
    try:
        board = (_BOARD_FN() if _BOARD_FN else {}) or {}
    except Exception:  # noqa: BLE001
        board = {}
    rows = board.get("rows") or []
    quotes = live_quotes([r.get("symbol") for r in rows if r.get("symbol")])
    with _LOCK:
        _STATE["quotes_live"] = len(quotes)
    # Pass one: everything that can be judged for free. A watchlist this size
    # would otherwise cost a daily-bar fetch for every green name before we
    # knew whether any of them was a candidate — hundreds of broker calls on
    # a shared budget, every morning.
    ready, cold = [], []
    for r in rows:
        sym = r.get("symbol")
        q = quotes.get(str(sym).upper()) if sym else None
        last = q[0] if q else _num(r.get("last"))
        chg = q[1] if q else _num(r.get("change"))
        if not sym or not last or chg is None or last < float(st["min_price"]):
            continue
        if chg <= 0:
            continue                       # this is a call-selling board
        prev_close = last / (1.0 + chg / 100.0)
        if prev_close <= 0:
            continue
        rec = {"symbol": sym, "last": last, "change_pct": chg, "prev_close": prev_close,
               "dollar_volume": (_num(r.get("avg_volume")) or 0) * last,
               "sector": r.get("sector")}
        sig = _cached_sigma(sym)
        if sig is None:
            cold.append(rec)
        else:
            rec["sigma"] = sig
            ready.append(rec)
    # Pass two: spend bars on the names we cannot yet judge, biggest movers
    # first and only a bounded number per pass, so the cache warms over a few
    # cycles instead of blocking the first scan of the day.
    cold.sort(key=lambda c: -c["change_pct"])
    budget = int((cfg.get("scan") or {}).get("cold_fetches_per_pass", COLD_FETCHES_PER_PASS))
    warmed = 0
    for rec in cold[:budget]:
        bars = _bars(rec["symbol"])
        if not bars or len(bars) < 60:
            continue
        sig = _sigma_for(rec["symbol"], bars)
        if not sig:
            continue
        rec["sigma"] = sig
        ready.append(rec)
        warmed += 1
    if warmed:
        _save_sigmas()
    with _LOCK:
        _STATE["warming"] = max(0, len(cold) - budget)
    out = []
    for rec in ready:
        move_s = sev.in_sigma(rec["last"], rec["prev_close"], rec["sigma"])
        if move_s is None or move_s < float(st["min_move_sigma"]):
            continue
        rec["move_sigma"] = move_s
        rec["sigma_annual"] = rec["sigma"] * math.sqrt(252)
        out.append(rec)
    out.sort(key=lambda c: -c["move_sigma"])
    return out[: int(st["max_candidates"])], len(rows)


# ── stage 2: one chain per candidate ────────────────────────────────────────
def _same_day_expiries(chain: dict, today: date, max_dte: int) -> list[str]:
    out = []
    for e in (chain.get("chains") or {}):
        try:
            d = date.fromisoformat(str(e)[:10])
        except (TypeError, ValueError):
            continue
        if 0 <= (d - today).days <= max_dte:
            out.append(e)
    return sorted(out)


def _liquidity(row: dict, cfg: dict) -> tuple[bool, list]:
    lq = cfg["liquidity"]
    bid, ask = _num(row.get("bid")) or 0.0, _num(row.get("ask")) or 0.0
    why = []
    if bid < float(lq["min_bid"]):
        why.append(f"no real bid ({bid:.2f})")
    mid = (bid + ask) / 2.0 if (bid > 0 and ask > 0) else 0.0
    spread_pct = ((ask - bid) / mid * 100.0) if mid > 0 else 999.0
    if spread_pct > float(lq["max_spread_pct"]):
        why.append(f"spread {spread_pct:.0f}% of mid")
    oi = _num(row.get("openInterest")) or 0
    if oi < float(lq["min_oi"]):
        why.append(f"open interest {oi:.0f}")
    return (not why), why


def _catalyst_refusal(sym: str, cfg: dict) -> str | None:
    """A takeover is the one spike that never comes back."""
    if not _CATALYST_FN:
        return None
    try:
        cat = _CATALYST_FN(sym) or {}
    except Exception:  # noqa: BLE001
        return None
    kind = str(cat.get("kind") or "").upper()
    if kind in {str(k).upper() for k in cfg["events"]["refuse_kinds"]}:
        return f"{kind.lower()} headline — the one move that does not come back"
    return None


def _reported(sym: str, today: date) -> bool | None:
    """Is the stock trading on its own report today? None when its report
    dates are not known, and then it is priced as if it were (v5.53)."""
    try:
        reports = _REPORTS_FN(sym) if _REPORTS_FN else None
    except Exception:  # noqa: BLE001
        reports = None
    return None if reports is None else today in reaction_days(reports)


def analyze(cand: dict, chain: dict, bars: list, cfg: dict | None = None,
            now: datetime | None = None) -> dict | None:
    """Every same-day call above the current price on one name, priced
    against the measured record."""
    cfg = cfg or config()
    st = cfg["select"]
    n = now or _now()
    today = n.date()
    exps = _same_day_expiries(chain, today, int(st["max_dte"]))
    if not exps:
        return None
    sym = cand["symbol"]
    elapsed = elapsed_fraction(n)
    reported = _reported(sym, today)
    spot = _num((chain.get("underlying") or {}).get("last")) or cand["last"]
    rows = []
    for exp in exps:
        calls = ((chain.get("chains") or {}).get(exp) or {}).get("calls") or []
        for r in calls:
            k = _num(r.get("strike"))
            bid = _num(r.get("bid"))
            if not k or k <= spot or bid is None:
                continue
            a = sev.assess(spot=spot, strike=k, prev_close=cand["prev_close"], bars=bars,
                           credit=bid, elapsed_frac=elapsed, report_day=reported is not False)
            if not a:
                continue
            if a["beyond_sigma"] < float(st["min_beyond_sigma"]):
                continue
            ok, why = _liquidity(r, cfg)
            ask = _num(r.get("ask")) or 0.0
            mid = (bid + ask) / 2.0 if (bid > 0 and ask > 0) else bid
            rows.append({
                "symbol": sym, "expiration": str(exp)[:10], "strike": k,
                "spot": spot, "prev_close": cand["prev_close"],
                "move_pct": a["move_pct"], "strike_pct": a["strike_pct"],
                "move_sigma": a["move_sigma"], "strike_sigma": a["strike_sigma"],
                "beyond_sigma": a["beyond_sigma"],
                "sigma_daily": a["sigma_daily"], "sigma_annual": a["sigma_annual"],
                "credit": bid, "ask": ask, "mid": mid,
                "spread_pct": (((ask - bid) / mid * 100.0) if mid > 0 else None),
                "oi": _num(r.get("openInterest")), "volume": _num(r.get("volume")),
                "iv": _num(r.get("iv")), "delta": _num(r.get("delta")),
                "p_close_above": a["p_close_above"], "p_touch": a["p_touch"],
                "left_pct": a["left_pct"], "reported": reported,
                "settles": a["settles"], "settles_average": a["settles_average"],
                "cushion": a["cushion"],
                "elapsed": elapsed,
                "edge_per_share": a["edge_per_share"],
                "edge_per_contract": a["edge_per_contract"],
                "liquidity_ok": ok, "liquidity_why": why,
                "sector": cand.get("sector"),
                "dollar_volume": cand.get("dollar_volume"),
            })
    if not rows:
        return None
    return {"symbol": sym, "spot": spot, "move_sigma": cand["move_sigma"],
            "change_pct": cand["change_pct"], "sigma_annual": cand["sigma_annual"],
            "n_strikes": len(rows), "rows": rows}


def qualify(rows: list, cfg: dict | None = None) -> tuple[list, list]:
    """Split the priced strikes into the ones worth listing and the ones
    refused, each with the reason."""
    cfg = cfg or config()
    ed, lq = cfg["edge"], cfg["liquidity"]
    keep, refused = [], []
    for r in rows:
        why = []
        if not r["liquidity_ok"]:
            why += r["liquidity_why"]
        if (r["credit"] or 0) < float(ed["min_credit"]):
            why.append(f"credit {r['credit']:.2f} below the floor")
        if (r["dollar_volume"] or 0) < float(lq["min_underlying_dollar_volume"]):
            why.append("the underlying is too thin to manage")
        if r["edge_per_contract"] is None or r["edge_per_contract"] < float(ed["min_edge_per_contract"]):
            why.append(f"the measured settlement leaves only "
                       f"${(r['edge_per_contract'] or 0):.0f} a contract")
        if why:
            refused.append({**r, "why": why})
        else:
            keep.append(r)
    return keep, refused


# ── the scan ────────────────────────────────────────────────────────────────
def _scan(sc) -> None:
    cfg = config()
    st = cfg["select"]
    n = _now()
    cands, universe = stage1(cfg)
    today = n.date().isoformat()
    to_date = (n.date() + timedelta(days=int(st["max_dte"]))).isoformat()
    # Spelled out, because "2026-09-08" is a record key and not a date a
    # reader should ever be shown. The headline uses the same phrase.
    window_words = _expiry_window_words(cfg)
    per_symbol, all_rows, refused_all = {}, [], []

    def one(c):
        sym = c["symbol"]
        stop = _catalyst_refusal(sym, cfg)
        if stop:
            return sym, None, [{"symbol": sym, "why": [stop], "gate": "event"}]
        # Four different things used to arrive as one message, "no chain or
        # no bars", and a reader could not tell them apart. Two of them are
        # ORDINARY — most stocks have no option expiring today, and it is not
        # this board's job to imply otherwise — and two are FAULTS. A board
        # that reports a broken feed in the same words as a Tuesday is the
        # silent degradation this app refuses everywhere else.
        try:
            chain = sc.get_option_chain(sym, expiration=today, to_date=to_date,
                                        strike_count=int(st["strike_count"]))
        except Exception as exc:  # noqa: BLE001
            return sym, None, [{"symbol": sym,
                                "why": [f"the options feed could not be read: {exc}"],
                                "gate": "data"}]
        if chain is None:
            # A FAULT. The provider answers a stock that simply has no option
            # expiring in the window with a chain that has no expirations in
            # it — handled next — so None means it did not answer at all.
            return sym, None, [{"symbol": sym,
                                "why": ["the options feed did not answer for this name"],
                                "gate": "data"}]
        if not _chain_expiries(chain):
            # ORDINARY, and the common case. Most stocks list options only on
            # Fridays, so on any other day there is nothing to sell — which is
            # the calendar, not a problem with the scanner.
            return sym, None, [{"symbol": sym,
                                "why": [f"no options on this name expire {window_words}"],
                                "gate": "expiry"}]
        bars, bars_why = _bars_with_reason(sym)
        if bars is None:
            return sym, None, [{"symbol": sym, "why": [bars_why], "gate": "data"}]
        res = analyze(c, chain, bars, cfg, n)
        if not res:
            return sym, None, [{"symbol": sym,
                                "why": [f"options expire {window_words}, but no call "
                                        "sits above the price"],
                                "gate": "select"}]
        keep, ref = qualify(res["rows"], cfg)
        res["rows"] = keep
        return sym, res, ref

    with ThreadPoolExecutor(max_workers=4) as ex:
        for sym, res, ref in ex.map(one, cands):
            refused_all.extend(ref or [])
            if not res:
                continue
            res["rows"].sort(key=lambda r: -(r["edge_per_contract"] or -1e9))
            cap = int(st["max_rows_per_symbol"])
            res["rows"] = res["rows"][:cap] if cap > 0 else res["rows"]
            per_symbol[sym] = res
            all_rows.extend(res["rows"])

    all_rows.sort(key=lambda r: -(r["edge_per_contract"] or -1e9))
    for i, r in enumerate(all_rows, 1):
        r["rank"] = i
    with _LOCK:
        _STATE["rows"] = all_rows
        _STATE["by_symbol"] = per_symbol
        _STATE["candidates"] = cands
        _STATE["refused"] = refused_all
        _STATE["universe"] = universe
        _STATE["scanned"] = len(cands)
        _STATE["as_of"] = n.replace(microsecond=0).isoformat()
        _STATE["error"] = None


def _loop() -> None:
    cfg = config()
    cycle = float((cfg["scan"] or {}).get("cycle_seconds") or CYCLE_SECS)
    try:
        while True:
            with _LOCK:
                idle = time.time() - _STATE["last_req"] > WORKER_IDLE_SECS
            if idle or not _market_open():
                break
            sc = _SCHWAB() if _SCHWAB else None
            if sc is None:
                with _LOCK:
                    _STATE["error"] = "the broker connection is not available"
                break
            t0 = time.time()
            try:
                _scan(sc)
            except Exception as exc:  # noqa: BLE001
                with _LOCK:
                    _STATE["error"] = str(exc)
            time.sleep(max(15.0, cycle - (time.time() - t0)))
    finally:
        with _LOCK:
            _STATE["scanning"] = False
            _STATE["thread"] = None


def snapshot(top_n: int | None = None) -> dict:
    """The board. Starts the worker on first read and lets it die when the
    tab is closed, so a scanner this eager costs nothing when nobody is
    looking at it."""
    cfg = config()
    top = int(top_n or cfg["select"]["top_n"])
    with _LOCK:
        _STATE["last_req"] = time.time()
        open_now = _market_open()
        if open_now and not _STATE["scanning"]:
            _STATE["scanning"] = True
            t = threading.Thread(target=_loop, name="spike-scan", daemon=True)
            _STATE["thread"] = t
            t.start()
        rows = list(_STATE["rows"])[:top]
        refused = list(_STATE["refused"])
        cands = list(_STATE["candidates"])
        out = {
            "ok": True, "version": SPIKE_SCAN_VERSION,
            "evidence_version": sev.SPIKE_EVIDENCE_VERSION,
            "as_of": _STATE["as_of"], "scanning": _STATE["scanning"],
            "market_open": open_now, "error": _STATE["error"],
            "universe": _STATE["universe"], "scanned": _STATE["scanned"],
            "warming": _STATE.get("warming", 0),
            "quotes_live": _STATE.get("quotes_live", 0),
            "quotes": ("live" if _QUOTES_FN else "board only — rebuilt twice a day, so a run "
                       "that started after the rebuild cannot be seen"),
            "rows": rows, "n_rows": len(_STATE["rows"]),
            "candidates": [{k: c[k] for k in ("symbol", "move_sigma", "change_pct",
                                              "sigma_annual", "last")} for c in cands],
            "refused": refused[:40],
            "elapsed": elapsed_fraction(),
            "measured": {k: sev.left_model().get(k) for k in ("n", "stocks", "from", "to")},
            "calendar": _calendar_note(),
            # One word for which part of the clock we are in, so the card can
            # be brief without re-deriving it from the prose. See market_phase.
            "phase": market_phase(),
        }
    if not out["rows"]:
        out["no_trade"] = True
        out["no_trade_reason"] = (
            _closed_reason() if not open_now
            else _why_nothing(cands, refused, _expiry_window_words()))
    else:
        out["no_trade"] = False
    return out


def detail(symbol: str) -> dict:
    sym = (symbol or "").upper()
    with _LOCK:
        _STATE["last_req"] = time.time()
        res = (_STATE["by_symbol"] or {}).get(sym)
        refused = [r for r in (_STATE["refused"] or []) if r.get("symbol") == sym]
    if not res:
        return {"ok": False, "symbol": sym,
                "error": "not on today's board — it has not run far enough, or the "
                         "scan has not reached it"}
    return {"ok": True, **res, "refused": refused}


def status() -> dict:
    with _LOCK:
        return {"version": SPIKE_SCAN_VERSION, "as_of": _STATE["as_of"],
                "scanning": _STATE["scanning"], "error": _STATE["error"],
                "universe": _STATE["universe"], "scanned": _STATE["scanned"],
                "rows": len(_STATE["rows"]), "warming": _STATE.get("warming", 0),
                "sigmas_cached": len(_SIGMAS),
                "profile_days": _STATE.get("profile_days_used", 0)}
