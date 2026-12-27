"""week_extremes.py (v5.52) — where this week's high and low should end up.

The Weekly returns chart drew one line at the middle of the last 15 weekly
highs, and Day of week counted which day they landed on. Neither knew what
the week had already done, how wild the stock is now, how much of the week is
left, or that a report is due. This answers, from wherever the week stands:

  * the chance the week's high (low) is already in;
  * where it should end, and the prices reached 1 time in 5 and 1 in 10;
  * which day it should land on.

HOW. What is left of the week is a reach up and a reach down from the price
now. Both are measured in units of what this stock should travel in the time
left: its own recent ranges (3, 10 and 60 day half-lives, report days left
out), the hour, and how wild today has been. The shape of those reaches comes
from real weeks (data/week_extremes.json, written by week_extremes_fit.py). A
report still ahead adds the size of this stock's own past reactions.

WHAT THE STUDY FOUND (unseen years and unseen stocks; the scorecard is in the
data file):
  * A stock's favourite high or low day does not repeat: it came true as often
    as that day does for every stock. Monday and Friday take over half.
  * Momentum, last week's move and the position in the range added nothing.
  * No resting price sells closer to the top of the week. The forecast says
    whether the high is in and what the week should not reach. It does not
    promise a better fill.

Pure stdlib, no network. Bars are {date, open, high, low, close}, oldest first.
"""
from __future__ import annotations

import json
import math
from bisect import bisect_right
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from statistics import median
from typing import Any, Iterable, Optional, Sequence

import market_calendar as mc

SCHEMA = "week_extremes/v1"
MODEL_PATH = Path(__file__).resolve().parent / "data" / "week_extremes.json"
HALF_LIVES = (3, 10, 60)
WARMUP = 60                 # sessions of history before a forecast is made
OLD_WEEKS = 15              # the dashed line's window, for the comparison
RECORD_WEEKS = 100
SURE = 0.70                 # "probably in"
OPEN_MIN = 9 * 60 + 30
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
SIDES = ("high", "low")
_MODEL: dict = {}


def model() -> dict:
    if not _MODEL:
        _MODEL.update(json.loads(MODEL_PATH.read_text()))
    return _MODEL


# ── Bars ────────────────────────────────────────────────────────────────────
def clean(bars: Iterable[dict]) -> list[dict]:
    """Usable bars, oldest first, one per date, high and low consistent."""
    out: dict = {}
    for b in bars or ():
        try:
            d = b["date"] if isinstance(b["date"], date) else date.fromisoformat(str(b["date"])[:10])
            if isinstance(d, datetime):
                d = d.date()
            v = [float(b[k]) for k in ("open", "high", "low", "close")]
        except (KeyError, TypeError, ValueError):
            continue
        if not all(math.isfinite(x) and x > 0 for x in v):
            continue
        out[d] = {"date": d, "open": v[0], "high": max(v), "low": min(v), "close": v[3]}
    return [out[d] for d in sorted(out)]


def reaction_date(report: datetime) -> date:
    """The session that trades on a report: the same day before noon, the
    next one after."""
    d = report.date()
    if report.hour >= 12:
        d += timedelta(days=1)
    while not mc.is_session(d):
        d += timedelta(days=1)
    return d


def report_when(report: datetime) -> str:
    """"Tue after the close". A report with no hour on it gets the day alone."""
    day = DAYS[report.weekday()]
    return day if not report.hour else f"{day} {'before the open' if report.hour < 12 else 'after the close'}"


def _variance(b: dict, prev_close: float) -> float:
    """One day's variance from its gap and its range (Rogers-Satchell)."""
    o, h, l, c = (math.log(b[k]) for k in ("open", "high", "low", "close"))
    return (o - math.log(prev_close)) ** 2 + (h - c) * (h - o) + (l - c) * (l - o)


