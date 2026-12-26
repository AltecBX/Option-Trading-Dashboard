"""setup_board.py — which names are worth selling today, and which are not.

Pure functions only: no network, no disk, no clock. `options_dashboard`
gathers the rows (from `edge_scan`, which already computes implied
volatility, expected realized volatility and the premium's richness) and
calls in here to decide what survives and in what order.

═══════════════════════════════════════════════════════════════════════════
WHY THIS IS NOT THE PREMIUM EDGE SCAN
═══════════════════════════════════════════════════════════════════════════

The Premium Edge scan ranks its stage-1 candidates by realized-volatility
rank PLUS a bonus for earnings inside the next week — a deliberate choice,
because an earnings report is where the richest premium lives and a trader
who closes before the print can harvest it.

This board is for the opposite discipline: selling and HOLDING TO EXPIRY.
A seller who sits through the report does not harvest that premium, they
underwrite it. So earnings inside the option's life is an EXCLUSION here,
not a bonus. Same data, opposite sign, because it is a different trade.

═══════════════════════════════════════════════════════════════════════════
WHAT THIS BOARD CLAIMS, AND WHAT IT DOES NOT
═══════════════════════════════════════════════════════════════════════════

It does NOT claim to find a better strike. Measurement on ten years of
large-cap history says the 15-22 delta band already sits at roughly the
85% win rate it targets, so there is no gap between "the distance the
evidence supports" and "the strike the market quotes" to harvest. More
premium, at that horizon, means a lower win rate — which is a decision
about risk appetite, not an edge.

What it does claim is narrower and better supported: on any given day some
names pay far more than their own history says that risk is worth, and most
pay about fair. Selling the rich ones at the SAME delta, and skipping the
rest, raises income without touching the win rate. That is a selection
claim, not a pricing claim, and it does not require the market to be wrong
about anything this app cannot measure.

═══════════════════════════════════════════════════════════════════════════
THE TWO STAGES, AND WHY
═══════════════════════════════════════════════════════════════════════════

Stage 1 is free: it reads the watchlist board, which is already computed,
and ranks the WHOLE universe on realized-volatility rank. That is only a
proxy for "premium is probably rich" — the real measurement needs an option
chain, and a chain costs a network round trip per symbol. Stage 1 exists to
decide which handful of symbols are worth spending those round trips on.

Stage 2 is the real measurement, on the few that survive.

The board therefore ranks every name it can see, but only MEASURES the top
few. It says so in the payload rather than implying it looked at everything.
"""

from __future__ import annotations

from datetime import date, timedelta

SETUP_BOARD_VERSION = "setup-board-1.1.0"

# ── stage 1: the free screen ──────────────────────────────────────────────
MIN_PRICE = 20.0             # penny-ish names have unsellable option chains
MIN_MARKET_CAP = 5e9
MIN_AVG_VOLUME = 1_000_000
STAGE1_LIMIT = 25            # how many symbols earn a chain fetch

# ── stage 2: the gates ────────────────────────────────────────────────────
# The option must pay at least this much more than the stock actually
# realizes. At 1.0 the premium is merely fair, and a fair price is not a
# reason to take assignment risk.
#
# This stayed at 1.05 through the v4.65 forecast fix and the v4.70 funnel
# split, deliberately. Before v4.65 the forecast read about a vol point low,
# so this floor was quietly looser than it looked — nearer 1.02 in effect.
# The fix made it a real 5%. Lowering it now to bring more names back would
# be paying for the same correction twice, and it would change a risk
# preference in the same breath as a correctness fix, leaving no way to tell
# which one moved the board. Whether 5% is the right cushion is a question
# about how much edge is worth assignment risk, which is the owner's call
# and not a measurement.
MIN_VRP_RATIO = 1.05
# Below this many past observations, "today is in the 90th percentile of
# this stock's own premium" is a coincidence with a decimal point.
MIN_HIST_N = 30
# An earnings report this many days beyond expiry still counts as inside:
# the date drifts, and an unconfirmed date drifts more.
EARNINGS_BUFFER_DAYS = 2


