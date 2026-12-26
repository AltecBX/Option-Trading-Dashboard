"""hf_scan.py — the Hedge Fund Pulse board: gather, answer, remember.

The stateful half of the aggregate layer. It fetches what the sources will
give, hands it to the pure `hf_pulse` math, and keeps every weekly answer
forever so "what changed from last week" is a record rather than a claim.

It also assembles the weekly report (`hf_report`) from three inputs — this
board, the Named Fund Watch and the prime-broker headlines — and keeps every
build of it.

Four things it is careful about:

  * **One reading per week, stored under its ISO week.** The CFTC report is
    the clock: positions as of Tuesday, published Friday at 3:30 PM ET. A
    re-run in the same week overwrites that week's snapshot; a run in a new
    week starts a new one and the previous becomes the comparison.

  * **Reports append, snapshots replace.** The board is a measurement and the
    latest read of it wins. A report is a record of what was known when it
    was written, so a rebuild adds a revision beside the old one instead of
    erasing it.

  * **A sector roll-up says what it covers.** Short interest arrives for
    twenty-two thousand symbols and the app can place a few thousand of
    them in a sector. The roll-up uses what it can place and reports the
    count, because a sector total built from a tenth of the market is a
    real number about a tenth of the market and nothing more.

  * **Nothing here can name a fund.** Every row it builds is REGULATORY or
    FLOW PROXY, and `hf_sources.evidence()` refuses to attach a fund name to
    either. The store checks again before writing.

HEDGE_FUND_INTEL.md §5b, §5e.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import hf_alert as AL
import hf_grade as GR
import hf_health as HL
import hf_names as NM
import hf_obs as OBS
import hf_press as PRESS
import hf_pulse as P
import hf_replay as RP
import hf_report as RPT
import hf_sources as S
import phone_push

HF_SCAN_VERSION = "1.2.0"

DEFAULTS = {
    "_doc": ("Hedge Fund Pulse (hf_scan.py, HEDGE_FUND_INTEL.md). The aggregate layer. "
             "Cadences and the two thresholds the verdicts use."),
    "pulse": {
        "refresh_hours": 12,        # the underlying sources are cached to their own cadence
        "cftc_weeks": 170,          # ~3¼ years of weekly history for percentiles
        "short_volume_days": 20,    # how many daily files build the short-share history
        "sector_min_symbols": 25,   # below this a sector short-interest roll-up is not reported
        "crowded_percentile": 90,   # at or beyond this, on its own history, an input is crowded
        "crowded_inputs": 2,        # this many crowded inputs makes a crowded trade
    },
    "report": {
        "press_max_age_days": 10,   # a prime-broker note describes the week just ended
        "rebuild_hours": 24,        # a stored week is refreshed at most this often
        "keep_revisions": 12,       # revisions kept per week before the oldest is dropped
    },
}

_DATA_DIR: Path | None = None
_UW_GETTER = None
_SECTOR_FN = None            # (symbol) -> sector label | None
_SECTOR_NORM = None          # (label) -> one of the app's eleven names | None
_NOW_FN = None
_FUNDS_FN = None             # () -> the Named Fund Watch snapshot
_POSITIONS_FN = None         # () -> each read manager's largest positions
_ALERT_FN = None             # (title, message, priority) -> a result, or None
_PUSH_READY_FN = None        # () -> can anything actually be delivered right now
_LOCK = threading.RLock()
_ALERT_RUN = threading.Lock()    # one check at a time: two workers at once sent it twice
_STATE: dict = {"board": None, "as_of": None, "refreshing": False, "thread": None,
                "error": None, "sources": {}, "week": None,
                "report": None, "report_week": None, "report_at": None,
                "report_refreshing": False, "report_error": None,
                "grades": None, "grades_at": None, "grades_refreshing": False,
                "grades_error": None, "grades_retry_at": None,
                "replay": None, "replay_at": None, "replay_refreshing": False,
                "replay_error": None, "replay_retry_at": None}

SECTOR_ETFS = {"XLB": "Materials", "XLC": "Communication Services", "XLE": "Energy",
               "XLF": "Financials", "XLI": "Industrials", "XLK": "Technology",
               "XLP": "Consumer Staples", "XLRE": "Real Estate", "XLU": "Utilities",
               "XLV": "Health Care", "XLY": "Consumer Discretionary"}
# The names Unusual Whales uses for the sector tide, mapped onto the app's.
UW_TIDE_SECTORS = {"Basic Materials": "Materials", "Communication Services": "Communication Services",
                   "Consumer Cyclical": "Consumer Discretionary", "Consumer Defensive": "Consumer Staples",
                   "Energy": "Energy", "Financial Services": "Financials", "Healthcare": "Health Care",
                   "Industrials": "Industrials", "Real Estate": "Real Estate",
                   "Technology": "Technology", "Utilities": "Utilities"}


def configure(data_dir=None, uw_getter=None, sector_fn=None, sector_norm=None, now_fn=None,
              funds_fn=None, positions_fn=None, alert_fn=None,
              push_ready_fn=None) -> None:
    """`funds_fn` is the Named Fund Watch snapshot, injected rather than
    imported. `hf_watch` must not import `hf_scan`, and the report needs
    both halves; passing the payload in keeps the dependency one-way and
    lets a test build a report from a fixture with no watch module at all.
    `positions_fn` is the same arrangement for the position rows the
    consensus layer reads."""
    global _DATA_DIR, _UW_GETTER, _SECTOR_FN, _SECTOR_NORM, _NOW_FN, _FUNDS_FN
    global _POSITIONS_FN, _ALERT_FN, _PUSH_READY_FN
    _DATA_DIR = Path(data_dir) if data_dir else None
    _UW_GETTER, _SECTOR_FN, _SECTOR_NORM, _NOW_FN = uw_getter, sector_fn, sector_norm, now_fn
    _FUNDS_FN = funds_fn
    # Separate from funds_fn because the position rows are far larger than
    # the summary and only the consensus layer wants them.
    _POSITIONS_FN = positions_fn
    # Injected too: this module decides WHAT deserves a push and never
    # learns how one is delivered.
    _ALERT_FN = alert_fn
    # And separately, whether a push could be delivered AT ALL right now.
    # The sender is a lambda that exists whether or not a provider is
    # configured, so its mere presence proved nothing — the panel claimed
    # push was set up when it was not, and worse, alerts were recorded as
    # delivered when nothing had gone anywhere.
    _PUSH_READY_FN = push_ready_fn
    if _DATA_DIR is not None:
        for sub in ("pulse", "reports", "obs"):
            try:
                (_DATA_DIR / "hf" / sub).mkdir(parents=True, exist_ok=True)
            except Exception:  # noqa: BLE001
                pass
    # The raw observation log shares this module's directory and clock. It is
    # configured here rather than by the dashboard so a test that configures
    # the board gets a log too, and neither can be pointed somewhere else by
    # accident.
    OBS.configure(data_dir=data_dir, now_fn=now_fn)
    _load_latest()
    _load_latest_report()
    _load_grades()
    _load_replay()


def config() -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    try:
        import premium_edge as pe
        full = json.loads((Path(__file__).resolve().parent / "thresholds.json").read_text())
        cfg = pe._deep_merge(cfg, full.get("hedge") or {})  # noqa: SLF001
        dd = getattr(pe, "_DATA_DIR", None)
        if dd:
            p = Path(dd) / "thresholds.json"
            if p.exists():
                cfg = pe._deep_merge(cfg, (json.loads(p.read_text()).get("hedge") or {}))  # noqa: SLF001
    except Exception:  # noqa: BLE001
        pass
    return cfg


def _knob(name: str):
    try:
        return (config().get("pulse") or {}).get(name, DEFAULTS["pulse"][name])
    except Exception:  # noqa: BLE001
        return DEFAULTS["pulse"][name]


def _report_knob(name: str):
    try:
        return (config().get("report") or {}).get(name, DEFAULTS["report"][name])
    except Exception:  # noqa: BLE001
        return DEFAULTS["report"][name]


def _now() -> datetime:
    if _NOW_FN:
        try:
            n = _NOW_FN()
            if isinstance(n, datetime):
                return n
        except Exception:  # noqa: BLE001
            pass
    return datetime.now(timezone.utc)


def _today() -> date:
    return _now().date()


def week_key(d: date) -> str:
    """ISO year and week — the identity of a stored reading. The CFTC
    publishes once a week, so a week is the natural unit of this record."""
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def long_date(s) -> str | None:
    try:
        d = date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None
    return f"{d.strftime('%B')} {d.day}, {d.year}"


# ── the weekly store ────────────────────────────────────────────────────────

def _pulse_dir() -> Path | None:
    return None if _DATA_DIR is None else _DATA_DIR / "hf" / "pulse"


def _snap_path(week: str) -> Path | None:
    d = _pulse_dir()
    return None if d is None else d / f"{week}.json"


# ── stamping and reading a stored document ──────────────────────────────────
#
# Seven kinds of document are persisted here, and they used to carry between
# one and zero version stamps each. `hf_report.normalize` exists because an
# older stored shape had to be reinterpreted, and it detects the version by
# the PRESENCE OF A FIELD rather than by a stamp. Every writer below now
# stamps; every reader below now checks.

def _stamped(doc: dict, kind: str) -> dict:
    return OBS.stamp(doc, kind, engine=f"hf_scan {HF_SCAN_VERSION}",
                     created_at=_now().isoformat(timespec="seconds"))


def _read_doc(p, kind: str):
    """One stored document, or None.

    A document written before stamping is read normally — refusing it would
    throw away history to enforce a rule about the future. A document stamped
    with a schema this build does not know is REFUSED rather than
    reinterpreted, because that is the case where guessing has gone wrong."""
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    return doc if OBS.accept(doc, kind) else None


def _save_snapshot(board: dict) -> None:
    if not S.attribution_ok(_all_inputs(board)):
        raise ValueError("refusing to store a pulse reading that attributes anonymous data to a fund")
    p = _snap_path(board["week"])
    if p is None:
        return
    try:
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(_stamped(board, "pulse")), encoding="utf-8")
        tmp.replace(p)
    except Exception:  # noqa: BLE001
        return
    # The board itself is overwritten — it is a measurement and the latest
    # read wins. The SUMMARY of every build is appended, so a week rebuilt
    # fourteen times keeps fourteen rows and a mid-week reversal survives.
    _append_index(board)


def _all_inputs(board: dict) -> list[dict]:
    rows = []
    for q in (board.get("questions") or []):
        rows.extend(q.get("inputs") or [])
    for r in ((board.get("sectors") or {}).get("rows") or []):
        rows.extend(r.get("inputs") or [])
    return rows


# ── the build index: every revision, and a cheap history ────────────────────
#
# Two problems, one small file.
#
# The board is a MEASUREMENT and the latest read of it wins, so `_save_snapshot`
# overwrites `hf/pulse/{week}.json`. With a 12-hour refresh a week is rebuilt
# roughly fourteen times and only the last survives — so a Monday reading that
# reversed by Thursday leaves no trace that it ever said anything else.
#
# And `history()` used to open every stored week's full 62.8 KB board to keep
# five fields from each. `build_grades` calls `history(400)`, so a mature store
# meant parsing ~25 MB of JSON to extract a couple of thousand values, on every
# grade build.
#
# `hf/pulse/index.jsonl` answers both: one APPENDED line per build, holding
# exactly the fields a summary needs. Every revision is kept because nothing is
# ever rewritten, and reading it is one small file instead of four hundred
# large ones. The full boards stay exactly where they were, in the shape every
# existing reader expects.

def _index_path() -> Path | None:
    d = _pulse_dir()
    return None if d is None else d / "index.jsonl"


def _summary_of(board: dict) -> dict:
    """The five fields `history()` keeps, plus what makes a revision
    identifiable. Deliberately small: this file is read whole."""
    return {
        # Its own stamp: the index is a second document with a second shape,
        # and it is checked where it is read rather than where the board is.
        "schema": OBS.SCHEMA,
        "week": board.get("week"), "as_of": board.get("as_of"),
        "cftc_as_of": board.get("cftc_as_of"),
        "verdicts": {k: (board.get(k) or {}).get("verdict")
                     for k in ("exposure", "leverage", "longs", "shorts")},
        "confidence": {k: ((board.get(k) or {}).get("confidence") or {}).get("level")
                       for k in ("exposure", "leverage", "longs", "shorts")},
        "crowded": [r.get("market")
                    for r in ((board.get("crowding") or {}).get("crowded") or [])],
        "n_changes": (board.get("changed") or {}).get("n"),
        "pulse_version": board.get("version"),
        "scan_version": board.get("scan_version"),
    }


def _append_index(board: dict) -> None:
    p = _index_path()
    if p is None:
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(_summary_of(board), separators=(",", ":")) + "\n")
            fh.flush()
    except Exception:  # noqa: BLE001
        pass          # the index is a convenience; the board itself is the record


def index_rows() -> list[dict]:
    """Every build ever recorded, oldest first."""
    p = _index_path()
    if p is None or not p.exists():
        return []
    out = []
    try:
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                # A row from a schema this build does not know is skipped,
                # not guessed at — the same rule the log itself keeps. The
                # week's full board is still on disk and `_scan_history`
                # picks it up.
                if row.get("week") and OBS.readable(row):
                    out.append(row)
    except Exception:  # noqa: BLE001
        return []
    return out


def revisions(week: str) -> list[dict]:
    """Every build of one week, oldest first.

    This is what the overwrite used to destroy: a week rebuilt fourteen times
    now has fourteen rows here, and a verdict that reversed mid-week is
    visible instead of gone."""
    return [r for r in index_rows() if r.get("week") == week]


def _scan_history(weeks: list[str]) -> list[dict]:
    """Summaries read the expensive way, for weeks the index does not cover.
    Every store written before the index existed lands here exactly once."""
    out = []
    for wk in weeks:
        p = _snap_path(wk)
        if p is None or not p.exists():
            continue
        b = _read_doc(p, "pulse")
        if b is not None:
            out.append(_summary_of(b))
    return out


def history(limit: int = 60) -> list[dict]:
    """Every stored week, newest first — the record of how positioning moved.

    One row per WEEK, showing that week's latest build. `revisions()` is where
    the earlier builds of a week live."""
    d = _pulse_dir()
    if d is None or not d.exists():
        return []
    latest: dict[str, dict] = {}
    for row in index_rows():          # oldest first, so the last write wins
        latest[row["week"]] = row
    stored = {p.stem for p in d.glob("*.json")}
    for row in _scan_history(sorted(stored - set(latest))):
        if row.get("week"):
            latest[row["week"]] = row
    # A week in the index whose file has since been removed is not a stored
    # week any more, and history() has always described what is stored.
    rows = [r for wk, r in latest.items() if wk in stored]
    rows.sort(key=lambda r: r.get("week") or "", reverse=True)
    return rows[:limit]


def rebuild_index() -> dict:
    """Write one index line per stored board, for a store that predates the
    index. Appends, like everything else here — a board already in the index
    is skipped rather than duplicated."""
    d, p = _pulse_dir(), _index_path()
    if d is None or p is None or not d.exists():
        return {"ok": False, "error": "no data directory is configured"}
    have = {(r.get("week"), r.get("as_of")) for r in index_rows()}
    added = 0
    for f in sorted(d.glob("*.json")):
        b = _read_doc(f, "pulse")
        if b is None or (b.get("week"), b.get("as_of")) in have:
            continue
        _append_index(b)
        added += 1
    return {"ok": True, "added": added, "n_rows": len(index_rows())}


def snapshot_for(week: str) -> dict | None:
    p = _snap_path(week)
    if p is None or not p.exists():
        return None
    return _read_doc(p, "pulse")


def _prior_snapshot(this_week: str) -> dict | None:
    """The most recent stored reading from a DIFFERENT week. Re-running in
    the same week must compare against last week, not against itself."""
    d = _pulse_dir()
    if d is None or not d.exists():
        return None
    for p in sorted(d.glob("*.json"), reverse=True):
        if p.stem == this_week:
            continue
        b = _read_doc(p, "pulse")
        if b is not None:
            return b
    return None


def _load_latest() -> None:
    h = history(1)
    if not h:
        return
    b = snapshot_for(h[0]["week"])
    if b:
        with _LOCK:
            _STATE.update({"board": b, "as_of": b.get("as_of"), "week": b.get("week")})


# ── gathering ───────────────────────────────────────────────────────────────

def _sector_of(sym: str):
    if _SECTOR_FN is None:
        return None
    try:
        raw = _SECTOR_FN(sym)
    except Exception:  # noqa: BLE001
        return None
    if not raw:
        return None
    if _SECTOR_NORM is None:
        return str(raw)
    try:
        return _SECTOR_NORM(raw) or None
    except Exception:  # noqa: BLE001
        return None


def _uw():
    if _UW_GETTER is None:
        return None
    try:
        return _UW_GETTER()
    except Exception:  # noqa: BLE001
        return None


def gather_etf_flows() -> dict | None:
    """Creations and redemptions in the sector ETFs — the money actually
    moving into or out of each sector's wrapper, over the last five
    sessions. Everyone's money, not hedge funds' alone, which is why it
    corroborates and never decides."""
    uw = _uw()
    if uw is None or not hasattr(uw, "sector_flow"):
        return None
    try:
        data = uw.sector_flow()
    except Exception:  # noqa: BLE001
        return None
    rows = (data or {}).get("data") if isinstance(data, dict) else data
    if not rows:
        return None
    by_sector, net_all, as_of = {}, 0.0, None
    for r in rows:
        t = str(r.get("ticker") or "").upper()
        flows = r.get("in_out_flow") or []
        net = sum(float(f.get("change") or 0) for f in flows)
        if flows:
            as_of = max(as_of or "", max(str(f.get("date") or "") for f in flows))
        net_all += net
        sec = SECTOR_ETFS.get(t)
        if sec:
            by_sector[sec] = {"etf": t, "net": net, "days": len(flows), "as_of": as_of}
    return {"by_sector": by_sector, "net_all": net_all, "as_of": as_of,
            "n_etfs": len(rows)} if by_sector else None


def gather_tide() -> dict | None:
    """Net options premium by sector — call premium minus put premium over
    the session, from institutional-sized flow. Anonymous, and a proxy."""
    uw = _uw()
    if uw is None or not hasattr(uw, "sector_tide"):
        return None
    out = {}
    for uw_name, ours in UW_TIDE_SECTORS.items():
        try:
            data = uw.sector_tide(uw_name)
        except Exception:  # noqa: BLE001
            continue
        # The UW client unwraps the envelope and hands back the rows as a
        # bare list; only the raw endpoint returns {data, date}. Both shapes
        # arrive here, so neither may be assumed.
        rows = data.get("data") if isinstance(data, dict) else data
        if not rows:
            continue
        last = rows[-1]
        try:
            net = float(last.get("net_call_premium") or 0) - float(last.get("net_put_premium") or 0)
        except (TypeError, ValueError):
            continue
        as_of = data.get("date") if isinstance(data, dict) else None
        out[ours] = {"net_premium": net, "as_of": as_of or last.get("date"),
                     "points": len(rows)}
    return out or None


def gather_short_interest() -> tuple[dict | None, dict | None]:
    """The latest published settlement, market-wide and rolled up by sector.

    FINRA's own rows carry the previous period's figure, so one pull gives
    both the level and the change — there is no need to fetch two reports
    and difference them."""
    settlements = S.finra_settlements(_today())
    for sett in settlements[:2]:
        rows = S.finra_short_interest(sett)
        if not rows:
            continue
        total = sum(r["short"] for r in rows.values() if r.get("short") is not None)
        prev = sum(r["short_prev"] for r in rows.values() if r.get("short_prev") is not None)
        agg = {"settlement": sett, "total": total, "prev": prev, "change": total - prev,
               "n_symbols": len(rows), "rows": rows}
        by_sector: dict[str, dict] = {}
        placed = 0
        for sym, r in rows.items():
            sec = _sector_of(sym)
            if not sec or r.get("short") is None:
                continue
            placed += 1
            s = by_sector.setdefault(sec, {"short": 0.0, "prev": 0.0, "n_symbols": 0,
                                           "settlement": sett})
            s["short"] += r["short"]
            s["prev"] += r.get("short_prev") or 0.0
            s["n_symbols"] += 1
        floor = int(_knob("sector_min_symbols"))
        by_sector = {k: {**v, "change": v["short"] - v["prev"]}
                     for k, v in by_sector.items() if v["n_symbols"] >= floor}
        agg["placed"] = placed
        agg["sector_coverage"] = {"placed": placed, "of": len(rows),
                                  "sectors": len(by_sector), "min_symbols": floor}
        return agg, by_sector
    return None, None


def gather_short_volume() -> dict | None:
    """The short share of daily volume, and where today's sits in the recent
    range. Pressure, not positions: most of it is market-maker inventory
    covered the same session."""
    import market_calendar as _cal
    days = int(_knob("short_volume_days"))
    shares, sessions = [], []
    d = _today()
    tries = 0
    while len(shares) < days and tries < days * 2:
        tries += 1
        d = _cal.previous_session(d)
        got = S.finra_short_volume(d)
        if got and got.get("market_share") is not None:
            shares.append(got["market_share"])
            sessions.append(d.isoformat())
    if not shares:
        return None
    change = (shares[0] - shares[1]) if len(shares) > 1 else None
    return {"share": shares[0], "change": change, "session": sessions[0],
            "n_days": len(shares), "history": shares,
            "percentile": P.percentile(shares, shares[0])}


def gather_press() -> dict | None:
    """The prime-broker channel: what the wires quoted the banks saying about
    hedge fund positioning this week.

    Corroboration only. `hf_press` throws away most of what comes back — the
    performance stories, the foreign books, the headlines with no bank cited
    — and what survives enters a verdict at half weight and can never create
    one."""
    items = S.prime_broker_news()
    if not items:
        return None
    got = PRESS.build(items, _today(), max_age_days=int(_report_knob("press_max_age_days")))
    return got or None


def gather() -> dict:
    """Every aggregate source, with whatever failed named rather than
    silently missing.

    Two records come out of one sweep. `_failed` is the sentence a reader
    sees. `_health` is the same attempt in a shape a query can use: which
    provider, did it answer, and if not, why — so a source that quietly
    starts returning nothing stops being indistinguishable from a quiet
    market. Both are kept: one is for the panel, the other for the log."""
    out, failed = {}, []
    health: dict[str, dict] = {}

    # A paid channel with no key is NOT a breakage — it is a decision, and
    # reporting it as one would train a reader to ignore the panel. The two
    # Unusual Whales channels are the only ones that can be in that state.
    no_key = _uw() is None

    def mark(key: str, ok: bool, note: str | None = None, exc: bool = False) -> None:
        if ok:
            quality = OBS.OK
        elif exc:
            quality = OBS.SHAPE_CHANGED
        elif no_key and key in ("etf_flows", "tide"):
            quality, note = OBS.AUTH_MISSING, "no Unusual Whales key is configured"
        else:
            quality = OBS.UNAVAILABLE
        health[key] = {"quality": quality, "note": note}

    try:
        out["cftc"] = S.cftc_all()
        mark("cftc", bool(out["cftc"]),
             None if out["cftc"] else "returned nothing")
    except Exception as exc:  # noqa: BLE001
        out["cftc"], _ = {}, failed.append(f"CFTC: {exc}")
        mark("cftc", False, str(exc), exc=True)
    if not out.get("cftc"):
        failed.append("CFTC Traders in Financial Futures returned nothing")
    for name, fn, key in (("Sector ETF flows", gather_etf_flows, "etf_flows"),
                          ("Sector options tide", gather_tide, "tide"),
                          ("Daily short volume", gather_short_volume, "short_volume"),
                          ("Prime broker press", gather_press, "press"),
                          ("Form PF leverage", S.ofr_leverage, "ofr")):
        try:
            out[key] = fn()
            mark(key, bool(out[key]), None if out[key] else "returned nothing")
        except Exception as exc:  # noqa: BLE001
            out[key] = None
            failed.append(f"{name}: {exc}")
            mark(key, False, str(exc), exc=True)
        if not out.get(key):
            failed.append(f"{name} unavailable")
    try:
        out["short_interest"], out["sector_si"] = gather_short_interest()
        mark("short_interest", bool(out["short_interest"]),
             None if out["short_interest"] else "no settled period published yet")
    except Exception as exc:  # noqa: BLE001
        out["short_interest"], out["sector_si"] = None, None
        failed.append(f"Short interest: {exc}")
        mark("short_interest", False, str(exc), exc=True)
    if not out.get("short_interest"):
        failed.append("FINRA short interest not published yet for a settled period")
    out["_failed"] = failed
    out["_health"] = health
    return out


# ── the raw observation log ─────────────────────────────────────────────────
#
# The board that gets stored is DERIVED. These lines are what the providers
# actually said, written once per build and never rewritten, so a later change
# to how a verdict is computed can be applied to weeks already gone. Nothing
# reads them yet — that is deliberate, and it is why this can ship without
# changing a single answer on the page.

# Which provider each raw key came from, and the evidence class it carries.
# The classes match `hf_pulse` exactly: a reading may not change class on its
# way into the record.
OBS_SOURCES = {
    "cftc": ("cftc.tff", S.REGULATORY),
    "short_interest": ("finra.short_interest", S.REGULATORY),
    "short_volume": ("finra.short_volume", S.FLOW_PROXY),
    "ofr": ("ofr.form_pf", S.REGULATORY),
    "etf_flows": ("uw.etf_creations", S.FLOW_PROXY),
    "tide": ("uw.sector_tide", S.FLOW_PROXY),
    "press": ("press.prime_broker", S.PRIME_BROKER),
}

# The CFTC figures worth keeping per market. `lev_net` and `lev_gross` are
# what the verdicts read; the two legs and open interest are kept because a
# net that did not move can hide two legs that did, and no later question can
# recover them once they are gone.
CFTC_METRICS = ("lev_net", "lev_gross", "lev_long", "lev_short", "open_interest")


def observations(raw: dict, at: str) -> list[dict]:
    """Every raw reading in this sweep, as observation lines.

    Pure: it takes the gathered dict and the moment, and returns records. No
    file is touched here, so the whole shape is unit-testable without a
    store — which is how the attribution and two-date rules are proved."""
    recs: list[dict] = []
    engine = f"hf_scan {HF_SCAN_VERSION}"

    def add(key: str, metric: str, value, **kw):
        source, cls = OBS_SOURCES[key]
        recs.append(OBS.observation(source, cls, metric, value, observed_at=at,
                                    engine=engine, **kw))

    for mkey, m in (raw.get("cftc") or {}).items():
        series = m.get("series") or []
        if not series:
            continue
        now_row, prev_row = series[0], (series[1] if len(series) > 1 else {})
        as_of = now_row.get("date")
        public_on = S.cftc_public_on(as_of)
        for metric in CFTC_METRICS:
            if now_row.get(metric) is None:
                continue          # missing stays missing; no zero-fill
            add("cftc", metric, now_row[metric], as_of=as_of, public_on=public_on,
                market=mkey, sector=m.get("sector"), prev=prev_row.get(metric),
                units="contracts")

    si = raw.get("short_interest") or {}
    if si.get("total") is not None:
        sett = si.get("settlement")
        add("short_interest", "shares_short", si["total"], as_of=sett,
            public_on=S.finra_public_on(sett), prev=si.get("prev"),
            units="shares", note=f"{si.get('n_symbols')} symbols reported")
    for sector, row in (raw.get("sector_si") or {}).items():
        add("short_interest", "shares_short", row.get("short"),
            as_of=row.get("settlement"), public_on=S.finra_public_on(row.get("settlement")),
            sector=sector, prev=row.get("prev"), units="shares",
            quality=OBS.PARTIAL,
            note=f"{row.get('n_symbols')} symbols placed in this sector")

    sv = raw.get("short_volume") or {}
    if sv.get("share") is not None:
        prev = (sv["share"] - sv["change"]) if sv.get("change") is not None else None
        # A daily FINRA file is public the same evening it describes.
        add("short_volume", "short_share_of_volume", sv["share"],
            as_of=sv.get("session"), public_on=sv.get("session"), prev=prev,
            units="fraction", note=f"{sv.get('n_days')} sessions in the window")

    for key, row in (raw.get("ofr") or {}).items():
        if row.get("value") is None:
            continue
        add("ofr", key, row["value"], as_of=row.get("as_of"), public_on=None,
            prev=row.get("prev"), units=None, note=row.get("name"))

    flows = raw.get("etf_flows") or {}
    for sector, row in (flows.get("by_sector") or {}).items():
        add("etf_flows", "net_creations", row.get("net"), as_of=row.get("as_of"),
            public_on=row.get("as_of"), sector=sector, symbol=row.get("etf"),
            units="dollars", note=f"{row.get('days')} sessions")
    if flows.get("net_all") is not None:
        add("etf_flows", "net_creations", flows["net_all"], as_of=flows.get("as_of"),
            public_on=flows.get("as_of"), units="dollars",
            note=f"{flows.get('n_etfs')} exchange traded funds")

    for sector, row in (raw.get("tide") or {}).items():
        add("tide", "net_options_premium", row.get("net_premium"),
            as_of=row.get("as_of"), public_on=row.get("as_of"), sector=sector,
            units="dollars", note=f"{row.get('points')} points")

    press = raw.get("press") or {}
    for q in (press.get("quotes") or []):
        # A quote is a claim, so its VALUE is the direction it asserts, and it
        # is stamped PRIME BROKER rather than measured.
        # `as_of` is None by design in hf_press: a note that says "last week"
        # names no date, and inventing one would be the fabrication this whole
        # layer refuses. `public_on` — when the outlet ran it — is real.
        add("press", "prime_broker_claim", q.get("direction"),
            as_of=q.get("as_of"), public_on=q.get("public_on"),
            units="direction", note=(q.get("bank") or None))

    # One health line per provider per attempt, in the same log — so "was this
    # source working?" is a question about the record rather than about a
    # separate structure someone has to remember to update.
    for key, h in (raw.get("_health") or {}).items():
        source, cls = OBS_SOURCES[key]
        recs.append(OBS.health(source, h.get("quality") or OBS.UNAVAILABLE,
                               observed_at=at, evidence_class=cls,
                               engine=engine, note=h.get("note"),
                               n=_counted(raw.get(key))))
    return recs


def _counted(got) -> int | None:
    """How much a provider returned, when that is a countable thing. None
    when it is not — an absent count is not a count of zero."""
    if isinstance(got, dict):
        return len(got)
    if isinstance(got, list):
        return len(got)
    return None


# ── building ────────────────────────────────────────────────────────────────

def build() -> dict:
    """One reading: gather, answer, stamp, store."""
    raw = gather()
    week = week_key(_today())
    prior = _prior_snapshot(week)
    press = raw.get("press") or {}
    board = P.build(
        raw.get("cftc") or {},
        etf_flows=raw.get("etf_flows"), tide=raw.get("tide"),
        short_interest=raw.get("short_interest"), short_volume=raw.get("short_volume"),
        sector_si=raw.get("sector_si"), ofr=raw.get("ofr"), prior=prior,
        prime_broker=press.get("quotes"))
    cftc_dates = [m.get("as_of") for m in (raw.get("cftc") or {}).values() if m.get("as_of")]
    board.update({
        "week": week, "as_of": _now().isoformat(timespec="seconds"),
        "cftc_as_of": max(cftc_dates) if cftc_dates else None,
        "scan_version": HF_SCAN_VERSION,
        "sources": {
            "cftc_markets": len(raw.get("cftc") or {}),
            "cftc_weeks": {k: v.get("weeks") for k, v in (raw.get("cftc") or {}).items()},
            "short_interest": (raw.get("short_interest") or {}).get("settlement"),
            "short_interest_symbols": (raw.get("short_interest") or {}).get("n_symbols"),
            "sector_coverage": (raw.get("short_interest") or {}).get("sector_coverage"),
            "short_volume_session": (raw.get("short_volume") or {}).get("session"),
            "short_volume_days": (raw.get("short_volume") or {}).get("n_days"),
            "etf_flow_as_of": (raw.get("etf_flows") or {}).get("as_of"),
            "tide_sectors": len(raw.get("tide") or {}),
            "ofr_as_of": (raw.get("ofr") or {}).get("lev_top10", {}).get("as_of"),
            "press_quotes": press.get("n_quotes") or 0,
            "press_captured": press.get("n_captured") or 0,
            "press_banks": press.get("banks") or [],
        },
        "press": press or None,
        "unavailable": raw.get("_failed") or [],
        "dates": {"cftc_as_of": long_date(max(cftc_dates) if cftc_dates else None),
                  "short_interest": long_date((raw.get("short_interest") or {}).get("settlement")),
                  "short_volume": long_date((raw.get("short_volume") or {}).get("session")),
                  "ofr": long_date((raw.get("ofr") or {}).get("lev_top10", {}).get("as_of"))},
    })
    # The RAW readings, appended before the derived board is stored. Wrapped
    # because the log must never be able to cost a build: a board that was
    # gathered and answered is worth keeping even if the disk refused the
    # record of it. The count is stamped so a log that silently stopped
    # writing shows up on the board rather than in nobody's log.
    try:
        board["observations_logged"] = OBS.append(observations(raw, board["as_of"]))
    except Exception as exc:  # noqa: BLE001
        board["observations_logged"] = 0
        board["unavailable"] = list(board.get("unavailable") or []) + [
            f"Observation log: {exc}"]

    # The full short-interest table is thousands of rows and is not part of
    # the answer — only the crowded names it produced are kept.
    _save_snapshot(board)
    with _LOCK:
        _STATE.update({"board": board, "as_of": board["as_of"], "week": week, "error": None})
    return board


def _stale() -> bool:
    with _LOCK:
        b, ts = _STATE["board"], _STATE["as_of"]
    if not b or not ts:
        return True
    if b.get("week") != week_key(_today()):
        return True          # a new week always earns a fresh reading
    try:
        then = datetime.fromisoformat(ts)
    except ValueError:
        return True
    return (_now() - then).total_seconds() > float(_knob("refresh_hours")) * 3600.0


def _kick() -> None:
    if not S.available():
        return
    with _LOCK:
        if _STATE["refreshing"]:
            return
        _STATE["refreshing"] = True

    def run():
        try:
            build()
            # Alerts are decided here rather than inside build(), which the
            # tests call directly: building a board must never be a way to
            # send somebody a push.
            if _alert_knob("enabled"):
                try:
                    check_alerts()
                except Exception as exc:  # noqa: BLE001
                    with _LOCK:
                        _STATE["alert_error"] = str(exc)[:300]
        except Exception as exc:  # noqa: BLE001
            with _LOCK:
                _STATE["error"] = str(exc)[:300]
        finally:
            with _LOCK:
                _STATE["refreshing"] = False

    t = threading.Thread(target=run, name="hf-pulse", daemon=True)
    with _LOCK:
        _STATE["thread"] = t
    t.start()


def refresh_now() -> dict:
    build()
    return status()


# ── payloads ────────────────────────────────────────────────────────────────

def snapshot() -> dict:
    if _stale():
        _kick()
    with _LOCK:
        b, refreshing, err = _STATE["board"], _STATE["refreshing"], _STATE["error"]
    if not b:
        return {"ok": True, "available": False, "refreshing": refreshing, "error": err,
                "version": HF_SCAN_VERSION, "pulse_version": P.HF_PULSE_VERSION,
                "note": ("The Pulse has not been read yet. It gathers on first look and once a "
                         "week after that, on the CFTC's schedule."),
                "history": history(12)}
    out = dict(b)
    out.update({"ok": True, "available": True, "refreshing": refreshing, "error": err,
                "version": HF_SCAN_VERSION, "history": history(12)})
    return out


def headline() -> dict:
    """The one sentence the Named Fund Watch shows under its own heading.

    Deliberately narrow: what the universe did, on what evidence, with the
    date. It is handed to the fund cards as a separate block and can never
    become part of a fund's own record."""
    with _LOCK:
        b = _STATE["board"]
    if not b:
        return {"available": False, "class": S.INFERENCE,
                "note": ("The aggregate layer has not been read yet. Nothing here is about "
                         "any one fund.")}
    ex, sec = b.get("exposure") or {}, b.get("sectors") or {}
    bits = []

    def streak_words(q) -> str:
        """Only a streak with a direction is worth saying. A streak of zero
        weeks means this week had no clear direction, and appending that to
        a verdict produces "reducing — no clear direction this week"."""
        st = q.get("streak") or {}
        return f" ({st['word']})" if st.get("weeks") and st.get("direction") else ""

    if ex.get("verdict") and ex["verdict"] != P.NO_DATA:
        bits.append(f"Overall exposure: {ex['verdict'].lower()}{streak_words(ex)}")
    for r in (sec.get("most_sold") or [])[:2]:
        bits.append(f"{r['sector']}: selling{streak_words(r)}")
    for r in (sec.get("most_bought") or [])[:2]:
        bits.append(f"{r['sector']}: buying{streak_words(r)}")
    return {"available": bool(bits), "class": S.INFERENCE, "week": b.get("week"),
            "as_of": b.get("cftc_as_of"), "as_of_text": (b.get("dates") or {}).get("cftc_as_of"),
            "text": " · ".join(bits) if bits else None,
            "confidence": (ex.get("confidence") or {}).get("level"),
            "note": ("This is the hedge fund universe as a whole, from anonymous sources. "
                     "It is not about any one fund and never becomes part of one.")}


