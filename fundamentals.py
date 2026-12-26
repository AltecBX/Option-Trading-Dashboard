"""fundamentals.py — reported company fundamentals from SEC EDGAR Company Facts.

sec_filings.py answers "what just happened" (8-Ks, offerings, Form 4s). This
module answers "what does this business actually earn", from the same source
and over the same transport: it imports sec_filings for the ticker→CIK map,
the request throttle and the SEC-mandated User-Agent, so there is exactly one
SEC client in the app.

Everything here comes from
    https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json
which is the machine-readable version of every number a company has XBRL-
tagged in its own filings. No vendor, no key, no estimate — only what the
company reported and signed.

WHAT THE DATA ACTUALLY LOOKS LIKE (measured, not assumed — 17 tickers probed
before a line of this was written):

* Concepts are NOT consistent across filers. Robinhood's revenue lives in
  `Revenues` (72 datapoints); its `RevenueFromContractWithCustomer…` has 4
  datapoints and stops in 2021. A fixed priority list picks the dead one, so
  concepts are chosen by COVERAGE AND RECENCY instead.

* Income-statement facts are discrete quarters. CASH-FLOW facts are
  cumulative year-to-date: Q1 is 3 months, Q2 is 6, Q3 is 9, FY is 12. Naive
  90-day filtering finds only Q1 and free cash flow comes out empty for
  almost every company. `discrete_quarters` differences them.

* The same period is reported many times as later filings restate it (and
  re-express it after a stock split). The latest `filed` wins, which is also
  what makes per-share history split-consistent with split-adjusted prices.

* Retail filers use 52/53-week fiscal calendars: Costco's Q3 year-to-date is
  252 days, not 273. Quarter classification is proportional, not a fixed
  window, or Costco returns nothing.

WHAT THIS MODULE REFUSES TO ANSWER (each verified against live EDGAR):

* IFRS / foreign private issuers (TSM, NVO) file under the `ifrs-full`
  taxonomy in TWD and DKK. The ADR-to-ordinary ratio and the FX rate are not
  in the filings, so a per-share number computed from them and a USD ADR
  price would be fiction. Returns N/A with the currency named.
* Annual-only filers (BABA files a 20-F, no 10-Qs) have no quarterly facts,
  so there is no trailing-twelve-month anything. N/A with the reason.
* Thin histories (Exxon's companyfacts currently holds six period-ends and no
  annual report at all) cannot form four contiguous quarters. N/A.
* Pre-revenue companies (Cingulate) have no revenue concept. N/A, not zero.

Nothing here ever returns 0 to mean "unknown".
"""

from __future__ import annotations

import bisect
import json
import math
import re
import threading
import time
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path

try:
    import sec_filings as _sec
except Exception:                                    # pragma: no cover
    _sec = None

import filing_reader as _reader
import business_routing as _routing

if _sec is not None:                                 # pragma: no branch
    _reader.configure(plain_fn=_sec._plain)          # noqa: SLF001

SCHEMA_VERSION = "1.0"

# Bumped whenever the cached company profile gains a field. A profile on
# disk written under an older version is rebuilt from the filing rather
# than read with the new field missing.
PROFILE_VERSION = 5

_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"

_FACTS_TTL = 12 * 3600.0        # companyfacts changes at most once a quarter
_MEM: dict = {}                 # SYMBOL -> (fetched_ts, facts dict)
_MEM_MAX = 24                   # each payload is 0.3–3 MB; keep the lid on
_LOCK = threading.RLock()
_DATA_DIR: Path | None = None

# A quarter is 91.31 days on average. Retail 52/53-week calendars stretch a
# "quarter" to 84 or 112 days and a three-quarter year-to-date to 252, so
# classification is proportional with a tolerance rather than a fixed window.
_Q_DAYS = 91.31
_Q_TOL = 26.0
_MAX_Q = 4


def configure(data_dir=None) -> None:
    """Give the facts cache somewhere to live. Optional: without it the
    module still works, just from memory and the network."""
    global _DATA_DIR
    if data_dir:
        _DATA_DIR = Path(data_dir) / "invest" / "facts"
        try:
            _DATA_DIR.mkdir(parents=True, exist_ok=True)
        except Exception:                            # pragma: no cover
            _DATA_DIR = None
    else:
        _DATA_DIR = None


def available() -> bool:
    return _sec is not None and _sec.available()


# ── transport (borrowed wholesale from sec_filings) ─────────────────────────

def _fetch_facts(cik: int) -> dict:
    return _sec._fetch_json(_FACTS_URL.format(cik=cik))    # noqa: SLF001


def _cache_path(symbol: str) -> Path | None:
    if _DATA_DIR is None:
        return None
    safe = re.sub(r"[^A-Z0-9._-]", "", symbol.upper())
    return _DATA_DIR / f"{safe}.json" if safe else None


def _atomic_write(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, separators=(",", ":")))
    tmp.replace(path)


def company_facts(symbol: str, max_age: float = _FACTS_TTL) -> dict | None:
    """Raw Company Facts for a ticker, memory- then disk-cached.

    Returns None when the ticker has no CIK (ETFs, indices, foreign tickers
    absent from the SEC map) or the fetch fails and nothing is cached.
    """
    sym = (symbol or "").upper().strip()
    if not sym:
        return None
    with _LOCK:
        hit = _MEM.get(sym)
    if hit and time.time() - hit[0] < max_age:
        return hit[1]

    path = _cache_path(sym)
    disk = None
    if path is not None and path.exists():
        try:
            disk = json.loads(path.read_text())
            if time.time() - float(disk.get("_fetched_ts") or 0) < max_age:
                _remember(sym, disk)
                return disk
        except Exception:
            disk = None

    if not available():
        return disk
    cik = _sec.cik_for(sym)
    if not cik:
        # No CIK because SEC's ticker map could not be fetched is "could not
        # ask", not "no such company" (Codex, #430).
        try:
            ready = _sec.ticker_map_ready()
        except Exception:  # noqa: BLE001
            ready = True
        with _LOCK:
            if ready:
                _FETCH_ERRORS.pop(sym, None)      # asked, and there is no such ticker
            else:
                _FETCH_ERRORS[sym] = LookupError("SEC ticker map unavailable")
        return disk
    try:
        facts = _fetch_facts(int(cik))
    except Exception as exc:
        with _LOCK:
            _FETCH_ERRORS[sym] = exc
        return disk                                  # last good beats nothing
    with _LOCK:
        _FETCH_ERRORS.pop(sym, None)
    facts["_fetched_ts"] = time.time()
    facts["_cik"] = int(cik)
    if path is not None:
        try:
            _atomic_write(path, facts)
        except Exception:                            # pragma: no cover
            pass
    _remember(sym, facts)
    return facts


_FETCH_ERRORS: dict = {}     # SYMBOL -> the exception from its last failed fetch


def last_fetch_failed(symbol: str) -> bool:
    """Whether the last Company Facts fetch for `symbol` failed for a reason
    other than SEC having no facts for it (a 404: ETFs, funds). A caller
    that got None can tell "could not ask" from "nothing there"."""
    with _LOCK:
        exc = _FETCH_ERRORS.get((symbol or "").upper().strip())
    if exc is None:
        return False
    return getattr(exc, "code", None) != 404


def _remember(sym: str, facts: dict) -> None:
    with _LOCK:
        _MEM[sym] = (time.time(), facts)
        while len(_MEM) > _MEM_MAX:
            oldest = min(_MEM, key=lambda k: _MEM[k][0])
            _MEM.pop(oldest, None)


# ── fact plumbing ───────────────────────────────────────────────────────────

def _d(s: str) -> date:
    return date.fromisoformat(s)


# Units whose values are expressed in SHARES and therefore change basis at a
# stock split. Dollar amounts never do.
_SHARE_BASIS_UNITS = ("USD/shares", "shares", "pure")

# Ratios a split can produce. A rescale is applied only when the ratio implied
# by two filings lands on one of these, because an ordinary restatement moves
# a number by an arbitrary amount and must NOT be undone. Apple's 2010
# retrospective revenue-recognition change moved earnings per share by a
# factor of 1.2649 between two filings; nothing in this list is within reach
# of it, so it is left exactly as filed.
_SPLIT_RATIOS = sorted(
    {float(k) for k in (2, 3, 4, 5, 6, 7, 8, 10, 12, 15, 20, 25, 30, 50, 100)}
    | {1.0 / k for k in (2, 3, 4, 5, 6, 7, 8, 10, 12, 15, 20, 25, 30, 50, 100)}
    | {1.5, 2.0 / 3.0})
_SPLIT_TOLERANCE = 0.02          # reported cents round; 1/4 shows up as 0.2523
_SPLIT_MIN_MOVE = 0.10           # ignore anything that is not a real jump


def _snap_split(ratio: float) -> float | None:
    """The clean split ratio this observed ratio is, or None."""
    if ratio is None or ratio <= 0 or abs(ratio - 1.0) < _SPLIT_MIN_MOVE:
        return None
    for cand in _SPLIT_RATIOS:
        if abs(ratio / cand - 1.0) <= _SPLIT_TOLERANCE:
            return cand
    return None


