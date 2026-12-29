"""move_forecast.py (v5.53) — how far a stock should move over the next k sessions.

One forecast for every seller's number on the page: strike odds, sell zones and
"is this premium rich". It is the average (in logs) of two reads, both with
report days taken out:

  * the blend vol_forecast has always used (20 days, EWMA, ranges, a year);
  * a fit on memories of 2 days to a year and on which way it has gone lately
    (a stock that fell moves more, both ways), one set of weights per horizon
    (data/move_forecast.json, written by move_forecast_fit.py).

WHAT DOES NOT HELP. Which way it goes next: after 3, 4 or 5 days in a row, a
stretched week or a 52-week extreme, direction stayed a coin flip (134 stocks,
ten years, both halves). Only the size changes.

WHY. A report's jump sat in the old blend for a month, so it ran about 14% too
high in the four weeks after earnings, when premium is sold most. And odds
counted over a stock's past windows, wild and calm alike, are wrong when today
is not an average day. `windows` measures each past window against what was
expected at the time and replays it at today's size.

Report dates are needed. Without them (`reports=None`) callers keep the old
blend. An empty list means a fund: no reports. Pure stdlib, no network, and no
bar after the one asked about is ever read.
"""
from __future__ import annotations

import json
import math
from bisect import bisect_left, bisect_right
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Optional, Sequence

import market_calendar as mc
import vol_forecast as vf
from week_extremes import _variance, clean, reaction_date

MODEL_PATH = Path(__file__).resolve().parent / "data" / "move_forecast.json"
TD = vf.TRADING_DAYS
HALF_LIVES = (2, 5, 10, 22, 63, 250)
CC_HALF_LIVES = (22, 250)
DRIFTS = (5, 22)            # sessions: a stock that has just fallen moves more, both ways
MEMORIES = len(HALF_LIVES) + len(CC_HALF_LIVES)
WARMUP = 120                # sessions before the first forecast
QUARTER = 55                # sessions before the first known report that surely held none
REPORT_MIN = 3              # own past report moves needed to size the next one
_MODEL: dict = {}


def model() -> dict:
    if not _MODEL:
        _MODEL.update(json.loads(MODEL_PATH.read_text()))
    return _MODEL


def reaction_days(reports: Iterable) -> set:
    """The sessions that traded on a report. Takes datetimes, dates or ISO
    text; a report with no hour marks its own day and the next session, since
    either may be the one that jumped."""
    out = set()
    for r in reports or ():
        if isinstance(r, str):
            try:
                r = datetime.fromisoformat(r)
            except ValueError:
                continue
        if not isinstance(r, date):
            continue
        t = r if isinstance(r, datetime) else datetime(r.year, r.month, r.day)
        out.add(reaction_date(t))
        if not t.hour:
            out.add(reaction_date(t.replace(hour=16)))
    return out