def status() -> dict:
    with _LOCK:
        b = _STATE["board"]
        return {"version": HF_SCAN_VERSION, "pulse_version": P.HF_PULSE_VERSION,
                "as_of": _STATE["as_of"], "week": _STATE["week"],
                "refreshing": _STATE["refreshing"], "error": _STATE["error"],
                "available": bool(b), "weeks_stored": len(history(200)),
                "cftc_as_of": (b or {}).get("cftc_as_of"),
                "unavailable": (b or {}).get("unavailable") or [],
                "online": S.available()}


# ── reading the log back: source health, and the daily view ─────────────────
#
# The log has been written since v4.91 and read by nothing. These are the two
# questions it was built to answer. Both are honest about their own depth: an
# answer from a record one day deep says so rather than looking confident.

HEALTH_WINDOW_DAYS = 30
DAILY_DAYS = 14


def _window(days: int) -> str:
    return (_now() - timedelta(days=int(days))).isoformat(timespec="seconds")


def source_health() -> dict:
    """Which sources are working, from the record of what they actually did.

    A query over the log rather than a structure kept beside it. A parallel
    structure has to be updated in the same places the readings are written,
    and the failure mode of that is a health panel that is confidently out of
    date — which is the exact failure it exists to catch.

    BOTH kinds of line are read, and that is not an optimisation to undo. The
    first version passed `metric=OBS.HEALTH` and read only the attempts. It
    looked right and shipped green, because the unit tests call `HL.assess`
    directly and hand it both kinds. On the live board every row came back
    with no newest date — and, far worse, `hours_since_data` was always None,
    so the STALE branch could never be reached. The one state worth having,
    "it answers but its data stopped moving", was unreachable in production
    while the panel said everything was working."""
    recs = OBS.read(since=_window(HEALTH_WINDOW_DAYS))
    card = HL.card(recs, _now().isoformat(timespec="seconds"))
    card["window_days"] = HEALTH_WINDOW_DAYS
    st = OBS.stats()
    card["log"] = st
    if not st.get("available"):
        card["note"] = ("No data directory is configured, so nothing has been "
                        "recorded and nothing can be said about the sources.")
    elif not recs:
        card["note"] = (f"The record holds no attempt in the last "
                        f"{HEALTH_WINDOW_DAYS} days. The log began on the "
                        "deploy that shipped it, so this is what a new record "
                        "looks like, not a fault.")
    return card



