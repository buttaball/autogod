"""Warnings from code that has no screen of its own (the model client, the policy list, the theme reader).

warn() logs the problem and queues it; the agent shows what is queued as a warning notice before its next request
(take()). A `kind` limits it to one notice per kind of failure until forget(kind) says it is over, so a loop that fails
every second shows one line, not a hundred. (Jack, 2026-11-16: "If something breaks, it's got to show an error.")
"""
from __future__ import annotations

import logging
import threading

log = logging.getLogger("autogod.problems")

_lock = threading.Lock()
_queue: list[str] = []
_seen: set[str] = set()


def warn(text: str, kind: str = "") -> None:
    """Log `text` and queue it for the user. With a kind, only the first one since forget(kind) is queued."""
    log.warning(text)
    with _lock:
        if kind:
            if kind in _seen:
                return
            _seen.add(kind)
        _queue.append(text)


def forget(kind: str) -> None:
    """The failure of this kind is over: the next one is shown again."""
    with _lock:
        _seen.discard(kind)


def take() -> list[str]:
    """What is waiting to be shown, once."""
    with _lock:
        out = list(_queue)
        _queue.clear()
    return out