class Vol:
    """Running daily volatility, report days left out, and how far this stock
    reached on its past report days."""

    def __init__(self):
        self.w = [0.0] * len(HALF_LIVES)
        self.s = [0.0] * len(HALF_LIVES)
        self.n = 0
        self.reach: list = []
        self.prev = None

    def add(self, b: dict, report: bool = False) -> None:
        if self.prev is not None:
            if report:
                x = self.read()
                if x:
                    self.reach.append(max(math.log(b["high"] / self.prev),
                                          math.log(self.prev / b["low"])) / x[2])
            else:
                v = _variance(b, self.prev)
                for i, hl in enumerate(HALF_LIVES):
                    k = 0.5 ** (1.0 / hl)
                    self.w[i] = self.w[i] * k + 1.0
                    self.s[i] = self.s[i] * k + v
                self.n += 1
        self.prev = b["close"]

    def read(self) -> Optional[tuple]:
        if self.n < 20:
            return None
        x = tuple(math.sqrt(max(s, 0.0) / w) for s, w in zip(self.s, self.w))
        return x if x[2] > 0.0005 else None

    def report_size(self, m: dict) -> float:
        """This stock's usual reach on a report day, in daily volatility,
        leaning on the ordinary stock's until it has several of its own."""
        own = self.reach[-8:]
        return (sum(own) + m["report"]["pool"] * m["report"]["lean"]) / (len(own) + m["report"]["lean"])


# ── The forecast ────────────────────────────────────────────────────────────
def _daily(m: dict, x: tuple, k: int) -> float:
    """Expected range over the next k sessions, seen from a close."""
    b = m["range"][k - 1]
    return math.exp(b[0] + sum(c * math.log(v + 1e-4) for c, v in zip(b[1:], x)))


def _nodes(m: dict, x: tuple, k: int, hour: Optional[float], today: float) -> list[tuple]:
    """(weight, unit, up shape, down shape, landing key) of the clock points
    around now. `hour` is None between sessions, else hours since the open on
    a 6.5 hour day; k counts today."""
    if hour is None:
        return [(1.0, _daily(m, x, k), m["reach"]["up"][k - 1], m["reach"]["down"][k - 1], ("d", k))]
    a = k - 1
    act = math.log(min(6.0, max(0.05, today / _daily(m, x, 1))))

    def at(b: int) -> tuple:
        unit = _daily(m, x, k) * math.exp(m["clock"][a][b] + (m["wild"][a] * act if b else 0.0))
        return unit, m["reach_live"]["up"][a][b], m["reach_live"]["down"][a][b], ("h", a, b)

    hour = min(6.5, max(0.0, hour))
    if hour < 6.0:
        b = int(hour)
        f = hour - b
        return [(1.0 - f, *at(b)), (f, *at(b + 1))] if f else [(1.0, *at(b))]
    f = (hour - 6.0) * 2.0              # the last half hour runs into the close
    if a == 0:
        u = at(6)
        return [(1.0, u[0] * math.sqrt(max(0.0, 1.0 - f)), *u[1:])]
    end = (_daily(m, x, a), m["reach"]["up"][a - 1], m["reach"]["down"][a - 1], ("d", a))
    return [(1.0 - f, *at(6)), (f, *end)]


def reaches(m: dict, x: tuple, k: int, hour: Optional[float] = None, today: float = 0.0,
            report: Optional[float] = None, news: float = 0.0) -> dict:
    """The reach up and down still to come, as a curve of log moves over
    m["p"]. `report` is the usual report-day reach (a log move) when one is
    still ahead; `news` what is left of it once it is out."""
    nodes = _nodes(m, x, k, hour, today)
    if news:
        nodes = [(w, math.hypot(u, news), *rest) for w, u, *rest in nodes]
    out = {}
    for side, i in (("high", 2), ("low", 3)):
        if report:
            shape = m["reach_report"]["up" if side == "high" else "down"][k - 1]
            unit = math.hypot(sum(n[0] * n[1] for n in nodes), m["report"]["add"] * report)
            out[side] = [unit * z for z in shape]
        else:
            out[side] = [sum(n[0] * n[1] * n[i][q] for n in nodes) for q in range(len(m["p"]))]
    out["nodes"] = nodes
    return out


def chance_within(m: dict, curve: Sequence[float], need: float) -> float:
    """The chance the reach still to come stays within `need`."""
    p = m["p"]
    i = bisect_right(curve, need)
    if i == 0:
        return 0.0
    if i == len(curve):
        return 1.0
    lo, hi = curve[i - 1], curve[i]
    return p[i - 1] + (p[i] - p[i - 1]) * ((need - lo) / (hi - lo) if hi > lo else 0.0)


def reach_at(m: dict, curve: Sequence[float], chance: float) -> float:
    """The reach passed with this chance."""
    q = 1.0 - chance
    p = m["p"]
    i = bisect_right(p, q)
    if i == 0:
        return curve[0]
    if i == len(p):
        return curve[-1]
    f = (q - p[i - 1]) / (p[i] - p[i - 1])
    return curve[i - 1] + f * (curve[i] - curve[i - 1])