def daily(days: int | None = None) -> dict:
    """What each measured source has said, day by day.

    The board answers once a week because the CFTC publishes once a week. Two
    of its inputs move EVERY day and were only ever seen at the moment a
    weekly build happened to look. This is those readings, in order, from the
    record — and it can only reach as far back as the record does, which it
    states rather than implies."""
    n = int(days or DAILY_DAYS)
    recs = [r for r in OBS.read(since=_window(n)) if r.get("metric") != OBS.HEALTH]
    by_source: dict[str, dict] = {}
    for r in recs:
        # One row per source and metric, at market-wide granularity: a daily
        # view of eleven sectors times seven metrics is a spreadsheet, not an
        # answer.
        if r.get("sector") or r.get("symbol") or r.get("market") not in (None, RP.ANCHOR):
            continue
        # A day view is built on the date a reading DESCRIBES. A prime-broker
        # claim has none by design — "last week" names no day — so it belongs
        # in the weekly report, not here.
        if not r.get("as_of"):
            continue
        key = f"{r['source']}:{r['metric']}"
        row = by_source.setdefault(key, {
            "source": r["source"], "metric": r["metric"],
            "label": HL.LABELS.get(r["source"], r["source"]),
            "class": r.get("class"), "units": r.get("units"), "points": []})
        row["points"].append({"as_of": r.get("as_of"), "public_on": r.get("public_on"),
                              "observed_at": r.get("observed_at"),
                              "value": r.get("value"), "change": r.get("change")})
    rows = []
    for row in by_source.values():
        # One point per as_of: a source read twice in a day said the same
        # thing twice, and counting it twice would invent a trend.
        seen, points = set(), []
        for p in sorted(row["points"], key=lambda x: (x.get("as_of") or "",
                                                      x.get("observed_at") or "")):
            if p.get("as_of") in seen:
                points[-1] = p          # the later reading of the same day wins
                continue
            seen.add(p.get("as_of"))
            points.append(p)
        row["points"] = points
        row["n_days"] = len({p.get("as_of") for p in points if p.get("as_of")})
        row["first"] = points[0].get("as_of") if points else None
        row["last"] = points[-1].get("as_of") if points else None
        rows.append(row)
    rows.sort(key=lambda r: (-r["n_days"], r["label"], r["metric"]))
    st = OBS.stats()
    depth = _log_depth_days(st)
    return {
        "available": bool(rows), "window_days": n, "rows": rows,
        "n_rows": len(rows), "log": st, "log_depth_days": depth,
        "version": HF_SCAN_VERSION,
        # The honest sentence, always present, whether or not there are rows.
        "depth_note": _depth_note(depth, n),
    }


