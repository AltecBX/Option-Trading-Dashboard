"""spike_evidence.py — what a stock still does after it has already run (v5.53).

The trade: a stock is up hard today, its same-day calls are briefly rich. What
does a call above THIS price cost its seller at the bell?

It depends on three things, all measured on hourly bars (data/spike_left.json,
written by spike_left_fit.py): how much of the session is left, how big the run
is, and whether the stock is trading on a report today. The unit is the
stock's OWN 20-day daily sigma, so one table serves a quiet stock and a wild
one: a 3.6% day at 81% volatility is ordinary, a 16% day at 55% is not.

Until v5.53 the answer came from daily bars and began at a level the session
had only touched at some moment. By midday that charged a call three to four
times what it went on to cost, and a report day looked like any other.

A seller's mistake is to be short a run that keeps going, and the biggest runs
are the fewest on record. For those, and on report days, the cost charged is
half as much again as the average (CUSHION).
"""
from __future__ import annotations

import json
import math
from pathlib import Path

SPIKE_EVIDENCE_VERSION = "spike-evidence-2.0.0"

SIGMA_WINDOW = 20             # sessions behind the daily sigma
MIN_SIGMA_BARS = 12
CUSHION = 1.5                 # on the cost of a big run or a report day


# ── basics ──────────────────────────────────────────────────────────────────
def _num(v):
    try:
        f = float(v)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def daily_sigma(bars: list, window: int = SIGMA_WINDOW, end: int | None = None) -> float | None:
    """The stock's own daily sigma from the `window` sessions BEFORE `end`.

    Point-in-time by construction: a caller asking about session i never
    sees session i's own return."""
    n = len(bars) if end is None else end
    lo = max(1, n - window)
    r = []
    for j in range(lo, n):
        c0, c1 = _num(bars[j - 1].get("close")), _num(bars[j].get("close"))
        if c0 and c1 and c0 > 0 and c1 > 0:
            r.append(math.log(c1 / c0))
    if len(r) < MIN_SIGMA_BARS:
        return None
    m = sum(r) / len(r)
    v = sum((x - m) ** 2 for x in r) / (len(r) - 1)
    return math.sqrt(v) if v > 0 else None


def in_sigma(price: float, prev_close: float, sigma: float) -> float | None:
    """How far `price` sits above yesterday's close, in the stock's sigma."""
    p, pc = _num(price), _num(prev_close)
    if not p or not pc or p <= 0 or pc <= 0 or not sigma or sigma <= 0:
        return None
    return math.log(p / pc) / sigma


def _interp(lo_v, hi_v, lo_k, hi_k, k):
    if lo_v is None:
        return hi_v
    if hi_v is None:
        return lo_v
    if hi_k == lo_k:
        return lo_v
    w = (k - lo_k) / (hi_k - lo_k)
    return lo_v + w * (hi_v - lo_v)


def prior_cell(move_sigma: float, beyond_sigma: float) -> dict | None:
    """The universe's answer for a move of this size and a strike this far
    beyond it, interpolated on both axes of the measured grid.

    Off the end of the grid it clamps rather than extrapolating: a
    seven-sigma move is reported with the six-sigma row and says so, because
    inventing a number past the measured edge is how a table starts lying."""
    prior = universe_prior()
    cells = prior.get("cells") or {}
    if not cells:
        return None
    moves = _grid(prior)
    if not moves:
        return None
    m = max(moves[0], min(moves[-1], float(move_sigma)))
    clamped = abs(m - float(move_sigma)) > 1e-9
    lo_m = max([x for x in moves if x <= m], default=moves[0])
    hi_m = min([x for x in moves if x >= m], default=moves[-1])

    def at(mk: float) -> dict | None:
        row = cells.get(f"{mk:g}")
        if not row:
            return None
        ks = sorted(float(x) for x in (row.get("strikes") or {}))
        if not ks:
            return None
        b = max(ks[0], min(ks[-1], float(beyond_sigma)))
        b_clamped = abs(b - float(beyond_sigma)) > 1e-9
        lo_b = max([x for x in ks if x <= b], default=ks[0])
        hi_b = min([x for x in ks if x >= b], default=ks[-1])
        a, c = row["strikes"][f"{lo_b:g}"], row["strikes"][f"{hi_b:g}"]
        return {
            "p_close": _interp(a["p_close"], c["p_close"], lo_b, hi_b, b),
            "p_touch": _interp(a["p_touch"], c["p_touch"], lo_b, hi_b, b),
            "settle_sigma": _interp(a["settle_sigma"], c["settle_sigma"], lo_b, hi_b, b),
            "n": row.get("n", 0), "p_finishes_at_high": row.get("p_finishes_at_high"),
            "clamped": b_clamped,
        }

    a, c = at(lo_m), at(hi_m)
    if a is None and c is None:
        return None
    if a is None or c is None:
        out = dict(a or c)
        out["move_clamped"] = clamped
        return out
    out = {k: _interp(a.get(k), c.get(k), lo_m, hi_m, m)
           for k in ("p_close", "p_touch", "settle_sigma", "p_finishes_at_high")}
    out["n"] = min(a.get("n", 0), c.get("n", 0))
    out["clamped"] = bool(a.get("clamped") or c.get("clamped"))
    out["move_clamped"] = clamped
    return out


