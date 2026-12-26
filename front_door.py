"""front_door.py (v5.51) — the app watches its own front door.

Twice (2026-09-15 and 2026-12-26) the site was down with Cloudflare's Error
526 while the app ran normally on Railway: the road to it was broken, not the
app. The GitHub watchman meant to say so had never been given its secrets,
and GitHub runs its "every ten minutes" schedule every three to seven hours.

So the app asks for its own public address, the way a browser does: out to
Cloudflare and back in. Every ten minutes it checks two things, by the same
rules as monitor_uptime.py: does /healthz answer, and is a stranger still
sent to the login. A problem is checked again a minute later (a deploy
restarts the app), then pushed to the phone, then once an hour until it is
fixed, and once more when it is. What it cannot catch is the app itself
being dead; the GitHub watchman stays for that.

/healthz has to be let past Cloudflare's login (OPERATIONS.md, "Switching
the alarm on"). Until it is, the state is "needs_setup" and the push card
says so.
"""
from __future__ import annotations

import os
import sys
import threading
import time

import monitor_uptime as _m

EVERY_SEC = 600
CONFIRM_SEC = 60
REMIND_SEC = 3600
DEFAULT_SITE = "https://dashboard.jerrytrade.com"

_LOCK = threading.Lock()
_STATE: dict = {}
_STARTED = False


def base_url() -> str | None:
    """The public address, or None where there is none to watch (a Mac)."""
    site = os.environ.get("SITE_URL", "").strip().rstrip("/")
    if site:
        return site
    on_railway = any(os.environ.get(k, "").strip()
                     for k in ("RAILWAY_PROJECT_ID", "RAILWAY_ENVIRONMENT"))
    return DEFAULT_SITE if on_railway else None


def fresh() -> dict:
    return {"fails": 0, "problem": None, "told": False, "last_push": None,
            "seeing": None, "message": "", "checked_at": None}


def step(st: dict, health: tuple, guard: tuple, now: float):
    """One look at the door. -> ((title, message) to push or None, seconds
    until the next look). Pure but for `st`; the caller reports the push's
    fate through pushed(), so one that failed is tried again."""
    st["checked_at"] = now
    st["seeing"] = health[0] is not None
    bad = guard if not guard[0] else health if health[0] is False else None
    if bad is None:
        was_told = st["told"]
        st.update(fails=0, problem=None, message=health[2])
        if was_told:
            return ("Dashboard is back", "The site answers again."), EVERY_SEC
        return None, EVERY_SEC
    st["fails"] += 1
    st.update(problem=bad[1], message=bad[2])
    if st["fails"] < 2:
        return None, CONFIRM_SEC
    if st["last_push"] is None or now - st["last_push"] >= REMIND_SEC:
        return (f"Dashboard: {bad[1]}", bad[2]), EVERY_SEC
    return None, EVERY_SEC


def pushed(st: dict, now: float, ok: bool) -> None:
    if not ok:
        return
    if st["problem"] is None:              # that was the all-clear
        st.update(told=False, last_push=None)
    else:
        st.update(told=True, last_push=now)


def describe(st: dict, can_push: bool) -> dict:
    """What the push card shows: is anything actually watching the site?"""
    if not st or st.get("checked_at") is None:
        state = "starting"
    elif st["problem"]:
        state = "problem"
    elif not can_push:
        state = "no_push"
    elif not st["seeing"]:
        state = "needs_setup"
    else:
        state = "on"
    return {"state": state, "message": (st or {}).get("message") or "",
            "checked_at": (st or {}).get("checked_at")}


def status(can_push: bool) -> dict:
    if not _STARTED:
        return {"state": "off", "message": "Only the live site is watched.", "checked_at": None}
    with _LOCK:
        return describe(dict(_STATE), can_push)


def _loop(base: str, push) -> None:
    while True:
        wait = EVERY_SEC
        try:
            health, guard = _m.probe_open_health(base)[:3], _m.probe_guard(base)[:3]
            now = time.time()
            with _LOCK:
                msg, wait = step(_STATE, health, guard, now)
            if msg:
                print(f"[front_door] {msg[0]}: {msg[1]}", file=sys.stderr)
                ok = bool(push(*msg))
                with _LOCK:
                    pushed(_STATE, now, ok)
        except Exception as exc:  # noqa: BLE001
            print(f"[front_door] check failed: {exc}", file=sys.stderr)
        time.sleep(wait)


def start(push) -> bool:
    """Start the watch once. push(title, message) -> True when delivered."""
    global _STARTED
    base = base_url()
    if _STARTED or base is None or os.environ.get("JERRY_NO_NET"):
        return False
    _STATE.update(fresh())
    _STARTED = True
    threading.Thread(target=_loop, args=(base, push), daemon=True,
                     name="front-door").start()
    return True
