"""move_forecast_fit.py — the study behind move_forecast.py (offline tool).

  python3 move_forecast_fit.py --data DIR      # fit, write, score

DIR is the folder week_extremes_fit.py fills (daily bars, report times and
universe.json). Fitted on the "fit" stocks before TEST_FROM. Scored on weeks
from TEST_FROM on and on the "unseen" stocks at any date; not refitted after.
The universe is today's watchlist, so names that vanished are missing.
Not imported by the server.
"""
from __future__ import annotations

import argparse
import json
import math
from datetime import date, datetime
from multiprocessing import Pool
from pathlib import Path

import numpy as np

import move_forecast as mf
import vol_forecast as vf
import week_extremes as we
import weekly_sell as ws
from week_extremes_fit import bars as load

TEST_FROM = date(2023, 7, 1)
SESSIONS = [1, 2, 3, 4, 5, 10, 21, 42]
CLAIMS = (0.05, 0.15, 0.25)
FUNDS = {"SPY", "QQQ", "IWM", "SMH", "XLF", "GLD", "XLE", "XLY", "XLB"}


def history(d: Path, s: str):
    b = [x for x in we.clean(load(d, s, "1d")) if x["high"] > x["low"]]
    rep = [datetime.fromisoformat(r) for r in json.loads((d / "reports.json").read_text()).get(s, [])]
    if len(b) < 400 or (len(rep) < 4 and s not in FUNDS):
        return None
    return b, rep


def rows(a) -> list:
    """Per bar and horizon: what was known, what the old blend said, what came."""
    d, s, unseen = a
    got = history(d, s)
    if not got:
        return []
    b, rep = got
    m = mf.Moves(b, rep)
    lc = np.log([x["close"] for x in m.bars])
    r2 = np.r_[0, np.diff(lc) ** 2]
    first = m.report_moves[0][0] if rep and m.report_moves else 0
    jumps = {i for i, _ in m.report_moves}
    out = []
    for i in range(max(260, first), len(lc) - 1, 3):
        h0 = m.bars[max(0, i - 400):i + 1]
        old = vf.expected_rv30(h0)["erv30"] ** 2 / mf.TD
        since = next((q for q in range(20) if i - q in jumps), 99)
        for j, k in enumerate(SESSIONS):
            if i + k < len(lc) and not any(q in jumps for q in range(i + 1, i + k + 1)):
                out.append([j, unseen, m.bars[i]["date"].toordinal(), old, m.state[i][0],
                            r2[i + 1:i + k + 1].mean(), since, lc[i + k] - lc[i], *m.state[i][1]])
    return out