def _basis_factors(rows: list[dict]) -> dict:
    """filed date -> the factor putting that filing's per-share values on the
    LATEST filing's share basis.

    A company that splits re-expresses its prior per-share figures in the next
    filing, so keeping the newest version of each PERIOD normally handles it.
    That breaks when a period is never restated again: Apple's fiscal 2019
    earnings per share stands at 11.89 in the filing that reported it and 2.97
    in the one after the 2020 four-for-one split, and the twelve-month figure
    for fiscal 2018 was left on the older basis entirely. Differencing a
    fourth quarter out of a post-split annual figure and a pre-split
    nine-month one then produced −6.01 a share for a quarter Apple earned
    money in.

    The repair uses the filings against each other. Consecutive filings repeat
    each other's periods as comparatives, so the ratio between the two
    versions of the same period IS the split — and only when that ratio lands
    on a clean split factor is anything rescaled.
    """
    by_filed: dict = {}
    for r in rows:
        f = r.get("filed")
        if not f or r.get("val") is None or not r.get("end"):
            continue
        by_filed.setdefault(f, {})[(r.get("start"), r.get("end"))] = float(r["val"])
    filings = sorted(by_filed)
    if len(filings) < 2:
        return {}
    steps = []
    for a, b in zip(filings, filings[1:]):
        A, B = by_filed[a], by_filed[b]
        ratios = [B[k] / A[k] for k in (set(A) & set(B)) if A[k]]
        step = 1.0
        if len(ratios) >= 2:
            ratios.sort()
            med = ratios[len(ratios) // 2]
            # Every overlapping period must agree, or this is not one basis
            # change but a set of unrelated restatements.
            if med and all(abs(x / med - 1.0) <= 0.03 for x in ratios):
                step = _snap_split(med) or 1.0
        steps.append(step)
    factors = {filings[-1]: 1.0}
    for i in range(len(filings) - 2, -1, -1):
        factors[filings[i]] = factors[filings[i + 1]] * steps[i]
    return {f: v for f, v in factors.items() if v != 1.0}


def latest_filed(entry: dict, unit: str) -> list[dict]:
    """All duration facts for one concept+unit, with the LATEST FILED value
    winning for each (start, end) period.

    This is what makes restatements and stock splits behave. A company that
    splits 10-for-1 re-expresses every prior per-share figure in its next
    filing; keeping the newest filing's version of each period yields a
    series already on today's share basis, which is the same basis
    split-adjusted price history uses.

    Where a period was never restated, `_basis_factors` recovers the split
    from the overlap between consecutive filings and puts it on today's basis
    anyway. Where even that is not recoverable — Apple's 2014 seven-for-one
    split falls between two filings that share no period at all — the value
    keeps the basis it was filed on, and `basis_breaks` below reports where
    the series stops being comparable across time.

    A proxy statement never counts (v5.51). Its pay table tags the year's net
    income again, later than the annual report and in its own rounding or
    units: Arista's says 3511 for 2025 where the 10-K says 3,511,400,000,
    which made its fourth quarter a loss of 2.6 billion.
    """
    rows = [r for r in (entry or {}).get("units", {}).get(unit, [])
            if "14" not in str(r.get("form") or "")]        # DEF 14A, PREC14A, DEF 14C
    factors = _basis_factors(rows) if unit in _SHARE_BASIS_UNITS else {}
    best: dict = {}
    first: dict = {}
    for r in rows:
        start, end = r.get("start"), r.get("end")
        if not start or not end or r.get("val") is None:
            continue
        key = (start, end)
        prev = best.get(key)
        if prev is None or (r.get("filed") or "") > (prev.get("filed") or ""):
            best[key] = r
        f = r.get("filed") or ""
        if f and (key not in first or f < first[key]):
            first[key] = f
    out = []
    for (start, end), r in best.items():
        try:
            dur = (_d(end) - _d(start)).days
        except ValueError:
            continue
        factor = factors.get(r.get("filed"), 1.0)
        out.append({"start": start, "end": end, "dur": dur,
                    "val": float(r["val"]) * factor, "form": r.get("form"),
                    "basis_factor": factor,
                    # `filed` is the LATEST filing that stated this period —
                    # the restated, split-adjusted version, which is the
                    # value to show. `first_filed` is when the period first
                    # became public, which is where it belongs on a chart.
                    # Every annual report repeats two years of comparatives,
                    # so without this split a quarter from 2021 would be
                    # plotted at the 2023 filing that mentioned it again.
                    "filed": r.get("filed"),
                    "first_filed": first.get((start, end)) or r.get("filed"),
                    "fy": r.get("fy"), "fp": r.get("fp")})
    out.sort(key=lambda r: (r["end"], r["dur"]))
    return out


def _real_split(ratio) -> bool:
    """A ratio only a stock split has: a small whole-number fraction (10,
    3/2, 1/25)."""
    try:
        x = float(ratio)
        x = max(x, 1.0 / x)
        near = Fraction(x).limit_denominator(20)
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        return False
    return near != 1 and abs(x / float(near) - 1.0) < 1e-4


def _share_ratio(facts: dict, day: str, ratio: float) -> float:
    """How many shares one share became on `day`, which is not always the
    ratio Yahoo gives. It lists a spin-off as a "split" too (GE, 1.281 in
    2023), which moves the price and never the share count; and Honeywell's
    one-for-two of Jun 29, 2026 came with a spin-off, listed together as
    0.9535. A ratio no split can have is measured on the filings instead: the
    same periods' share counts as stated just before and just after it."""
    if _real_split(ratio):
        return ratio
    gaap = facts.get("facts", {}).get("us-gaap") or {}
    for concept in CONCEPTS["diluted_shares"][0]:
        before: dict = {}
        after: dict = {}
        for r in ((gaap.get(concept) or {}).get("units") or {}).get("shares") or []:
            filed, key = r.get("filed") or "", (r.get("start"), r.get("end"))
            if not filed or not r.get("val"):
                continue
            if filed < day:
                if key not in before or filed > before[key][0]:
                    before[key] = (filed, float(r["val"]))
            elif key not in after or filed < after[key][0]:
                after[key] = (filed, float(r["val"]))
        both = sorted(after[k][1] / before[k][1] for k in set(before) & set(after))
        if len(both) >= 2:
            mid = both[len(both) // 2]
            same = all(abs(x / mid - 1.0) <= 0.03 for x in both)
            return (_snap_split(mid) or 1.0) if same else 1.0
    return 1.0


_SPLITS_OK: dict = {}        # SYMBOL -> the last split list that could be read
_TODAY_MEM: dict = {}        # SYMBOL -> (facts, splits, facts on today's shares)


def _split_history(sym: str) -> list | None:
    """[(ex-date, ratio)] so far, from the split list share_history.py uses
    for the market-cap charts, or None when it could not be read."""
    try:
        import share_history as _sh
        today = date.today().isoformat()
        got = [(d, r) for d, r in _sh._splits(sym) if d <= today]    # noqa: SLF001
    except Exception:  # noqa: BLE001
        with _LOCK:
            return _SPLITS_OK.get(sym)
    with _LOCK:
        _SPLITS_OK[sym] = got
    return got


def on_todays_shares(facts: dict, splits: list) -> dict:
    """Company Facts with every share count and per-share figure on today's
    shares, from the dates of the splits (v5.51).

    A filing is on the share basis of the day it was filed. Netflix split ten
    for one on Nov 17, 2025, after its October report: until January its filed
    earnings of $24 a share stood beside a $94 price (a P/E of 3.9, not 39)
    and its filed count made the market cap a tenth of the truth. Then the
    annual report came on the new basis and the three quarters before it stayed
    on the old one until their own 2026 reports, so a fourth quarter differenced
    from the two was nonsense. `_basis_factors` can only see a split when two
    filings in a row state the same periods, which a 10-Q and the 10-K after it
    do not.

    This is the ONE place a split is applied to these facts: nothing that reads
    them adjusts again. Dollar amounts never move. A cover-page count is placed
    by share_history.py's own rule, which also spots a filing already stated
    after a split that is still a few days away.

    The cover counts also show a period filed in the wrong units: McDonald's
    has stated its average shares as "708.3", in millions, since 2023, which
    put its free cash flow yield at 3,684,642%.
    """
    import share_history as _sh
    splits = [(d, r) for d, r in ((d, _share_ratio(facts, d, r)) for d, r in splits)
              if r != 1.0]
    entry = (facts.get("facts", {}).get("dei") or {}).get(
        "EntityCommonStockSharesOutstanding") or {}
    covers: dict = {}
    for r in (entry.get("units") or {}).get("shares") or []:
        if r.get("end") and r.get("val"):
            prev = covers.get(r["end"])
            if prev is None or (r.get("filed") or "") < prev["filed"]:
                covers[r["end"]] = {"as_of": r["end"], "reported": float(r["val"]),
                                    "filed": r.get("filed") or ""}
    pts = [covers[k] for k in sorted(covers)]
    _sh._place_on_todays_basis(pts, splits)              # noqa: SLF001
    early = {p["filed"]: p["split_factor"] for p in pts if p.get("basis_note")}

    def factor(r: dict, is_cover: bool) -> float:
        if is_cover and r.get("end") in covers:
            return covers[r["end"]]["split_factor"]
        filed = r.get("filed") or "9999"
        return early.get(filed) or _sh._factor(filed, splits)    # noqa: SLF001

    days = [p["as_of"] for p in pts]

    def units_error(r: dict, val: float) -> float:
        """1,000 or 1,000,000 when an average count is that far below the
        cover counts around it, else 1. The middle one of five is used: one
        cover can have the units wrong too (Fortinet, 2014)."""
        if len(pts) < 3 or val <= 0 or not r.get("start"):
            return 1.0
        i = min(bisect.bisect_left(days, r["end"]), len(pts) - 1)
        near = sorted(p["shares"] for p in pts[max(0, i - 2):i + 3])
        for k in (1e3, 1e6):
            if 0.2 <= near[len(near) // 2] / (val * k) <= 5.0:
                return k
        return 1.0

    changed = False
    out: dict = {}
    for ns, tags in (facts.get("facts") or {}).items():
        out[ns] = dict(tags)
        for tag, ent in tags.items():
            units = dict(ent.get("units") or {})
            for unit, rows in units.items():
                per_share = unit.endswith("/shares")
                if not per_share and unit != "shares":
                    continue
                fixed = []
                for r in rows:
                    f = factor(r, ent is entry)
                    if r.get("val") is not None:
                        if not per_share and tag in CONCEPTS["diluted_shares"][0]:
                            f *= units_error(r, r["val"] * f)
                        if f != 1.0:
                            r = {**r, "val": r["val"] / f if per_share else r["val"] * f}
                            changed = True
                    fixed.append(r)
                units[unit] = fixed
            out[ns][tag] = {**ent, "units": units}
    return {**facts, "facts": out} if changed else facts


def facts_today(symbol: str) -> dict | None:
    """`company_facts` on today's shares: what every per-share figure and
    share count set beside a price is read from. share_history.py and other
    readers that adjust for splits themselves take `company_facts`."""
    facts = company_facts(symbol)
    if not facts:
        return facts
    sym = (symbol or "").upper().strip()
    splits = _split_history(sym)
    with _LOCK:
        hit = _TODAY_MEM.get(sym)
    if hit and hit[0] is facts and hit[1] == splits:
        return hit[2]
    out = on_todays_shares(facts, splits or [])
    if splits is None:
        out = {**out, "_splits_unknown": True}
    with _LOCK:
        _TODAY_MEM[sym] = (facts, splits, out)
        while len(_TODAY_MEM) > _MEM_MAX:
            _TODAY_MEM.pop(next(iter(_TODAY_MEM)))
    return out


def basis_breaks(facts: dict) -> list[dict]:
    """Where this filer's per-share history stops being comparable.

    `_basis_factors` recovers a split when consecutive filings share a period
    to measure it on. Sometimes they do not: Apple's June 2014 seven-for-one
    split sits between two quarterly filings that have no period in common,
    so everything last restated before it is still on the old basis and
    everything after is on today's. Comparing across that line is comparing
    two different shares.

    Detected on the diluted share count, where a split is a clean multiple
    and ordinary issuance is a few percent. A jump that does NOT land on a
    split ratio is left alone — a company that really did double its share
    count has not changed basis, it has diluted, and that is a fact the
    history should keep.
    """
    pts = pit_series(facts, "diluted_shares")
    out = []
    for a, b in zip(pts, pts[1:]):
        va, vb = a.get("value"), b.get("value")
        if not va or not vb or va <= 0:
            continue
        snapped = _snap_split(vb / va)
        if snapped is not None:
            out.append({"at": b["period_end"], "ratio": vb / va,
                        "split": snapped, "from": a["period_end"]})
    return out


def consistent_basis_from(facts: dict) -> dict:
    """The earliest period end from which per-share figures share one basis."""
    breaks = basis_breaks(facts)
    if not breaks:
        return {"from": None, "breaks": [], "reason": ""}
    last = breaks[-1]
    return {"from": last["at"], "breaks": breaks,
            "reason": (f"The share basis changes at {last['at']} — the "
                       f"reported diluted share count steps by a factor of "
                       f"{last['split']:.4g}, which is a stock split this "
                       f"filer's own filings never restated all the way "
                       f"back. Per-share figures before that date are not "
                       f"comparable with the ones after it, so they are left "
                       f"out rather than silently averaged in.")}


def quarters_spanned(dur_days: float) -> int | None:
    """How many fiscal quarters a reporting period covers, or None if it is
    not a whole number of quarters (monthly stubs, transition periods)."""
    if dur_days <= 0:
        return None
    n = round(dur_days / _Q_DAYS)
    if 1 <= n <= _MAX_Q and abs(dur_days - n * _Q_DAYS) <= _Q_TOL:
        return int(n)
    return None


def discrete_quarters(rows: list[dict], aggregate: str = "sum") -> list[dict]:
    """Reduce every reported period to a single fiscal quarter.

    Income-statement concepts already report discrete quarters, so the
    1-quarter facts are used as they are. Cash-flow concepts report
    cumulative year-to-date, so an n-quarter fact minus the (n-1)-quarter
    fact sharing its start date is the quarter that was added. The same
    subtraction recovers the fourth quarter of any company that reports it
    only inside the annual figure.

    Differencing is arithmetic on flows and is switched off for `mean`
    metrics, where a six-month weighted-average share count minus a
    three-month one is not a quarter of anything.
    """
    by_start: dict = {}
    for r in rows:
        n = quarters_spanned(r["dur"])
        if n:
            slot = by_start.setdefault(r["start"], {})
            # A duplicated span keeps the more recently filed row.
            if n not in slot or (r.get("filed") or "") > (slot[n].get("filed") or ""):
                slot[n] = r

    out: dict = {}
    for _start, by_n in by_start.items():
        for n in sorted(by_n):
            r = by_n[n]
            if n == 1:
                out.setdefault(r["end"], {**r, "derived": False})
                continue
            if aggregate != "sum":
                continue
            prev = by_n.get(n - 1)
            if prev is None:
                continue                             # gap: cannot difference
            out.setdefault(r["end"], {
                "start": prev["end"], "end": r["end"],
                "dur": (_d(r["end"]) - _d(prev["end"])).days,
                "val": r["val"] - prev["val"], "form": r.get("form"),
                "filed": r.get("filed"),
                "first_filed": max((r.get("first_filed") or ""),
                                   (prev.get("first_filed") or "")) or None,
                "fy": r.get("fy"), "fp": r.get("fp"),
                "derived": True})
    return sorted(out.values(), key=lambda r: r["end"])


def ttm(quarters: list[dict], as_of: str | None = None,
        aggregate: str = "sum") -> dict | None:
    """Trailing twelve months = the last four CONTIGUOUS quarters.

    The contiguity test is the point. A company that skipped a quarter in the
    dataset (Exxon is missing 2025-09-30 today) would otherwise silently
    produce a "twelve month" figure spanning fifteen months.

    `aggregate` is "sum" for flows (revenue, earnings, cash) and "mean" for
    stock-like quantities. A weighted-average diluted share count is NOT
    additive: adding Microsoft's four quarterly counts would claim it has
    thirty billion shares outstanding instead of seven and a half.
    """
    qs = [q for q in quarters if as_of is None or q["end"] <= as_of]
    if len(qs) < 4:
        return None
    last4 = qs[-4:]
    span = (_d(last4[-1]["end"]) - _d(last4[0]["start"])).days
    if not (330 <= span <= 400):
        return None
    for a, b in zip(last4, last4[1:]):
        if abs((_d(b["start"]) - _d(a["end"])).days) > 7:
            return None
    total = sum(q["val"] for q in last4)
    return {"value": total / 4.0 if aggregate == "mean" else total,
            "period_end": last4[-1]["end"],
            "period_start": last4[0]["start"],
            "filed": max((q["filed"] or "") for q in last4) or None,
            # A twelve-month figure becomes computable when the LAST of its
            # four quarters is first published, not when an annual report
            # later restates the whole set.
            "first_filed": max((q.get("first_filed") or "") for q in last4) or None,
            "quarters": len(last4), "span_days": span,
            "aggregate": aggregate,
            "derived": any(q.get("derived") for q in last4)}


# ── concept selection ───────────────────────────────────────────────────────
#
# Ordered by preference, but preference only breaks ties: the concept with
# the most recent quarterly data wins, then the one with the longest history.
# Measured reason: Robinhood tags revenue under `Revenues`, and its
# `RevenueFromContractWithCustomerExcludingAssessedTax` series died in 2021.

CONCEPTS = {
    "revenue": (["RevenueFromContractWithCustomerExcludingAssessedTax",
                 "Revenues",
                 "RevenueFromContractWithCustomerIncludingAssessedTax",
                 "RevenuesNetOfInterestExpense",
                 "SalesRevenueNet", "SalesRevenueGoodsNet",
                 "SalesRevenueServicesNet"], "USD", "sum"),
    "net_income": (["NetIncomeLoss", "ProfitLoss",
                    "NetIncomeLossAvailableToCommonStockholdersBasic"], "USD", "sum"),
    "eps": (["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted",
             "IncomeLossFromContinuingOperationsPerDilutedShare"],
            "USD/shares", "sum"),
    "diluted_shares": (["WeightedAverageNumberOfDilutedSharesOutstanding",
                        "WeightedAverageNumberOfDilutedSharesOutstandingBasicAndDiluted",
                        "WeightedAverageNumberOfSharesOutstandingBasic"],
                       "shares", "mean"),
    "operating_cash_flow": (["NetCashProvidedByUsedInOperatingActivities",
                             "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
                            "USD", "sum"),
    "capex": (["PaymentsToAcquirePropertyPlantAndEquipment",
               "PaymentsToAcquireProductiveAssets",
               "PaymentsToAcquireOtherProductiveAssets",
               "PaymentsForCapitalImprovements"], "USD", "sum"),

    # ── Phase 2 quality inputs ─────────────────────────────────────────
    # Coverage is genuinely partial and that is the point: measured across
    # twenty tickers, OperatingIncomeLoss is absent for JPMorgan, Realty
    # Income, Robinhood, Exxon, Chevron and Pfizer; share-based compensation
    # is absent for Walmart, Exxon, Chevron and AT&T; Microsoft tags no
    # combined depreciation-and-amortisation figure at all. Each metric is
    # therefore independently optional, with its own reason when missing —
    # never a zero, and never a quality score that pretends it had the input.
    "operating_income": (["OperatingIncomeLoss"], "USD", "sum"),
    "tax_expense": (["IncomeTaxExpenseBenefit"], "USD", "sum"),
    "pretax_income": (
        ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
         "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
         "IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic"], "USD", "sum"),
    "share_based_comp": (["ShareBasedCompensation",
                          "AllocatedShareBasedCompensationExpense"], "USD", "sum"),
    "depreciation_amortization": (["DepreciationDepletionAndAmortization",
                                   "DepreciationAndAmortization",
                                   "DepreciationAmortizationAndAccretionNet",
                                   "Depreciation"], "USD", "sum"),

    # ── Phase 3 ────────────────────────────────────────────────────────
    # Dividends declared per share. Which concept a filer uses varies and
    # changes over time: Apple and Microsoft tag Declared throughout, while
    # Coca-Cola's Declared series stops in 2018 and only CashPaid continues
    # to today. That is exactly what pick_concept's coverage-and-recency
    # selection exists for — a fixed priority list would read Coca-Cola's
    # dividend as of 2018 and call it current.
    "dividends_per_share": (["CommonStockDividendsPerShareDeclared",
                             "CommonStockDividendsPerShareCashPaid"],
                            "USD/shares", "sum"),

    # ── Phase 4 — banks ────────────────────────────────────────────────
    # Measured across fifteen large and regional US banks: net interest
    # income, non-interest income and non-interest expense are tagged by
    # fourteen of the fifteen, and deposit interest expense by thirteen.
    # Net interest MARGIN is tagged by none of them, which is why it is
    # derived below under its own honest name rather than read off a
    # concept that does not exist.
    "net_interest_income": (["InterestIncomeExpenseNet",
                             "InterestIncomeExpenseAfterProvisionForLoanLoss"],
                            "USD", "sum"),
    "noninterest_income": (["NoninterestIncome",
                            "NoninterestIncomeOtherOperatingIncome"],
                           "USD", "sum"),
    "noninterest_expense": (["NoninterestExpense",
                             "OtherNoninterestExpense"], "USD", "sum"),
    "interest_expense_deposits": (["InterestExpenseDeposits",
                                   "InterestExpenseDomesticDeposits"],
                                  "USD", "sum"),
    "net_charge_offs": (
        ["FinancingReceivableAllowanceForCreditLossWriteOffs",
         "FinancingReceivableAllowanceForCreditLossesWriteOffs",
         "AllowanceForLoanAndLeaseLossesWriteOffsNet",
         "AllowanceForLoanAndLeaseLossesWriteOffs"], "USD", "sum"),
    "provision_credit_losses": (
        ["ProvisionForLoanLeaseAndOtherLosses",
         "ProvisionForLoanAndLeaseLosses",
         "ProvisionForDoubtfulAccounts"], "USD", "sum"),

    # ── Phase 4 — property trusts ──────────────────────────────────────
    # Funds from operations is NOT tagged by any of the twenty property
    # trusts measured — not one filer publishes `FundsFromOperations` in
    # XBRL. It is therefore reconstructed in reit_model.py from these
    # filed components under the NAREIT definition, and labelled as a
    # reconstruction everywhere it appears.
    "net_income_common": (["NetIncomeLossAvailableToCommonStockholdersBasic"],
                          "USD", "sum"),
    "real_estate_depreciation": (
        ["RealEstateInvestmentPropertyDepreciation",
         "DepreciationAndAmortization",
         "DepreciationDepletionAndAmortization",
         "DepreciationAmortizationAndAccretionNet",
         "Depreciation",
         "OtherDepreciationAndAmortization"], "USD", "sum"),
    # Ordered widest-first and read under STRICT_PRIORITY below, because a
    # trust that tags both a property-only gain and an all-asset gain is
    # describing two different scopes rather than the same one twice.
    # Adding the last three concepts moved Digital Realty's reconstruction
    # from $9.45 to $7.41 a share against a published figure near $7.00, and
    # Boston Properties' from $8.40 to $7.23 against a published $6.80.
    "gain_on_sale_real_estate": (
        ["GainLossOnSaleOfProperties",
         "GainsLossesOnSalesOfInvestmentRealEstate",
         "GainLossOnDispositionOfRealEstate",
         "GainLossOnSaleOfPropertiesNetOfApplicableIncomeTaxes",
         "GainLossOnDispositionOfAssets1",
         "GainLossOnDispositionOfAssets",
         "GainLossOnSaleOfPropertyPlantEquipment",
         "GainLossOnSalesOfAssetsAndAssetImpairmentCharges"], "USD", "sum"),
    "real_estate_impairment": (
        ["ImpairmentOfRealEstate", "AssetImpairmentCharges",
         "TangibleAssetImpairmentCharges"], "USD", "sum"),
    "preferred_dividends": (
        ["PreferredStockDividendsIncomeStatementImpact",
         "DividendsPreferredStock",
         "PreferredStockDividendsAndOtherAdjustments"], "USD", "sum"),

    # ── Phase 5 — insurers ─────────────────────────────────────────────
    # Measured across thirty-six US insurers spanning property-casualty,
    # life, health, reinsurance and multiline. Premiums earned and claims
    # incurred are tagged by all thirty-six; reserves by thirty-four; net
    # investment income by thirty-three. What is NOT there is the expense
    # side: only five tag `OtherUnderwritingExpense`, which is why the
    # expense ratio — and with it the combined ratio — is refused for most
    # insurers rather than assembled out of whatever cost line happens to
    # be tagged. See insurance_model.py.
    "premiums_earned": (["PremiumsEarnedNet",
                         "PremiumsEarnedNetPropertyAndCasualty",
                         "PremiumsEarnedNetLife"], "USD", "sum"),
    "premiums_written": (["PremiumsWrittenNet", "PremiumsWrittenGross"],
                         "USD", "sum"),
    "losses_incurred": (["PolicyholderBenefitsAndClaimsIncurredNet",
                         "IncurredClaimsPropertyCasualtyAndLiability",
                         "PolicyholderBenefitsAndClaimsIncurredHealthCare"],
                        "USD", "sum"),
    "policy_acquisition_amortization": (
        ["DeferredPolicyAcquisitionCostAmortizationExpense",
         "DeferredPolicyAcquisitionCostsAndPresentValueOfFutureProfitsAmortization1"],
        "USD", "sum"),
    "other_underwriting_expense": (["OtherUnderwritingExpense"], "USD", "sum"),
    "net_investment_income": (["NetInvestmentIncome",
                               "GrossInvestmentIncomeOperating"],
                              "USD", "sum"),
    # Negative means reserves set aside in earlier years turned out to be
    # more than enough and were released; positive means they were not.
    "prior_year_reserve_development": (
        ["SupplementalInformationForPropertyCasualtyInsuranceUnderwritersPriorYearClaimsAndClaimsAdjustmentExpense",
         "LiabilityForUnpaidClaimsAndClaimsAdjustmentExpenseIncurredClaimsPriorYears"],
        "USD", "sum"),

    # ── Phase 5 — brokers ──────────────────────────────────────────────
    # Measured across twenty-four broker-dealers, exchanges and asset
    # managers. Employee compensation is tagged by twenty of them under
    # `LaborAndRelatedExpense`; commissions, principal transactions and
    # investment banking are each tagged by a handful, and are read as
    # EVIDENCE THAT THE FILER IS A BROKER as much as for their own sake.
    "brokerage_commissions": (["BrokerageCommissionsRevenue",
                               "CommissionsRevenue"], "USD", "sum"),
    "principal_transactions": (["PrincipalTransactionsRevenue"], "USD", "sum"),
    "investment_banking_revenue": (["InvestmentBankingRevenue"], "USD", "sum"),
    "compensation_expense": (["LaborAndRelatedExpense",
                              "EmployeeBenefitsAndShareBasedCompensation"],
                             "USD", "sum"),
    "interest_income_gross": (["InterestAndDividendIncomeOperating",
                               "InterestIncomeOperating",
                               "InvestmentIncomeInterest"], "USD", "sum"),
    # Phase 6 — what a financial company actually EARNS from, which is how
    # an exchange is told from a broker and an asset manager from both. An
    # industry code cannot do it: 6211 holds Schwab, Goldman Sachs and
    # BlackRock, and 6200 holds LPL Financial and the CME.
    "investment_advisory_fees": (["InvestmentAdvisoryManagementAndAdministrativeFee",
                                  "InvestmentAdvisoryFees",
                                  "AssetManagementFees",
                                  "ManagementFeeRevenue"], "USD", "sum"),
    "market_data_revenue": (["MarketDataRevenue"], "USD", "sum"),
    "clearing_fees_revenue": (["ClearingFeesRevenue"], "USD", "sum"),
    # Kept separate from principal_transactions on purpose: this is the
    # market maker's tag, and adding it to the Phase 5 broker evidence list
    # would change who that gate admits. Routing uses it, nothing else does.
    "trading_gains": (["TradingGainsLosses"], "USD", "sum"),
}

# Balance-sheet facts. These are INSTANTS — a value at a date, with no
# start — so they are read by their own path rather than the duration
# machinery above, and never summed or differenced.
INSTANT_CONCEPTS = {
    "equity": ["StockholdersEquity",
               "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue",
             "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
    # When it was last tagged, not how much is owed: that takes several
    # concepts read off one balance sheet (`balance_sheets`, v5.51).
    "long_term_debt": ["LongTermDebtNoncurrent", "LongTermDebt",
                       "LongTermDebtAndCapitalLeaseObligations",
                       "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities"],
    "assets": ["Assets"],

    # ── Phase 4 ────────────────────────────────────────────────────────
    # Goodwill and other intangibles come off tangible book; preferred
    # equity comes off common equity. Every one of these is optional and
    # reported as N/A with its reason when absent — Bank of America tags
    # no preferred-equity concept at all, and the honest consequence is
    # that its tangible book value is refused rather than overstated by
    # treating its preferred stock as zero.
    "goodwill": ["Goodwill"],
    # Property held to let or to sell, not the office a company sits in.
    "investment_property": ["RealEstateInvestmentPropertyNet",
                            "RealEstateInvestmentPropertyAtCost",
                            "RealEstateInvestments"],
    "intangible_assets": ["IntangibleAssetsNetExcludingGoodwill",
                          "FiniteLivedIntangibleAssetsNet"],
    "preferred_equity": ["PreferredStockLiquidationPreferenceValue",
                         "PreferredStockValue",
                         "PreferredStockValueOutstanding"],
    "deposits": ["Deposits", "InterestBearingDepositLiabilities"],
    "loans": ["FinancingReceivableExcludingAccruedInterestBeforeAllowanceForCreditLoss",
              "LoansAndLeasesReceivableNetReportedAmount",
              "LoansAndLeasesReceivableNetOfDeferredIncome",
              "NotesReceivableGross"],
    "nonaccrual_loans": [
        "FinancingReceivableExcludingAccruedInterestNonaccrualStatus",
        "FinancingReceivableRecordedInvestmentNonaccrualStatus",
        "NotesReceivableGrossNonaccrualStatus"],

    # ── Phase 5 ────────────────────────────────────────────────────────
    # Insurance reserves and the investment portfolio that backs them; the
    # customer receivables and segregated cash that mark a filer out as an
    # actual broker-dealer rather than an asset manager sharing its
    # industry code.
    "insurance_reserves": [
        "LiabilityForClaimsAndClaimsAdjustmentExpense",
        "LiabilityForUnpaidClaimsAndClaimsAdjustmentExpenseNet",
        "LiabilityForClaimsAndClaimsAdjustmentExpensePropertyCasualtyLiability"],
    "investments": ["Investments",
                    "AvailableForSaleSecuritiesDebtSecurities",
                    "DebtSecuritiesAvailableForSaleExcludingAccruedInterest"],
    # Phase 6, and deliberately separate from future_policy_benefits so the
    # Phase 5 insurer model is untouched: what a life or annuity writer owes
    # its policyholders, under the concepts filers actually still tag today.
    # Apollo tags PolicyholderContractDeposits and Ameriprise tags
    # PolicyholderFunds; Ameriprise's future-policy-benefit series stopped in
    # 2013. Routing reads this to see an annuity business inside a company
    # whose industry code says asset manager.
    "policyholder_liabilities": [
        "PolicyholderContractDeposits",
        "PolicyholderFunds",
        "LiabilityForFuturePolicyBenefits",
        "LiabilityForFuturePolicyBenefitsAndUnpaidClaimsAndClaimsAdjustmentExpense",
    ],
    "future_policy_benefits": [
        "LiabilityForFuturePolicyBenefitsAndUnpaidClaimsAndClaimsAdjustmentExpense",
        "LiabilityForFuturePolicyBenefit",
        "PolicyholderContractDeposits",
        "PolicyholderAccountBalance"],
    "customer_receivables": ["ReceivablesFromCustomers",
                             "BrokerageReceivablesNet"],
    "segregated_cash": [
        "CashAndSecuritiesSegregatedUnderFederalAndOtherRegulations",
        "CashAndSecuritiesSegregatedUnderSecuritiesExchangeCommissionRegulation",
        "CashSegregatedUnderFederalAndOtherRegulations",
        "CashSegregatedUnderOtherRegulations"],
}

# Instants reported as a RATIO rather than in dollars. Same reader, a
# different unit — a capital ratio filed as 0.118 is not eleven cents.
INSTANT_RATIO_CONCEPTS = {
    "capital_ratio": ["CommonEquityTierOneCapitalToRiskWeightedAssets",
                      "BankingRegulatoryCommonEquityTier1CapitalToRiskWeightedAssetsRatio",
                      "TierOneRiskBasedCapitalToRiskWeightedAssets",
                      "CapitalToRiskWeightedAssets"],
}

# Tier one and COMMON EQUITY tier one are different ratios — tier one
# includes preferred stock, common equity tier one does not — so whichever
# the filer actually tagged is named on screen rather than all of them
# being called the same thing.
INSTANT_RATIO_LABELS = {
    "CommonEquityTierOneCapitalToRiskWeightedAssets":
        "Common equity tier one capital ratio",
    "BankingRegulatoryCommonEquityTier1CapitalToRiskWeightedAssetsRatio":
        "Common equity tier one capital ratio",
    "TierOneRiskBasedCapitalToRiskWeightedAssets":
        "Tier one capital ratio",
    "CapitalToRiskWeightedAssets": "Total capital ratio",
}

INSTANT_RATIO_BASIS = {
    "capital_ratio": "Regulatory capital as a share of risk-weighted "
                     "assets, at the latest reported date",
}

INSTANT_BASIS = {
    "equity": "Shareholders' equity at the latest reported balance-sheet date",
    "cash": "Cash and cash equivalents at the latest reported balance-sheet date",
    "long_term_debt": "Long-term borrowings at the latest balance-sheet date",
    "assets": "Total assets at the latest reported balance-sheet date",
    "goodwill": "Goodwill carried at the latest reported balance-sheet date",
    "investment_property": "Investment property at the latest reported "
                           "balance-sheet date",
    "intangible_assets": "Intangible assets other than goodwill, at the "
                         "latest reported balance-sheet date",
    "preferred_equity": "Preferred stock at the latest reported "
                        "balance-sheet date",
    "deposits": "Customer deposits at the latest reported balance-sheet date",
    "loans": "Loans and leases outstanding before the credit-loss allowance, "
             "at the latest reported balance-sheet date",
    "nonaccrual_loans": "Loans on non-accrual status at the latest reported "
                        "balance-sheet date",
    "insurance_reserves": "Liability held for claims already incurred and the "
                          "cost of settling them, at the latest reported "
                          "balance-sheet date",
    "investments": "The investment portfolio at the latest reported "
                   "balance-sheet date",
    "policyholder_liabilities": "What the company owes its policyholders — "
                                "annuity account balances, policyholder funds "
                                "and future policy benefits — at the latest "
                                "reported balance-sheet date",
    "future_policy_benefits": "Liability held for benefits promised under "
                              "policies still in force, at the latest "
                              "reported balance-sheet date",
    "customer_receivables": "Amounts owed by customers — chiefly margin "
                            "lending — at the latest reported balance-sheet "
                            "date",
    "segregated_cash": "Cash and securities held apart from the firm's own "
                       "money for the benefit of customers, as the SEC's "
                       "customer-protection rule requires, at the latest "
                       "reported balance-sheet date",
}


# Balance-sheet metrics whose alternative concepts differ in SCOPE rather
# than being synonyms — the instant-fact twin of STRICT_PRIORITY above.
#
# `StockholdersEquity` is the parent company's shareholders' equity;
# `StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest`
# adds equity that belongs to somebody else. Both are usually filed on the
# same date, so the old coverage tie-break picked whichever had been tagged
# for longer — and that was the wrong one for twenty-two of the fifty-three
# filers measured. Interactive Brokers' book value came out 73% too high,
# American Tower's 65%, Simon Property Group's 21%: in each case the public
# company owns a slice of a partnership and the rest was being credited to
# its shareholders. The same applies to total versus component borrowings,
# to total versus finite-lived intangibles, and to cash with and without
# restricted balances. For these, the list order is a statement about scope and
# outranks coverage; recency still comes first, so a filer that stops
# tagging its preferred concept still falls back cleanly.
STRICT_INSTANT_PRIORITY = frozenset({
    "equity", "preferred_equity", "loans", "cash",
    "long_term_debt", "intangible_assets",
    "insurance_reserves", "investments", "future_policy_benefits",
    "policyholder_liabilities",
})

# Human-readable basis shown next to every number in the UI.
BASIS = {
    "net_interest_income": "Net interest income, trailing twelve months, "
                           "as reported to the SEC",
    "noninterest_income": "Fee and other non-interest income, trailing "
                          "twelve months",
    "noninterest_expense": "Non-interest operating expense, trailing "
                           "twelve months",
    "interest_expense_deposits": "Interest paid on deposits, trailing "
                                 "twelve months",
    "net_charge_offs": "Loans written off net of recoveries, trailing "
                       "twelve months",
    "provision_credit_losses": "Provision charged for expected credit "
                               "losses, trailing twelve months",
    "net_income_common": "GAAP net income available to common shareholders, "
                         "trailing twelve months",
    "real_estate_depreciation": "Depreciation and amortisation, trailing "
                                "twelve months, as reported to the SEC",
    "gain_on_sale_real_estate": "Gains on property sales, trailing twelve "
                                "months, as reported to the SEC",
    "real_estate_impairment": "Impairment charges, trailing twelve months",
    "preferred_dividends": "Preferred dividends, trailing twelve months",
    "revenue": "GAAP trailing twelve months, as reported to the SEC",
    "net_income": "GAAP trailing twelve months, as reported to the SEC",
    "eps": "GAAP diluted, trailing twelve months, as reported to the SEC",
    "diluted_shares": "Average weighted-average diluted shares over the "
                      "trailing twelve months",
    "operating_cash_flow": "GAAP trailing twelve months, as reported to the SEC",
    "capex": "GAAP trailing twelve months, as reported to the SEC",
    "operating_income": "GAAP operating income, trailing twelve months",
    "tax_expense": "GAAP income tax expense, trailing twelve months",
    "pretax_income": "GAAP pre-tax income, trailing twelve months",
    "share_based_comp": "Share-based compensation expense, trailing twelve months",
    "depreciation_amortization": "Depreciation and amortisation, trailing twelve months",
    "dividends_per_share": "Dividends per common share declared, trailing "
                           "twelve months, as reported to the SEC",
    "premiums_earned": "Net premiums earned, trailing twelve months, as "
                       "reported to the SEC",
    "premiums_written": "Net premiums written, trailing twelve months",
    "losses_incurred": "Claims and policyholder benefits incurred net of "
                       "reinsurance, trailing twelve months",
    "policy_acquisition_amortization": "Amortisation of deferred policy "
                                       "acquisition costs, trailing twelve "
                                       "months",
    "other_underwriting_expense": "Other underwriting expense, trailing "
                                  "twelve months",
    "net_investment_income": "Income earned on the investment portfolio, "
                             "trailing twelve months",
    "prior_year_reserve_development": "Change during the last twelve months "
                                      "in the reserves held for claims from "
                                      "earlier years. Negative means those "
                                      "reserves proved more than enough and "
                                      "were released; positive means they "
                                      "did not.",
    "brokerage_commissions": "Commissions earned on customer trades, "
                             "trailing twelve months",
    "principal_transactions": "Gains on trading the firm's own positions, "
                              "trailing twelve months",
    "investment_banking_revenue": "Underwriting and advisory revenue, "
                                  "trailing twelve months",
    "compensation_expense": "Employee compensation and benefits, trailing "
                            "twelve months",
    "interest_income_gross": "Interest and dividend income before funding "
                             "costs, trailing twelve months",
    "investment_advisory_fees": "Fees for managing or advising on other "
                                "people's money, trailing twelve months",
    "market_data_revenue": "Revenue from selling price and trading data, "
                           "trailing twelve months",
    "clearing_fees_revenue": "Revenue from clearing and settling trades, "
                             "trailing twelve months",
    "trading_gains": "Gains and losses from trading as principal, trailing "
                     "twelve months",
}


# Metrics whose alternative concepts differ in SCOPE rather than being
# synonyms, so the list order is a statement about which is the wider
# measure and must outrank how many quarters each one happens to cover.
#
# Citigroup tags both `NoninterestExpense` (48 quarters, the total) and
# `OtherNoninterestExpense` (70 quarters, one line inside it) and both end
# on the same date, so coverage alone picked the component and read
# Citigroup's cost of running the bank as seven percent of its revenue
# rather than sixty-five. For a synonym list — the Phase 1 and Phase 2
# metrics, where every alternative names the same thing — longer coverage
# is still the better tie-break and nothing changes.
STRICT_PRIORITY = frozenset({
    "noninterest_expense", "noninterest_income", "real_estate_depreciation",
    "provision_credit_losses", "net_interest_income",
    "gain_on_sale_real_estate", "real_estate_impairment",
    # Phase 5. Same reasoning: `PremiumsEarnedNet` is the consolidated
    # figure and `PremiumsEarnedNetPropertyAndCasualty` is one segment of
    # it; `PolicyholderBenefitsAndClaimsIncurredNet` is all claims and
    # `IncurredClaimsPropertyCasualtyAndLiability` is the property-casualty
    # part. Allstate tags a property-casualty premium series that stopped in
    # 2018 alongside an all-claims series that runs to today, and reading
    # one against the other put its loss ratio at 123%.
    "premiums_earned", "losses_incurred", "premiums_written",
    "policy_acquisition_amortization", "net_investment_income",
    "prior_year_reserve_development", "compensation_expense",
    "brokerage_commissions", "interest_income_gross",
})


def pick_concept(gaap: dict, metric: str) -> tuple[str, str, list[dict]] | None:
    """(concept, unit, discrete quarterly series) for a metric, or None.

    The most recently reported concept wins. Ties are broken by coverage, or
    by list order for the metrics named in `STRICT_PRIORITY` above.
    """
    names, unit, agg = CONCEPTS[metric]
    strict = metric in STRICT_PRIORITY
    best = None
    for rank, name in enumerate(names):
        entry = gaap.get(name)
        if not entry or unit not in (entry.get("units") or {}):
            continue
        qs = discrete_quarters(latest_filed(entry, unit), aggregate=agg)
        if not qs:
            continue
        score = ((qs[-1]["end"], -rank, len(qs)) if strict
                 else (qs[-1]["end"], len(qs), -rank))
        if best is None or score > best[0]:
            best = (score, name, unit, qs)
    return (best[1], best[2], best[3]) if best else None


# ── filer eligibility ───────────────────────────────────────────────────────

def _currency_of(facts: dict) -> str | None:
    """Reporting currency of a non-US-GAAP filer, read off its own units."""
    for taxo in ("ifrs-full",):
        for entry in (facts.get("facts", {}).get(taxo) or {}).values():
            for unit in (entry.get("units") or {}):
                cur = unit.split("/")[0]
                if len(cur) == 3 and cur.isalpha():
                    return cur.upper()
    return None


def eligibility(facts: dict | None) -> dict:
    """Can this filer's numbers be used at all? {'ok': bool, 'reason': str}."""
    if not facts:
        return {"ok": False,
                "reason": "No SEC filer record for this symbol — funds, ETFs "
                          "and most foreign tickers do not file with EDGAR."}
    gaap = facts.get("facts", {}).get("us-gaap") or {}
    if not gaap:
        cur = _currency_of(facts)
        if cur:
            return {"ok": False,
                    "reason": f"Files under IFRS in {cur}. The ADR-to-ordinary "
                              f"share ratio and the exchange rate are not in the "
                              f"filings, so per-share figures cannot be lined up "
                              f"against a US dollar share price."}
        return {"ok": False,
                "reason": "This filer reports no US GAAP figures to the SEC."}
    return {"ok": True, "reason": ""}


# ── the public read ─────────────────────────────────────────────────────────

def _na(reason: str) -> dict:
    return {"value": None, "reason": reason}


def _annual_fact(gaap: dict, name: str, as_of: str | None) -> dict | None:
    """The most recent full-year fact for a metric, used as-is."""
    names, unit, _agg = CONCEPTS[name]
    best = None
    for concept in names:
        entry = gaap.get(concept)
        if not entry or unit not in (entry.get("units") or {}):
            continue
        for r in latest_filed(entry, unit):
            if quarters_spanned(r["dur"]) != 4:
                continue
            if as_of is not None and r["end"] > as_of:
                continue
            if best is None or r["end"] > best["end"]:
                best = r
    if not best:
        return None
    return {"value": best["val"], "period_end": best["end"],
            "period_start": best["start"], "filed": best.get("filed"),
            "quarters": 4, "span_days": best["dur"], "aggregate": "annual",
            "derived": False}


# How far a figure may end before the newest report it is read beside. An average share count is often stated only in the annual report,
# which is 280 days behind by the third quarter; anything past that is a tag
# the filer has stopped using.
_METRIC_MAX_LAG = 300.0

_EVERY_REPORT = ("Assets", "LiabilitiesAndStockholdersEquity", "StockholdersEquity",
                 "NetIncomeLoss", "ProfitLoss")


def _last_report(facts: dict) -> str:
    """The newest period end of the figures every 10-Q and 10-K carries."""
    gaap = facts.get("facts", {}).get("us-gaap") or {}
    return max((r.get("end") or "" for name in _EVERY_REPORT
                for rows in ((gaap.get(name) or {}).get("units") or {}).values()
                for r in rows), default="")


def _long_ago(facts: dict, end: str, as_of: str | None = None) -> str:
    """The date of the report a figure dated `end` is too old to stand beside
    (the newest one, or the newest by `as_of`), or "" when it is current."""
    newest = _last_report(facts)
    ref = min(as_of, newest) if as_of and newest else (as_of or newest)
    return ref if (_days_between(end, ref) or 0.0) > _METRIC_MAX_LAG else ""


def metric(facts: dict, name: str, as_of: str | None = None) -> dict:
    """One trailing-twelve-month metric with its full provenance, or an
    explicit N/A carrying the reason it could not be built.

    A figure the filer stopped tagging is N/A, not its last value (v5.51):
    KLA's operating income was still the one for March 2015 and Oracle's
    pre-tax income August 2018, each divided into today's figures."""
    out = _metric(facts, name, as_of)
    if out.get("value") is None:
        return out
    since = _long_ago(facts, out["period_end"], as_of)
    if since:
        return _na(f"This company last reported that figure for the twelve "
                   f"months to {out['period_end']}. Its reports since then, up "
                   f"to {since}, do not carry it, so there is no current one.")
    return out


def _metric(facts: dict, name: str, as_of: str | None = None) -> dict:
    gaap = facts.get("facts", {}).get("us-gaap") or {}
    agg = CONCEPTS[name][2]
    got = pick_concept(gaap, name)
    if not got and agg == "mean":
        # A filer that states a weighted-average share count only for the
        # full year has no quarters to pick from, but the twelve-month
        # average is right there and needs no reconstruction.
        annual = _annual_fact(gaap, name, as_of)
        if annual:
            return _metric_out(name, CONCEPTS[name][0][0], CONCEPTS[name][1],
                               annual)
    if not got:
        if any(c in gaap for c in CONCEPTS[name][0]):
            # The concept is there, it just never appears over a quarter.
            # Foreign private issuers on Form 20-F (Alibaba) report once a
            # year, and a trailing-twelve-month figure needs quarters.
            return _na("This company reports that figure only once a year, "
                       "so there are no quarterly numbers to build a "
                       "trailing-twelve-month figure from.")
        return _na("This company does not report that figure to the SEC.")
    concept, unit, qs = got
    t = ttm(qs, as_of=as_of, aggregate=agg)
    if not t and agg == "mean":
        # A filer that reports a weighted-average share count only for the
        # full year states the twelve-month average outright — no quarters
        # needed, and no differencing that would corrupt an average.
        t = _annual_fact(gaap, name, as_of)
    if not t:
        have = len([q for q in qs if as_of is None or q["end"] <= as_of])
        if have < 4:
            return _na(f"Only {have} quarter{'s' if have != 1 else ''} of "
                       f"{concept} are on file — a trailing-twelve-month "
                       f"figure needs four.")
        return _na("The four most recent quarters on file do not form a "
                   "continuous year (a period is missing or restated), so no "
                   "trailing-twelve-month figure can be built from them.")
    return _metric_out(name, concept, unit, t)


def _metric_out(name: str, concept: str, unit: str, t: dict) -> dict:
    return {"value": t["value"], "concept": concept, "unit": unit,
            "period_end": t["period_end"], "period_start": t["period_start"],
            "filed": t["filed"], "quarters_used": t["quarters"],
            "derived": t["derived"], "basis": BASIS[name],
            "source": "SEC EDGAR Company Facts (XBRL)",
            "reason": ""}


def ttm_series(facts: dict, name: str) -> list[dict]:
    """Every trailing-twelve-month point this company's history supports,
    each stamped with the date the market first learned it (`filed`).

    Plotting at `filed` rather than `period_end` is what keeps a chart free
    of lookahead: a quarter that ended in March was not knowable until it was
    filed in May.
    """
    gaap = facts.get("facts", {}).get("us-gaap") or {}
    got = pick_concept(gaap, name)
    if not got:
        return []
    _concept, _unit, qs = got
    agg = CONCEPTS[name][2]
    out = []
    for i in range(3, len(qs)):
        t = ttm(qs[: i + 1], aggregate=agg)
        if t and t["period_end"] == qs[i]["end"]:
            out.append({"period_end": t["period_end"], "filed": t["filed"],
                        "first_filed": t.get("first_filed"),
                        "value": t["value"]})
    return out


def pit_series(facts: dict, name: str) -> list[dict]:
    """Point-in-time values for a STOCK-like metric, one per report.

    Trailing-twelve-month aggregation is wrong for a weighted-average share
    count, and requiring four contiguous quarters is worse: Apple reports no
    separate fourth-quarter share count at all — it appears only inside the
    annual figure — so the contiguity rule empties the series for one of the
    most-viewed companies in the app.

    This returns each reported period's own value instead: every discrete
    quarter, plus the annual figures for the periods no quarter covers, each
    dated at the filing that first stated it.
    """
    gaap = facts.get("facts", {}).get("us-gaap") or {}
    got = pick_concept(gaap, name)
    out: dict = {}
    if got:
        for q in got[2]:
            out[q["end"]] = {"period_end": q["end"], "value": q["val"],
                             "first_filed": q.get("first_filed") or q.get("filed"),
                             "filed": q.get("filed"), "span": "quarter"}
    names, unit, _agg = CONCEPTS[name]
    for concept in names:
        entry = gaap.get(concept)
        if not entry or unit not in (entry.get("units") or {}):
            continue
        for r in latest_filed(entry, unit):
            if quarters_spanned(r["dur"]) == 4 and r["end"] not in out:
                out[r["end"]] = {"period_end": r["end"], "value": r["val"],
                                 "first_filed": r.get("first_filed") or r.get("filed"),
                                 "filed": r.get("filed"), "span": "year"}
    return sorted(out.values(), key=lambda r: r["period_end"])


def quarterly(facts: dict, name: str) -> list[dict]:
    """Discrete quarterly series for a metric (used by the EPS bridge)."""
    gaap = facts.get("facts", {}).get("us-gaap") or {}
    got = pick_concept(gaap, name)
    return got[2] if got else []


# ── balance-sheet (instant) facts ───────────────────────────────────────────
#
# An instant fact is a value AT a date: total debt on March 31st, not debt
# earned during March. They carry `end` and no `start`, are never summed and
# never differenced, and the newest filing still wins each date so a
# restatement is picked up the same way it is for flows.

def instant_series(entry: dict, unit: str = "USD") -> list[dict]:
    rows = (entry or {}).get("units", {}).get(unit, [])
    best: dict = {}
    first: dict = {}
    for r in rows:
        end = r.get("end")
        if r.get("start") or not end or r.get("val") is None:
            continue
        prev = best.get(end)
        if prev is None or (r.get("filed") or "") > (prev.get("filed") or ""):
            best[end] = r
        f = r.get("filed") or ""
        if f and (end not in first or f < first[end]):
            first[end] = f
    out = [{"end": end, "val": float(r["val"]), "form": r.get("form"),
            "filed": r.get("filed"), "first_filed": first.get(end) or r.get("filed")}
           for end, r in best.items()]
    out.sort(key=lambda r: r["end"])
    return out


def instant_pick(facts: dict, name: str,
                 as_of: str | None = None) -> tuple[str, list[dict]] | None:
    """(concept, full dated series) for a balance-sheet metric, or None.

    The most recently reported concept wins. Ties are broken by list order
    for the metrics named in `STRICT_INSTANT_PRIORITY`, where the order is a
    statement about scope, and by coverage for the rest, where the
    alternatives are synonyms. Every reader of a balance-sheet series goes
    through here, so a per-share figure and the ratio built on it can never
    end up reading two different concepts.

    None too when the newest reading is long before the newest report
    (v5.51, `_METRIC_MAX_LAG`): Wells Fargo's loans last came under these tags
    in June 2022, and stood against this year's deposits.
    """
    gaap = facts.get("facts", {}).get("us-gaap") or {}
    strict = name in STRICT_INSTANT_PRIORITY
    best = None
    for rank, concept in enumerate(INSTANT_CONCEPTS[name]):
        entry = gaap.get(concept)
        if not entry:
            continue
        rows = [r for r in instant_series(entry)
                if as_of is None or r["end"] <= as_of]
        if not rows:
            continue
        score = ((rows[-1]["end"], -rank, len(rows)) if strict
                 else (rows[-1]["end"], len(rows), -rank))
        if best is None or score > best[0]:
            best = (score, concept, rows)
    if not best or _long_ago(facts, best[2][-1]["end"], as_of):
        return None
    return best[1], best[2]


def instant(facts: dict, name: str, as_of: str | None = None) -> dict:
    """The latest balance-sheet value for a metric, with provenance."""
    best = instant_pick(facts, name, as_of)
    if not best:
        return _na("This company does not report that balance-sheet figure "
                   "to the SEC in a machine-readable form, or no longer does.")
    concept, rows = best
    last = rows[-1]
    return {"value": last["val"], "concept": concept, "unit": "USD",
            "as_of": last["end"], "filed": last.get("filed"),
            "first_filed": last.get("first_filed"),
            "points": len(rows), "basis": INSTANT_BASIS[name],
            "source": "SEC EDGAR Company Facts (XBRL)", "reason": ""}


def instant_ratio(facts: dict, name: str, as_of: str | None = None) -> dict:
    """The latest reported value of a balance-sheet RATIO, as a percent.

    Filers are inconsistent about the unit: some tag a capital ratio in the
    `pure` unit as 0.118 and others in `percent` as 11.8. Both are read, and
    a `pure` value above 1.5 is treated as already being a percentage —
    no bank has ever held eleven times its risk-weighted assets in common
    equity, so the reading is unambiguous.
    """
    gaap = facts.get("facts", {}).get("us-gaap") or {}
    best = None
    for rank, concept in enumerate(INSTANT_RATIO_CONCEPTS[name]):
        entry = gaap.get(concept)
        if not entry:
            continue
        for unit in ("pure", "percent"):
            rows = [r for r in instant_series(entry, unit)
                    if as_of is None or r["end"] <= as_of]
            if not rows:
                continue
            score = (rows[-1]["end"], len(rows), -rank)
            if best is None or score > best[0]:
                best = (score, concept, unit, rows)
    if not best:
        return _na("This company does not report that ratio to the SEC in a "
                   "machine-readable form.")
    _score, concept, unit, rows = best
    last = rows[-1]
    val = last["val"]
    pct = val if (unit == "percent" or val > 1.5) else val * 100.0
    return {"value": pct, "concept": concept, "unit": "percent",
            "label": INSTANT_RATIO_LABELS.get(concept, name),
            "as_of": last["end"], "filed": last.get("filed"),
            "points": len(rows), "basis": INSTANT_RATIO_BASIS[name],
            "source": "SEC EDGAR Company Facts (XBRL)", "reason": ""}


def net_income_to_common(facts: dict, as_of: str | None = None) -> dict:
    """Profit belonging to the ordinary shareholder, or the closest the
    filings get to it.

    Two concepts describe this and neither is reliable alone.
    `NetIncomeLossAvailableToCommonStockholdersBasic` is the right numerator
    for a return on common equity — it is after preferred dividends and after
    the slice belonging to non-controlling interests — and LPL Financial's
    series stopped in 2012, so reading it blind put LPL's return on equity at
    2.8% against a real 18.6%. `NetIncomeLoss` is current far more often.

    So: whichever is CURRENT wins, and where both are equally current the
    common figure wins, because it is the one that matches the denominator.
    """
    common = metric(facts, "net_income_common", as_of)
    total = metric(facts, "net_income", as_of)
    c_end = common.get("period_end") or ""
    t_end = total.get("period_end") or ""
    if common.get("value") is not None and c_end >= t_end:
        return {**common, "attributable_to": "common shareholders"}
    if total.get("value") is not None:
        note = ""
        if common.get("value") is None:
            common = _metric(facts, "net_income_common", as_of)
            c_end = common.get("period_end") or ""
        if common.get("value") is not None:
            note = (f" This filer's net-income-to-common series stops at "
                    f"{c_end}, so the figure used is total net income to "
                    f"{t_end} instead. Where the company has preferred stock "
                    f"or minority interests, that is more than the ordinary "
                    f"shareholder's share.")
        return {**total, "attributable_to": "the company as a whole",
                "basis": (total.get("basis") or "") + note}
    return common if common.get("reason") else total


# How far behind the filer's own newest fact a preferred-stock reading may
# be and still describe today's balance sheet. Progressive redeemed its
# preferred in 2025 and its old readings must not go on being deducted.
_PREF_MAX_LAG = 400.0


def total_equity(facts: dict, as_of: str | None = None) -> dict:
    """All the equity on the balance sheet, non-controlling interests
    included.

    This is the RIGHT denominator for a leverage ratio and the WRONG one for
    book value per share, and the difference is not small. Interactive
    Brokers consolidates a group whose public company owns about a quarter of
    it: dividing consolidated assets by the public company's own equity puts
    its leverage at 42 times when the group is levered about 14. Book value
    per share uses `instant(facts, "equity")` — the parent's own equity —
    because those are the shares being valued.
    """
    gaap = facts.get("facts", {}).get("us-gaap") or {}
    for concept in ("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
                    "StockholdersEquity"):
        entry = gaap.get(concept)
        if not entry:
            continue
        rows = [r for r in instant_series(entry)
                if as_of is None or r["end"] <= as_of]
        if not rows:
            continue
        lag = _days_between(rows[-1]["end"], as_of or _newest_period(facts))
        if lag is not None and lag > _PREF_MAX_LAG:
            continue
        return {"value": rows[-1]["val"], "concept": concept, "unit": "USD",
                "as_of": rows[-1]["end"], "filed": rows[-1].get("filed"),
                "points": len(rows),
                "basis": ("All equity on the balance sheet at the latest "
                          "reported date, including the part belonging to "
                          "non-controlling interests"),
                "source": "SEC EDGAR Company Facts (XBRL)", "reason": ""}
    return _na("Total equity is not reported in a machine-readable form.")


def preferred_equity_series(facts: dict) -> dict:
    """{period end: the preferred-stock claim on that date}.

    Filers tag preferred stock under three concepts that mean different
    things. `PreferredStockLiquidationPreferenceValue` is what the preferred
    holders would actually take; `PreferredStockValue` is often the PAR
    value, which for MetLife is rounded to zero against a real claim of
    several billion. Taking the LARGEST figure the filer tags on a date is
    therefore the conservative reading — it can only reduce what is credited
    to the common shareholder, never inflate it.
    """
    gaap = facts.get("facts", {}).get("us-gaap") or {}
    out: dict = {}
    for concept in INSTANT_CONCEPTS["preferred_equity"]:
        entry = gaap.get(concept)
        if not entry:
            continue
        for r in instant_series(entry):
            prev = out.get(r["end"])
            if prev is None or r["val"] > prev["val"]:
                out[r["end"]] = {**r, "concept": concept}
    return out


def _preferred_evidence(facts: dict, newest: str) -> str:
    """A reason to believe preferred stock exists even though no balance is
    tagged, or "" when there is none.

    Bank of America tags no preferred-stock balance at all and pays well over
    a billion dollars of preferred dividends a year. Treating its preferred
    as zero would credit the common shareholder with equity that belongs to
    somebody else. Chubb, Aflac and Progressive tag no balance either — and
    no preferred dividend and no preferred share count, which is the filings
    saying there is none rather than failing to say what there is.
    """
    div = metric(facts, "preferred_dividends")
    if div.get("value") and _num_or_none(div["value"]) and abs(div["value"]) > 0:
        if _days_between(div.get("period_end"), newest) is None \
                or (_days_between(div.get("period_end"), newest) or 0) <= _PREF_MAX_LAG:
            return (f"it paid {abs(div['value']) / 1e6:,.0f} million dollars "
                    f"of preferred dividends over the twelve months to "
                    f"{div.get('period_end')}")
    gaap = facts.get("facts", {}).get("us-gaap") or {}
    entry = gaap.get("PreferredStockSharesOutstanding")
    if entry:
        for unit in ("shares", "pure"):
            rows = instant_series(entry, unit)
            if not rows:
                continue
            lag = _days_between(rows[-1]["end"], newest)
            if rows[-1]["val"] and (lag is None or lag <= _PREF_MAX_LAG):
                return (f"it reports {rows[-1]['val']:,.0f} preferred shares "
                        f"outstanding at {rows[-1]['end']}")
    return ""


def _num_or_none(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def preferred_equity(facts: dict, as_of: str | None = None) -> dict:
    """The claim preferred holders have on this company's equity.

    Returns zero — with the evidence for it — when the filings say there is
    no preferred stock, and REFUSES when they tag no balance but show that
    preferred stock exists. "We could not find the preferred" and "there is
    no preferred" are different statements and this tells them apart.
    """
    newest = _newest_period(facts)
    series = preferred_equity_series(facts)
    rows = sorted((r for e, r in series.items()
                   if as_of is None or e <= as_of), key=lambda r: r["end"])
    if rows:
        last = rows[-1]
        lag = _days_between(last["end"], as_of or newest)
        if lag is None or lag <= _PREF_MAX_LAG:
            return {"value": last["val"], "concept": last["concept"],
                    "unit": "USD", "as_of": last["end"],
                    "filed": last.get("filed"),
                    "first_filed": last.get("first_filed"),
                    "points": len(rows), "basis": INSTANT_BASIS["preferred_equity"],
                    "source": "SEC EDGAR Company Facts (XBRL)", "reason": ""}
    why = _preferred_evidence(facts, as_of or newest)
    if why:
        stale = (f" Its most recent preferred-stock balance is from "
                 f"{rows[-1]['end']}, too old to describe today's balance "
                 f"sheet." if rows else "")
        return {"value": None, "concept": None, "unit": "USD",
                "basis": INSTANT_BASIS["preferred_equity"],
                "source": "SEC EDGAR Company Facts (XBRL)",
                "reason": (f"This company does not tag the value of its "
                           f"preferred stock in a machine-readable form, and "
                           f"it plainly has some: {why}.{stale} Treating it "
                           f"as zero would credit the common shareholder with "
                           f"equity that belongs to the preferred holders.")}
    return {"value": 0.0, "concept": None, "unit": "USD", "as_of": None,
            "points": len(rows),
            "basis": ("No preferred stock. The filings tag no preferred "
                      "balance, no preferred dividend and no preferred shares "
                      "outstanding, which is the company saying it has none "
                      "rather than failing to say what it has."),
            "source": "SEC EDGAR Company Facts (XBRL)", "reason": ""}


# ── The debt on each balance sheet (v5.51) ───────────────────────────────────
#
# No one concept is "the debt", and filers move between them: Oracle's
# `LongTermDebt` ends at zero in 2022 and its $125 billion is under
# `LongTermNotesAndLoans`. Taking each metric's own latest value made one
# balance sheet out of several: Oracle came out with net cash. So each
# balance sheet is read by itself, from the facts dated on that very day,
# and one whose borrowings can't be told is refused, never filled in from an
# older one. The rules below were measured on 132 filers.

_LT_NONCURRENT = ("LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations")
# Totals by name, current maturities included. Beside a current-maturities
# line on the same sheets it is the noncurrent line under the wrong name
# (Tesla, Adobe, KLA, Qualcomm, and Chevron's second one).
_LT_TOTAL = ("LongTermDebt",
             "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities")
# Every borrowing at Oracle, GameStop, Plug and Cloudflare; only the
# convertible notes at DraftKings and Super Micro, which have bank loans too.
_LT_NOTES = ("LongTermNotesAndLoans", "LongTermNotesPayable",
             "ConvertibleLongTermNotesPayable", "ConvertibleDebtNoncurrent")
_ST_MATURITIES = ("LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent")
_ST_NOTES = ("NotesPayableCurrent", "ConvertibleNotesPayableCurrent",
             "ConvertibleDebtCurrent")
_ST_PAPER = ("CommercialPaper", "OtherShortTermBorrowings")
# Not read as the debt, only as proof that there is some.
_DEBT_EVIDENCE = ("DebtInstrumentCarryingAmount", "DebtLongtermAndShorttermCombinedAmount",
                  "NotesPayable", "LoansPayable", "NotesAndLoansPayable",
                  "ConvertibleNotesPayable", "ConvertibleDebt", "SeniorNotes",
                  "SecuredDebt", "UnsecuredDebt", "LineOfCredit",
                  "LongTermLineOfCredit", "LongTermLoansPayable")
_CASH = ("CashAndCashEquivalentsAtCarryingValue",
         "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "Cash")
# One line, one part of it, or the same line twice: the largest is the line.
_INVESTMENTS = ("ShortTermInvestments", "MarketableSecuritiesCurrent",
                "OtherShortTermInvestments", "DebtSecuritiesCurrent",
                "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
                "DebtSecuritiesAvailableForSaleExcludingAccruedInterestCurrent")
_SHEET_TAGS = (_LT_NONCURRENT + _LT_TOTAL + _LT_NOTES + _ST_MATURITIES + _ST_NOTES
               + _ST_PAPER + ("DebtCurrent", "ShortTermBorrowings")
               + _DEBT_EVIDENCE + _CASH + _INVESTMENTS)


def _borrowings_hold_maturities(series: dict, ends: list) -> bool:
    """Whether this filer's `ShortTermBorrowings` is all its short-term debt,
    current maturities included (IBM, Johnson & Johnson, Applied Materials),
    or the borrowings beside them, as the name says (Walmart, Honeywell).
    A total is never smaller than its part."""
    pairs = [(series["ShortTermBorrowings"][e]["val"], series[t][e]["val"])
             for e in ends for t in _ST_MATURITIES
             if e in series["ShortTermBorrowings"] and e in series[t]
             and series[t][e]["val"] > 0]
    if not pairs:
        return False
    whole, part = pairs[-1]
    if abs(whole - part) <= 0.005 * max(whole, part):
        return True                                  # one line, tagged twice
    return len(pairs) >= 4 and all(w >= p * 0.995 for w, p in pairs)


def _sheet_debt(series: dict, ends: list, i: int) -> dict:
    """The borrowings on balance sheet `ends[i]`:
    {long, short, long_tag, short_tag}, or {reason, unknown}: `unknown` when
    there are borrowings and how much can't be told, rather than none tagged."""
    end = ends[i]
    on = {t: series[t][end]["val"] for t in _SHEET_TAGS if end in series[t]}
    near = [e for e in ends[max(0, i - 1):i + 2] if e != end]

    def footnote(tag):
        """In the annual report's debt note only, not a balance-sheet line:
        on this sheet, on neither one beside it, and on an earlier one."""
        return not any(e in series[tag] for e in near) \
            and any(e in series[tag] for e in ends[:max(0, i - 1)])

    def first(tags):
        return next((t for t in tags if t in on), None)

    # Short-term: the total if there is one, else maturities + borrowings.
    short_tags = [t for t in ("DebtCurrent", "ShortTermBorrowings") + _ST_MATURITIES + _ST_PAPER
                  if t in on]
    lines = [t for t in short_tags if not footnote(t)]
    use = lines or [t for t in short_tags if t not in _ST_PAPER]   # McDonald's: inside the long-term line
    due = next((t for t in _ST_MATURITIES if t in use), None)
    if "DebtCurrent" in use:
        parts = ["DebtCurrent"]
    elif "ShortTermBorrowings" in use:
        parts = ["ShortTermBorrowings"]
        if due and not _borrowings_hold_maturities(series, ends[max(0, i - 11):i + 1]):
            parts.append(due)
    else:
        parts = ([due] if due else []) + [t for t in _ST_PAPER if t in use]
    if not parts:
        notes = [t for t in _ST_NOTES if t in on]
        parts = [max(notes, key=on.get)] if notes else []
    short = sum(on[t] for t in parts)

    tag = first(_LT_NONCURRENT) or first(_LT_TOTAL)
    if tag:
        long = on[tag]
        if tag in _LT_TOTAL and parts and not lines:
            # Equinix: a total, with its maturities only in the yearly note.
            due_in = sum(on[t] for t in parts if t not in _ST_PAPER + ("ShortTermBorrowings",))
            long = max(0.0, long - due_in)
        return {"long": long, "short": short, "long_tag": tag, "short_tag": " + ".join(parts)}

    evidence = {t: on[t] for t in _DEBT_EVIDENCE if on.get(t)}
    notes = [t for t in _LT_NOTES if t in on]
    if notes:
        tag = max(notes, key=on.get)
        whole = on[tag] + short
        other = {t: v for t, v in evidence.items()
                 if abs(v - whole) > 0.1 * whole and abs(v - on[tag]) > 0.1 * on[tag]}
        if tag == "LongTermNotesAndLoans":
            other = {t: v for t, v in other.items() if v > whole}
        if not other:
            return {"long": on[tag], "short": short, "long_tag": tag,
                    "short_tag": " + ".join(parts)}
        return {"unknown": True,
                "reason": f"Only part of the borrowings on the {end} balance sheet is "
                          f"tagged in a field that says what it is ({tag}); "
                          f"{next(iter(other))} shows there is more."}

    # No long-term borrowings on this sheet. None, or tagged another way?
    dead = [series[t][max(past)]["val"] for t in _LT_NONCURRENT + _LT_TOTAL + _LT_NOTES
            if (past := [e for e in series[t] if e < end])]
    if any(dead) or any(v > max(short, 0.0) * 1.1 for v in evidence.values()):
        return {"unknown": True,
                "reason": f"This company's long-term borrowings are not tagged in the "
                          f"standard fields on its {end} balance sheet, so its debt "
                          f"can't be told from the filings."}
    if not parts and not dead:
        return {"reason": "No borrowings are tagged in this company's filings, so "
                          "net debt cannot be told apart from a company that simply "
                          "has none."}
    return {"long": 0.0, "short": short, "long_tag": None, "short_tag": " + ".join(parts)}


def balance_sheets(facts: dict | None) -> list[dict]:
    """Every balance sheet on file, oldest first: {end, filed, form, long,
    short, debt, cash, investments, net_debt, unknown, reason, tags}. `debt`
    is None when the borrowings on it can't be told, `net_debt` when either
    they or the cash can't, and `reason` says why."""
    gaap = ((facts or {}).get("facts") or {}).get("us-gaap") or {}
    series = {t: {r["end"]: r for r in instant_series(gaap[t])} if t in gaap else {}
              for t in _SHEET_TAGS}
    dates = {r["end"]: r for t in ("LiabilitiesAndStockholdersEquity", "Assets")
             for r in instant_series(gaap.get(t) or {})}
    if not dates:
        dates = {e: r for t in _SHEET_TAGS for e, r in series[t].items()}
    ends = sorted(dates)
    out = []
    for i, end in enumerate(ends):
        d = _sheet_debt(series, ends, i)
        cash_tag = next((t for t in _CASH if end in series[t]), None)
        cash = series[cash_tag][end]["val"] if cash_tag else None
        inv_tag = max((t for t in _INVESTMENTS if end in series[t]),
                      key=lambda t: series[t][end]["val"], default=None)
        inv = series[inv_tag][end]["val"] if inv_tag else 0.0
        debt = d["long"] + d["short"] if "long" in d else None
        reason = d.get("reason") or (
            "" if cash_tag else f"No cash is tagged on the {end} balance sheet.")
        out.append({"end": end, "filed": dates[end].get("filed"),
                    "form": dates[end].get("form"),
                    "long": d.get("long"), "short": d.get("short"), "debt": debt,
                    "cash": cash, "investments": inv,
                    "net_debt": debt - cash - inv if debt is not None and cash_tag else None,
                    "unknown": bool(d.get("unknown") or (debt is not None and not cash_tag)),
                    "reason": reason,
                    "tags": {"long_term_debt": d.get("long_tag"),
                             "short_term_debt": d.get("short_tag"),
                             "cash": cash_tag, "short_investments": inv_tag}})
    return out


HISTORY_MAX_AGE_DAYS = 200     # the reach of a filed share count (share_history)


def _days(a: str, b: str) -> int:
    return (date.fromisoformat(b[:10]) - date.fromisoformat(a[:10])).days


def sheet_on(sheets: list[dict], day: str,
             max_age_days: int | None = HISTORY_MAX_AGE_DAYS) -> dict | None:
    """The balance sheet a company had on `day`: the last one dated on or
    before it, or None when that is over max_age_days old, so a missed filing
    is a gap and not a guess."""
    i = bisect.bisect_right(sheets, day[:10], key=lambda r: r["end"])
    if not i or (max_age_days is not None and _days(sheets[i - 1]["end"], day) > max_age_days):
        return None
    return sheets[i - 1]


def net_debt(facts: dict, as_of: str | None = None) -> dict:
    """Borrowings minus cash and short-term investments, all from the latest
    balance sheet (v5.51).

    A company that reports no borrowings at all is reported as N/A rather
    than as zero net debt, because "we could not find the debt" and "there is
    no debt" are different statements. `debt_unknown` says it is the first.
    """
    s = sheet_on(balance_sheets(facts), as_of or "9999-12-31", None)
    if s is None:
        return _na("This company does not report a balance sheet to the SEC "
                   "in a machine-readable form.")
    if s["net_debt"] is None:
        return {**_na(s["reason"]), "as_of": s["end"], "debt_unknown": s["unknown"]}
    def part(name, value):
        return {"value": value, "concept": s["tags"][name], "as_of": s["end"],
                "filed": s["filed"], "unit": "USD"}
    return {"value": s["net_debt"], "debt": s["debt"],
            "liquid": s["cash"] + s["investments"], "as_of": s["end"],
            "components": {"long_term_debt": part("long_term_debt", s["long"]),
                           "short_term_debt": part("short_term_debt", s["short"]),
                           "cash": part("cash", s["cash"]),
                           "short_investments": part("short_investments", s["investments"])},
            "basis": "Long-term plus short-term borrowings, less cash and "
                     "short-term investments, at the latest balance-sheet date",
            "source": "SEC EDGAR Company Facts (XBRL)", "reason": ""}


# ── SEC company metadata (SIC industry, fiscal year, exchange) ──────────────
#
# The submissions feed sec_filings already reads carries a Standard Industrial
# Classification code assigned by the SEC. It is free, it is on every filer,
# and — unlike a vendor's sector string — it is the same field the company
# itself files under. It drives both peer grouping and the business-type
# check, so a bank is never handed a net-debt-to-EBITDA ratio.

_META_TTL = 30 * 86400.0
_META: dict = {}


def _meta_path(symbol: str) -> Path | None:
    if _DATA_DIR is None:
        return None
    safe = re.sub(r"[^A-Z0-9._-]", "", symbol.upper())
    return _DATA_DIR.parent / "meta" / f"{safe}.json" if safe else None


def sic_metadata(symbol: str) -> dict | None:
    """{sic, sic_description, fiscal_year_end, exchanges, name, cik} or None."""
    sym = (symbol or "").upper().strip()
    if not sym:
        return None
    hit = _META.get(sym)
    if hit and time.time() - hit[0] < _META_TTL:
        return hit[1]
    path = _meta_path(sym)
    if path is not None and path.exists():
        try:
            disk = json.loads(path.read_text())
            if time.time() - float(disk.get("_fetched_ts") or 0) < _META_TTL:
                _META[sym] = (time.time(), disk)
                return disk
        except Exception:
            pass
    if not available():
        return None
    cik = _sec.cik_for(sym)
    if not cik:
        return None
    try:
        raw = _sec._fetch_json(_sec._SUB_URL.format(cik=int(cik)))  # noqa: SLF001
    except Exception:
        return None
    sic = raw.get("sic")
    out = {"symbol": sym, "cik": int(cik),
           "sic": str(sic).zfill(4) if sic else None,
           "sic_description": raw.get("sicDescription") or "",
           "fiscal_year_end": raw.get("fiscalYearEnd") or "",
           "exchanges": raw.get("exchanges") or [],
           "name": raw.get("name") or "",
           "category": raw.get("category") or "",
           "source": "SEC EDGAR company submissions",
           "_fetched_ts": time.time()}
    _META[sym] = (time.time(), out)
    if path is not None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(path, out)
        except Exception:                            # pragma: no cover
            pass
    return out


# How far behind the latest reported period a cover-page share count may
# sit and still be treated as current. A quarterly filer's cover page is
# dated within days of filing, so a genuine one is AHEAD of its period end;
# Robinhood's largest honest gap measured across thirty-eight tickers was
# 181 days, and Simon Property Group's abandoned tag was 6,117.
_COVER_MAX_LAG = 200.0


def _newest_period(facts: dict) -> str:
    """The newest period end this filer reports ANYWHERE.

    The staleness test compares the cover-page share count against the
    latest period the company reported. Where the diluted share count itself
    is missing there is still a company filing accounts, and its newest fact
    of any kind says how recently. Read from the filings rather than from the
    clock, so the answer does not change with the date the app is run.

    A date after the filing itself is a schedule, not a report (v5.51): Oracle
    has tagged one for 2199 and Nucor one for 2027.
    """
    newest = ""
    for taxonomy in ("us-gaap", "ifrs-full"):
        for entry in (facts.get("facts", {}).get(taxonomy) or {}).values():
            for rows in (entry.get("units") or {}).values():
                for r in rows or ():
                    end = r.get("end") or ""
                    if end > newest and end <= (r.get("filed") or end):
                        newest = end
    return newest


def _days_between(a: str | None, b: str | None) -> float | None:
    """Days from `a` to `b`, or None if either date is missing or unparseable."""
    try:
        return float((_d(str(b)[:10]) - _d(str(a)[:10])).days)
    except (ValueError, TypeError):
        return None


def shares_outstanding(facts: dict, symbol: str | None = None) -> dict:
    """Shares currently outstanding, for market cap.

    Preferred: the cover-page count (`dei:EntityCommonStockSharesOutstanding`),
    which is a point-in-time headcount dated within days of the filing.
    Companies with multiple share classes (Robinhood, Shopify) report it only
    per class, and Company Facts drops the per-class breakdown, so those fall
    back to the weighted-average diluted count with the basis said out loud.

    A filer can also simply STOP tagging the cover-page count while carrying
    on filing: Simon Property Group's newest `EntityCommonStockSharesOutstanding`
    is dated September 2009 against a June 2026 income statement, and taking
    it at face value understated its market value by thirteen percent and
    every ratio built on it. A cover-page count more than `_COVER_MAX_LAG`
    days behind the latest reported period is therefore treated as abandoned
    rather than as current.

    The same limit holds for the average count (v5.51), and it is the newest
    reported quarter's: the twelve-month average exists only once a year, so
    Strategy's was 278 million from last year's report with 428 million in the
    newest quarter. Berkshire last tagged one in 2015, in Class A shares; its
    count comes from the covers share_history.py reads, which weighs the
    classes (needs `symbol`).
    """
    out = _shares_outstanding(facts, symbol)
    if facts.get("_splits_unknown") and out.get("value"):
        out["basis"] += (f". The split history could not be read just now: if the stock "
                         f"split after {out.get('filed')}, this count and earnings per "
                         f"share are still on the old shares")
    return out


def _shares_outstanding(facts: dict, symbol: str | None) -> dict:
    newest = _newest_period(facts)

    def behind(day) -> float:
        return _days_between(day, newest) or 0.0

    dei = facts.get("facts", {}).get("dei") or {}
    rows = [r for r in ((dei.get("EntityCommonStockSharesOutstanding") or {})
                        .get("units", {}).get("shares") or []) if r.get("val")]
    why = ("this filer reports its cover-page share count per share class, "
           "which SEC Company Facts does not carry")
    if rows:
        r = max(rows, key=lambda x: (x.get("end") or "", x.get("filed") or ""))
        if behind(r.get("end")) <= _COVER_MAX_LAG:
            return {"value": float(r["val"]), "as_of": r.get("end"),
                    "filed": r.get("filed"),
                    "basis": "Shares outstanding from the latest filing "
                             "cover page",
                    "source": "SEC EDGAR Company Facts (dei)", "reason": ""}
        why = (f"this filer last tagged a cover-page share count for "
               f"{r.get('end')}, {behind(r.get('end')):.0f} days before its latest "
               f"reported period, so that count is no longer current")
    avg = next((p for p in reversed(pit_series(facts, "diluted_shares")) if p["value"]), None)
    if avg and behind(avg["period_end"]) <= _COVER_MAX_LAG:
        return {"value": avg["value"], "as_of": avg["period_end"],
                "filed": avg.get("filed"),
                "basis": f"Average diluted shares over the {avg['span']} to "
                         f"{avg['period_end']} ({why})",
                "source": "SEC EDGAR Company Facts (XBRL)", "reason": ""}
    return _weighed_covers(symbol, newest) or _na(
        "No current share count on file." if rows or avg else "No share count on file.")


def _weighed_covers(symbol: str | None, newest: str) -> dict | None:
    """share_history.py's newest count, where it knows what each share class
    is worth. None for the others: Visa's classes do not count one for one."""
    if not symbol:
        return None
    try:
        import share_history as _sh
        if not _sh._weights(str(symbol)):                # noqa: SLF001
            return None
        got = _sh.get(symbol)
    except Exception:  # noqa: BLE001
        return None
    last = got.get("latest") or {}
    if got.get("status") != "ok" or not last.get("shares"):
        return _na("Its share classes are being counted from its filings' cover "
                   "pages; ask again in a minute.")
    if (_days_between(last.get("as_of"), newest) or 0.0) > _COVER_MAX_LAG:
        return None
    return {"value": last["shares"], "as_of": last["as_of"], "filed": last.get("filed"),
            "basis": "Every share class on the latest filing cover page, each at "
                     "what it converts into",
            "source": "SEC filings (cover page)", "reason": ""}


def reports_missing(symbol: str, facts: dict) -> list[dict]:
    """The 10-Qs and 10-Ks this company has filed since the newest one in its
    Company Facts, newest first (v5.51). SEC's machine-readable data can lack
    them for months: in December 2026 it had none of Citigroup's three 10-Qs
    of the year. The last three days are left out, while SEC catches up."""
    if _sec is None:
        return []
    try:
        import share_history as _sh
        have = _sh._filings(facts)                       # noqa: SLF001
        newest = max((m["filed"] for m in have.values()), default="")
        settled = (date.today() - timedelta(days=3)).isoformat()
        return [{"form": r["form"], "date": r["date"], "after": newest}
                for r in (_sec.filings(symbol) if newest else [])
                if r.get("form") in ("10-Q", "10-K", "10-KT")
                and r.get("accession") not in have and newest < r["date"] <= settled]
    except Exception:  # noqa: BLE001
        return []


def missing_note(gone: list) -> str:
    """What `reports_missing` found, for the page. "" when nothing."""
    if not gone:
        return ""
    many = len(gone) > 1
    return (f"SEC's machine-readable data for this company stops at the report "
            f"filed {gone[-1]['after']}. "
            + (f"The {len(gone)} filed since, the newest a {gone[0]['form']} on "
               f"{gone[0]['date']}, are" if many else
               f"The {gone[0]['form']} filed {gone[0]['date']} is")
            + " not in it, so its earnings and balance sheet here are out of date.")


def fundamentals(symbol: str, as_of: str | None = None) -> dict:
    """Everything Phase 1 needs from the filings, for one ticker."""
    facts = facts_today(symbol)
    elig = eligibility(facts)
    gone = reports_missing(symbol, facts) if elig["ok"] and as_of is None else []
    if len(gone) > 1:
        # Half a year of reports is more than a caution: nothing built on what
        # is left describes the company the price is for.
        elig = {"ok": False, "reason": missing_note(gone) + " Nothing is rated until SEC adds them."}
    out = {"symbol": (symbol or "").upper(), "ok": elig["ok"],
           "reason": elig["reason"], "schema": SCHEMA_VERSION,
           "source": "SEC EDGAR Company Facts (XBRL)",
           "entity_name": (facts or {}).get("entityName") or "",
           "cik": (facts or {}).get("_cik"),
           "fetched_ts": (facts or {}).get("_fetched_ts"),
           "reports_note": missing_note(gone),
           "metrics": {}}
    if not elig["ok"]:
        for name in CONCEPTS:
            out["metrics"][name] = _na(elig["reason"])
        out["shares_outstanding"] = _na(elig["reason"])
        return out

    for name in CONCEPTS:
        out["metrics"][name] = metric(facts, name, as_of=as_of)

    # Prior-year TTM, for year-over-year. Same four-contiguous-quarter rule,
    # measured one year back from the latest period end.
    for name in ("revenue", "eps", "net_income"):
        cur = out["metrics"][name]
        if not cur.get("value") and cur.get("value") != 0:
            out["metrics"][name]["prior"] = None
            continue
        cutoff = _minus_a_year(cur["period_end"])
        prior = metric(facts, name, as_of=cutoff)
        out["metrics"][name]["prior"] = (
            {"value": prior["value"], "period_end": prior["period_end"]}
            if prior.get("value") is not None else None)

    out["shares_outstanding"] = shares_outstanding(facts, symbol)
    ocf = out["metrics"]["operating_cash_flow"]
    cap = out["metrics"]["capex"]
    if ocf.get("value") is not None and cap.get("value") is not None:
        out["free_cash_flow"] = {
            "value": ocf["value"] - cap["value"],
            "period_end": ocf["period_end"], "filed": ocf.get("filed"),
            "basis": "Operating cash flow minus capital expenditure, "
                     "trailing twelve months, both as reported",
            "source": "SEC EDGAR Company Facts (XBRL)", "reason": ""}
    else:
        missing = "capital expenditure" if ocf.get("value") is not None else "operating cash flow"
        out["free_cash_flow"] = _na(
            f"Free cash flow needs both halves and this filer's {missing} is "
            f"not available. " + (cap.get("reason") or ocf.get("reason") or ""))
    return out


def _minus_a_year(iso: str) -> str:
    d = _d(iso)
    try:
        return (d.replace(year=d.year - 1) + timedelta(days=3)).isoformat()
    except ValueError:                               # Feb 29
        return (d.replace(year=d.year - 1, day=28) + timedelta(days=3)).isoformat()


# ── business description + moat tags (no runtime LLM) ───────────────────────
#
# The description comes from Item 1 "Business" of the latest 10-K, read once
# and cached by accession number forever, because a filing never changes.

# The `\s*` after the first letter is not decoration. Microsoft sets the
# first letter of a chapter heading as a drop cap in its own element, so the
# flattened text reads "ITEM 1. B USINESS" and a plain \bbusiness\b never
# matches it.
_BUSINESS_HDR = re.compile(r"item\s*1\s*[.\-—:)]*\s*b\s*usiness\b", re.I)
_RISK_HDR = re.compile(r"item\s*1a\s*[.\-—:)]*\s*r\s*isk\s+factors", re.I)
_SENT = re.compile(r"(?<=[.!?])\s+")

# Modern 10-Ks are inline XBRL: the file opens with a hidden <ix:header>
# block holding thousands of machine-readable facts. It carries no tags of
# its own once tags are stripped, so Plug Power's description came out as
# "http://fasb.org/us-gaap/2025#AssetImpairmentCharges" repeated. Cut it out
# before the document is flattened to text.
_IX_HEADER = re.compile(rb"(?is)<ix:header.*?</ix:header>")
_HIDDEN_DIV = re.compile(rb"(?is)<div[^>]*display:\s*none[^>]*>.*?</div>")

_PROFILE_CACHE: dict = {}


def _profile_path(symbol: str) -> Path | None:
    if _DATA_DIR is None:
        return None
    safe = re.sub(r"[^A-Z0-9._-]", "", symbol.upper())
    return _DATA_DIR.parent / "profiles" / f"{safe}.json" if safe else None


def business_description(symbol: str, max_chars: int = 420) -> dict | None:
    """Short plain-English description of what the company does, quoted from
    its own 10-K. Returns None when no 10-K can be read."""
    sym = (symbol or "").upper().strip()
    if not sym:
        return None
    hit = _PROFILE_CACHE.get(sym)
    if hit is not None and hit.get("profile_version") == PROFILE_VERSION:
        return hit
    path = _profile_path(sym)
    if path is not None and path.exists():
        try:
            hit = json.loads(path.read_text())
            # A profile written before the current version simply lacks the
            # fields added since. It is rebuilt rather than patched, so an
            # old cache never silently reads as "no property type".
            if hit.get("profile_version") == PROFILE_VERSION:
                _PROFILE_CACHE[sym] = hit
                return hit
        except Exception:
            pass
    if not available():
        return None
    # The document reader lives in its own module because reading a filing
    # properly is a job of its own: which filing, which heading, where the
    # chapter ends, and how sure any of that is. It returns the provenance
    # with the text, and a caller that classifies a business is expected to
    # check the confidence rather than the length.
    got = _reader.business_section(sym, _sec, strip_lead_in=_strip_lead_in)
    body = got.get("text") or ""
    prov = got.get("provenance") or {}
    if not body:
        return {"symbol": sym, "description": "", "moat_tags": [],
                "profile_version": PROFILE_VERSION,
                "property_type": None, "property_type_scores": {},
                "insurer_subtype": None, "insurer_subtype_scores": {},
                "insurer_classification": {
                    "primary": None, "secondary": [], "method": "",
                    "confidence": "FAILED", "keyword_scores": {},
                    "segment_scores": {}, "evidence": {},
                    "reason": ("No business chapter of an annual report could "
                               "be read for this company.")},
                "broker_subtype": None, "broker_subtype_scores": {},
                "routing_phrases": {},
                "as_of": prov.get("filed"), "accession": prov.get("accession"),
                "url": prov.get("url"), "form": prov.get("form"),
                "extraction": prov,
                "extraction_confidence": got.get("confidence")
                                         or _reader.FAILED,
                "extraction_reason": got.get("reason") or "",
                "source": "SEC EDGAR — Item 1, Business, of the latest annual report",
                "fallback": False}
    out = _trim_sentences(body, max_chars)
    if not out:
        return None
    # What kind of business this is may only be read off a chapter the
    # reader is confident it found. A LOW extraction is still shown as a
    # description, because a reader can judge prose for themselves; it is
    # not allowed to decide which valuation model runs.
    conf = got.get("confidence")
    if _reader.acceptable(conf):
        # A fixed budget of the chapter, so what kind of business this is
        # does not move when the reader manages to keep more of it.
        head = body[:_reader.CLASSIFY_CHARS]
        ptype, pscores = property_type(head)
        meta = sic_metadata(sym) or {}
        iclass = insurer_classification(head, meta.get("sic"))
        isub, iscores = iclass["primary"], iclass["keyword_scores"]
        bsub, bscores = broker_subtype(head)
        phrases = _routing.phrase_evidence(head)
    else:
        ptype, pscores = None, {}
        iclass = {"primary": None, "secondary": [], "method": "",
                  "confidence": "FAILED", "keyword_scores": {},
                  "segment_scores": {}, "evidence": {},
                  "reason": ("The business chapter of this company's annual "
                             "report could not be read with enough confidence "
                             "to say what kind of insurer it is.")}
        isub, iscores = None, {}
        bsub, bscores = None, {}
        phrases = {}
    profile = {"symbol": sym, "description": out,
               "moat_tags": moat_tags(body),
               "profile_version": PROFILE_VERSION,
               "property_type": ptype, "property_type_scores": pscores,
               "insurer_subtype": isub, "insurer_subtype_scores": iscores,
               # How that subtype was reached, what else the company is in,
               # and the evidence behind both. Phase 7: an insurer whose
               # report is organised by segment rather than by adjective is
               # classified from the segments, and the mixed-basis rule
               # reads the secondary exposures from here.
               "insurer_classification": iclass,
               "broker_subtype": bsub, "broker_subtype_scores": bscores,
               # What kinds of business the chapter describes, reduced to
               # family names once and cached, so routing never has to hold
               # sixty thousand characters of annual report in memory.
               "routing_phrases": phrases,
               "as_of": prov.get("filed"), "accession": prov.get("accession"),
               "url": prov.get("url"), "form": prov.get("form"),
               "extraction": prov,
               "extraction_confidence": got.get("confidence"),
               "extraction_reason": got.get("reason") or "",
               "source": "SEC EDGAR — Item 1, Business, of the latest annual report",
               "fallback": False}
    _PROFILE_CACHE[sym] = profile
    if path is not None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(path, profile)
        except Exception:                            # pragma: no cover
            pass
    return profile


# A candidate this long is the chapter itself rather than a cross-reference
# with a run of unrelated text behind it. The shortest real Item 1 measured
# across fifty-three filers is Realty Income's, at 3,485 characters.
_ITEM1_MIN_CHAPTER = 1500


def _item1_body(text: str) -> str:
    """The text of Item 1, Business — not its table-of-contents entry, and
    not a cross-reference to it from somewhere later in the report.

    "Item 1. Business" appears at least twice in every annual report: once in
    the contents list, where the next words are a page number, and once at
    the chapter itself. Filers also point back at it from later sections
    ("see Part I, Item 1 — Business — Regulation"), and taking the LONGEST
    candidate picked one of those for Travelers and for CME Group, because
    the text running from a late cross-reference to the next mention of Risk
    Factors is longer than the chapter it points at. Travelers' business
    description read as a paragraph about holding-company liquidity.

    A document is written in order, so the chapter is the FIRST candidate
    with a chapter's worth of prose behind it. The contents entry fails that
    test on length, and every cross-reference is by definition later.
    """
    cands = []
    for m in _BUSINESS_HDR.finditer(text):
        s = m.end()
        nxt = _RISK_HDR.search(text, s)
        body = text[s: nxt.start() if nxt else min(len(text), s + 40_000)]
        body = re.sub(r"^[\s​‌‍﻿.:;\-—]*\d{0,4}[\s​‌‍﻿]*", "", body)
        body = _strip_lead_in(body)
        # A contents entry is a page number followed by the next heading;
        # a chapter is thousands of characters of sentences.
        if body.count(".") >= 3:
            cands.append(body)
    if not cands:
        return ""
    chapter = next((c for c in cands if len(c) >= _ITEM1_MIN_CHAPTER), None)
    # Nothing reached chapter length, so this is a short filer rather than a
    # mis-pick: take the most substantial candidate as before.
    return (chapter or max(cands, key=len))[:40_000].strip()


# Section headings and the "what the pronouns mean" paragraph that opens
# many Item 1s. Neither says anything about the business.
_LEAD_WORDS = re.compile(
    r"^[\s​‌‍﻿]*"
    r"(general|overview|company overview|business overview|background|"
    r"introduction|company background)\b[.\-—:]*[\s​‌‍﻿]*",
    re.I)
_LEAD_BOILERPLATE = re.compile(
    r"^(unless the context|in this annual report|references (in|to)|"
    r"as used (in|herein)|all references)", re.I)


_LEAD_CAPS = re.compile(r"^[\s​‌‍﻿]*(THE COMPANY|OUR COMPANY|OUR BUSINESS|"
                        r"THE BUSINESS|COMPANY OVERVIEW)\b[.\-—:]*[\s​‌‍﻿]*")


def _strip_lead_in(body: str) -> str:
    """Drop heading words and reference boilerplate from the front."""
    # An ALL-CAPS lead is a section heading ("THE COMPANY"); the same words
    # in sentence case are the sentence itself ("The Company designs …").
    body = _LEAD_CAPS.sub("", body)
    for _ in range(3):
        new = _LEAD_WORDS.sub("", body)
        if new == body:
            break
        body = new
    parts = _SENT.split(body.strip(), maxsplit=3)
    while parts and _LEAD_BOILERPLATE.match(parts[0].strip()):
        parts = parts[1:]
        body = " ".join(parts)
        parts = _SENT.split(body.strip(), maxsplit=3)
    # Again at the end: dropping the boilerplate sentence can expose the
    # heading that sat behind it.
    return _LEAD_WORDS.sub("", _LEAD_CAPS.sub("", body)).strip()


def _trim_sentences(text: str, max_chars: int) -> str:
    # Zero-width joiners survive tag stripping and render as stray gaps.
    text = re.sub(r"[​‌‍﻿]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    out = ""
    for s in _SENT.split(text):
        if len(out) + len(s) + 1 > max_chars:
            break
        out = f"{out} {s}".strip()
    return out or text[:max_chars].rsplit(" ", 1)[0]


# Moat tags are keyword rules over the company's own words. They are tags,
# never scores: a 1-to-10 "moat score" would imply a precision that reading
# Item 1 for keywords cannot possibly support.
_MOAT_RULES = [
    ("Patents & intellectual property",
     r"\b(patent|patents|intellectual property|proprietary technology|trade secret)"),
    ("Regulatory approval barrier",
     r"\b(FDA[- ]approved|regulatory approval|licensed by|BLA|NDA approval|"
     r"clinical trials required|regulated utility|certificate of need)"),
    ("Recurring & subscription revenue",
     r"\b(subscription|recurring revenue|renewal rate|annual recurring|"
     r"multi[- ]year contracts|maintenance contracts)"),
    ("Network effects",
     r"\b(network effect|two[- ]sided|marketplace connects|more (buyers|sellers|users) attract)"),
    ("Switching costs",
     r"\b(switching cost|deeply embedded|mission[- ]critical|integrated into (our|their) customers)"),
    ("Scale & cost advantage",
     r"\b(economies of scale|lowest[- ]cost producer|cost advantage|"
     r"purchasing power|scale advantage)"),
    ("Brand strength",
     r"\b(brand recognition|brand loyalty|iconic brand|trusted brand)"),
    ("Distribution & installed base",
     r"\b(installed base|distribution network|exclusive distribution|"
     r"shelf space|dealer network)"),
]
_MOAT_MAX = 3


def moat_tags(text: str) -> list[str]:
    """Up to three durable-advantage tags a company claims in its own 10-K.

    Ranked by how often the language appears, so a company that mentions
    patents forty times outranks one that mentions them once in a boilerplate
    risk sentence.
    """
    if not text:
        return []
    scored = []
    for label, pattern in _MOAT_RULES:
        n = len(re.findall(pattern, text, re.I))
        if n:
            scored.append((n, label))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [label for _n, label in scored[:_MOAT_MAX]]


# ── property type ───────────────────────────────────────────────────────────
#
# The SEC assigns every property trust the same industry code, 6798, so the
# code cannot say whether a trust owns data centres or shopping centres —
# and those two do not trade at the same multiple in any market anyone has
# observed. The trust says which it is in its own annual report, so that is
# where this reads it.
#
# Measured against twenty large US property trusts: sixteen classified
# correctly, three declined to answer, and one — Iron Mountain, whose Item 1
# now leads with data centres rather than records storage — came back as a
# data-centre trust. Declining is the designed outcome when two categories
# are close: an unclassified trust is compared against all property trusts,
# which is weaker than a matched comparison but is never a wrong one.

PROPERTY_TYPES = ("LIFE SCIENCE", "DATA CENTER", "COMMUNICATIONS",
                  "INDUSTRIAL", "OFFICE", "HEALTHCARE", "RETAIL",
                  "RESIDENTIAL", "SELF STORAGE", "LODGING", "TIMBER",
                  "SPECIALTY")

PROPERTY_TYPE_LABELS = {
    "LIFE SCIENCE": "Laboratory and life-science space",
    "DATA CENTER": "Data centres",
    "COMMUNICATIONS": "Communications towers and sites",
    "INDUSTRIAL": "Warehouses and logistics space",
    "OFFICE": "Offices",
    "HEALTHCARE": "Health-care property and senior housing",
    "RETAIL": "Shops, shopping centres and net-leased retail",
    "RESIDENTIAL": "Homes and apartments",
    "SELF STORAGE": "Self-storage",
    "LODGING": "Hotels and resorts",
    "TIMBER": "Timberland",
    "SPECIALTY": "Specialty property",
}

_PROPERTY_RULES = (
    ("LIFE SCIENCE",
     r"life science|laborator(?:y|ies)|research and development "
     r"(?:space|building|campus)"),
    ("DATA CENTER", r"data\s?cent(?:er|re)s?|colocation|interconnection"),
    ("COMMUNICATIONS",
     r"communications? (?:site|tower|infrastructure)|cell tower|"
     r"macro ?tower|broadcast tower"),
    ("INDUSTRIAL",
     r"logistics (?:facilit|propert|real estate|space)|"
     r"industrial (?:propert|facilit|building|real estate|space)|"
     r"distribution cent(?:er|re)s?|warehouse"),
    ("OFFICE",
     r"office (?:propert|building|space|portfolio|park|asset)|workplace|"
     r"class a office"),
    ("HEALTHCARE",
     r"senior housing|seniors housing|skilled nursing|medical office|"
     r"health\s?care (?:propert|facilit|real estate)|hospitals?|outpatient"),
    ("RETAIL",
     r"shopping cent(?:er|re)s?|retail (?:propert|space|real estate|store)|"
     r"malls?|freestanding retail|net lease|grocery[- ]anchored"),
    ("RESIDENTIAL",
     r"apartment (?:communit|home|propert)|multifamily|single-family rental|"
     r"manufactured hous|student housing"),
    ("SELF STORAGE", r"self[- ]storage|storage (?:facilit|unit)"),
    ("LODGING", r"hotels?|lodging|resorts?"),
    ("TIMBER", r"timberland"),
    ("SPECIALTY",
     r"records? (?:management|storage)|information management|casino|"
     r"gaming propert|billboard|outdoor advertis|farmland"),
)

# An annual report opens by saying what the business is and then spends
# thousands of words on everything it also touches, so the opening counts
# for more than a passing mention forty pages later.
_PROPERTY_LEAD_CHARS = 6000
_PROPERTY_LEAD_WEIGHT = 3
_PROPERTY_MIN_HITS = 3
_PROPERTY_MIN_RAW_HITS = 2
_PROPERTY_MARGIN = 1.5


def property_type(text: str) -> tuple[str | None, dict]:
    """(property type, the scores behind it) from a trust's own Item 1.

    Returns None when the leader is thin or when a runner-up is close, which
    is a refusal to guess rather than a failure.
    """
    if not text:
        return None, {}
    body = text.lower()
    lead = body[:_PROPERTY_LEAD_CHARS]
    scores: dict = {}
    raw: dict = {}
    for label, pattern in _PROPERTY_RULES:
        base = len(re.findall(pattern, body))
        if not base:
            continue
        raw[label] = base
        scores[label] = base + (_PROPERTY_LEAD_WEIGHT - 1) * len(
            re.findall(pattern, lead))
    if not scores:
        return None, {}
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    top = dict(ranked[:4])
    # The opening of an annual report counts for more, but weighting must
    # not manufacture a classification out of a single passing mention: a
    # trust that says "office building" once in the first paragraph and
    # never again has not told us what it owns.
    if raw.get(ranked[0][0], 0) < _PROPERTY_MIN_RAW_HITS:
        return None, top
    if ranked[0][1] < _PROPERTY_MIN_HITS:
        return None, top
    if len(ranked) > 1 and ranked[1][1] > ranked[0][1] / _PROPERTY_MARGIN:
        return None, top
    return ranked[0][0], top


# ── insurer subtype ─────────────────────────────────────────────────────────
#
# An insurer's industry code says it is an insurer and not much more. The
# SEC gives Progressive, RenaissanceRe, Chubb and Berkshire Hathaway the
# same 6331, and those four are a car insurer, a reinsurer, a multiline
# group and a conglomerate. The distinction matters more here than it does
# for property trusts, because it decides WHICH NUMBERS ARE VALID: a
# property-casualty insurer's loss ratio is claims over premiums and means
# what it says, while the same arithmetic on a life insurer reads 99% for
# MetLife and 129% for Principal Financial — because a life insurer's
# premiums exclude fee and spread income while its benefits include
# interest credited to policyholder accounts. The two are not the same
# ratio wearing different names; the second one is not a ratio at all.
#
# So the subtype is read from the insurer's own annual report and confirmed
# against its industry code, and where the two cannot agree the answer is a
# refusal. Measured across forty-two US insurers: twenty-six classified,
# and the sixteen refusals are the six whose Item 1 could not be read at
# all plus American International Group, whose annual report does not carry
# a readable Item 1 heading.

INSURER_SUBTYPES = ("P&C", "LIFE", "HEALTH", "REINSURANCE", "MULTILINE")

INSURER_SUBTYPE_LABELS = {
    "P&C": "Property and casualty insurer",
    "LIFE": "Life and annuity insurer",
    "HEALTH": "Health insurer",
    "REINSURANCE": "Reinsurer",
    "MULTILINE": "Multiline insurer, writing both property-casualty and life",
}

# Which family of measures each subtype supports. UNDERWRITING means the
# loss ratio and everything built on it are meaningful; SPREAD means they
# are not, and the insurer is read on premiums, investment income, reserves
# and book value instead.
INSURER_METRIC_BASIS = {
    "P&C": "UNDERWRITING",
    "REINSURANCE": "UNDERWRITING",
    "MULTILINE": "UNDERWRITING",
    "HEALTH": "BENEFIT",
    "LIFE": "SPREAD",
}

_INSURER_RULES = (
    ("life", r"life insurance|annuit|universal life|term life|whole life|"
             r"policyholder account"),
    ("health", r"health (?:insurance|plan|benefit)|medical (?:cost|benefit|member)|"
               r"medicaid|medicare|health care benefits|health benefits|dental"),
    ("pc", r"property and casualty|property & casualty|property-casualty|"
           r"casualty insurance|automobile insurance|homeowners|"
           r"commercial lines|personal lines|underwriting (?:income|profit|result)|"
           r"workers.? compensation"),
    ("reins", r"reinsurer|ceding compan|cedants?|retrocession|treaty reinsurance|"
              r"reinsurance segment|reinsurance business"),
)

# Below this many mentions the annual report has not said what the insurer
# writes; it has mentioned it.
_INSURER_MIN_HITS = 8
# A health insurer's report is about health cover to the exclusion of
# everything else. A life insurer that also sells supplemental health cover
# — Globe Life, Unum, Aflac — mentions both about equally, and is a life
# insurer. Only the industry code can settle that, so it does.
_SIC_HEALTH_PLANS = 6324


def insurer_subtype(text: str, sic=None) -> tuple[str | None, dict]:
    """(insurer subtype, the counts behind it) from its own Item 1.

    Returns None whenever the report does not say clearly enough what kind
    of insurance this is. That refusal is the point: the wrong subtype
    applies the wrong ratios, and a wrong ratio is worse than a blank.
    """
    if not text:
        return None, {}
    body = text.lower()
    hits = {k: len(re.findall(p, body)) for k, p in _INSURER_RULES}
    code = None
    try:
        code = int(str(sic).strip()) if sic not in (None, "") else None
    except (TypeError, ValueError):
        code = None

    life, health = hits["life"], hits["health"]
    pc, reins = hits["pc"], hits["reins"]

    # Health plans, and only health plans. The industry code is the SEC's
    # own "Hospital & Medical Service Plans", and the report has to agree.
    if code == _SIC_HEALTH_PLANS:
        if health >= _INSURER_MIN_HITS and health > life:
            return "HEALTH", hits
        return None, hits
    if health >= _INSURER_MIN_HITS and health >= 3 * max(life, pc, reins, 1):
        return "HEALTH", hits

    # A reinsurer talks about the companies it reinsures more than about the
    # policies it writes directly.
    if reins >= _INSURER_MIN_HITS and reins > pc and reins > life:
        return "REINSURANCE", hits
    if life >= _INSURER_MIN_HITS and pc >= _INSURER_MIN_HITS:
        return "MULTILINE", hits
    if pc >= _INSURER_MIN_HITS and pc >= 2 * life:
        return "P&C", hits
    if life >= _INSURER_MIN_HITS and life >= 2 * pc:
        return "LIFE", hits
    return None, hits


# ── insurer subtype, second path: reports organised by segment ──────────────
#
# The rules above count what an insurer SAYS it writes. That works for the
# forty-three insurers of forty-seven measured whose annual report describes
# its business in those words, and fails for the ones that describe it by
# SEGMENT instead. American International Group's Item 1 is read at high
# confidence and mentions "property and casualty" five times in forty-three
# thousand characters, because it never needs to: it opens "We report the
# results of our businesses through three segments", names them, and then
# heads two chapters COMMERCIAL LINES PRODUCTS and PERSONAL INSURANCE
# PRODUCTS. That IS the answer, written the way a filer with reportable
# segments writes it.
#
# So a second path reads the segment names rather than the adjectives, and
# it runs ONLY when the first path has refused. Nothing above is loosened:
# an insurer the keyword rules can classify is classified by them.

SEGMENT_FAMILIES = {
    "pc": ("general insurance", "commercial lines", "personal lines",
           "property casualty", "property and casualty", "property & casualty",
           "property-casualty", "commercial p&c", "personal p&c",
           "specialty insurance", "commercial insurance", "personal insurance",
           "property & short tail", "property and short tail",
           "financial lines", "global specialty", "excess and surplus",
           "excess & surplus", "workers compensation", "workers' compensation",
           "workers’ compensation", "surety", "crop insurance",
           "agricultural insurance", "mortgage insurance", "auto insurance",
           "homeowners", "underwriting income", "commercial auto",
           "personal auto", "general liability"),
    "life": ("life and retirement", "life & retirement", "life insurance",
             "annuities", "annuity", "group retirement",
             "individual retirement", "retirement services",
             "retirement solutions", "retirement and income",
             "institutional markets", "group benefits", "universal life",
             "variable annuit", "fixed annuit", "deferred annuit",
             "term life", "whole life", "policyholder account",
             "life and annuity", "life & annuity", "life and health",
             "life & health"),
    "health": ("accident and health", "accident & health", "group health",
               "health benefits", "health care benefits", "medicare",
               "medicaid", "dental", "vision care", "supplemental health",
               "specialty benefits", "health plan", "medical cost"),
    "reins": ("reinsurance segment", "global reinsurance",
              "property catastrophe reinsurance", "casualty and specialty",
              "reinsurance operations", "retrocession", "ceding compan",
              "treaty reinsurance", "assumed reinsurance",
              "reinsurance business", "life reinsurance"),
}

# The sentence in which a filer declares its reporting structure, and the
# text that follows it, where the segments are actually named.
_SEGMENT_DECL = re.compile(
    r"(?i)[^.]{0,200}\b(?:report|manage|operat\w*|organiz\w*|conduct\w*|"
    r"classif\w*)\b[^.]{0,200}?\bsegments?\b[^.]{0,300}\.")
_DECL_WINDOW = 800

# Filers style chapter headings in capitals, and the plain text keeps them.
# "COMMERCIAL LINES PRODUCTS" is a heading; "commercial lines" in a sentence
# is a mention. Both count, and the heading counts for more.
_UPPER_HEADING = re.compile(r"\b[A-Z][A-Z&'’/\-]{2,}(?:\s+[A-Z][A-Z&'’/\-]{1,}){1,6}\b")

# What a family name is worth where it appears. Measured across forty-seven
# insurers: the declaration window and the headings are what separate a
# segment-organised report from one that merely mentions a line of business.
_W_DECLARATION, _W_HEADING, _W_BODY = 4, 3, 1

# Below this the report has not named a business, it has mentioned one. AIG
# scores forty on property-casualty against three on health; the thinnest
# real answer measured is a mortgage insurer at fourteen.
SEGMENT_MIN_SCORE = 12
# How far ahead of the runner-up the winner has to be to be called dominant.
SEGMENT_DOMINANCE = 3.0
# And how far ahead to call it high confidence rather than moderate.
SEGMENT_STRONG = 30

_FAMILY_SUBTYPE = {"pc": "P&C", "life": "LIFE", "health": "HEALTH",
                   "reins": "REINSURANCE"}


def segment_evidence(text: str) -> dict:
    """What businesses this annual report says the company is organised into.

    Returns a score per family with the phrases behind it, so the answer can
    be shown rather than asserted.
    """
    body = text or ""
    low = body.lower()
    decl = " ".join(low[m.start():m.end() + _DECL_WINDOW]
                    for m in _SEGMENT_DECL.finditer(body))
    heads = " | ".join(u.group(0).lower()
                       for u in _UPPER_HEADING.finditer(body))
    scores: dict[str, int] = {}
    hits: dict[str, list] = {}
    for family, phrases in SEGMENT_FAMILIES.items():
        total, found = 0, []
        for phrase in phrases:
            b, d, h = low.count(phrase), decl.count(phrase), heads.count(phrase)
            if b or d or h:
                total += _W_BODY * b + _W_DECLARATION * d + _W_HEADING * h
                found.append({"phrase": phrase, "mentions": b,
                              "in_segment_declaration": d, "in_headings": h})
        scores[family] = total
        hits[family] = sorted(found, key=lambda f: -(f["in_segment_declaration"]
                                                     * 4 + f["in_headings"] * 3
                                                     + f["mentions"]))[:6]
    return {"scores": scores, "phrases": hits,
            "declaration": (decl[:400].strip() or ""),
            "has_declaration": bool(decl)}


def insurer_segment_subtype(text: str) -> tuple[str | None, dict]:
    """(subtype, evidence) from the way the report divides the company up.

    Property-casualty and life both material and neither dominant is
    MULTILINE, which is what such a company is. Anything else the evidence
    cannot separate is left unresolved: a wrong subtype applies the wrong
    ratios, and a wrong ratio is worse than a blank.
    """
    ev = segment_evidence(text)
    scores = ev["scores"]
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    top, top_score = ranked[0]
    runner, runner_score = ranked[1]
    ev["ranked"] = ranked
    ev["method"] = "segment names in the annual report"
    if top_score < SEGMENT_MIN_SCORE:
        ev["confidence"] = "FAILED"
        ev["reason"] = (
            "This annual report does not name enough of the businesses it is "
            "organised into for the kind of insurance to be read off it.")
        return None, ev
    if runner_score and top_score < SEGMENT_DOMINANCE * runner_score:
        if {top, runner} == {"pc", "life"}:
            ev["confidence"] = "MODERATE"
            ev["reason"] = (
                f"The report names property-casualty businesses and life and "
                f"retirement businesses at comparable weight "
                f"({scores['pc']} against {scores['life']}), which is what a "
                f"multiline insurer is.")
            return "MULTILINE", ev
        ev["confidence"] = "FAILED"
        ev["reason"] = (
            f"The two kinds of business this report names most — "
            f"{top} and {runner} — are too close together "
            f"({top_score} against {runner_score}) for either to be called "
            f"the company's business.")
        return None, ev
    ev["confidence"] = ("HIGH" if top_score >= SEGMENT_STRONG else "MODERATE")
    ev["reason"] = (
        f"The report is organised by segment, and the segments it names are "
        f"{top} businesses ({top_score} against {runner_score} for the next).")
    return _FAMILY_SUBTYPE[top], ev


# How much of a family's score, relative to the winner, counts as a real
# second business rather than a passing mention.
SECONDARY_SHARE = 0.25


def insurer_classification(text: str, sic=None) -> dict:
    """What kind of insurer this is, by whichever path can answer.

    The keyword rules go first and are unchanged. The segment reading is
    asked only when they refuse, and it answers in the same vocabulary, so
    everything downstream sees one subtype and one reason for it.
    """
    out = {"primary": None, "secondary": [], "method": "", "confidence":
           "FAILED", "reason": "", "keyword_scores": {},
           "segment_scores": {}, "evidence": {}}
    if not text:
        out["reason"] = "There is no readable business chapter to classify."
        return out
    sub, hits = insurer_subtype(text, sic)
    out["keyword_scores"] = hits
    if sub:
        out.update({"primary": sub, "method": "business keywords",
                    "confidence": "HIGH",
                    "reason": ("What this insurer writes is described in its "
                               "own annual report in so many words.")})
    else:
        seg, ev = insurer_segment_subtype(text)
        out["segment_scores"] = ev.get("scores") or {}
        out["evidence"] = {"phrases": ev.get("phrases") or {},
                           "declaration": ev.get("declaration") or "",
                           "ranked": ev.get("ranked") or []}
        if seg:
            out.update({"primary": seg, "method": ev["method"],
                        "confidence": ev["confidence"],
                        "reason": ev["reason"]})
        else:
            out["reason"] = ev.get("reason") or ""
            return out

    # Which OTHER businesses the report shows, whichever path answered. This
    # never changes the primary; it is what the mixed-basis rule reads to
    # decide whether a company-wide ratio means anything.
    if not out["segment_scores"]:
        ev = segment_evidence(text)
        out["segment_scores"] = ev["scores"]
        out["evidence"] = {"phrases": ev["phrases"],
                           "declaration": ev["declaration"],
                           "ranked": sorted(ev["scores"].items(),
                                            key=lambda kv: -kv[1])}
    scores = out["segment_scores"]
    best = max(scores.values() or [0])
    primary_family = next((f for f, s in _FAMILY_SUBTYPE.items()
                           if s == out["primary"]), None)
    out["secondary"] = [
        _FAMILY_SUBTYPE[f] for f, v in sorted(scores.items(), key=lambda kv: -kv[1])
        if f != primary_family and v >= SEGMENT_MIN_SCORE
        and best and v >= SECONDARY_SHARE * best]
    if out["primary"] == "MULTILINE":
        out["secondary"] = [s for s in out["secondary"]
                            if s not in ("P&C", "LIFE")]
    return out


# ── broker subtype ──────────────────────────────────────────────────────────
#
# The broker industry codes are the widest in this app. 6211 holds Charles
# Schwab, Goldman Sachs AND BlackRock; 6200 holds LPL Financial and the CME;
# 6282 holds Evercore and T. Rowe Price. An asset manager and an exchange
# are perfectly good businesses and neither is a broker-dealer, so the
# question "is this a broker at all" is answered from the BALANCE SHEET
# rather than from the code or from the prose — see broker_model.py. Only
# once a filer has cleared that gate does the prose below say what kind.
#
# Unlike the insurer subtypes, these do not change which numbers are valid:
# a retail broker and an institutional one are both read on book value,
# return on equity and their own history of price to earnings. So where the
# report cannot separate them, the model still runs and the mix is reported
# as undetermined rather than the whole filer being refused.

BROKER_SUBTYPES = ("RETAIL", "INSTITUTIONAL", "DIVERSIFIED", "UNDETERMINED")

BROKER_SUBTYPE_LABELS = {
    "RETAIL": "Retail brokerage",
    "INSTITUTIONAL": "Institutional broker-dealer",
    "DIVERSIFIED": "Diversified brokerage, retail and institutional",
    "UNDETERMINED": "Broker-dealer, retail and institutional mix not "
                    "determined from its annual report",
}

_BROKER_RULES = (
    ("retail", r"retail (?:brokerage|client|investor)|self-directed|"
               r"individual investors|brokerage account|advisory (?:solution|account)|"
               r"custody"),
    ("institutional", r"institutional (?:securities|client|brokerage)|"
                      r"investment banking|market mak|prime brokerage"),
    ("exchange", r"clearing house|clearinghouse|derivatives exchange|"
                 r"listing (?:service|venue)|our exchanges|exchange operat|"
                 r"securities exchanges we|trading venue"),
    ("asset_manager", r"assets under management|"
                      r"investment management (?:business|service)|"
                      r"mutual funds|exchange-traded funds"),
)

_BROKER_MIN_HITS = 8


def broker_subtype(text: str) -> tuple[str, dict]:
    """(retail / institutional / diversified / undetermined, the counts).

    Never returns None: a filer that reached this function has already been
    shown to be a broker-dealer by what is on its balance sheet, and the
    honest answer to an unreadable annual report is "the mix is not known",
    not "this is not a broker".
    """
    if not text:
        return "UNDETERMINED", {}
    body = text.lower()
    hits = {k: len(re.findall(p, body)) for k, p in _BROKER_RULES}
    retail, inst = hits["retail"], hits["institutional"]
    if retail >= _BROKER_MIN_HITS and inst >= _BROKER_MIN_HITS:
        return "DIVERSIFIED", hits
    if retail >= _BROKER_MIN_HITS and retail > inst:
        return "RETAIL", hits
    if inst >= _BROKER_MIN_HITS and inst > retail:
        return "INSTITUTIONAL", hits
    return "UNDETERMINED", hits
