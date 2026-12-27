"""week_extremes_fit.py — the study behind week_extremes.py (offline tool).

Replays real weeks through week_extremes' own volatility code, measures how
far price still reached from every point of the week, writes the tables to
data/week_extremes.json and prints the scorecard.

  python3 week_extremes_fit.py --data DIR            # fit, write, score
  python3 week_extremes_fit.py --data DIR --fetch    # download first (Yahoo)

DIR holds universe.json {"fit": [...], "unseen": [...]}, <SYM>_1d.json and
<SYM>_1h.json (Yahoo chart answers) and reports.json {SYM: [iso times]}.

Nothing it is scored on was used to fit it: weeks from TEST_FROM on (hourly
bars reach back two years only: TEST_FROM_LIVE), and the "unseen" stocks at
any date. What is written is what was scored; it is not refitted afterwards.
The universe is today's watchlist, so names that have since vanished are
missing. Not imported by the server.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

import week_extremes as we

TEST_FROM = date(2023, 7, 1)
TEST_FROM_LIVE = date(2026, 1, 15)
P = [0.005, 0.01] + [round(0.02 * i, 2) for i in range(1, 50)] + [0.99, 0.995]
EDGES = [0.1, 0.3, 0.6]
ADD, LEAN = 0.9, 4
OUT = [0.6, 0.2]            # what is left of a report's reach at the open, and an hour on
ET = ZoneInfo("America/New_York")


def fetch(d: Path, u: dict) -> None:
    import time
    import urllib.request
    import yfinance as yf
    rep = {}
    for s in u["fit"] + u["unseen"]:
        for iv, rg in (("1d", "10y"), ("1h", "730d")):
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{s}?range={rg}&interval={iv}"
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                (d / f"{s}_{iv}.json").write_bytes(urllib.request.urlopen(req, timeout=40).read())
            except OSError as e:
                print(s, iv, e, file=sys.stderr)
            time.sleep(0.3)
        try:
            e = yf.Ticker(s).get_earnings_dates(limit=48)
            rep[s] = [] if e is None else [t.isoformat() for t in e.index]
        except Exception as e:  # noqa: BLE001
            print(s, "reports", e, file=sys.stderr)
    (d / "reports.json").write_text(json.dumps(rep))


def bars(d: Path, s: str, iv: str) -> list[dict]:
    try:
        r = json.loads((d / f"{s}_{iv}.json").read_text())["chart"]["result"][0]
        q = r["indicators"]["quote"][0]
        t = r["timestamp"]
    except (OSError, KeyError, TypeError, ValueError):
        return []
    out = []
    for i, x in enumerate(t):
        when = datetime.fromtimestamp(x, timezone.utc).astimezone(ET)
        out.append({"date": when.date(), "when": when, **{k: q[k][i] for k in ("open", "high", "low", "close")}})
    return out


def rows_for(d: Path, s: str, reports: list) -> tuple[list, list]:
    """(seen from a close or before the week, seen during a session)."""
    day = we.clean(bars(d, s, "1d"))
    # A stock that stopped trading leaves flat bars; a bad split leaves a jump.
    day = [b for b in day if b["high"] > b["low"]]
    reacts = {we.reaction_date(datetime.fromisoformat(r)) for r in reports}
    hrs = defaultdict(list)
    for b in bars(d, s, "1h"):
        if all(b[k] for k in ("open", "high", "low", "close")) and 9 <= b["when"].hour < 16:
            hrs[b["date"]].append(b)
    v = we.Vol()
    close, live = [], []
    i, n = 0, len(day)
    while i < n:
        mon = day[i]["date"] - timedelta(days=day[i]["date"].weekday())
        j = i
        while j < n and day[j]["date"] < mon + timedelta(days=7):
            j += 1
        wk = day[i:j]
        days = [b["date"] for b in wk]
        whole = i > 0 and len(wk) >= 4 and days == we.week_sessions(mon) and max(
            abs(math.log(b["close"] / a["close"])) for a, b in zip(day[i - 1:j - 1], wk)) < 1.0
        H, L = [b["high"] for b in wk], [b["low"] for b in wk]
        full = whole and all(len(hrs.get(x, ())) == 7 for x in days) and abs(
            math.log(hrs[days[0]][0]["open"] / wk[0]["open"])) < 0.02
        if full:
            hb = [b for x in days for b in hrs[x]]
            hh, hl = [b["high"] for b in hb], [b["low"] for b in hb]
            th, tl = hh.index(max(hh)) // 7, hl.index(min(hl)) // 7
        for a, b in enumerate(wk):
            x = v.read()
            if whole and x and v.n >= we.WARMUP:
                left = [q + 1 for q, z in enumerate(days[a:]) if z in reacts]
                own = v.reach[-8:]
                size = (sum(own), len(own), x[2])
                c = day[i + a - 1]["close"]
                base = dict(sym=s, week=mon, n=len(wk), done=a, k=len(wk) - a, x=x, rep=left[0] if left else 0, size=size)
                far = (max(H[:a]), min(L[:a])) if a else (None, None)
                close.append(dict(base, hour=None, today=0.0, price=c, far=far,
                                  up=math.log(max(H[a:]) / c), down=math.log(c / min(L[a:])),
                                  end=(max(H), min(L)), land=(H.index(max(H)) - a, L.index(min(L)) - a)))
                if full:
                    for h in range(7):
                        t = a * 7 + h
                        c = hb[t]["open"] if h == 0 else hb[t - 1]["close"]
                        sh, sl = max(hh[:t] + [c]), min(hl[:t] + [c])
                        td = math.log(max(hh[a * 7:t] + [c]) / min(hl[a * 7:t] + [c]))
                        live.append(dict(base, hour=h, today=td, price=c, far=(sh, sl), reacting=days[a] in reacts,
                                         rep=next((q for q in left if q > 1), 0),
                                         up=max(0.0, math.log(max(hh[t:]) / c)), down=max(0.0, math.log(c / min(hl[t:]))),
                                         end=(max(hh), min(hl)), land=(th - a, tl - a)))
            v.add(b, b["date"] in reacts)
        i = j
    return close, live


def rnd(v, d=3):
    return [rnd(x, d) for x in v] if isinstance(v, (list, tuple, np.ndarray)) else round(float(v), d)


def curve(z) -> list:
    return rnd(np.quantile(np.asarray(z), P))


def landing(rows: list, unit, side: int, k: int, by_need: bool = True) -> list:
    """Share of the extremes still to come on each session left, by how far
    the one so far is."""
    out = []
    lands = np.array([r["land"][side] for r in rows])
    need = np.array([abs(math.log(r["far"][side] / r["price"])) if r["far"][side] else 0.0 for r in rows]) / unit
    allday = np.bincount(lands[lands >= 0], minlength=k)[:k] + 1.0
    for g in range(len(EDGES) + 1) if by_need else (None,):
        m = lands >= 0
        if g is not None:
            m &= sum((need > e).astype(int) for e in EDGES) == g
        n = np.bincount(lands[m], minlength=k)[:k] + 20.0 * allday / allday.sum()
        out.append(rnd(n / n.sum()))
    return out if by_need else out[0]


def fit(close: list, live: list) -> dict:
    lx = lambda r: [1.0] + [math.log(v + 1e-4) for v in r["x"]]
    m: dict = {"schema": we.SCHEMA, "p": P, "land_edges": EDGES, "range": []}
    calm = [r for r in close if not r["rep"]]
    for k in range(1, 6):
        q = [r for r in calm if r["k"] == k]
        y = np.log([max(r["up"] + r["down"], 1e-4) for r in q])
        m["range"].append(rnd(np.linalg.lstsq(np.array([lx(r) for r in q]), y, rcond=None)[0], 4))
    unit = lambda r: we._daily(m, r["x"], r["k"])
    m["reach"], m["land"] = {"up": [], "down": []}, {"high": [], "low": []}
    for k in range(1, 6):
        q = [r for r in calm if r["k"] == k]
        u = np.array([unit(r) for r in q])
        for i, (a, b) in enumerate((("up", "high"), ("down", "low"))):
            m["reach"][a].append(curve(np.array([r[a] for r in q]) / u))
            m["land"][b].append(landing(q, u, i, k))
    # A report still ahead.
    rep = [r for r in close if r["rep"]]
    pool = float(np.median([r["size"][0] / r["size"][1] for r in rep if r["size"][1] >= 4]))
    m["report"] = {"pool": round(pool, 3), "lean": LEAN, "add": ADD, "out": OUT}
    size = lambda r: (r["size"][0] + pool * LEAN) / (r["size"][1] + LEAN) * r["size"][2]
    m["reach_report"], m["land_report"] = {"up": [], "down": []}, {"high": [], "low": []}
    for k in range(1, 6):
        q = [r for r in rep if r["k"] == k]
        u = np.array([math.hypot(unit(r), ADD * size(r)) for r in q])
        for i, (a, b) in enumerate((("up", "high"), ("down", "low"))):
            m["reach_report"][a].append(curve(np.array([r[a] for r in q]) / u))
            m["land_report"][b].append([landing([r for r in q if r["rep"] == w], 1.0, i, k, False)
                                        for w in range(1, k + 1)])
    # During a session: a = sessions after today, b = hours since the open.
    ok = [r for r in live if not r["rep"] and not r["reacting"]]
    m["clock"], m["wild"] = [], []
    for a in range(5):
        q = [r for r in ok if r["k"] == a + 1]
        y = np.log([max(r["up"] + r["down"], 1e-4) / unit(r) for r in q])
        act = np.array([math.log(min(6.0, max(0.05, r["today"] / we._daily(m, r["x"], 1)))) if r["hour"] else 0.0 for r in q])
        hour = np.array([r["hour"] for r in q])
        X = np.column_stack([(hour == b).astype(float) for b in range(7)] + [act])
        c = np.linalg.lstsq(X, y, rcond=None)[0]
        m["clock"].append(rnd(c[:7], 4))
        m["wild"].append(round(float(c[7]), 4))
    m["reach_live"] = {"up": [], "down": []}
    m["land_live"] = {"high": [], "low": []}
    for a in range(5):
        for i, (g, h) in enumerate((("up", "high"), ("down", "low"))):
            cs, ls = [], []
            for b in range(7):
                q = [r for r in ok if r["k"] == a + 1 and r["hour"] == b]
                u = np.array([we._nodes(m | {"reach_live": {"up": [[0] * 7] * 5, "down": [[0] * 7] * 5}},
                                        r["x"], a + 1, float(b), r["today"])[0][1] for r in q])
                cs.append(curve(np.array([r[g] for r in q]) / u))
                ls.append(landing(q, u, i, a + 1))
            m["reach_live"][g].append(cs)
            m["land_live"][h].append(ls)
    m["usual"] = {}
    for n in (5, 4):
        q = [r for r in close if r["done"] == 0 and r["n"] == n]
        m["usual"][str(n)] = {s: rnd(np.bincount([r["land"][i] for r in q], minlength=n) / len(q))
                              for i, s in enumerate(we.SIDES)}
    return m


def score(m: dict, rows: list) -> dict:
    """Calibration on rows never fitted on."""
    said, was, passed = [], [], {0.5: [], 0.2: [], 0.1: []}
    brier_day, n_day = 0.0, 0
    for r in rows:
        size = (r["size"][0] + m["report"]["pool"] * LEAN) / (r["size"][1] + LEAN) * r["size"][2]
        f = we.forecast(m, price=r["price"], x=r["x"], k=r["k"], high=r["far"][0], low=r["far"][1],
                        hour=None if r["hour"] is None else float(r["hour"]), today=r["today"],
                        report=size if r["rep"] else None, report_in=r["rep"] or None,
                        news=we.news_left(m, r["hour"]) * size if r.get("reacting") else 0.0)
        for i, side in enumerate(we.SIDES):
            s = 1 if i == 0 else -1
            g = f[side]
            if g["so_far"]:
                said.append(g["in"])
                was.append(abs(r["end"][i] / g["so_far"] - 1) < 1e-9)
            for c, key in ((0.5, "likely"), (0.2, "one_in_5"), (0.1, "one_in_10")):
                passed[c].append(s * (r["end"][i] - g[key]) > 1e-9 * r["price"])
            for q in range(r["k"]):
                brier_day += g["land"][q] - (r["land"][i] == q)
                n_day += 1
    said, was = np.array(said), np.array(was, float)
    cal = []
    for lo in np.arange(0, 1, 0.1):
        q = (said >= lo) & (said < lo + 0.1 + (lo > 0.85))
        if q.sum() >= 100:
            cal.append([round(100 * said[q].mean()), round(100 * was[q].mean()), int(q.sum())])
    return {"n": len(rows), "said_vs_was_pct": cal, "sure_right_pct": round(100 * float(was[said >= we.SURE].mean()), 1) if len(said) else None,
            **{f"passed_{int(c * 100)}_pct": round(100 * float(np.mean(v)), 1) for c, v in passed.items()}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, type=Path)
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--out", type=Path, default=we.MODEL_PATH)
    a = ap.parse_args()
    u = json.loads((a.data / "universe.json").read_text())
    if a.fetch:
        fetch(a.data, u)
    reports = json.loads((a.data / "reports.json").read_text())
    close, live = [], []
    for s in u["fit"] + u["unseen"]:
        c, l = rows_for(a.data, s, reports.get(s) or [])
        close += c
        live += l
    new = set(u["unseen"])
    m = fit([r for r in close if r["week"] < TEST_FROM and r["sym"] not in new],
            [r for r in live if r["week"] < TEST_FROM_LIVE and r["sym"] not in new])
    tc = [r for r in close if r["week"] >= TEST_FROM]
    tl = [r for r in live if r["week"] >= TEST_FROM_LIVE]
    m["study"] = {
        "fit": {"stocks": len(u["fit"]), "weeks": len({(r["sym"], r["week"]) for r in close if r["week"] < TEST_FROM and r["sym"] not in new})},
        "from_the_close": score(m, tc), "unseen_stocks": score(m, [r for r in tc if r["sym"] in new]),
        "report_ahead": score(m, [r for r in tc if r["rep"]]),
        "during_the_day": score(m, tl), "during_the_day_unseen_stocks": score(m, [r for r in tl if r["sym"] in new]),
        "on_a_report_day": score(m, [r for r in live if r["reacting"]]),
        "live_report_ahead": score(m, [r for r in live if r["rep"]]),
    }
    a.out.write_text(json.dumps(m, separators=(",", ":")) + "\n")
    print(json.dumps(m["study"], indent=1))
    print({k: m[k] for k in ("range", "clock", "wild", "report", "usual")}, a.out.stat().st_size)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
