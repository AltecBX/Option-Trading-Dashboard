"""spike_left_fit.py — how much of a run is still to come, by the hour (offline tool).

  python3 spike_left_fit.py --data DIR      # fit, score, write data/spike_left.json

DIR is the folder week_extremes_fit.py fills (daily and hourly bars, report
times and universe.json). Every full session from the open and from each hour
mark, when the stock stood at least one daily sigma above its last close: what
it did from THAT price to the bell. The recipe is scored twice on data it was
not fitted on (2026, and the "unseen" stocks), then fitted once on everything.
Not imported by the server.
"""
from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from datetime import date
from multiprocessing import Pool
from pathlib import Path

import numpy as np

import move_forecast as mf
import spike_evidence as sp
from move_forecast_fit import history
from week_extremes_fit import bars as load

LATER = date(2026, 1, 1).toordinal()
Z = (0, .1, .25, .5, .75, 1, 1.5, 2, 2.5, 3, 4, 5, 7, 10)
STRIKES = (.25, .5, 1.)


def rows(a) -> list:
    """(hour mark, run, from here to the close, from here to the later high,
    report day, day, unseen), moves in the stock's daily sigma."""
    d, s, unseen = a
    got = history(d, s)
    if not got:
        return []
    b, rep = got[0], mf.reaction_days(got[1])
    day = defaultdict(list)
    for x in load(d, s, "1h"):
        if all(x[k] for k in ("open", "high", "low", "close")) and 9 <= x["when"].hour < 16:
            day[x["date"]].append(x)
    out = []
    for i in range(61, len(b)):
        x = day.get(b[i]["date"], [])
        sd = sp.daily_sigma(b[i - 60:i + 1], end=60)
        if len(x) != 7 or not sd:
            continue
        def at(p):
            return math.log(p / b[i - 1]["close"]) / sd
        end = at(x[-1]["close"])
        for q in range(7):
            here = at(x[0]["open"] if q == 0 else x[q - 1]["close"])
            if here >= 1:
                out.append((q, here, end - here, max(at(y["high"]) for y in x[q:]) - here,
                            b[i]["date"] in rep, b[i]["date"].toordinal(), unseen))
    return out


def features(R):
    return np.column_stack([(R[:, 0] == k) * 1. for k in range(7)]
                           + [np.log(np.minimum(R[:, 1], sp.LEFT_RUN_CAP)), R[:, 4]])


def fit(R) -> dict:
    """The usual size of what is left (a log-linear variance, Gamma loss), and
    the shape around it: one for ordinary runs, one for big ones."""
    A, y = features(R), np.maximum(R[:, 2] ** 2, 1e-6)
    b = np.r_[[math.log(y[R[:, 0] == k].mean()) for k in range(7)], 0., 0.]
    for _ in range(80):
        mu = np.exp(A @ b)
        step = np.linalg.solve((A * (y / mu)[:, None]).T @ A, A.T @ (y / mu - 1))
        b += step * min(1, 1 / abs(step).max())
    s, shapes = np.exp(A @ b / 2), []
    for w in (R[:, 1] < sp.LEFT_BIG_RUN, R[:, 1] >= sp.LEFT_BIG_RUN):
        z, h = (R[:, 2] / s)[w], (R[:, 3] / s)[w]
        shapes.append({"n": int(w.sum()), "close": [round(float((z >= k).mean()), 5) for k in Z],
                       "touch": [round(float((h >= k).mean()), 5) for k in Z],
                       "pays": [round(float(np.maximum(z - k, 0).mean()), 5) for k in Z]})
    return {"hours": [round(float(v), 4) for v in b[:7]], "run": round(float(b[7]), 4),
            "report": round(float(b[8]), 4), "z": list(Z), "shapes": shapes}


def score(R, m) -> list:
    """Said and real, for strikes a quarter, a half and one sigma above."""
    out = []
    cuts = [(f"mark {k}", R[:, 0] == k) for k in range(7)] + [
        ("run 1-3", R[:, 1] < 3), ("run 3-5", (R[:, 1] >= 3) & (R[:, 1] < 5)), ("run 5+", R[:, 1] >= 5),
        ("report day", R[:, 4] == 1)]
    for name, w in cuts:
        for k in STRIKES:
            e = [sp.left_from_here(r[1], k, r[0] / 6.5, bool(r[4]), m) for r in R[w][::max(1, w.sum() // 3000)]]
            q = R[w]
            out.append({"when": name, "beyond": k, "n": int(w.sum()),
                        "close": [round(float(np.mean([x["p_close"] for x in e])), 3), round(float((q[:, 2] >= k).mean()), 3)],
                        "touch": [round(float(np.mean([x["p_touch"] for x in e])), 3), round(float((q[:, 3] >= k).mean()), 3)],
                        "pays": [round(float(np.mean([x["settle_sigma"] for x in e])), 4),
                                 round(float(np.maximum(q[:, 2] - k, 0).mean()), 4)]})
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    d = Path(ap.parse_args().data)
    u = json.loads((d / "universe.json").read_text())
    todo = [(d, s, 0) for s in u["fit"]] + [(d, s, 1) for s in u["unseen"]]
    with Pool(4) as p:
        R = np.array([r for x in p.map(rows, todo) for r in x], float)
    late, un = R[:, 5] >= LATER, R[:, 6] == 1
    out = {**fit(R), "n": len(R), "stocks": len(todo),
           "from": date.fromordinal(int(R[:, 5].min())).isoformat(), "to": date.fromordinal(int(R[:, 5].max())).isoformat(),
           "study": {"2026": score(R[late], fit(R[~late])), "unseen stocks": score(R[un], fit(R[~un]))}}
    Path("data/spike_left.json").write_text(json.dumps(out, separators=(",", ":")))
    print({k: out[k] for k in ("hours", "run", "report", "n", "from", "to")})
    for k, v in out["study"].items():
        for t in v:
            print(k, t)


if __name__ == "__main__":
    main()