# What each structure the scan can hand over is called, in words. The scan
# runs in "premium only" mode, so today that is one of the three defined-risk
# shapes; the two single-option kinds are here so a later mode cannot show
# up on the board as an unlabelled strike.
KIND_LABEL = {
    "put_credit_spread": "Put credit spread",
    "call_credit_spread": "Call credit spread",
    "iron_condor": "Iron condor",
    "cash_secured_put": "Cash-secured put",
    "covered_call": "Covered call",
}


def legs(row: dict) -> list:
    """The trade as the orders a person would place: [{"action": "sell" |
    "buy", "right": "put" | "call", "strike": float}], sells first. Empty
    when the scan row does not carry enough to say — never a guess."""
    kind = row.get("best_kind")
    short, long_ = _num(row.get("best_strike")), _num(row.get("best_long_strike"))

    def leg(action, right, strike):
        return {"action": action, "right": right, "strike": strike}

    if kind in ("put_credit_spread", "call_credit_spread"):
        right = "put" if kind.startswith("put") else "call"
        if short is None:
            return []
        out = [leg("sell", right, short)]
        if long_ is not None:
            out.append(leg("buy", right, long_))
        return out
    if kind == "iron_condor":
        sp, lp = _num(row.get("best_short_put")), _num(row.get("best_long_put"))
        sc, lc = _num(row.get("best_short_call")), _num(row.get("best_long_call"))
        if None in (sp, lp, sc, lc):
            return []
        return [leg("sell", "put", sp), leg("buy", "put", lp),
                leg("sell", "call", sc), leg("buy", "call", lc)]
    if kind == "cash_secured_put" and short is not None:
        return [leg("sell", "put", short)]
    if kind == "covered_call" and short is not None:
        return [leg("sell", "call", short)]
    return []


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f


# ══════════════════════════════════════════════════════════════════════════
# STAGE 1 — THE FREE SCREEN OVER THE WHOLE UNIVERSE
# ══════════════════════════════════════════════════════════════════════════

def stage1(rows, horizon_days: float = 45.0, limit: int = STAGE1_LIMIT,
           min_price: float = MIN_PRICE, min_market_cap: float = MIN_MARKET_CAP,
           min_avg_volume: float = MIN_AVG_VOLUME) -> dict:
    """Rank the whole watchlist on what a hold-to-expiry seller wants.

    Returns {"candidates": [...], "considered": n, "dropped": {why: n},
             "basis": str}. The ranking figure is realized-volatility rank,
    which is a PROXY: it says premium is probably rich, not that it is.
    Stage 2 measures whether it actually is.
    """
    ranked, dropped = [], {}

    def drop(why):
        dropped[why] = dropped.get(why, 0) + 1

    considered = 0
    for r in (rows or []):
        sym = (r.get("ticker") or r.get("symbol") or "").upper().strip()
        if not sym:
            continue
        considered += 1
        last = _num(r.get("last"))
        if last is None or last < min_price:
            drop(f"under ${min_price:.0f} a share"); continue
        mcap = _num(r.get("market_cap"))
        if mcap is not None and mcap < min_market_cap:
            drop("too small to have a usable option chain"); continue
        avol = _num(r.get("avg_volume"))
        if avol is not None and avol < min_avg_volume:
            drop("too thinly traded"); continue
        # The inversion: a report inside the option's life is the risk a
        # hold-to-expiry seller underwrites rather than harvests.
        dte_e = _num(r.get("days_to_earnings"))
        if dte_e is not None and 0 <= dte_e <= (horizon_days + EARNINGS_BUFFER_DAYS):
            drop("earnings inside the option's life"); continue
        rank = _num(r.get("rvol_rank"))
        if rank is None:
            drop("no volatility history yet"); continue
        ranked.append({"symbol": sym, "stage1_score": round(rank, 1),
                       "rvol": _num(r.get("rvol")),
                       "rvol_rank": round(rank, 1),
                       "days_to_earnings": dte_e})
    ranked.sort(key=lambda x: -x["stage1_score"])
    return {
        "candidates": ranked[:max(0, int(limit))],
        "considered": considered,
        "ranked": len(ranked),
        "dropped": dropped,
        "limit": int(limit),
        "basis": ("Ranked on 20-day realized volatility versus this stock's own "
                  "year — a free proxy for premium being rich. Whether it "
                  "actually is rich needs the option chain, which is measured "
                  "for the top names only."),
    }