class Moves:
    """A stock's history, read once, then asked for a forecast at any bar."""

    def __init__(self, bars: Sequence[dict], reports: Iterable = ()):
        self.bars = clean(bars)
        self.reacts = reaction_days(reports)
        n = len(self.bars)
        self.state: list = [None] * n
        self.report_moves: list = []            # (bar index, log move)
        ew = [[0.0, 0.0] for _ in HALF_LIVES + CC_HALF_LIVES]
        ks = [0.5 ** (1.0 / h) for h in HALF_LIVES + CC_HALF_LIVES]
        r1, r2, pk = [0.0], [0.0], [0.0]        # running sums: return, squared, range squared
        rm = None
        seed = []
        for i in range(1, n):
            b, p = self.bars[i], self.bars[i - 1]
            r = math.log(b["close"] / p["close"])
            if b["date"] in self.reacts:
                self.report_moves.append((i, r))
            else:
                v = _variance(b, p["close"])
                for j, k in enumerate(ks):
                    x = v if j < len(HALF_LIVES) else r * r
                    ew[j][0] = ew[j][0] * k + 1.0
                    ew[j][1] = ew[j][1] * k + x
                r1.append(r1[-1] + r)
                r2.append(r2[-1] + r * r)
                pk.append(pk[-1] + math.log(b["high"] / b["low"]) ** 2)
                if rm is None:
                    seed.append(r * r)
                    rm = sum(seed) / 20 if len(seed) == 20 else None
                else:
                    rm = 0.94 * rm + 0.06 * r * r
            m = len(r1) - 1
            if m >= WARMUP and rm:
                self.state[i] = (self._blend(r1, r2, pk, rm, m),
                                 [math.log(max(s / w, 1e-7)) for w, s in ew]
                                 + [self._drift(r1, r2, m, w) for w in DRIFTS])

    @staticmethod
    def _drift(r1, r2, m, w) -> float:
        """The move over the last w sessions in its usual size, within 3."""
        usual = math.sqrt((r2[m] - r2[m - WARMUP]) / WARMUP * w)
        return max(-3.0, min(3.0, (r1[m] - r1[m - w]) / usual)) if usual > 0 else 0.0

    @staticmethod
    def _blend(r1, r2, pk, rm, m) -> float:
        """vol_forecast's blend, as a variance per session."""
        def sd(w):
            a = r1[m] - r1[m - w]
            return math.sqrt(max(0.0, (r2[m] - r2[m - w] - a * a / w) / (w - 1)))

        def park(w):
            return math.sqrt((pk[m] - pk[m - w]) / w / (4.0 * math.log(2.0)))
        year = min(m, vf.GAP_RATIO_WINDOW)
        base = park(year)
        gap = min(vf.GAP_RATIO_CEIL, max(vf.GAP_RATIO_FLOOR, sd(year) / base)) if base > 0 else vf.GAP_RATIO_DEFAULT
        w = vf.GLOBAL_WEIGHTS
        core = w["RV20"] * sd(20) + w["EWMA94"] * math.sqrt(rm) + w["PARK20C"] * park(20) * gap
        s = vf.ANCHOR_SHRINK * sd(year) + (1.0 - vf.ANCHOR_SHRINK) * core
        return max(s * s, 1e-9)

    def daily_var(self, sessions: float, i: int = -1) -> Optional[float]:
        """Expected variance per session over the next `sessions`, seen from
        the close of bar i. Report days are not in it."""
        st = self.state[i] if self.state else None
        if st is None:
            return None
        blend, x = st
        m = model()
        hs = m["sessions"]
        h = min(hs[-1], max(hs[0], sessions))
        j = min(len(hs) - 2, max(0, bisect_right(hs, h) - 1))
        f = math.log(h / hs[j]) / math.log(hs[j + 1] / hs[j])
        g = [b[0] + sum(c * v for c, v in zip(b[1:], x)) for b in m["weights"][j:j + 2]]
        return math.sqrt(blend * math.exp(g[0] + f * (g[1] - g[0])))

    def report_var(self, i: Optional[int] = None) -> Optional[float]:
        """The usual squared move on a report day, from this stock's last eight
        before bar i. None with fewer than three."""
        own = [r * r for q, r in self.report_moves if i is None or q <= i][-8:]
        return sum(own) / len(own) if len(own) >= REPORT_MIN else None

    def sigma(self, sessions: float) -> Optional[float]:
        """Annualised volatility for the next `sessions`, no report inside."""
        v = self.daily_var(sessions)
        return math.sqrt(v * TD) if v else None

    def scales(self, k: int, *, last: Optional[int] = None, back: int = 504,
               sessions: Optional[float] = None, report_ahead: bool = False) -> dict:
        """{bar index: what to multiply that k-session window's log moves by}
        so it is the size expected now. Windows that held a report are left
        out, and so are those from before the reports are known. `sessions` is
        what is really left when part of today is gone. With a report ahead its
        usual move is added. Empty when it cannot be said."""
        last = len(self.bars) - 1 if last is None else last
        left = sessions or k
        now = self.daily_var(left, last) if last >= 0 else None
        rep = self.report_var(last) if report_ahead else 0.0
        if not now or rep is None:
            return {}
        want = now * left + rep
        jumps = [q for q, _ in self.report_moves]
        first = max(0, last - k - back + 1, jumps[0] - QUARTER if jumps else 0)
        out = {}
        for i in range(first, last - k + 1):
            then = self.daily_var(k, i)
            if then and bisect_left(jumps, i + 1) == bisect_right(jumps, i + k):
                out[i] = math.sqrt(want / (then * k))
        return out

    def windows(self, k: int, **kw) -> list[dict]:
        """Those windows replayed at today's size: {date, size, low, high, term},
        `size` the multiple and the rest fractions of the start, the shape weekly_sell.forward_windows uses."""
        out = []
        for i, f in self.scales(k, **kw).items():
            c = self.bars[i]["close"]
            seg = self.bars[i + 1:i + k + 1]
            out.append({"date": self.bars[i]["date"], "size": f,
                        "low": (min(b["low"] for b in seg) / c) ** f - 1.0,
                        "high": (max(b["high"] for b in seg) / c) ** f - 1.0,
                        "term": (seg[-1]["close"] / c) ** f - 1.0})
        return out


def report_inside(reports: Iterable, now: datetime, expiry: date, next_report=None) -> bool:
    """Is a report's reaction still ahead, by the expiry's close? The one that
    opened today's session is behind. `next_report` is a date from another
    source, used when the list holds nothing to come."""
    coming = [r for r in reports or () if isinstance(r, datetime) and reaction_date(r) >= now.date()]
    if not coming and next_report:
        try:
            return now.date() <= date.fromisoformat(str(next_report)[:10]) <= expiry
        except ValueError:
            return False
    for r in coming:
        d = reaction_date(r)
        if d <= expiry and (d > now.date() or now.time() < mc.SESSION_OPEN):
            return True
    return False


def sized_windows(bars: Sequence[dict], reports: Optional[Iterable], now: datetime, expiry: date,
                  next_report=None):
    """A function (k, sessions left) -> windows, for the strike engines. None
    when report dates or enough history are missing: they keep the plain ones."""
    if reports is None:
        return None
    done = mc.is_session(now.date()) and now.time() >= mc.close_time(now.date())
    past = [b for b in clean(bars) if b["date"] < now.date() or (done and b["date"] == now.date())]
    m = Moves(past, reports)
    if m.daily_var(1) is None:
        return None

    def windows(k, sessions=None):
        """With fewer sessions than are left, the sale comes later: it is
        judged from its own day, when an earlier report is behind."""
        sold = now
        if k < math.ceil(mc.sessions_left(now, expiry)):
            day, n = expiry, int(mc.is_session(expiry))
            while n < k:
                day -= timedelta(days=1)
                n += mc.is_session(day)
            sold = datetime(day.year, day.month, day.day, 12)
        return m.windows(k, sessions=sessions, report_ahead=report_inside(reports, sold, expiry, next_report))
    return windows