def _landing(m: dict, side: str, k: int, nodes: list, need: float,
             report_in: Optional[int]) -> list[float]:
    """If the extreme is still to come, the share of it on each session left."""
    if report_in:
        return list(m["land_report"][side][k - 1][report_in - 1])
    out = [0.0] * k
    for w, unit, _, _, key in nodes:
        z = need / unit if unit > 0 else 9.0
        g = sum(1 for e in m["land_edges"] if z > e)
        if key[0] == "h":
            row = m["land_live"][side][key[1]][key[2]][g]
        else:
            row = m["land"][side][key[1] - 1][g]
        row = [0.0] * (k - len(row)) + list(row)
        out = [a + w * b for a, b in zip(out, row)]
    t = sum(out) or 1.0
    return [v / t for v in out]


def forecast(m: dict, *, price: float, x: tuple, k: int, high: Optional[float] = None,
             low: Optional[float] = None, hour: Optional[float] = None, today: float = 0.0,
             report: Optional[float] = None, report_in: Optional[int] = None, news: float = 0.0) -> dict:
    """Both sides from here. k sessions left, counting today while it trades.
    high/low are the week's so far (None before it starts)."""
    r = reaches(m, x, k, hour, today, report, news)
    out = {}
    for side in SIDES:
        s = 1.0 if side == "high" else -1.0
        far = high if side == "high" else low
        curve = r[side]
        need = s * math.log(far / price) if far else None
        inn = chance_within(m, curve, need) if far else 0.0

        def px(chance: float) -> float:
            v = price * math.exp(s * reach_at(m, curve, chance))
            return v if far is None else (max(v, far) if s > 0 else min(v, far))

        out[side] = {"so_far": far, "in": inn, "likely": px(0.5), "one_in_5": px(0.2), "one_in_10": px(0.1),
                     "land": [(1.0 - inn) * v for v in
                              _landing(m, side, k, r["nodes"], need or 0.0, report_in)]}
    return out


# ── The week ────────────────────────────────────────────────────────────────
def week_sessions(monday: date) -> list[date]:
    return [d for d in (monday + timedelta(days=i) for i in range(5)) if mc.is_session(d)]


def _where(now: datetime) -> dict:
    """The week being forecast and the clock in it. From the closing bell of
    the last session it is the next week."""
    today = now.date()
    monday = today - timedelta(days=today.weekday())
    days = week_sessions(monday)
    mins = now.hour * 60 + now.minute + now.second / 60.0
    hour = None
    if today in days:
        end = mc.close_time(today)
        end_min = end.hour * 60 + end.minute
        if OPEN_MIN <= mins < end_min:
            hour = 6.5 * (mins - OPEN_MIN) / (end_min - OPEN_MIN)
        done = [d for d in days if d < today or (d == today and mins >= end_min)]
    else:
        done = [d for d in days if d < today]
    nxt = len(done) == len(days)
    while len(done) == len(days):
        monday += timedelta(days=7)
        days, done = week_sessions(monday), []
    return {"monday": monday, "days": days, "done": done, "hour": hour, "next_week": nxt}


def _pct(v: float) -> float:
    return round(100.0 * v, 1)


def news_left(m: dict, hour: float) -> float:
    """How much of a report's reach is left once it is out: most of it goes
    in the first hour of trading."""
    a, b = m["report"]["out"]
    return a + (b - a) * min(1.0, hour)


def _words(p: float) -> str:
    return ("almost surely in" if p >= 0.90 else "probably in" if p >= SURE else "more likely in than not" if p >= 0.55
            else "a coin flip" if p >= 0.45 else "more likely still ahead" if p >= 0.30
            else "probably still ahead" if p >= 0.10 else "almost surely still ahead")


def headline(high: dict, low: dict, started: bool) -> str:
    if not started:
        return "The week has not started. These are the ordinary ends for a week like this one."
    h, l = _words(high["in"]), _words(low["in"])
    if h == l:
        return "Both the high and the low are a coin flip." if h == "a coin flip" else f"The high and the low are both {h}."
    return f"The high is {h}. The low is {l}."