# ══════════════════════════════════════════════════════════════════════════
# STAGE 2 — THE GATES, ON REAL CHAIN DATA
# ══════════════════════════════════════════════════════════════════════════

def _report_by_expiry(row: dict) -> bool:
    """A report on or before the picked option's expiry, plus the buffer
    (v5.51). False when either date is unknown or the report is past."""
    try:
        earn = date.fromisoformat(str(row["earnings_date"])[:10])
        last = date.fromisoformat(str(row["best_expiry"])[:10])
    except (KeyError, ValueError):
        return False
    if earn.isoformat() < str(row.get("as_of") or "")[:10]:
        return False
    return earn <= last + timedelta(days=EARNINGS_BUFFER_DAYS)


def gate(row: dict, horizon_days: float | None = None,
         min_vrp_ratio: float = MIN_VRP_RATIO) -> dict:
    """Should this name be sold today at all?

    Every rejection carries its reason in words, because a board that
    silently drops names teaches nothing about why the list is short.
    """
    reasons, codes = [], []
    if not row.get("data_ok", True):
        codes.append("no_data")
        reasons.append("The data needed to price it did not come back.")
    if row.get("liquidity_ok") is False or row.get("liquidity_poor") is True:
        codes.append("liquidity")
        reasons.append("The bid/ask spread or open interest fails the "
                       "liquidity floor — the exit costs more than the edge.")
    dte = _num(row.get("best_dte")) if horizon_days is None else horizon_days
    if row.get("earnings_inside") or _report_by_expiry(row):
        codes.append("earnings")
        reasons.append("Earnings falls inside the option's life. Holding to "
                       "expiry through a report underwrites the event rather "
                       "than harvesting it.")
    ev = _num(row.get("best_ev"))
    if ev is not None and ev <= 0:
        codes.append("negative_ev")
        reasons.append(f"Expected value is {ev:+.2f} per share at the "
                       f"volatility this stock actually realizes — a high "
                       f"chance of keeping the credit at a price that loses "
                       f"money over repetition.")
    ratio = _num(row.get("vrp_ratio"))
    if ratio is None:
        codes.append("no_reading")
        reasons.append("No reading on how the premium compares to what this "
                       "stock realizes.")
    elif ratio < min_vrp_ratio:
        codes.append("fair_pay")
        reasons.append(f"The option pays {ratio:.2f}x what this stock "
                       f"actually realizes — under the {min_vrp_ratio:.2f}x "
                       f"floor. Fair pay is not a reason to take assignment "
                       f"risk.")
    # premium_edge.danger_model says JUICY, MIXED or DANGEROUS (v5.51: this
    # looked for HIGH and EXTREME, which it never returns).
    if str(row.get("danger") or "").upper() == "DANGEROUS":
        codes.append("danger")
        reasons.append(f"The danger model rates this {row.get('danger')}.")
    return {"ok": not reasons, "reasons": reasons, "codes": codes, "dte": dte}