# ── what is left from here (v5.53) ──────────────────────────────────────────
LEFT_BIG_RUN = 3.0          # a run this big has a fatter tail, so its own shape
LEFT_RUN_CAP = 12.0
_LEFT: dict = {}


def left_model() -> dict:
    """data/spike_left.json, written by spike_left_fit.py."""
    if not _LEFT:
        _LEFT.update(json.loads((Path(__file__).resolve().parent / "data" / "spike_left.json").read_text()))
    return _LEFT


def left_from_here(move_sigma: float, beyond_sigma: float, elapsed_frac: float,
                   report_day: bool = False, model: dict | None = None) -> dict:
    """What a stock standing `move_sigma` above its last close, `elapsed_frac`
    through the session, does to a strike `beyond_sigma` above THAT price:
    {p_close, p_touch, settle_sigma, left_sigma}. Measured on hourly bars from
    the price a seller could take. The daily tables start from a level the
    session only reached, so by midday they charged three to four times what
    such a call went on to cost."""
    m = model or left_model()
    e = min(1.0, max(0.0, float(elapsed_frac))) * 6.5
    hrs, last = m["hours"], len(m["hours"]) - 1
    if e >= last:                   # the last half hour runs out with the clock
        log_v = hrs[last] + math.log(max(1e-6, (6.5 - e) / (6.5 - last)))
    else:
        j = int(e)
        log_v = hrs[j] + (e - j) * (hrs[j + 1] - hrs[j])
    run = min(LEFT_RUN_CAP, max(1.0, float(move_sigma)))
    left = math.exp((log_v + m["run"] * math.log(run) + (m["report"] if report_day else 0.0)) / 2.0)
    sh, zs = m["shapes"][1 if move_sigma >= LEFT_BIG_RUN else 0], m["z"]
    z = min(zs[-1], max(0.0, float(beyond_sigma)) / left)
    j = min(len(zs) - 2, max(i for i, v in enumerate(zs) if v <= z))
    def at(k):
        return _interp(sh[k][j], sh[k][j + 1], zs[j], zs[j + 1], z)
    return {"p_close": at("close"), "p_touch": at("touch"), "settle_sigma": at("pays") * left, "left_sigma": left}


# ── the answer for one strike ───────────────────────────────────────────────
def assess(spot: float, strike: float, prev_close: float, bars: list,
           credit: float | None = None, elapsed_frac: float | None = None,
           report_day: bool = False) -> dict | None:
    """The whole picture for one same-day call, from prices the caller has.

    `spot` is where the stock is now, `strike` the call being sold, `credit`
    what the market pays for it. With no `elapsed_frac` the whole session is
    ahead. None only when the stock's own volatility cannot be established."""
    sigma = daily_sigma(bars)
    if not sigma:
        return None
    m = in_sigma(spot, prev_close, sigma)
    k = in_sigma(strike, prev_close, sigma)
    if m is None or k is None:
        return None
    beyond = k - m
    here = left_from_here(m, beyond, elapsed_frac or 0.0, report_day)
    # a strike already passed pays back at least the distance it is behind
    cost = here["settle_sigma"] + max(0.0, -beyond)
    cushion = CUSHION if (m >= LEFT_BIG_RUN or report_day) else 1.0
    dollar = sigma * prev_close
    out = {"version": SPIKE_EVIDENCE_VERSION,
           "sigma_daily": sigma, "sigma_annual": sigma * math.sqrt(252),
           "move_pct": (spot / prev_close - 1) * 100.0,
           "strike_pct": (strike / prev_close - 1) * 100.0,
           "move_sigma": m, "strike_sigma": k, "beyond_sigma": beyond,
           "p_close_above": here["p_close"], "p_touch": here["p_touch"],
           "left_pct": (math.exp(here["left_sigma"] * sigma) - 1) * 100.0,
           "settles": cost * cushion * dollar, "settles_average": cost * dollar,
           "cushion": cushion, "report_day": bool(report_day)}
    c = _num(credit)
    if c is not None:
        out["credit"] = c
        out["edge_per_share"] = c - out["settles"]
        out["edge_per_contract"] = out["edge_per_share"] * 100.0
    return out