def build(symbol: str, bars: Iterable[dict], price: Any, now: datetime,
          reports: Optional[Iterable[datetime]] = (), record: bool = True,
          price_time: Optional[datetime] = None) -> dict:
    """The whole answer for one stock. `now`, `reports` (past and coming
    report times; None when they could not be read) and `price_time` (when the
    price last traded) are New York times without a zone. Never raises on thin
    data: ok False."""
    m = model()
    rows = clean(bars)
    try:
        price = float(price)
    except (TypeError, ValueError):
        price = None
    if not price or price <= 0 or not math.isfinite(price):
        price = rows[-1]["close"] if rows else None
    if not rows or price is None or len(rows) < WARMUP:
        return {"ok": False, "symbol": symbol, "reason": f"Needs {WARMUP} days of prices. {symbol} has {len(rows)}."}
    if abs(math.log(price / rows[-1]["close"])) > 1.0:
        return {"ok": False, "symbol": symbol, "reason": "The price and the history do not match. A split may not be in yet."}
    w = _where(now)
    today, days, done, hour = now.date(), w["days"], w["done"], w["hour"]
    times = {reaction_date(r): r for r in reports or ()}
    past = set(times)
    gone = [d for d in done if d > rows[-1]["date"]]
    if gone:
        return {"ok": False, "symbol": symbol, "reason": f"{DAYS[gone[0].weekday()]}'s prices have not arrived yet."}
    # Volatility is read at the last close: a session still trading only
    # counts through `today` below.
    v = Vol()
    cutoff = done[-1] if done else days[0] - timedelta(days=1)
    for b in rows:
        if b["date"] <= cutoff:
            v.add(b, b["date"] in past)
    x = v.read()
    base = next(b["close"] for b in reversed(rows) if b["date"] < days[0])   # the close the week is measured from
    if x is None:
        return {"ok": False, "symbol": symbol, "reason": f"Not enough price movement on record for {symbol}."}
    live = hour is not None
    week = [b for b in rows if b["date"] in days and (b["date"] in done or (live and b["date"] == today))]
    left = [d for d in days if d not in done]
    k = len(left)
    hi = max(week, key=lambda b: b["high"]) if week else None
    lo = min(week, key=lambda b: b["low"]) if week else None
    high, low = (hi["high"], lo["low"]) if week else (None, None)
    hi_day, lo_day = (hi["date"], lo["date"]) if week else (None, None)
    reach_today = 0.0
    if live:
        if high is None or price > high:
            high, hi_day = price, today
        if low is None or price < low:
            low, lo_day = price, today
        t = next((b for b in week if b["date"] == today), None)
        if t:
            reach_today = math.log(max(t["high"], price) / min(t["low"], price))
    # A report is out once its session has opened, or once the price has
    # traded an hour past it before that: then only the rest of its reach
    # is left.
    coming = sorted(d for d in past if d in left)
    out = bool(coming) and coming[0] == left[0] and (live or (
        price_time is not None and price_time >= times[coming[0]] + timedelta(hours=1)))
    ahead = coming[1:] if out else coming
    report_in = left.index(ahead[0]) + 1 if ahead else None
    if out and hour is None:
        hour = 0.0                      # the price stands where it will open
    news = news_left(m, hour) * v.report_size(m) * x[2] if out else 0.0
    f = forecast(m, price=price, x=x, k=k, high=high, low=low, hour=hour, today=reach_today,
                 report=v.report_size(m) * x[2] if ahead else None, report_in=report_in, news=news)
    usual = m["usual"][str(len(days))] if str(len(days)) in m["usual"] else None
    sess = [{"date": d.isoformat(), "day": DAYS[d.weekday()],
             "state": "done" if d in done else "today" if d == today else "ahead",
             "high": 0.0, "low": 0.0,
             "usual_high": _pct(usual["high"][i]) if usual else None,
             "usual_low": _pct(usual["low"][i]) if usual else None} for i, d in enumerate(days)]
    for side, far_day in (("high", hi_day), ("low", lo_day)):
        for s, d in zip(sess, days):
            p = f[side]["land"][left.index(d)] if d in left else 0.0
            if d == far_day:
                p += f[side]["in"]
            s[side] = _pct(p)
    heat = x[0] / x[2]

    def side_out(side: str, day: Optional[date]) -> dict:
        r = f[side]
        return {"so_far": r["so_far"], "day": DAYS[day.weekday()] if day else None,
                "in_pct": _pct(r["in"]) if r["so_far"] else None, "likely": r["likely"],
                "one_in_5": r["one_in_5"], "one_in_10": r["one_in_10"]}

    return {
        "ok": True, "schema": SCHEMA, "symbol": symbol, "as_of": now.isoformat(timespec="seconds"),
        "price": price, "base": base,
        "week_start": w["monday"].isoformat(), "next_week": w["next_week"], "live": live,
        "started": high is not None, "sessions_left": k,
        "high": side_out("high", hi_day), "low": side_out("low", lo_day), "sessions": sess,
        "pace": "hot" if heat > 1.35 else "calm" if heat < 0.75 else "normal",
        "report": {"date": ahead[0].isoformat(), "day": DAYS[ahead[0].weekday()],
                   "when": report_when(times[ahead[0]]), "past": min(8, len(v.reach))}
        if ahead else None,
        "report_out": out, "reports_known": reports is not None,
        "today_missing": live and today not in {b["date"] for b in rows},
        "headline": headline(f["high"], f["low"], high is not None),
        "record": track_record(m, rows, past, today) if record else None,
    }