def _log_depth_days(st: dict) -> int | None:
    """How many days of record exist at all. None when there is no log."""
    if not st.get("available") or not st.get("first_month"):
        return None
    first = OBS.read(limit=1)
    if not first:
        return None
    at = first[0].get("observed_at")
    try:
        started = datetime.fromisoformat(str(at))
    except (TypeError, ValueError):
        return None
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return max(0, (_now() - started).days)


def _depth_note(depth: int | None, window: int) -> str:
    if depth is None:
        return ("Nothing has been recorded yet, so there is no daily view. "
                "The record starts on the first build after this deploy.")
    if depth < 2:
        return ("The record is less than two days old, so there is nothing to "
                "compare day against day yet. It deepens by itself: every "
                "build appends, and nothing is ever removed.")
    if depth < window:
        return (f"The record reaches back {depth} day"
                f"{'' if depth == 1 else 's'}, not {window}. It began on the "
                "deploy that shipped it and deepens on every build.")
    return (f"The record reaches back {depth} days; this view shows the last "
            f"{window}.")


# ══════════════════════════════════════════════════════════════════════════
# PHASE 3 — the weekly report: assemble, store forever, compare.
#
# One document per ISO week under hf/reports/<week>.json. A re-run inside the
# same week does NOT overwrite: it appends a revision, because a report is a
# record of what was known at a moment and a later rebuild is a second
# moment, not a correction of the first. The newest revision is the current
# report; the older ones stay readable.
# ══════════════════════════════════════════════════════════════════════════

