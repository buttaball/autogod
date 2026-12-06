"""Telegram pings to Jack's phone: a plan starting, a long turn finishing (or failing), AUTOGOD waiting on him, and a
call repeated over and over (it never stops anything; Jack spots loops himself, this only tells him).

The texts come from AUTOGOD's own bot, never the Claude Code one (Jack, 2026-11-11: Claude-labelled texts from
AUTOGOD, the second time): they go to the core's POST /text on the server (core.url), which sends them to his
chat only. The core's token is read from core.token_file (default ~/.config/autogod/core.token) at send time, and
never shown or logged. No token: pings are off, silently. What needs him (done, failed, waiting on him) is marked
loud and what is only news (a plan, a possible loop) silent: silent ones go with "silent": true, which the core hands to Telegram as disable_notification; a request
without the flag is loud, as before. A
send never raises and never blocks a turn.
"""
from __future__ import annotations

from pathlib import Path

import httpx

TIMEOUT = 20.0
MAX = 3900          # Telegram allows 4096 characters a message
LOOP_AFTER = 3      # the same call this many times in a row is worth one ping


def core_token(token_file: str) -> str:
    """The core's API token, or "" when the file is missing or empty."""
    try:
        return Path(token_file).expanduser().read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""


async def send(core_url: str, token_file: str, text: str, loud: bool = False) -> bool:
    """One message through the core. True when the core sent it; False (never an exception) otherwise."""
    token = core_token(token_file)
    if not token or not core_url:
        return False
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=TIMEOUT) as c:
            r = await c.post(f"{core_url.rstrip('/')}/text", json={"text": text[:MAX], **({} if loud else {"silent": True})},
                             headers={"Authorization": f"Bearer {token}"})
            return r.status_code == 200
    except (httpx.HTTPError, ValueError):
        return False


async def _core(core_url: str, token_file: str, method: str, path: str, body: dict | None = None) -> dict | None:
    """One call to the core's approval door: its JSON answer, or None (never an exception) when it can't be had."""
    token = core_token(token_file)
    if not token or not core_url:
        return None
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=TIMEOUT) as c:
            r = await c.request(method, f"{core_url.rstrip('/')}{path}", json=body, headers={"Authorization": f"Bearer {token}"})
            d = r.json() if r.status_code == 200 else {"state": "gone"} if r.status_code == 404 else None
            return d if isinstance(d, dict) else None
    except (httpx.HTTPError, ValueError):
        return None


async def ask_open(core_url: str, token_file: str, ask: dict) -> str | None:
    """Put an approval on the phone (POST /ask). Its id when the message with 👍/👎 reached Telegram, else None."""
    d = await _core(core_url, token_file, "POST", "/ask", ask)
    return d.get("id") if d and d.get("buttons") and isinstance(d.get("id"), str) else None


async def ask_state(core_url: str, token_file: str, ask_id: str) -> str | None:
    """pending / up / down / expired / always / gone, or None when the core can't be reached."""
    d = await _core(core_url, token_file, "GET", f"/ask/{ask_id}")
    return d.get("state") if d else None


async def ask_close(core_url: str, token_file: str, ask_id: str, outcome: str) -> bool:
    """Tell the core the keyboard answered (yes / no / always) or time ran out (timeout): the phone message updates."""
    return await _core(core_url, token_file, "POST", f"/ask/{ask_id}/close", {"outcome": outcome}) is not None


def took(secs: float) -> str:
    s = int(secs)
    return f"{s}s" if s < 60 else f"{s // 60}m {s % 60}s" if s < 3600 else f"{s // 3600}h {s % 3600 // 60}m"


def first_line(text: str, n: int = 200) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[:n - 3].rstrip() + "..."


class Loop:
    """Counts the same tool call (name and arguments, its why left out) coming back to back within a turn."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.last, self.n, self.told = "", 0, False

    def seen(self, name: str, args: dict) -> bool:
        """True the first time a call reaches LOOP_AFTER in a row this turn (once per turn)."""
        sig = name + repr(sorted((k, repr(v)) for k, v in args.items() if k != "why"))
        self.n = self.n + 1 if sig == self.last else 1
        self.last = sig
        if self.n >= LOOP_AFTER and not self.told:
            self.told = True
            return True
        return False