def richness(row: dict, min_hist_n: int = MIN_HIST_N) -> dict:
    """How rich today's premium is, and on what basis.

    Preferred: where today's premium sits in this stock's OWN history of
    premiums, which is self-normalising — an 8-point premium means something
    different on a 15% stock than on a 60% one. That needs enough past
    observations to mean anything; below the floor it falls back to the raw
    ratio and says so, rather than quoting a percentile from six readings.
    """
    pct = _num(row.get("vrp_percentile"))
    n = int(_num(row.get("hist_n")) or 0)
    ratio = _num(row.get("vrp_ratio"))
    points = _num(row.get("vrp_points"))
    if pct is not None and n >= min_hist_n:
        return {"value": pct, "basis": "percentile", "n": n,
                "ratio": ratio, "points": points,
                "why": (f"Today's premium is richer than {pct:.0f}% of the "
                        f"{n} readings on file for this stock.")}
    if ratio is None:
        return {"value": None, "basis": "none", "n": n,
                "ratio": None, "points": points,
                "why": "No usable reading on the premium's richness."}
    # Map the ratio onto the same 0-100 axis so one sort order works, while
    # the basis field keeps the two kinds of number distinguishable.
    scaled = max(0.0, min(100.0, (ratio - 1.0) * 200.0))
    return {"value": round(scaled, 1), "basis": "ratio", "n": n,
            "ratio": ratio, "points": points,
            "why": (f"The option pays {ratio:.2f}x what this stock actually "
                    f"realizes"
                    + (f", {points:+.1f} volatility points."
                       if points is not None else ".")
                    + (f" Only {n} past readings on file, too few for a "
                       f"percentile." if n else
                       " No past readings on file yet for a percentile."))}


# ══════════════════════════════════════════════════════════════════════════
# THE SECOND OPINION (v5.34) — Unusual Whales' implied vs realized
# ══════════════════════════════════════════════════════════════════════════
#
# Jerry: rank the board by the RICH/THIN check from his Unusual Whales plan.
# UW measures the same idea from a different angle: its 30-day implied
# volatility against the 21 trading days the stock actually moved, where
# this board uses its own forecast of realized. Every row already passed
# this board's gates, so UW's verdict does not decide whether a name
# qualifies; it decides the ORDER. Where both say rich, the name leads.
# Where UW calls it thin, the two measurements disagree, the row drops to
# the bottom and says so. Within each tier the board's own richness order
# is kept, so nothing about how this board ranks has been thrown away.
UW_TIER = {"rich": 0, "fair": 1, None: 1, "thin": 2}


def second_opinion(rows, checks: dict | None) -> list:
    """Attach UW's premium verdict to each row and order rows by it: UW
    rich first, then fair or unknown, then thin. Stable within a tier."""
    checks = checks or {}
    out = []
    for r in (rows or []):
        c = checks.get(r.get("symbol"))
        state = (c or {}).get("state")
        out.append({**r, "uw_check": ({"state": state, "text": c.get("text"),
                                       "iv": c.get("iv"), "rv": c.get("rv"),
                                       "gap": c.get("gap")} if c else None)})
    out.sort(key=lambda r: UW_TIER.get((r.get("uw_check") or {}).get("state"), 1))
    return out


def attach_risks(rows, risks: dict | None) -> list:
    """v5.36 — warnings before selling. An FDA decision inside the
    option's life can move a biotech 40% overnight, and a heavily shorted
    stock can squeeze through a short call. Neither is a measurement of
    richness, so neither drops a row; both go on it in words, and a row
    carrying one moves below the rows that carry none (stable, so the
    order above is otherwise kept)."""
    risks = risks or {}
    out = []
    for r in (rows or []):
        k = risks.get(r.get("symbol")) or {}
        fda = list(k.get("fda") or [])
        sq = k.get("squeeze")
        warn = []
        if fda:
            e = fda[0]
            more = f" (+{len(fda) - 1} more)" if len(fda) > 1 else ""
            warn.append({"kind": "fda", "level": "high", "short": f"FDA {e['text']}{more}",
                         "text": f"An FDA catalyst falls inside this option's life: {e['text']}{more} "
                                 "A decision can move the stock 40% overnight."})
        if sq and sq.get("level") in ("high", "elevated"):
            warn.append({"kind": "squeeze", "level": sq["level"], "text": sq["text"],
                         "short": sq["text"].split(" (FINRA")[0]})
        out.append({**r, "fda": fda, "squeeze": sq, "warnings": warn})
    out.sort(key=lambda r: 1 if any(w["level"] == "high" for w in r["warnings"]) else 0)
    return out