def _report_dir() -> Path | None:
    return None if _DATA_DIR is None else _DATA_DIR / "hf" / "reports"


def _report_path(week: str) -> Path | None:
    d = _report_dir()
    return None if d is None else d / f"{week}.json"


def week_start(d: date) -> str:
    """The Monday of the ISO week — the boundary "filed this week" uses."""
    return (d - timedelta(days=d.weekday())).isoformat()


def _read_week_file(week: str) -> dict | None:
    p = _report_path(week)
    if p is None or not p.exists():
        return None
    return _read_doc(p, "report")


def save_report(rep: dict) -> dict | None:
    """Append this build as a new revision of its week.

    The attribution check runs again here for the same reason the pulse store
    runs it: a file on disk outlives the code that wrote it, and a stored row
    that named a fund against anonymous data would be a permanent error."""
    rows = []
    for c in rep.get("conclusions") or []:
        rows.extend(c.get("inputs") or [])
    if not S.attribution_ok(rows):
        raise ValueError("refusing to store a report that attributes anonymous data to a fund")
    week = rep.get("week")
    p = _report_path(week) if week else None
    if p is None:
        return None
    doc = _read_week_file(week) or {"week": week, "revisions": []}
    revs = doc.get("revisions") or []
    # Number from the builds that have HAPPENED, not from the ones still on
    # disk. Once a week passes the retention limit the list holds only the
    # survivors, so counting them reused the highest number: build 14 wrote
    # a second revision 13, and asking for revision 13 returned the older of
    # the two. The count of builds is its own field for the same reason.
    built = max([int(doc.get("n_revisions") or 0)]
                + [int(r.get("revision") or 0) for r in revs]) + 1
    revs.append({"revision": built, "built_at": rep.get("built_at"), "report": rep})
    keep = int(_report_knob("keep_revisions"))
    doc["revisions"] = revs[-keep:] if keep > 0 else revs
    doc["week"] = week
    doc["n_revisions"] = built
    doc = _stamped(doc, "report")
    try:
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc), encoding="utf-8")
        tmp.replace(p)
    except Exception:  # noqa: BLE001
        return None
    return doc


def report_for(week: str, revision: int | None = None) -> dict | None:
    """A stored week's report — the newest revision unless one is named.

    Normalised on the way out, never on disk: an older report that predates
    a field the card reads gets it filled in here, and the stored bytes stay
    exactly what was written."""
    doc = _read_week_file(week)
    revs = (doc or {}).get("revisions") or []
    if not revs:
        return None
    if revision is None:
        return RPT.normalize(revs[-1].get("report"))
    for r in revs:
        if int(r.get("revision") or 0) == int(revision):
            return RPT.normalize(r.get("report"))
    return None


def report_revisions(week: str) -> list[dict]:
    doc = _read_week_file(week)
    return [{"revision": r.get("revision"), "built_at": r.get("built_at"),
             "built_at_text": RPT.long_date(r.get("built_at"))}
            for r in (doc or {}).get("revisions") or []]


def report_history(limit: int = 60) -> list[dict]:
    """Every stored week, newest first, one line each."""
    d = _report_dir()
    if d is None or not d.exists():
        return []
    out = []
    for p in sorted(d.glob("*.json"), reverse=True)[:limit]:
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        revs = doc.get("revisions") or []
        if not revs:
            continue
        row = RPT.digest(revs[-1].get("report") or {})
        row["n_revisions"] = doc.get("n_revisions") or len(revs)
        out.append(row)
    return out


def _prior_report(this_week: str) -> dict | None:
    """The newest stored report from a DIFFERENT week. Rebuilding inside the
    same week must diff against last week, never against this week's own
    earlier revision — otherwise "what changed" would report the noise
    between two builds an hour apart."""
    d = _report_dir()
    if d is None or not d.exists():
        return None
    for p in sorted(d.glob("*.json"), reverse=True):
        if p.stem == this_week:
            continue
        rep = report_for(p.stem)
        if rep:
            return rep
    return None


def _funds() -> dict:
    if _FUNDS_FN is None:
        return {}
    try:
        return _FUNDS_FN() or {}
    except Exception:  # noqa: BLE001
        return {}


def build_report() -> dict:
    """Assemble this week's report from the board, the fund watch and the
    press, then store it as a new revision."""
    with _LOCK:
        board = _STATE["board"]
    # The board must belong to THIS week before a report is built from it.
    # Taking last week's stored reading here produced a report filed under
    # last week, which `_report_stale` then judged stale forever — so every
    # look at the card appended another revision to a week that was already
    # over, and the pulse was never re-read.
    if not board or board.get("week") != week_key(_today()):
        board = build()
    week = board.get("week") or week_key(_today())
    rep = RPT.build(board, _funds(), board.get("press"), _prior_report(week),
                    week=week, built_at=_now().isoformat(timespec="seconds"),
                    week_start=week_start(_today()))
    rep["scan_version"] = HF_SCAN_VERSION
    save_report(rep)
    with _LOCK:
        _STATE.update({"report": rep, "report_week": week, "report_at": rep["built_at"],
                       "report_error": None})
    return rep


def _report_stale() -> bool:
    with _LOCK:
        rep, ts = _STATE["report"], _STATE["report_at"]
    if not rep or not ts:
        return True
    if rep.get("week") != week_key(_today()):
        return True
    try:
        then = datetime.fromisoformat(ts)
    except ValueError:
        return True
    return (_now() - then).total_seconds() > float(_report_knob("rebuild_hours")) * 3600.0


def _kick_report() -> None:
    if not S.available():
        return
    with _LOCK:
        if _STATE["report_refreshing"]:
            return
        _STATE["report_refreshing"] = True

    def run():
        try:
            build_report()
        except Exception as exc:  # noqa: BLE001
            with _LOCK:
                _STATE["report_error"] = str(exc)[:300]
        finally:
            with _LOCK:
                _STATE["report_refreshing"] = False

    t = threading.Thread(target=run, name="hf-report", daemon=True)
    t.start()


def _load_latest_report() -> None:
    h = report_history(1)
    if not h:
        return
    rep = report_for(h[0]["week"])
    if rep:
        with _LOCK:
            _STATE.update({"report": rep, "report_week": rep.get("week"),
                           "report_at": rep.get("built_at")})


def report(week: str | None = None, revision: int | None = None) -> dict:
    """The current report, or a stored week's. Builds lazily on first look."""
    if week:
        rep = report_for(week, revision)
        if not rep:
            return {"ok": False, "available": False, "week": week,
                    "error": f"no report stored for {week}",
                    "history": report_history(60)}
        return {"ok": True, "available": True, **rep,
                "revisions": report_revisions(week), "history": report_history(60)}
    if _report_stale():
        _kick_report()
    with _LOCK:
        rep, refreshing, err = _STATE["report"], _STATE["report_refreshing"], _STATE["report_error"]
    if not rep:
        return {"ok": True, "available": False, "refreshing": refreshing, "error": err,
                "version": RPT.HF_REPORT_VERSION, "scan_version": HF_SCAN_VERSION,
                "note": ("The weekly report has not been assembled yet. It is built from the "
                         "Pulse, the Named Fund Watch and the prime-broker headlines, once a "
                         "week on the CFTC's schedule."),
                "history": report_history(60)}
    return {"ok": True, "available": True, "refreshing": refreshing, "error": err,
            **rep, "revisions": report_revisions(rep.get("week") or ""),
            "history": report_history(60)}


def report_compare(week_a: str, week_b: str) -> dict:
    a, b = report_for(week_a), report_for(week_b)
    if not a:
        return {"ok": False, "error": f"no report stored for {week_a}"}
    if not b:
        return {"ok": False, "error": f"no report stored for {week_b}"}
    return RPT.compare(a, b)


def report_now() -> dict:
    build_report()
    return report_status()


def report_status() -> dict:
    with _LOCK:
        rep = _STATE["report"]
        # `version` describes the document being served, not the code doing
        # the serving. Between a deploy and the next rebuild those differ,
        # and a status that reported the running module's number claimed a
        # shape the stored document did not have.
        return {"version": (rep or {}).get("version") or RPT.HF_REPORT_VERSION,
                "code_version": RPT.HF_REPORT_VERSION,
                "press_version": PRESS.HF_PRESS_VERSION,
                "scan_version": HF_SCAN_VERSION,
                "week": _STATE["report_week"], "built_at": _STATE["report_at"],
                "refreshing": _STATE["report_refreshing"], "error": _STATE["report_error"],
                "available": bool(rep), "weeks_stored": len(report_history(200)),
                "n_conflicts": (rep or {}).get("n_conflicts"),
                "n_quotes": ((rep or {}).get("press") or {}).get("n_quotes"),
                "online": S.available()}


# ══════════════════════════════════════════════════════════════════════════
# PHASE 4 — the outcome grader: did the reading precede the move?
#
# Every limitation section since Phase 2 has carried the line "nothing here
# is calibrated against outcomes yet." This is that calibration.
#
# Crowding can be graded across three years because it is computed from the
# CFTC series and nothing else: truncating that series at week W reproduces
# exactly what the board would have said in week W, with no data that
# arrived later. The four weekly verdicts cannot — they need short interest
# and flows that are not kept historically — so they are graded only from
# readings stored since the board started keeping them.
# ══════════════════════════════════════════════════════════════════════════

DEFAULTS["grade"] = {
    "min_history_weeks": 52,    # a reconstructed week needs this much past to rank against
    "min_graded_weeks": 20,     # below this, no share is offered as a finding
    "rebuild_hours": 168,       # once a week; the inputs move once a week
    "retry_hours": 1,           # cooldown after a build that priced nothing
    "closes_timeframe": "3Y",   # how much weekly candle history to ask for
}


def _grade_knob(name: str):
    try:
        return (config().get("grade") or {}).get(name, DEFAULTS["grade"][name])
    except Exception:  # noqa: BLE001
        return DEFAULTS["grade"][name]


def grade_symbols() -> list[str]:
    """Every proxy the grader prices, deduplicated."""
    return sorted({*GR.GRADE_PROXY.values(), *GR.SECTOR_PROXY.values(), "SPY"})


def gather_weekly_closes(symbols: list[str] | None = None) -> dict:
    """One weekly close per ISO week per proxy.

    Unusual Whales returns weekly candles whose `date` is the Monday of the
    ISO week, which is the key the board already files readings under, so
    the two line up without any date arithmetic here."""
    uw = _uw()
    if uw is None or not hasattr(uw, "ohlc"):
        return {}
    tf = str(_grade_knob("closes_timeframe"))
    out: dict[str, dict] = {}
    for sym in (symbols or grade_symbols()):
        try:
            data = uw.ohlc(sym, "1w", tf)
        except Exception:  # noqa: BLE001
            continue
        # The client unwraps the envelope for some endpoints and not others,
        # the same difference that broke the sector tide in v4.86.
        rows = data.get("data") if isinstance(data, dict) else data
        if not rows:
            continue
        by_week = {}
        for r in rows:
            try:
                d = date.fromisoformat(str(r.get("date"))[:10])
                close = float(r.get("close"))
            except (TypeError, ValueError):
                continue
            by_week[GR.week_key(d)] = close
        if by_week:
            out[sym] = by_week
    return out


