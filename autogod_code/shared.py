"""Talking to the AUTOGOD core on the server for the data every machine shares: learned guides and gripes
(Jack, 2026-11-15: "everything should be shared across machines"). The core owns them; every machine reads and
writes through it and keeps a local copy for when the core is down (guides.py and gripes.py do the copying).

This file is only the wire: the core's URL and token (config core.url, core.token_file, the same ones the pings use),
a short timeout, a "down" memory so a dead core costs one timeout and not one per call, and the small outbox files
a change waits in until the core answers. Nothing blocks a turn for more than TIMEOUT. A core that does not answer is
quiet (it is down, the outbox keeps the change); a config, state file or outbox that can't be read or written raises
with the path, because carrying on would drop or overwrite what is in it.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import httpx

from . import config
from .telegram import core_token

TIMEOUT = 3.0        # one request; the core is on the tailnet, an answer takes milliseconds
DOWN_S = 30.0        # after a failure, don't try again for this long
CFG_S = 60.0         # how long the config is trusted before it is read again

OVERRIDE: tuple[str, str] | None = None   # (url, token) for the checks
_lock = threading.Lock()
_down_until = 0.0
_cfg: tuple[float, str, str] | None = None   # (read at, url, token_file)
online = False       # did the core answer last time we asked? (False before the first try)
tried = False


def endpoint() -> tuple[str, str]:
    """(core url, token), or ("", "") when this machine has no core set up."""
    global _cfg
    if OVERRIDE:
        return OVERRIDE
    now = time.monotonic()
    if _cfg is None or now - _cfg[0] > CFG_S:
        try:
            c = config.load()
        except Exception as e:
            raise RuntimeError(f"can't read the core settings from config.yaml: {e}") from e
        _cfg = (now, c.core_url, c.core_token_file)
    return (_cfg[1].rstrip("/"), core_token(_cfg[2])) if _cfg[1] else ("", "")


def enabled() -> bool:
    url, token = endpoint()
    return bool(url and token)


def call(method: str, path: str, body: dict | None = None, params: dict | None = None) -> dict | None:
    """One request to the core. The answer (a dict) or None when the core did not answer (not set up, down, or an
    error). A refusal the core gives on purpose comes back as {"ok": false, "error": ...}, not None."""
    global _down_until, online, tried
    url, token = endpoint()
    if not url or not token:
        return None
    if time.monotonic() < _down_until:
        return None
    tried = True
    try:
        with httpx.Client(trust_env=False, timeout=TIMEOUT) as c:
            r = c.request(method, url + path, params=params, json=body if method == "POST" else None,
                          headers={"Authorization": f"Bearer {token}"})
        if r.status_code == 200:
            d = r.json()
            online = isinstance(d, dict)
            return d if online else None
        if r.status_code >= 500 or r.status_code in (401, 403, 404):    # 404: an older core without these doors
            _down_until = time.monotonic() + DOWN_S
        online = False
        return None
    except (httpx.HTTPError, ValueError):
        _down_until = time.monotonic() + DOWN_S
        online = False
        return None


def forget_down() -> None:
    """Try again at once (the checks, and a fresh /guides)."""
    global _down_until
    _down_until = 0.0


def state_file() -> Path:
    return config.HOME / "shared.json"


def state() -> dict:
    p = state_file()
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise RuntimeError(f"can't read {p}: {e}") from e
    try:
        d = json.loads(text)
    except ValueError as e:
        raise RuntimeError(f"{p} is corrupt ({e}); fix or move it, it will not be overwritten") from e
    if not isinstance(d, dict):
        raise RuntimeError(f"{p} must hold a JSON object, got {type(d).__name__}; it will not be overwritten")
    return d


def set_state(**kw) -> None:
    d = {**state(), **kw}
    try:
        state_file().parent.mkdir(parents=True, exist_ok=True)
        state_file().write_text(json.dumps(d), encoding="utf-8", newline="\n")
    except OSError as e:
        raise RuntimeError(f"can't write {state_file()}: {e}") from e


# -- outbox: one JSON object per line, oldest first -----------------------------------------------------


def outbox_read(p: Path) -> list[dict]:
    out = []
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return out
    except OSError as e:
        raise RuntimeError(f"can't read {p}: {e}") from e
    for n, ln in enumerate(text.splitlines(), 1):
        if not ln.strip():
            continue
        try:
            d = json.loads(ln)
        except ValueError as e:
            raise RuntimeError(f"{p} line {n} is not JSON ({e}); fix or remove it, nothing was changed") from e
        if not isinstance(d, dict):
            raise RuntimeError(f"{p} line {n} is not a JSON object; fix or remove it, nothing was changed")
        out.append(d)
    return out


def outbox_write(p: Path, rows: list[dict]) -> None:
    try:
        if not rows:
            p.unlink(missing_ok=True)
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("".join(json.dumps(d, ensure_ascii=False) + "\n" for d in rows), encoding="utf-8", newline="\n")
    except OSError as e:
        raise RuntimeError(f"can't write {p}: {e}") from e


def outbox_add(p: Path, row: dict) -> None:
    with _lock:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as e:
            raise RuntimeError(f"can't queue to {p}: {e}") from e


def lock() -> threading.Lock:
    return _lock