def build(rows, horizon_days: float | None = None, limit: int = 10,
          min_vrp_ratio: float = MIN_VRP_RATIO,
          min_hist_n: int = MIN_HIST_N) -> dict:
    """The board: what to sell today, in order, and what was skipped and why."""
    keep, skipped, tally = [], [], []
    for r in (rows or []):
        sym = (r.get("symbol") or r.get("ticker") or "").upper().strip()
        if not sym:
            continue
        g = gate(r, horizon_days=horizon_days, min_vrp_ratio=min_vrp_ratio)
        rich = richness(r, min_hist_n=min_hist_n)
        entry = {
            "symbol": sym,
            "spot": _num(r.get("spot")),
            "richness": rich["value"], "richness_basis": rich["basis"],
            "richness_why": rich["why"],
            "vrp_ratio": rich["ratio"], "vrp_points": rich["points"],
            "hist_n": rich["n"],
            "iv30": _num(r.get("iv30")), "erv30": _num(r.get("erv30")),
            "expiration": r.get("best_expiry"), "dte": _num(r.get("best_dte")),
            "strike": _num(r.get("best_strike")),
            "delta": _num(r.get("best_delta")),
            "credit": _num(r.get("best_credit")),
            "roc_pct": _num(r.get("best_roc_pct")),
            "ev_per_share": _num(r.get("best_ev")),
            "kind": r.get("best_kind"),
            "trade": KIND_LABEL.get(r.get("best_kind") or ""),
            "legs": legs(r),
            "long_strike": _num(r.get("best_long_strike")),
            # Per share, like the credit. The most the trade can lose once
            # the credit is counted: spread width minus credit.
            "max_loss": _num(r.get("best_max_loss")),
            "danger": r.get("danger"),
            "earnings_date": r.get("earnings_date"),
            "premium_class": r.get("premium_class"),
        }
        if g["ok"] and rich["value"] is not None:
            keep.append(entry)
        else:
            codes = list(g["codes"]) or ["no_reading"]
            tally.extend(codes)
            skipped.append({**entry, "why": g["reasons"] or
                            ["No usable reading on the premium's richness."],
                            "codes": codes})
    # Richest first. Ties break on return on collateral, so of two equally
    # rich names the one that pays more for the same money wins.
    keep.sort(key=lambda x: (-(x["richness"] or 0.0), -(x["roc_pct"] or 0.0)))
    # A one-line tally of WHY the list is short. Without it, "0 qualified"
    # looks the same whether the market is quiet or something upstream is
    # broken — and those need completely different responses.
    order = ["no_data", "no_reading", "fair_pay", "negative_ev",
             "earnings", "liquidity", "danger"]
    label = {"no_data": "no data", "no_reading": "no premium reading",
             "fair_pay": "paying only fair", "negative_ev": "negative value",
             "earnings": "earnings inside", "liquidity": "poor liquidity",
             "danger": "rated dangerous"}
    counts = {c: tally.count(c) for c in order if tally.count(c)}
    return {
        "rows": keep[:max(0, int(limit))],
        "shown": min(len(keep), max(0, int(limit))),
        "qualified": len(keep),
        "refused_by": [{"code": c, "label": label[c], "n": n}
                       for c, n in counts.items()],
        "skipped": skipped,
        "version": SETUP_BOARD_VERSION,
        "basis": ("Ranked by how rich today's premium is against what this "
                  "stock itself realizes — not by how much it pays in "
                  "dollars, which mostly tracks how volatile the stock is."),
    }