def crowded_history(cftc: dict, min_history: int | None = None) -> list[dict]:
    """Crowding as it would have read in every past week.

    Point in time by construction: for week W the series is truncated so
    that W is the newest row, and `hf_pulse.crowding` sees exactly the
    history that existed then. Nothing later can leak into the percentile.

    The CFTC report describes Tuesday of week W and is published that
    Friday, so a reading dated week W was in hand before week W closed —
    which is why grading forward from week W's own close is fair rather
    than a peek."""
    if not cftc:
        return []
    floor = int(min_history if min_history is not None else _grade_knob("min_history_weeks"))
    rows = []
    # Market by market, each as deep as its OWN series allows. Slicing every
    # market together to the shortest one's depth cut all twelve down to the
    # 69 weeks the Communication Services contract has, throwing away two
    # years of the S&P's history for no reason.
    for key, m in (cftc or {}).items():
        series = m.get("series") or []
        for i in range(max(0, len(series) - floor)):
            window = series[i:]
            # `as_of` has to move with the window. Carrying the market's
            # original as_of labelled every reconstructed week with today's
            # date, so 204 rows all landed in the same week.
            one = {key: {**m, "series": window, "as_of": window[0].get("date")}}
            try:
                board = P.crowding(one)
            except Exception:  # noqa: BLE001
                continue
            for r in board.get("markets") or []:
                as_of = r.get("as_of")
                try:
                    wk = GR.week_key(date.fromisoformat(str(as_of)[:10]))
                except (TypeError, ValueError):
                    continue
                rows.append({"week": wk, "market": r.get("market"), "key": r.get("key"),
                             "state": r.get("state"), "side": r.get("side"), "as_of": as_of})
    return rows


# ── the grade store ─────────────────────────────────────────────────────────

def _grade_path() -> Path | None:
    return None if _DATA_DIR is None else _DATA_DIR / "hf" / "grades.json"


def save_grades(card: dict) -> None:
    p = _grade_path()
    if p is None:
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(_stamped(card, "grades")), encoding="utf-8")
        tmp.replace(p)
    except Exception:  # noqa: BLE001
        pass


def _load_grades() -> None:
    p = _grade_path()
    if p is None or not p.exists():
        return
    try:
        card = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return
    with _LOCK:
        _STATE.update({"grades": card, "grades_at": card.get("as_of")})


def data_week(row: dict) -> str | None:
    """The week a stored reading DESCRIBES, not the week it was built in.

    The board stamps a snapshot with the calendar week it ran in, but the
    CFTC report it read is dated the Tuesday before and published that
    Friday — so a board built on Monday of week 37 is reading week 36's
    data. The crowding backfill has always filed a reading under its data
    week; the stored verdicts were filed under the build week, and the
    grader then priced the two from weeks a week apart inside one card. It
    showed up live as a single reading stamped 2026-W37 whose `cftc_as_of`
    was 2026-09-01, which is 2026-W36.

    With one stored reading that was invisible. With a replayed record
    beside it, it would have mis-priced every week."""
    stamped = row.get("cftc_as_of")
    try:
        return GR.week_key(date.fromisoformat(str(stamped)[:10]))
    except (TypeError, ValueError):
        return row.get("week")


def stored_readings() -> list[dict]:
    """The weeks the board itself recorded, keyed by the data they describe.

    One reading a week (v5.51): until a new futures report is out, the next
    week's board reads the same one again. The first of them is kept; the
    later one also had what came out after that week."""
    out: dict[str, dict] = {}
    for h in history(400):             # newest first, so the earliest board wins
        wk = data_week(h)
        if wk:
            out[wk] = {"week": wk, "verdicts": h.get("verdicts") or {}}
    return sorted(out.values(), key=lambda r: r["week"], reverse=True)


def replayed_readings() -> list[dict]:
    """The weeks recomputed from data as it stood then.

    A stored week always wins over a replayed one for the same week: the
    board's own record is what it actually published, and the replay is a
    reconstruction of what it would have."""
    with _LOCK:
        card = _STATE.get("replay")
    if not card:
        card = load_replay() or {}
    have = {r["week"] for r in stored_readings()}
    return [r for r in (card.get("readings") or []) if r.get("week") not in have]


def build_grades() -> dict:
    """Reconstruct the crowding history, price it, and grade both layers."""
    raw_cftc = S.cftc_all()
    weeks = crowded_history(raw_cftc)
    closes = gather_weekly_closes()
    stored, replayed = stored_readings(), replayed_readings()
    readings = stored + replayed
    with _LOCK:
        replay_card = _STATE.get("replay")
    if not replay_card:
        replay_card = load_replay()
    card = GR.build(weeks, readings, closes,
                    min_n=int(_grade_knob("min_graded_weeks")),
                    source="CFTC Traders in Financial Futures, reconstructed week by week",
                    as_of=_now().isoformat(timespec="seconds"))
    card.update({"scan_version": HF_SCAN_VERSION,
                 "proxies_priced": sorted(closes),
                 "n_proxies": len(closes),
                 "cftc_markets": len(raw_cftc),
                 "min_history_weeks": int(_grade_knob("min_history_weeks")),
                 # Where the graded weeks came from. A reader is owed the
                 # difference: one is what the board published, the other is
                 # what it would have published had it existed then.
                 "readings_from": {"recorded": len(stored), "replayed": len(replayed),
                                   "replay_version": (replay_card or {}).get("version")},
                 # Carried onto the grade card so the panel reads one payload
                 # rather than joining two that can disagree about how deep
                 # each question goes.
                 "replay_coverage": (replay_card or {}).get("coverage"),
                 "headline": GR.headline(card),
                 "unavailable": ([] if closes else
                                 ["Weekly closes unavailable, so nothing could be graded."])})
    if not closes:
        # Nothing was priced, so nothing was graded. Storing this and
        # stamping it fresh would cache an outage as a finished answer for a
        # week: the panel would show an empty table, report itself available,
        # and never retry once the provider came back. So it is not stored.
        #
        # But "not stored" alone meant "still stale", and every look at the
        # panel then started another full reconstruction — the panel polls
        # every twenty seconds while one is running, so an outage spun the
        # CFTC and proxy calls continuously instead of waiting for the
        # provider to come back. The retry stamp below is the wait. An
        # explicit rebuild ignores it, because a person asking is not a loop.
        with _LOCK:
            _STATE["grades_error"] = ("No weekly closes were returned, so the record could not "
                                      "be graded. Nothing was stored; it will try again in "
                                      f"{int(_grade_knob('retry_hours'))} hour(s).")
            _STATE["grades_retry_at"] = (_now() + timedelta(
                hours=float(_grade_knob("retry_hours")))).isoformat(timespec="seconds")
        return card
    save_grades(card)
    with _LOCK:
        _STATE.update({"grades": card, "grades_at": card["as_of"], "grades_error": None,
                       "grades_retry_at": None})
    return card


def _grades_stale() -> bool:
    with _LOCK:
        card, ts = _STATE.get("grades"), _STATE.get("grades_at")
        retry_at = _STATE.get("grades_retry_at")
    # A failed build sets a cooldown. Until it passes the answer is "not
    # yet", not "try again right now".
    if retry_at:
        try:
            if _now() < datetime.fromisoformat(retry_at):
                return False
        except ValueError:
            pass
    if not card or not ts:
        return True
    try:
        then = datetime.fromisoformat(ts)
    except ValueError:
        return True
    return (_now() - then).total_seconds() > float(_grade_knob("rebuild_hours")) * 3600.0


def _kick_grades() -> None:
    if not S.available():
        return
    with _LOCK:
        if _STATE.get("grades_refreshing"):
            return
        _STATE["grades_refreshing"] = True

    def run():
        try:
            build_grades()
        except Exception as exc:  # noqa: BLE001
            with _LOCK:
                _STATE["grades_error"] = str(exc)[:300]
        finally:
            with _LOCK:
                _STATE["grades_refreshing"] = False

    threading.Thread(target=run, name="hf-grade", daemon=True).start()


def grades() -> dict:
    if _grades_stale():
        _kick_grades()
    with _LOCK:
        card = _STATE.get("grades")
        refreshing, err = _STATE.get("grades_refreshing"), _STATE.get("grades_error")
    if not card:
        return {"ok": True, "available": False, "refreshing": refreshing, "error": err,
                "version": GR.HF_GRADE_VERSION, "scan_version": HF_SCAN_VERSION,
                "note": ("The record has not been graded yet. It reconstructs three years of "
                         "crowding from the CFTC series and prices what followed, which takes "
                         "about a minute the first time.")}
    return {"ok": True, "available": True, "refreshing": refreshing, "error": err, **card}


def grades_now() -> dict:
    build_grades()
    return grade_status()


def grade_status() -> dict:
    with _LOCK:
        card = _STATE.get("grades")
        # The card's version, not the module's. A grade card is rebuilt
        # weekly, so after a deploy the stored one can be several versions
        # behind — and a status saying 1.0.1 while serving a 1.0.0 card is
        # how a counting bug survived a live check.
        return {"version": (card or {}).get("version") or GR.HF_GRADE_VERSION,
                "code_version": GR.HF_GRADE_VERSION,
                "scan_version": HF_SCAN_VERSION,
                "as_of": _STATE.get("grades_at"),
                "refreshing": bool(_STATE.get("grades_refreshing")),
                "error": _STATE.get("grades_error"),
                "retry_after": _STATE.get("grades_retry_at"),
                "available": bool(card),
                "n_market_weeks": (card or {}).get("n_market_weeks"),
                "n_crowded_weeks": (card or {}).get("n_crowded_weeks"),
                "n_crowded_weeks_graded": (card or {}).get("n_crowded_weeks_graded"),
                "n_readings": (card or {}).get("n_readings"),
                "n_proxies": (card or {}).get("n_proxies"),
                "online": S.available()}


# ══════════════════════════════════════════════════════════════════════════
# PHASE 5 — replaying the four weekly verdicts (HEDGE_FUND_INTEL.md §12)
#
# The grader can price three years of crowding but only the weeks of the four
# verdicts the board has stored since it began keeping them. `hf_replay`
# recomputes those verdicts for past weeks from the data as it stood then;
# this section fetches the three histories it needs and stores the result.
# ══════════════════════════════════════════════════════════════════════════

DEFAULTS["replay"] = {
    "min_history_weeks": 12,     # shortest truncated series worth reading a verdict from
    "rebuild_hours": 168,        # the CFTC moves weekly, so the replay does too
    "retry_hours": 1,            # after a build that reconstructed nothing
    "si_settlements": 60,        # short-interest readings to fetch (~2½ years)
    "shvol_budget_days": 40,     # daily short-volume files per build; the cache deepens
    "shvol_max_days": 800,       # ceiling on the cached daily shares
    "flow_days": 900,            # calendar days of ETF creations to ask for
}


def _replay_knob(name: str):
    try:
        return (config().get("replay") or {}).get(name, DEFAULTS["replay"][name])
    except Exception:  # noqa: BLE001
        return DEFAULTS["replay"][name]