def fit(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """The fit with no memory weighing below zero: a wild day may never lower
    the forecast. The most negative one is dropped until none is left."""
    keep = list(range(x.shape[1]))
    while True:
        b = _fit(x[:, keep], y)
        worst = int(np.argmin(np.where(np.array(keep) < mf.MEMORIES, b[1:], 0)))
        if keep[worst] >= mf.MEMORIES or b[1 + worst] >= 0:
            out = np.zeros(x.shape[1] + 1)
            out[[0] + [k + 1 for k in keep]] = b
            return out
        keep.pop(worst)


def _fit(x: np.ndarray, y: np.ndarray, ridge=1e-3) -> np.ndarray:
    """log variance = b0 + b.x, by the loss a variance forecast is judged on."""
    x = np.c_[np.ones(len(x)), x]
    pen = np.eye(x.shape[1]) * ridge
    pen[0, 0] = 0
    b = np.linalg.lstsq(x, np.log(np.maximum(y, 1e-7)), rcond=None)[0]
    b[0] += math.log((y / np.exp(x @ b)).mean())

    def loss(b):
        return np.mean(y * np.exp(-x @ b) + x @ b) + b @ pen @ b / 2
    for _ in range(60):
        w = y * np.exp(-x @ b)
        step = np.linalg.solve((x * w[:, None]).T @ x / len(y) + pen, -(x.T @ (1 - w) / len(y) + pen @ b))
        t = 1.0
        while loss(b + t * step) > loss(b) and t > 1e-6:
            t /= 2
        b = b + t * step
        if abs(t * step).max() < 1e-7:
            break
    return b


def odds(a) -> list:
    """Sell levels claimed at 5, 15 and 25%, and whether the stock finished past."""
    d, s, unseen = a
    got = history(d, s)
    if not got:
        return []
    b, rep = got
    m = mf.Moves(b, rep)
    lc = [x["close"] for x in m.bars]
    jumps = [i for i, _ in m.report_moves]
    out = []
    t0 = TEST_FROM.toordinal()
    for i in range(700, len(lc) - 5, 10):
        day = m.bars[i]["date"].toordinal()
        if day < t0 and not unseen:
            continue
        for k in (1, 3, 5):
            real = lc[i + k] / lc[i] - 1
            ahead = any(i < q <= i + k for q in jumps)
            old = ws.forward_windows(m.bars[i - 504:i + 1], k)
            new = m.windows(k, last=i, report_ahead=ahead)
            if len(new) < 40:
                continue
            x = m.state[i][1]
            pace = math.exp((x[2] - x[5]) / 2)
            for p in CLAIMS:
                o, n = ws.terminal_band(old, p), ws.terminal_band(new, p)
                out.append([k, p, ahead, pace, real < o["low"], real > o["high"], real < n["low"], real > n["high"],
                            o["high"] - o["low"], n["high"] - n["low"]])
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    d = ap.parse_args().data
    u = json.loads((d / "universe.json").read_text())
    jobs = [(d, s, g == "unseen") for g in ("fit", "unseen") for s in u[g]]
    with Pool() as pool:
        r = np.array([q for part in pool.imap_unordered(rows, jobs) for q in part], float)
    t0 = TEST_FROM.toordinal()
    q = lambda f, y: float(np.mean(y / f - np.log(np.maximum(y, 1e-9) / f) - 1))  # noqa: E731
    weights, score = [], {}
    for j, k in enumerate(SESSIONS):
        a = r[(r[:, 0] == j) & (r[:, 5] > 0)]
        b = fit(*(lambda t: (t[:, 8:], t[:, 5]))(a[(a[:, 1] == 0) & (a[:, 2] < t0 - 63)]))
        weights.append([round(float(v), 5) for v in b])
        new = np.sqrt(a[:, 4] * np.exp(np.c_[np.ones(len(a)), a[:, 8:]] @ b))
        cuts = {"later years": a[:, 2] >= t0, "unseen stocks": (a[:, 1] == 1),
                "month after a report": (a[:, 2] >= t0) & (a[:, 6] < 20)}
        score[k] = {n: {"n": int(c.sum()), "old_miss": round(q(a[c, 3], a[c, 5]), 4), "new_miss": round(q(new[c], a[c, 5]), 4),
                        "old_bias": round(float(np.sqrt(np.mean(a[c, 3]) / np.mean(a[c, 5]))), 3),
                        "new_bias": round(float(np.sqrt(np.mean(new[c]) / np.mean(a[c, 5]))), 3)} for n, c in cuts.items()}
    out = {"sessions": SESSIONS, "weights": weights, "study": {"test_from": TEST_FROM.isoformat(), "forecast": score}}
    mf.MODEL_PATH.write_text(json.dumps(out))
    with Pool() as pool:                         # new processes read the weights just written
        o = np.array([x for part in pool.imap_unordered(odds, jobs) for x in part], float)
    table = []
    for k in (1, 3, 5):
        for p in CLAIMS:
            c = (o[:, 0] == k) & (o[:, 1] == p)
            quiet = c & (o[:, 2] == 0)
            for n, w in (("calm", quiet & (o[:, 3] < 0.75)), ("usual", quiet & (o[:, 3] >= 0.75) & (o[:, 3] <= 1.25)),
                         ("wild", quiet & (o[:, 3] > 1.25)), ("report ahead", c & (o[:, 2] == 1))):
                x = o[w].mean(0)
                table.append({"sessions": k, "claim": p, "when": n, "n": int(w.sum()),
                              "old": [round(float(v), 3) for v in x[4:6]], "new": [round(float(v), 3) for v in x[6:8]],
                              "width": [round(float(v), 4) for v in x[8:10]]})
    out["study"]["odds"] = table
    mf.MODEL_PATH.write_text(json.dumps(out, indent=1) + "\n")
    for k, v in score.items():
        print(k, v)
    for t in table:
        print(t)


if __name__ == "__main__":
    main()