# ── Its record on this stock ────────────────────────────────────────────────
def replay(m: dict, rows: list[dict], reacts: set, before: date) -> Iterable[dict]:
    """Every close of every finished week, forecast with only what was known
    then. rows from clean()."""
    v = Vol()
    old: list = []          # (high, low) of the weeks before, vs their base
    i, n = 0, len(rows)
    while i < n:
        mon = rows[i]["date"] - timedelta(days=rows[i]["date"].weekday())
        j = i
        while j < n and rows[j]["date"] < mon + timedelta(days=7):
            j += 1
        wk = rows[i:j]
        days = [b["date"] for b in wk]
        whole = i > 0 and len(wk) >= 4 and days == week_sessions(mon) and days[-1] < before
        if i > 0:
            base = rows[i - 1]["close"]
            fh, fl = max(b["high"] for b in wk), min(b["low"] for b in wk)
        for s, b in enumerate(wk):
            x = v.read()
            if whole and x and v.n >= WARMUP and len(old) >= OLD_WEEKS:
                k = len(wk) - s
                seen = wk[:s]
                nxt = [q + 1 for q, d in enumerate(days[s:]) if d in reacts]
                f = forecast(m, price=seen[-1]["close"] if seen else base, x=x, k=k,
                             high=max(z["high"] for z in seen) if seen else None,
                             low=min(z["low"] for z in seen) if seen else None,
                             report=v.report_size(m) * x[2] if nxt else None,
                             report_in=nxt[0] if nxt else None)
                last = old[-OLD_WEEKS:]
                yield {"week": mon, "done": s, "left": k, "f": f, "high": fh, "low": fl, "base": base,
                       "price": seen[-1]["close"] if seen else base, "report": bool(nxt),
                       "old_high": base * (1 + median(o[0] for o in last)),
                       "old_low": base * (1 + median(o[1] for o in last))}
            v.add(b, b["date"] in reacts)
        if i > 0:
            old.append((fh / base - 1, fl / base - 1))
        i = j


def track_record(m: dict, rows: list[dict], reacts: set, before: date,
                 weeks: int = RECORD_WEEKS) -> Optional[dict]:
    """How this did on this stock: how far its likely end sat from the real
    one two sessions in (the dashed line never credited with less than what
    had already printed), how often "probably in" was right, and how often
    the 1 in 10 price was passed."""
    got: dict = {}
    for r in replay(m, rows, reacts, before):
        got.setdefault(r["week"], []).append(r)
    keep = sorted(got)[-weeks:]
    if len(keep) < 20:
        return None
    new, old, sure, passed = [], [], [], []
    for w in keep:
        for r in got[w]:
            for side in SIDES:
                s = 1 if side == "high" else -1
                f, end = r["f"][side], r[side]
                if r["done"] == 0:
                    passed.append(s * (end - f["one_in_10"]) > 1e-9)
                    continue
                if f["in"] >= SURE:
                    sure.append(abs(end - f["so_far"]) < 1e-9)
                if r["done"] == 2:
                    line = r["old_high"] if s > 0 else r["old_low"]
                    line = max(line, f["so_far"]) if s > 0 else min(line, f["so_far"])
                    new.append(abs(end / f["likely"] - 1))
                    old.append(abs(end / line - 1))
    return {"weeks": len(keep), "from": keep[0].isoformat(),
            "miss_pct": round(100 * sum(new) / len(new), 2), "line_miss_pct": round(100 * sum(old) / len(old), 2),
            "sure_right_pct": _pct(sum(sure) / len(sure)) if len(sure) >= 20 else None, "sure_n": len(sure),
            "passed_1_in_10_pct": _pct(sum(passed) / len(passed))}