# ── the daily short-volume share, cached one number per session ─────────────

def _shvol_path() -> Path | None:
    return None if _DATA_DIR is None else _DATA_DIR / "hf" / "shvol_daily.json"


def load_shvol() -> dict:
    """The cached short share of volume, {session: share}.

    Each FINRA daily file is several megabytes and yields exactly one number
    the verdict reads. Fetching them again on every rebuild would move
    gigabytes to recompute a few hundred floats, so the numbers are kept and
    the files are not."""
    p = _shvol_path()
    if p is None or not p.exists():
        return {}
    doc = _read_doc(p, "shvol")
    if doc is None:
        return {}
    try:
        return {k: float(v) for k, v in (doc.get("shares") or {}).items() if v is not None}
    except (ValueError, AttributeError):
        return {}


def save_shvol(shares: dict) -> None:
    p = _shvol_path()
    if p is None:
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(_stamped(
        {"shares": shares, "n": len(shares),
         "saved_at": _now().isoformat(timespec="seconds")}, "shvol")),
        encoding="utf-8")
    tmp.replace(p)


def gather_shvol_history(budget: int | None = None) -> dict:
    """Deepen the cached daily short-volume shares, a bounded number per run.

    Deliberately incremental. Reading eight hundred daily files in one build
    would take most of an hour and hold a worker the whole time, so each
    build walks back over the sessions it does not yet have and stops at its
    budget. The `shorts` question therefore starts shallow and reaches
    further back every week, and the panel reports how far it got rather
    than pretending to a depth it has not reached."""
    import market_calendar as _cal
    shares = load_shvol()
    budget = int(budget if budget is not None else _replay_knob("shvol_budget_days"))
    ceiling = int(_replay_knob("shvol_max_days"))
    fetched = 0
    d = _today()
    # Walk back until the budget is spent or the ceiling is reached, skipping
    # sessions already cached — a resumed walk, not a restarted one.
    for _ in range(ceiling * 2):
        if fetched >= budget or len(shares) >= ceiling:
            break
        d = _cal.previous_session(d)
        key = d.isoformat()
        if key in shares:
            continue
        got = S.finra_short_volume(d)
        fetched += 1
        if got and got.get("market_share") is not None:
            shares[key] = float(got["market_share"])
    if fetched:
        save_shvol(shares)
    return shares


# ── short interest, one aggregate per settlement ────────────────────────────

def gather_si_history(n: int | None = None) -> list[dict]:
    """The market-wide short-interest total for each published settlement.

    Only the total, its change and the symbol count reach the verdict, so
    the per-symbol rows are summed and dropped rather than stored. Each
    reading carries the date it became public, because that — not the
    settlement date — decides which week could have read it."""
    n = int(n if n is not None else _replay_knob("si_settlements"))
    out = []
    for sett in S.finra_settlements(_today(), n=n):
        rows = S.finra_short_interest(sett)
        if not rows:
            continue
        total = sum(r["short"] for r in rows.values() if r.get("short") is not None)
        prev = sum(r["short_prev"] for r in rows.values() if r.get("short_prev") is not None)
        out.append({"settlement": sett, "public_on": S.finra_public_on(sett),
                    "total": total, "prev": prev, "change": total - prev,
                    "n_symbols": len(rows)})
    return out


# ── ETF creations, per session ──────────────────────────────────────────────

def parse_in_outflow(data) -> dict[str, float]:
    """One ETF's creations minus redemptions, by session.

    Written tolerantly on purpose: this endpoint is not one the board reads
    daily, and the field carrying the figure is confirmed only against the
    live deployment. Anything without a date and a number is skipped rather
    than guessed at, and the caller reports how many rows survived so a
    silent zero cannot pass for a quiet week."""
    rows = data.get("data") if isinstance(data, dict) else data
    out: dict[str, float] = {}
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        day = str(r.get("date") or r.get("session") or "")[:10]
        if not day:
            continue
        for field in ("change", "net_flow", "flow", "in_out_flow", "net"):
            v = r.get(field)
            if v is None:
                continue
            try:
                out[day] = out.get(day, 0.0) + float(v)
            except (TypeError, ValueError):
                continue
            break
    return out


def gather_flow_history() -> tuple[dict, dict]:
    """Net ETF creations per session, across the same tickers the live board
    sums, and a note on what was actually fetched.

    The universe is read from the daily endpoint rather than assumed. The
    live gatherer adds up every row that endpoint returns — SPY and anything
    else alongside the eleven sector funds — so a replay built from the
    eleven alone would produce a different `net_all` and therefore a
    different answer wearing the same name."""
    uw = _uw()
    if uw is None or not hasattr(uw, "etf_in_outflow"):
        return {}, {"available": False, "why": "no ETF in-and-out-flow endpoint on this client"}
    tickers = []
    try:
        snap = uw.sector_flow() if hasattr(uw, "sector_flow") else None
        rows = (snap or {}).get("data") if isinstance(snap, dict) else snap
        tickers = [str(r.get("ticker") or "").upper() for r in (rows or []) if r.get("ticker")]
    except Exception:  # noqa: BLE001
        tickers = []
    if not tickers:
        # Without the live universe the sum cannot be the same sum.
        return {}, {"available": False,
                    "why": "the daily sector-ETF endpoint did not say which funds it sums"}
    end = _today()
    start = end - timedelta(days=int(_replay_knob("flow_days")))
    daily: dict[str, float] = {}
    got, empty = 0, []
    for t in tickers:
        try:
            data = uw.etf_in_outflow(t, start_date=start.isoformat(), end_date=end.isoformat())
        except Exception:  # noqa: BLE001
            empty.append(t)
            continue
        per_day = parse_in_outflow(data)
        if not per_day:
            empty.append(t)
            continue
        got += 1
        for day, v in per_day.items():
            daily[day] = daily.get(day, 0.0) + v
    note = {"available": bool(daily), "n_tickers": len(tickers), "n_with_rows": got,
            "no_rows": sorted(empty), "n_sessions": len(daily),
            "first": min(daily) if daily else None, "last": max(daily) if daily else None,
            "why": None if daily else "the in-and-out-flow endpoint returned no dated rows"}
    if got and got < len(tickers):
        # A partial universe is a different sum, so it is refused rather than
        # quietly summed over whichever funds happened to answer.
        return {}, {**note, "available": False,
                    "why": f"only {got} of {len(tickers)} funds returned rows, so the "
                           "total would not be the total the board adds up"}
    return daily, note


# ── the replayed record ─────────────────────────────────────────────────────

def _replay_path() -> Path | None:
    return None if _DATA_DIR is None else _DATA_DIR / "hf" / "replay.json"


def save_replay(card: dict) -> None:
    p = _replay_path()
    if p is None:
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(_stamped(card, "replay")), encoding="utf-8")
    tmp.replace(p)


def load_replay() -> dict | None:
    p = _replay_path()
    if p is None or not p.exists():
        return None
    return _read_doc(p, "replay")


def build_replay() -> dict:
    """Recompute the four weekly verdicts for every week the record reaches."""
    cftc = S.cftc_all()
    settlements = gather_si_history()
    shvol = gather_shvol_history()
    flows, flow_note = gather_flow_history()
    card = RP.build(cftc, settlements=settlements, short_volume_daily=shvol,
                    etf_flow_daily=flows,
                    min_history=int(_replay_knob("min_history_weeks")),
                    as_of=_now().isoformat(timespec="seconds"),
                    source="CFTC, FINRA and ETF creations, each read as of the week replayed")
    card.update({"scan_version": HF_SCAN_VERSION,
                 "sources": {"cftc_markets": len(cftc),
                             "si_settlements": len(settlements),
                             "si_first": min((s["public_on"] for s in settlements
                                              if s.get("public_on")), default=None),
                             "shvol_days": len(shvol),
                             "shvol_first": min(shvol) if shvol else None,
                             "etf_flows": flow_note}})
    if not card.get("n_readings"):
        # Nothing was reconstructed, so there is nothing to store. Stamping
        # this fresh would cache an outage as a finished record for a week —
        # the same trap the grader fell into — and leaving it merely stale
        # would rebuild it on every look, so it waits.
        with _LOCK:
            _STATE["replay_error"] = (
                "No week could be replayed, so nothing was stored. It will try again in "
                f"{int(_replay_knob('retry_hours'))} hour(s).")
            _STATE["replay_retry_at"] = (_now() + timedelta(
                hours=float(_replay_knob("retry_hours")))).isoformat(timespec="seconds")
        return card
    save_replay(card)
    with _LOCK:
        _STATE.update({"replay": card, "replay_at": card["as_of"],
                       "replay_error": None, "replay_retry_at": None})
    return card


def _load_replay() -> None:
    """Bring the stored replay back into memory at start-up.

    It was missing. `configure` loaded the board, the report and the grades
    but not this, so every deploy ignored a card on disk that takes minutes
    to rebuild and immediately rebuilt it. The grader never noticed because
    `replayed_readings` falls back to the file, which is exactly why the
    hole survived: the expensive path was covered and the cheap one was
    not."""
    card = load_replay()
    if not card:
        return
    with _LOCK:
        _STATE.update({"replay": card, "replay_at": card.get("as_of")})


def _replay_stale() -> bool:
    with _LOCK:
        card, ts = _STATE.get("replay"), _STATE.get("replay_at")
        retry_at = _STATE.get("replay_retry_at")
    if retry_at:
        try:
            if _now() < datetime.fromisoformat(retry_at):
                return False
        except ValueError:
            pass
    if not card or not ts:
        return True
    try:
        then = datetime.fromisoformat(ts)
    except ValueError:
        return True
    return (_now() - then).total_seconds() > float(_replay_knob("rebuild_hours")) * 3600.0


def _kick_replay() -> None:
    if not S.available():
        return
    with _LOCK:
        if _STATE.get("replay_refreshing"):
            return
        _STATE["replay_refreshing"] = True

    def run():
        try:
            build_replay()
        except Exception as exc:  # noqa: BLE001
            with _LOCK:
                _STATE["replay_error"] = str(exc)[:300]
        finally:
            with _LOCK:
                _STATE["replay_refreshing"] = False

    threading.Thread(target=run, name="hf-replay", daemon=True).start()


def replay() -> dict:
    if _replay_stale():
        _kick_replay()
    with _LOCK:
        card = _STATE.get("replay")
        refreshing, err = _STATE.get("replay_refreshing"), _STATE.get("replay_error")
    if not card:
        return {"ok": True, "available": False, "refreshing": refreshing, "error": err,
                "version": RP.HF_REPLAY_VERSION, "scan_version": HF_SCAN_VERSION,
                "note": ("The four weekly answers have not been replayed yet. It recomputes "
                         "them for every past week from the data as it stood in that week, "
                         "which takes a few minutes the first time.")}
    # The weeks themselves are hundreds of rows and nothing renders them, so
    # the payload carries the coverage and the sources and leaves them out.
    slim = {k: v for k, v in card.items() if k != "weeks"}
    return {"ok": True, "available": True, "refreshing": refreshing, "error": err, **slim}


def replay_now() -> dict:
    build_replay()
    return replay_status()


