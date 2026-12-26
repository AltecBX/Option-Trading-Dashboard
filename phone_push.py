"""phone_push.py (v5.51): did the phone alert really go out?

Every module that pushes must remember what it sent, or it sends it again.
Several remembered an alert because the sender had not raised. It never
raises: it answers {"ok": False} when the provider refused, and None when no
push service is set up. So one failed delivery silenced that alert for good.

This is the one reading of the answer:

  SENT     a provider took it: remember it.
  FAILED   it was tried and refused: do not remember it, try again.
  OFF      no push service is set up: remember it as seen. Nothing queues up,
           and setting push up later does not deliver a day of old alerts.
"""
from __future__ import annotations

SENT, FAILED, OFF = "sent", "failed", "off"


def outcome(answer) -> str:
    """What a sender's answer means: a _push_notify dict, a bool or None."""
    if isinstance(answer, dict):
        if answer.get("ok"):
            return SENT
        return OFF if answer.get("configured") is False else FAILED
    if answer is None:
        return OFF
    return SENT if answer else FAILED


def send(sender, title: str, message: str, **kw) -> str:
    """Hand one alert to `sender` and say what became of it."""
    if sender is None:
        return OFF
    try:
        return outcome(sender(title, message, **kw))
    except Exception as exc:  # noqa: BLE001
        import sys
        print(f"[phone_push] {exc}", file=sys.stderr)
        return FAILED
