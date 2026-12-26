"""
money_map.py — the Big Money Map (v5.33).

Jerry upgraded Unusual Whales to API Basic: "figure out how to use my App
for these features I may not have coded". The app already read flow,
tide, net premium, sector flow and 13Fs. What it never read was where
the big players are *positioned*:

  - the gamma levels dealers hedge around (call wall, put wall, flip,
    magnet), and max pain for the nearest expiry;
  - the prices where dark pools traded the most shares;
  - which contracts gained the most open interest overnight, and whether
    the prior session's volume printed at the ask or the bid;
  - whether options are priced above or below what the stock really
    moves (implied vs realized volatility, the seller's edge);
  - insider buys and sells, and congressional trades.

This module turns those answers into one dict of plain sentences, one
per section, for a premium seller reading at a glance. It is pure: the
UW client is passed in, every call is guarded, and a section that cannot
be answered is listed in `missing` instead of raising. Nothing here
decides a trade; it says where the levels are and what they usually mean.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta
from typing import Any, Callable, Optional

from smart_buyers import without_corrected

INSIDER_DAYS = 90
CONGRESS_DAYS = 180
DARK_LEVELS = 3
OPENED_N = 4
# Implied minus realized, in volatility points, that counts as rich/thin.
RICH_PTS = 3.0
THIN_PTS = -2.0

LEVEL_TEXT = {
    "call_wall": ("Call wall", "Resistance: dealers sell into rallies here."),
    "put_wall": ("Put wall", "Support: dealers buy dips here."),
    "gamma_magnet": ("Magnet", "Price tends to get pulled to this strike and pinned."),
    "gamma_flip": ("Gamma flip", "Above it moves get calmer; below it they get bigger."),
    "max_pain": ("Max pain", "Where the most options expire worthless; price often drifts here into expiry."),
    "dark_pool": ("Dark pool", "Big buyers and sellers traded the most shares here, off the exchange."),
    # Across every expiry added together: a level the market is built
    # around, not a Friday pin (the Friday walls read one expiry).
    "oi_call": ("Big call OI", "Across every expiry, the most open calls above the price: often a ceiling."),
    "oi_put": ("Big put OI", "Across every expiry, the most open puts below the price: often a floor."),
    "fri_call": ("Friday call OI", "The most calls expiring this Friday above the price: a ceiling into expiry."),
    "fri_put": ("Friday put OI", "The most puts expiring this Friday below the price: a floor into expiry."),
}

# ── v5.36 thresholds ──
FDA_DAYS = 180
# FINRA short interest as a share of the float, and days to cover. Above
# the first pair a squeeze is a real risk to a short call; above the
# second it is worth knowing.
SQUEEZE_HIGH = (0.20, 7.0)
SQUEEZE_ELEVATED = (0.10, 4.0)
EARNINGS_N = 8
OI_LEVELS = 2
MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]

_OCC = re.compile(r"^([A-Z][A-Z0-9.]*?)(\d{6})([CP])(\d{8})$")


def _num(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _pct(level: Optional[float], spot: Optional[float]) -> Optional[float]:
    if level is None or not spot:
        return None
    return round((level / spot - 1.0) * 100.0, 2)


def _date(v) -> Optional[date]:
    if not v:
        return None
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _money(v: Optional[float]) -> str:
    if v is None:
        return "—"
    a = abs(v)
    if a >= 1e9:
        return f"${a / 1e9:.1f}B"
    if a >= 1e6:
        return f"${a / 1e6:.1f}M"
    if a >= 1e3:
        return f"${a / 1e3:.0f}K"
    return f"${a:.0f}"


def _px(v: Optional[float]) -> str:
    if v is None:
        return "—"
    return f"${v:,.2f}".replace(".00", "")


def _short_day(d: Optional[date]) -> str:
    return f"{d.strftime('%b')} {d.day}" if d else ""


def _rows(v) -> list:
    """UW peels `data`; some answers are a list, some a dict holding one."""
    if isinstance(v, list):
        return [r for r in v if isinstance(r, dict)]
    if isinstance(v, dict):
        inner = v.get("data")
        if isinstance(inner, list):
            return [r for r in inner if isinstance(r, dict)]
        return [v]
    return []


def parse_occ(sym) -> Optional[dict]:
    """MSFT240315C00350000 -> {root, expiry, right, strike}."""
    m = _OCC.match(str(sym or "").strip().upper())
    if not m:
        return None
    root, ymd, cp, strike = m.groups()
    try:
        exp = datetime.strptime(ymd, "%y%m%d").date()
    except ValueError:
        return None
    return {"root": root, "expiry": exp.isoformat(),
            "right": "call" if cp == "C" else "put", "strike": int(strike) / 1000.0}


def _call(fn: Callable, *a, **k):
    try:
        return fn(*a, **k), None
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)[:120]


# ── sections ───────────────────────────────────────────────────────────────

def levels_section(gex, max_pain, dark, spot: Optional[float], today: date,
                   extra: Optional[list] = None) -> dict:
    levels: list[dict] = list(extra or [])
    g = gex if isinstance(gex, dict) else (_rows(gex)[0] if _rows(gex) else {})
    for key in ("call_wall", "gamma_magnet", "gamma_flip", "put_wall"):
        v = _num(g.get(key))
        if v is not None:
            levels.append({"kind": key, "price": v})
    # Max pain for the nearest expiry that has not passed.
    mp_rows = sorted(((d, _num(r.get("max_pain"))) for r in _rows(max_pain)
                      for d in [_date(r.get("expiry"))] if d and d >= today),
                     key=lambda t: t[0])
    mp = next(((d, v) for d, v in mp_rows if v is not None), None)
    if mp:
        levels.append({"kind": "max_pain", "price": mp[1], "expiry": mp[0].isoformat()})
    # The price buckets with the most dark pool shares.
    dp = [(p, int(_num(r.get("dark_pool_volume")) or 0))
          for r in _rows(dark) for p in [_num(r.get("price"))] if p is not None]
    dp = [t for t in dp if t[1] > 0]
    dp.sort(key=lambda t: t[1], reverse=True)
    for p, vol in dp[:DARK_LEVELS]:
        levels.append({"kind": "dark_pool", "price": p, "shares": vol})
    for lv in levels:
        name, meaning = LEVEL_TEXT[lv["kind"]]
        if lv["kind"] == "max_pain":
            name = f"Max pain ({_short_day(_date(lv['expiry']))})"
        if lv["kind"] == "dark_pool":
            meaning = f"{lv['shares']:,} shares traded off the exchange here: a price big money cared about."
        if lv["kind"] in ("oi_call", "oi_put", "fri_call", "fri_put"):
            meaning = f"{lv['contracts']:,} open {'call' if lv['kind'] in ('oi_call', 'fri_call') else 'put'} contracts. " + meaning
        lv["label"] = name
        lv["meaning"] = meaning
        lv["pct"] = _pct(lv["price"], spot)
        lv["side"] = None if spot is None else ("above" if lv["price"] > spot else "below" if lv["price"] < spot else "at")
    levels.sort(key=lambda lv: lv["price"], reverse=True)

    flip = _num(g.get("gamma_flip"))
    regime = None
    if spot is not None and flip is not None:
        if spot >= flip:
            regime = {"state": "calm", "flip": flip,
                      "text": f"Above the gamma flip ({_px(flip)}): dealers sell rallies and buy dips, "
                              "so moves get damped. A calmer tape suits selling premium."}
        else:
            regime = {"state": "wild", "flip": flip,
                      "text": f"Below the gamma flip ({_px(flip)}): dealers chase the move, "
                              "so swings get bigger. Give short strikes extra room."}

    seller = []
    pw, cw = _num(g.get("put_wall")), _num(g.get("call_wall"))
    if spot is not None and pw is not None and pw < spot:
        seller.append({"side": "put", "level": pw, "pct": _pct(pw, spot),
                       "text": f"Selling puts: the put wall at {_px(pw)} is {abs(_pct(pw, spot)):.1f}% below. "
                               f"A short put at or under {_px(pw)} has dealer support in front of it."})
    if spot is not None and cw is not None and cw > spot:
        seller.append({"side": "call", "level": cw, "pct": _pct(cw, spot),
                       "text": f"Selling calls: the call wall at {_px(cw)} is {_pct(cw, spot):.1f}% above. "
                               f"A short call at or over {_px(cw)} has dealer selling in front of it."})
    return {"levels": levels, "regime": regime, "seller": seller,
            "as_of": g.get("time") or g.get("date")}


def premium_section(vrp) -> Optional[dict]:
    rows = [r for r in _rows(vrp) if _num(r.get("implied_volatility")) is not None
            and _num(r.get("realized_volatility")) is not None]
    if not rows:
        return None
    r = max(rows, key=lambda x: str(x.get("date") or ""))
    iv, rv = _num(r["implied_volatility"]), _num(r["realized_volatility"])
    # UW quotes both as fractions (0.26); a percent would already be > 3.
    scale = 100.0 if max(iv, rv) <= 3 else 1.0
    iv_p, rv_p = iv * scale, rv * scale
    gap = round(iv_p - rv_p, 1)
    ivd = r.get("implied_volatility_days") or 30
    rvd = r.get("realized_volatility_days") or 21
    if gap >= RICH_PTS:
        state, text = "rich", (f"Options price a {iv_p:.0f}% yearly move; the stock has actually moved "
                               f"{rv_p:.0f}% (last {rvd} trading days). Premium is RICH: sellers are being overpaid "
                               f"by {gap:.1f} points.")
    elif gap <= THIN_PTS:
        state, text = "thin", (f"Options price a {iv_p:.0f}% move but the stock has really moved {rv_p:.0f}%. "
                               f"Premium is THIN: selling here pays less than the risk.")
    else:
        state, text = "fair", (f"Options price a {iv_p:.0f}% move; the stock has moved {rv_p:.0f}%. "
                               "Premium is FAIR: no extra edge for sellers.")
    rank = _num(r.get("rank"))
    return {"state": state, "text": text, "iv": round(iv_p, 1), "rv": round(rv_p, 1), "gap": gap,
            "iv_days": ivd, "rv_days": rvd, "rank": rank, "date": r.get("date")}


def opened_section(oi_rows, symbol: str) -> list:
    out = []
    for r in _rows(oi_rows):
        diff = _num(r.get("oi_diff_plain"))
        occ = parse_occ(r.get("option_symbol"))
        if not diff or diff <= 0 or not occ:
            continue
        ask, bid = _num(r.get("prev_ask_volume")) or 0, _num(r.get("prev_bid_volume")) or 0
        vol = _num(r.get("volume")) or (ask + bid) or 0
        multi = _num(r.get("prev_multi_leg_volume")) or 0
        if ask > 1.5 * bid and ask > 0:
            how, lean = "bought", ("bullish" if occ["right"] == "call" else "bearish")
        elif bid > 1.5 * ask and bid > 0:
            how, lean = "sold", ("bearish" if occ["right"] == "call" else "bullish")
        else:
            how, lean = "mixed", None
        exp = _date(occ["expiry"])
        prem = _num(r.get("prev_total_premium"))
        spreads = vol > 0 and multi / vol >= 0.5
        what = {"bought": "mostly bought at the ask", "sold": "mostly sold at the bid",
                "mixed": "bought and sold about evenly"}[how]
        text = (f"+{int(diff):,} contracts of the {_short_day(exp)} {_px(occ['strike'])} {occ['right']} opened, "
                f"{what}" + (f" ({_money(prem)})" if prem else "") +
                (". Mostly part of spreads." if spreads else "."))
        out.append({"symbol": r.get("option_symbol"), "right": occ["right"], "strike": occ["strike"],
                    "expiry": occ["expiry"], "opened": int(diff), "how": how, "lean": lean,
                    "premium": prem, "spreads": spreads, "text": text})
    out.sort(key=lambda x: x["opened"], reverse=True)
    return out[:OPENED_N]


def insiders_section(rows, today: date) -> Optional[dict]:
    if rows is None:
        return None
    since = today - timedelta(days=INSIDER_DAYS)
    buys, sells = [], []
    for r in without_corrected(rows):
        code = str(r.get("transaction_code") or "").upper()
        if str(r.get("formtype") or "").startswith("144"):
            continue                           # a notice of intent, not a trade
        d = _date(r.get("transaction_date") or r.get("filing_date"))
        if d is None or d < since:
            continue
        shares = _num(r.get("amount")) or 0
        price = _num(r.get("price")) or _num(r.get("stock_price")) or 0
        value = abs(shares) * price
        row = {"name": str(r.get("owner_name") or "").title(),
               "title": r.get("officer_title") or ("Director" if r.get("is_director") else ""),
               "date": d.isoformat(), "value": round(value, 2),
               "planned": bool(r.get("is_10b5_1"))}
        if code == "P":
            buys.append(row)
        elif code == "S":
            sells.append(row)
    bv, sv = sum(b["value"] for b in buys), sum(s["value"] for s in sells)
    nb = len({b["name"] for b in buys})
    ns = len({s["name"] for s in sells})
    planned = sum(1 for s in sells if s["planned"])
    top = max(buys, key=lambda b: b["value"]) if buys else None
    if buys:
        who = f"{top['title'] + ' ' if top['title'] else ''}{top['name']}".strip()
        state = "buying"
        text = (f"Insiders are BUYING: {nb} bought {_money(bv)} in {INSIDER_DAYS} days "
                f"(biggest: {who}, {_money(top['value'])} on {_short_day(_date(top['date']))}).")
        if sells:
            text += f" {ns} sold {_money(sv)}."
    elif sells:
        state = "selling"
        text = f"Only selling: {ns} insider{'s' if ns != 1 else ''} sold {_money(sv)} in {INSIDER_DAYS} days"
        text += (f", {planned} of {len(sells)} pre-planned (10b5-1), which is usually routine." if planned
                 else ", none of it pre-planned.")
    else:
        state, text = "quiet", f"No insider buys or sells in the last {INSIDER_DAYS} days."
    recent = sorted(buys + [dict(s, sell=True) for s in sells], key=lambda x: x["date"], reverse=True)[:4]
    for x in recent:
        x.setdefault("sell", False)
    return {"state": state, "text": text, "buy_value": round(bv, 2), "sell_value": round(sv, 2),
            "buyers": nb, "sellers": ns, "planned_sells": planned, "recent": recent}


def congress_section(rows, today: date) -> Optional[dict]:
    if rows is None:
        return None
    since = today - timedelta(days=CONGRESS_DAYS)
    trades = []
    for r in _rows(rows):
        d = _date(r.get("transaction_date"))
        if d is None or d < since:
            continue
        kind = str(r.get("txn_type") or "").lower()
        side = "buy" if "buy" in kind or "purchase" in kind else "sell" if "sell" in kind or "sale" in kind else kind
        trades.append({"name": r.get("name") or r.get("reporter") or "", "side": side,
                       "amount": r.get("amounts") or "", "date": d.isoformat(),
                       "filed": r.get("filed_at_date"), "chamber": r.get("member_type")})
    trades.sort(key=lambda t: t["date"], reverse=True)
    nb = sum(1 for t in trades if t["side"] == "buy")
    ns = sum(1 for t in trades if t["side"] == "sell")
    if not trades:
        text = "No congressional trades in the last 6 months."
    else:
        t = trades[0]
        text = (f"{nb} buy{'s' if nb != 1 else ''} and {ns} sale{'s' if ns != 1 else ''} by members of "
                f"Congress in 6 months. Latest: {t['name']} {'bought' if t['side'] == 'buy' else 'sold'} "
                f"{t['amount']} on {_short_day(_date(t['date']))}.")
    return {"text": text, "buys": nb, "sells": ns, "recent": trades[:4]}


def live_levels(uw, symbol: str) -> Optional[dict]:
    """The two levels the Live Scanner alerts on (v5.34): the gamma flip,
    and the three prices with the most dark pool shares today, as
    [[price, shares], ...]. None when UW answered neither."""
    sym = str(symbol or "").upper().strip()
    gex, _e1 = _call(getattr(uw, "gex_levels", lambda s: None), sym)
    dark, _e2 = _call(getattr(uw, "darkpool_levels", lambda s: None), sym)
    if gex is None and dark is None:
        return None
    g = gex if isinstance(gex, dict) else (_rows(gex)[0] if _rows(gex) else {})
    dp = [(p, int(_num(r.get("dark_pool_volume")) or 0))
          for r in _rows(dark) for p in [_num(r.get("price"))] if p is not None]
    dp = sorted((t for t in dp if t[1] > 0), key=lambda t: t[1], reverse=True)[:DARK_LEVELS]
    return {"gamma_flip": _num(g.get("gamma_flip")), "dark": [[p, v] for p, v in dp]}


def premium_checks(uw, symbols, workers: int = 6, budget_s: float = 12.0) -> dict:
    """{symbol: premium_section} for several symbols at once, in parallel
    and inside a time budget: a board must not wait on the slowest call.
    A symbol with no answer maps to None. Never raises."""
    from concurrent.futures import ThreadPoolExecutor, wait
    syms = [str(s).upper() for s in dict.fromkeys(symbols or []) if s]
    out: dict = {s: None for s in syms}
    fn = getattr(uw, "variance_risk_premium", None)
    if fn is None or not syms:
        return out
    pool = ThreadPoolExecutor(max_workers=max(1, min(workers, len(syms))))
    try:
        futs = {pool.submit(_call, fn, s): s for s in syms}
        done, _ = wait(futs, timeout=budget_s)
        for f in done:
            v, _err = f.result()
            out[futs[f]] = premium_section(v) if v is not None else None
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return out


# ── v5.36: warnings before selling, and better strikes ─────────────────────

def fda_events(rows, today: date, until: Optional[date] = None, ticker: Optional[str] = None) -> list:
    """Upcoming FDA catalysts, soonest first. An event's window is
    start_date..end_date (UW widens vague targets like "2026-Q4" into a
    range); it counts while any of that window is still ahead, and when
    `until` is given, only if it starts on or before then."""
    out = []
    for r in _rows(rows):
        if ticker and str(r.get("ticker") or "").upper() != ticker:
            continue
        s, e = _date(r.get("start_date")), _date(r.get("end_date"))
        s = s or e
        e = e or s
        if s is None or e < today or (until is not None and s > until):
            continue
        if r.get("outcome"):
            continue                     # already decided
        exact = s == e
        when = _short_day(s) if exact else f"{_short_day(s)} to {_short_day(e)}"
        cat = r.get("catalyst") or "FDA event"
        drug = r.get("drug") or ""
        out.append({"ticker": str(r.get("ticker") or "").upper(), "start": s.isoformat(), "end": e.isoformat(),
                    "exact": exact, "catalyst": cat, "drug": drug, "indication": r.get("indication") or "",
                    "status": r.get("status") or "",
                    "text": f"{cat}{' for ' + drug if drug else ''}: {when}" +
                            (f" ({r.get('indication')})" if r.get("indication") else "") + "."})
    out.sort(key=lambda x: x["start"])
    return out


def squeeze_section(si) -> Optional[dict]:
    rows = _rows(si)
    r = rows[0] if rows else None
    if not r:
        return None
    pct = _num(r.get("si_float"))
    dtc = _num(r.get("days_to_cover"))
    if pct is None and dtc is None:
        return None
    pct_v = (pct or 0) * (100.0 if (pct or 0) <= 1.5 else 1.0)
    frac = pct_v / 100.0
    if frac >= SQUEEZE_HIGH[0] or (dtc or 0) >= SQUEEZE_HIGH[1]:
        level = "high"
    elif frac >= SQUEEZE_ELEVATED[0] or (dtc or 0) >= SQUEEZE_ELEVATED[1]:
        level = "elevated"
    else:
        level = "low"
    bits = []
    if pct is not None:
        bits.append(f"{pct_v:.1f}% of the float is sold short")
    if dtc is not None:
        bits.append(f"{dtc:.1f} days to cover")
    head = {"high": "Squeeze risk HIGH", "elevated": "Squeeze risk elevated", "low": "Squeeze risk low"}[level]
    tail = {"high": " A sharp jump up would hurt a short call; give call strikes extra room or skip the call side.",
            "elevated": " Worth remembering before selling calls.",
            "low": ""}[level]
    return {"level": level, "si_pct": round(pct_v, 2) if pct is not None else None, "days_to_cover": dtc,
            "as_of": r.get("market_date"),
            "text": f"{head}: {', '.join(bits)} (FINRA, {r.get('market_date') or 'latest'}).{tail}"}


def earnings_section(rows) -> Optional[dict]:
    reps = []
    for r in _rows(rows):
        exp = _num(r.get("expected_move_perc"))
        act = _num(r.get("post_earnings_move_1d"))
        d = _date(r.get("report_date"))
        if exp is None or act is None or d is None:
            continue
        reps.append({"date": d.isoformat(), "expected": abs(exp) * 100, "actual": abs(act) * 100,
                     "time": r.get("report_time"), "short_straddle_1d": _num(r.get("short_straddle_1d"))})
    reps.sort(key=lambda x: x["date"], reverse=True)
    reps = reps[:EARNINGS_N]
    if not reps:
        return None
    n = len(reps)
    e_avg = sum(x["expected"] for x in reps) / n
    a_avg = sum(x["actual"] for x in reps) / n
    beat = sum(1 for x in reps if x["actual"] > x["expected"])
    if a_avg > e_avg * 1.15:
        state = "under"
        verdict = "Options have UNDERPRICED its earnings: selling premium through a report here has been a losing bet."
    elif a_avg < e_avg * 0.85:
        state = "over"
        verdict = "Options have OVERPRICED its earnings: the crush after the report has usually paid sellers."
    else:
        state = "fair"
        verdict = "Options have priced its earnings about right."
    return {"state": state, "n": n, "expected_avg": round(e_avg, 2), "actual_avg": round(a_avg, 2),
            "bigger": beat, "reports": reps,
            "text": (f"Last {n} reports: options expected ±{e_avg:.1f}% on average; the stock actually moved "
                     f"±{a_avg:.1f}% the next day, more than expected {beat} of {n} times. {verdict}")}


def oi_levels(rows, spot: Optional[float]) -> list:
    if spot is None:
        return []
    calls, puts = [], []
    for r in _rows(rows):
        k = _num(r.get("strike"))
        if k is None:
            continue
        c, p = int(_num(r.get("call_oi")) or 0), int(_num(r.get("put_oi")) or 0)
        if k > spot and c > 0:
            calls.append((k, c))
        if k < spot and p > 0:
            puts.append((k, p))
    out = []
    for kind, lst in (("oi_call", calls), ("oi_put", puts)):
        for k, n in sorted(lst, key=lambda t: t[1], reverse=True)[:OI_LEVELS]:
            out.append({"kind": kind, "price": k, "contracts": n})
    return out


def seasonality_section(rows, today: date) -> Optional[dict]:
    by = {}
    for r in _rows(rows):
        m = int(_num(r.get("month")) or 0)
        if 1 <= m <= 12:
            by[m] = r

    def one(m):
        r = by.get(m)
        if not r:
            return None
        avg, pos = _num(r.get("avg_change")), _num(r.get("positive_months_perc"))
        yrs = int(_num(r.get("years")) or 0)
        up = int(round((pos or 0) * yrs)) if yrs else int(_num(r.get("positive_closes")) or 0)
        worst, best = _num(r.get("min_change")), _num(r.get("max_change"))
        if avg is None or not yrs:
            return None
        return {"month": m, "name": MONTHS[m - 1], "years": yrs, "up": up, "avg": round(avg * 100, 2),
                "worst": round(worst * 100, 1) if worst is not None else None,
                "best": round(best * 100, 1) if best is not None else None,
                "text": (f"{MONTHS[m - 1]}: up {up} of the last {yrs} years, average {avg * 100:+.1f}%"
                         + (f" (worst {worst * 100:+.1f}%, best {best * 100:+.1f}%)" if worst is not None and best is not None else "")
                         + ".")}
    this = one(today.month)
    nxt = one(today.month % 12 + 1) if today.day >= 22 else None
    if not this and not nxt:
        return None
    return {"this": this, "next": nxt, "text": " ".join(x["text"] for x in (this, nxt) if x)}


# The shapes that lose when a stock jumps UP: a short call is part of them.
CALL_SIDE = {"call_credit_spread", "iron_condor", "covered_call"}
BOARD_FDA_DAYS = 75


def board_risks(uw, rows, today: Optional[date] = None, workers: int = 6,
                budget_s: float = 12.0) -> dict:
    """{symbol: {"fda": [events inside the option's life], "squeeze": {...}|None}}
    for Worth Selling Today. One market-wide FDA call covers every row;
    short interest is asked only for trades with a short call, in
    parallel inside a time budget. Never raises."""
    from concurrent.futures import ThreadPoolExecutor, wait
    today = today or date.today()
    rows = [r for r in (rows or []) if r.get("symbol")]
    out = {r["symbol"]: {"fda": [], "squeeze": None} for r in rows}
    fn = getattr(uw, "fda_calendar", None)
    if fn is not None and rows:
        raw, _e = _call(fn, None, target_date_min=today.isoformat(),
                        target_date_max=(today + timedelta(days=BOARD_FDA_DAYS)).isoformat(), limit=500)
        events = fda_events(raw, today) if raw is not None else []
        for r in rows:
            exp = _date(r.get("expiration")) or (today + timedelta(days=BOARD_FDA_DAYS))
            out[r["symbol"]]["fda"] = [e for e in events if e["ticker"] == r["symbol"] and e["start"] <= exp.isoformat()]
    sfn = getattr(uw, "short_interest", None)
    want = sorted({r["symbol"] for r in rows if r.get("kind") in CALL_SIDE})
    if sfn is not None and want:
        pool = ThreadPoolExecutor(max_workers=max(1, min(workers, len(want))))
        try:
            futs = {pool.submit(_call, sfn, s): s for s in want}
            done, _ = wait(futs, timeout=budget_s)
            for f in done:
                v, _err = f.result()
                out[futs[f]]["squeeze"] = squeeze_section(v) if v is not None else None
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    return out


def next_friday(today: date) -> date:
    """The next weekly expiry, today included: Friday, or the Thursday before
    a holiday Friday (v5.51)."""
    from market_calendar import expiry_friday, weekly_expiry
    exp = weekly_expiry(expiry_friday(today))
    return exp if exp >= today else weekly_expiry(expiry_friday(today) + timedelta(days=7))


def expiry_oi_levels(rows, spot: Optional[float]) -> list:
    """The biggest open interest for ONE expiry, from its contracts."""
    if spot is None:
        return []
    calls, puts = [], []
    for r in _rows(rows):
        occ = parse_occ(r.get("option_symbol"))
        oi = int(_num(r.get("open_interest")) or 0)
        if not occ or oi <= 0:
            continue
        if occ["right"] == "call" and occ["strike"] > spot:
            calls.append((occ["strike"], oi))
        elif occ["right"] == "put" and occ["strike"] < spot:
            puts.append((occ["strike"], oi))
    out = []
    for kind, lst in (("fri_call", calls), ("fri_put", puts)):
        for k, n in sorted(lst, key=lambda t: t[1], reverse=True)[:OI_LEVELS]:
            out.append({"kind": kind, "price": k, "contracts": n})
    return out


FRIDAY_KINDS = ("fri_call", "call_wall", "gamma_magnet", "max_pain", "put_wall", "fri_put")


def friday_walls(uw, symbol: str, spot: Optional[float] = None, today: Optional[date] = None) -> dict:
    """The walls into THIS Friday's expiry (Codex, #423): open interest
    from that one expiry's contracts and max pain for that exact expiry,
    with the gamma walls and magnet around them. Never raises."""
    symbol = str(symbol or "").upper().strip()
    today = today or date.today()
    spot = _num(spot) if spot else None
    exp = next_friday(today)
    missing: list = []

    def get(name, *a, **k):
        fn = getattr(uw, name, None)
        v, _e = _call(fn, *a, **k) if fn else (None, None)
        if v is None:
            missing.append(name)
        return v

    contracts = get("option_contracts", symbol, exp.isoformat())
    gex = get("gex_levels", symbol)
    mp = get("max_pain", symbol)
    mp_fri = [r for r in _rows(mp) if str(r.get("expiry") or "")[:10] == exp.isoformat()]
    lv = levels_section(gex, mp_fri, None, spot, today, extra=expiry_oi_levels(contracts, spot))
    levels = [l for l in lv["levels"] if l["kind"] in FRIDAY_KINDS]
    return {"symbol": symbol, "spot": spot, "expiry": exp.isoformat(), "levels": levels,
            "has_weekly": bool(_rows(contracts)), "missing": missing}


def build(uw, symbol: str, spot: Optional[float] = None, today: Optional[date] = None) -> dict:
    """Every section for one ticker. Never raises."""
    symbol = str(symbol or "").upper().strip()
    today = today or date.today()
    spot = _num(spot) if spot else None
    missing: list[str] = []

    def get(name, *a, **k):
        fn = getattr(uw, name, None)
        if fn is None:
            missing.append(name)
            return None
        v, err = _call(fn, *a, **k)
        if v is None:
            missing.append(name)
        return v

    gex = get("gex_levels", symbol)
    mp = get("max_pain", symbol)
    dark = get("darkpool_levels", symbol)
    vrp = get("variance_risk_premium", symbol)
    oi = get("oi_change", symbol, limit=25)
    ins = get("insider_transactions", symbol,
              start_date=(today - timedelta(days=INSIDER_DAYS)).isoformat(), limit=200)
    cong = get("congress_trades", symbol, limit=50)
    fda = get("fda_calendar", symbol, target_date_min=today.isoformat(),
              target_date_max=(today + timedelta(days=FDA_DAYS)).isoformat(), limit=50)
    si = get("short_interest", symbol)
    earn = get("earnings_history", symbol)
    oips = get("oi_per_strike", symbol)
    seas = get("seasonality_monthly", symbol)

    lv = levels_section(gex, mp, dark, spot, today, extra=oi_levels(oips, spot))
    return {
        "symbol": symbol, "spot": spot, "date": today.isoformat(),
        "levels": lv["levels"], "regime": lv["regime"], "seller": lv["seller"], "levels_as_of": lv["as_of"],
        "premium": premium_section(vrp),
        "opened": opened_section(oi, symbol),
        "insiders": insiders_section(ins, today),
        "congress": congress_section(cong, today),
        # v5.36
        "fda": fda_events(fda, today, ticker=symbol) if fda is not None else None,
        "squeeze": squeeze_section(si),
        "earnings": earnings_section(earn),
        "seasonality": seasonality_section(seas, today),
        "missing": missing,
    }