def replay_status() -> dict:
    with _LOCK:
        card = _STATE.get("replay")
        return {"version": (card or {}).get("version") or RP.HF_REPLAY_VERSION,
                "code_version": RP.HF_REPLAY_VERSION,
                "scan_version": HF_SCAN_VERSION,
                "as_of": _STATE.get("replay_at"),
                "refreshing": bool(_STATE.get("replay_refreshing")),
                "error": _STATE.get("replay_error"),
                "retry_after": _STATE.get("replay_retry_at"),
                "available": bool(card),
                "n_weeks": (card or {}).get("n_weeks"),
                "n_readings": (card or {}).get("n_readings"),
                "sources": (card or {}).get("sources"),
                "online": S.available()}


# ══════════════════════════════════════════════════════════════════════════
# PHASE 5B — the names behind the crowd (HEDGE_FUND_INTEL.md §13)
#
# The Pulse says a market is crowded and the short side already names stocks,
# anonymously, out of FINRA's short interest. This is the long side, and it
# is attributable: every row comes from a named manager's own 13F.
# ══════════════════════════════════════════════════════════════════════════

def _positions() -> list[dict]:
    if _POSITIONS_FN is None:
        return []
    try:
        return _POSITIONS_FN() or []
    except Exception:  # noqa: BLE001
        return []


def names() -> dict:
    """Which names the readable books agree on, built fresh from what the
    Named Fund Watch has read.

    Not stored. A 13F changes four times a year and the watch already keeps
    the filings; another copy on disk would be a second thing to keep in
    step with the first, and this costs nothing to recompute."""
    rows = _positions()
    card = NM.build(rows, as_of=_now().isoformat(timespec="seconds"))
    card["headline"] = NM.headline(card)
    card["scan_version"] = HF_SCAN_VERSION
    return {"ok": True, "available": bool(card["held"] or card["bought"] or card["sold"]),
            **card}


# ══════════════════════════════════════════════════════════════════════════
# PHASE 6 — alerts (HEDGE_FUND_INTEL.md §14)
#
# The board stops being only a page you visit. `hf_alert` decides what is
# worth a push; this keeps the record of what was already sent and hands the
# words to whatever the app uses to deliver them.
# ══════════════════════════════════════════════════════════════════════════

DEFAULTS["alerts"] = {
    "enabled": True,
    "cap_per_run": 6,             # pushes per run, however much is waiting
    "keep_sent": 200,             # how many sent alerts are remembered
    "kinds": list(AL.DEFAULT_KINDS),
}


def _alert_knob(name):
    try:
        return (config().get("alerts") or {}).get(name, DEFAULTS["alerts"][name])
    except Exception:  # noqa: BLE001
        return DEFAULTS["alerts"][name]


def _alerts_path() -> Path | None:
    return None if _DATA_DIR is None else _DATA_DIR / "hf" / "alerts.json"


def load_alerts() -> dict:
    p = _alerts_path()
    if p is None or not p.exists():
        return {"sent": [], "crowding_state": {}, "primed": False}
    doc = _read_doc(p, "alerts")
    if doc is None:
        return {"sent": [], "crowding_state": {}, "primed": False}
    return {"sent": doc.get("sent") or [], "crowding_state": doc.get("crowding_state") or {},
            "primed": bool(doc.get("primed"))}


def save_alerts(doc: dict) -> None:
    p = _alerts_path()
    if p is None:
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(_stamped(doc, "alerts")), encoding="utf-8")
    tmp.replace(p)


def push_ready() -> bool:
    """Can a notification actually be delivered right now?

    Asked rather than inferred from the sender existing: the sender is
    injected as a lambda that is present either way, so treating it as proof
    of a configured provider marked undelivered alerts as sent."""
    if _PUSH_READY_FN is not None:
        try:
            return bool(_PUSH_READY_FN())
        except Exception:  # noqa: BLE001
            return False
    return _ALERT_FN is not None


def check_alerts(send: bool = True) -> dict:
    """What deserves a push; see _check_alerts. A preview needs no turn."""
    if not send:
        return _check_alerts(send=False)
    with _ALERT_RUN:
        return _check_alerts()


def _check_alerts(send: bool = True) -> dict:
    """Decide what deserves a push, send it, and remember that it went.

    `send=False` answers the same question without delivering anything,
    which is what the panel calls to show what would fire.

    A run with no sender configured still records everything and stays
    silent. That is deliberate: it means switching push on later delivers
    the next genuine change rather than every state that has been sitting
    there quietly since the board started."""
    store = load_alerts()
    board = _STATE.get("board") or {}
    with _LOCK:
        report = _STATE.get("report")
    funds = _funds()
    card = AL.build(board, funds, report,
                    last_crowding=store.get("crowding_state"),
                    sent_keys=[s.get("key") for s in store.get("sent") or []],
                    # Not primed until a pass has run AND there is something
                    # to send with. `send` is deliberately NOT part of this:
                    # priming decides what WOULD fire, delivery is the early
                    # return below. Folding them together made the panel's
                    # preview claim a quiet week during a noisy one.
                    primed=bool(store.get("primed")) and push_ready(),
                    cap=int(_alert_knob("cap_per_run")),
                    kinds=tuple(_alert_knob("kinds") or AL.DEFAULT_KINDS),
                    today=_today(),
                    as_of=_now().isoformat(timespec="seconds"))
    if not card.get("attribution_ok"):
        # Never send a batch that breaks the attribution rule. A push is the
        # one place a reader cannot click through to check.
        card["send"], card["n_send"] = [], 0
        card["blocked"] = "an alert carried a fund name on anonymous evidence"
        return card
    if not send:
        return card
    delivered, refused = [], set()
    for row in card["send"]:
        words = row.get("rendered") or AL.render(row)
        # Only a real delivery is recorded as one. One the provider refused is
        # not remembered at all, so the next run tries it again (v5.51: it
        # was filed under "seen", and one refusal silenced it for good).
        did = phone_push.send(_ALERT_FN, words["title"], words["message"], priority=words.get("priority", 0))
        if did == phone_push.FAILED:
            refused.add(row["key"])
            if row["kind"] == AL.CROWDING:
                card["crowding_state"][row["market_key"]] = row["was"]
        delivered.append({"key": row["key"], "kind": row["kind"],
                          "at": card["as_of"], "sent": did == phone_push.SENT,
                          "title": words["title"], "message": words["message"]})
    # Everything SEEN is remembered, not only what was delivered — a held
    # alert must never arrive later dressed as new.
    keep = int(_alert_knob("keep_sent"))
    already = {s.get("key") for s in store["sent"]}
    for key in card["remember"]:
        if key not in already and key not in refused:
            row = next((d for d in delivered if d["key"] == key), None)
            store["sent"].append(row or {"key": key, "at": card["as_of"], "sent": False,
                                         "kind": next((c["kind"] for c in card["send"] + card["held"]
                                                       if c["key"] == key), None)})
    store["sent"] = store["sent"][-keep:]
    store["crowding_state"] = card["crowding_state"]
    # A pass before the first EDGAR sweep has not seen the filings yet, and
    # calling it the first run would make a week of them look new (v5.51).
    store["primed"] = store["primed"] or funds.get("last_sweep", True) is not None
    save_alerts(store)
    card["delivered"] = delivered
    return card


def alerts_check() -> dict:
    """Look now, and send whatever has become true since the last look.

    The public entry point for anything that has just learned something —
    the EDGAR sweep, the route below, a future scheduler. Before this the
    ONLY caller of `check_alerts` was the pulse worker, gated by a
    twelve-hour staleness check, so a SCHEDULE 13D that the six-hourly watch
    sweep already had in hand could wait half a day for a clock it has
    nothing to do with. A filing has its own clock and this is it.

    Honours the enabled knob, and reports the reason rather than pretending
    to have looked when it did not."""
    if not _alert_knob("enabled"):
        return {"ok": True, "checked": False, "n_sent": 0,
                "note": "Alerts are switched off in the thresholds file."}
    try:
        card = check_alerts()
    except Exception as exc:  # noqa: BLE001
        with _LOCK:
            _STATE["alert_error"] = str(exc)[:300]
        return {"ok": False, "checked": True, "error": str(exc)[:300]}
    with _LOCK:
        _STATE["alert_error"] = None
    return {"ok": True, "checked": True,
            "n_sent": sum(1 for d in card.get("delivered") or [] if d["sent"]),
            "n_would_send": card.get("n_send") or 0,
            "n_held": len(card.get("held") or []),
            "can_send": push_ready(),
            "note": card.get("note")}


def alerts() -> dict:
    """What has been sent, and what would fire right now."""
    store = load_alerts()
    preview = check_alerts(send=False)
    sent = [s for s in store["sent"] if s.get("sent")]
    return {"ok": True, "version": AL.HF_ALERT_VERSION, "scan_version": HF_SCAN_VERSION,
            "enabled": bool(_alert_knob("enabled")),
            "can_send": push_ready(),
            "primed": bool(store.get("primed")),
            "n_sent": len(sent), "sent": list(reversed(sent))[:40],
            "n_seen": len(store["sent"]),
            "would_send": [{**r, "rendered": AL.render(r)} for r in preview["send"]],
            "held": preview["held"][:20],
            "crowding_state": store.get("crowding_state") or {},
            "kinds": list(_alert_knob("kinds") or AL.DEFAULT_KINDS),
            "cap_per_run": int(_alert_knob("cap_per_run")),
            "note": preview.get("note")}


# ── the background check (v5.51) ─────────────────────────────────────────────
#
# Both layers refreshed only when somebody opened the tab, so the alerts,
# which are for the days nobody does, had nothing to go on.

CHECK_FIRST_S = 300           # after boot, when the app's own start-up calls are done
CHECK_EVERY_S = 1800
CHECK_HOURS = (6, 22)         # ET. EDGAR's daily index is out about 10 PM: the 6 AM look has it
_THREAD: threading.Thread | None = None


def background_tick() -> bool:
    """One look by each layer, then the alerts. Every call here is the one
    the tab makes, so each source is still read only as often as its own
    refresh setting allows. False when it is not the time to look."""
    if not S.available() or not CHECK_HOURS[0] <= _now().hour < CHECK_HOURS[1]:
        return False
    funds = _funds()
    board = snapshot()
    # Not before this week's board and the filings are in: the report would
    # gather the board a second time, or go out without the funds.
    if board.get("week") == week_key(_today()) and funds.get("last_sweep"):
        report()
    alerts_check()            # also what tries a refused push again
    return True


def _loop() -> None:
    time.sleep(CHECK_FIRST_S)
    while True:
        try:
            background_tick()
        except Exception as exc:  # noqa: BLE001
            print(f"[hf_scan] background check failed: {exc}", file=sys.stderr)
        time.sleep(CHECK_EVERY_S)


def start_scheduler() -> None:
    """Called once, from serve(). Nothing to do without a network."""
    global _THREAD
    with _LOCK:
        if not S.available() or (_THREAD is not None and _THREAD.is_alive()):
            return
        _THREAD = threading.Thread(target=_loop, name="hf-background", daemon=True)
        _THREAD.start()
