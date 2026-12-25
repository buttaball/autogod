"""Python's full garbage pass, moved to when nobody is looking.

Measured (200x50, effects full, typing): Python ran a full pass about every 1.5 s and each one froze
the app for 40-290 ms, because it walks every live object and the smoke's strip caches hold millions. Keys waited
behind it. The small passes (young objects, ~1-2 ms) keep running as normal; the full one runs here instead:
once they have left the keys and mouse alone for IDLE seconds and no answer is streaming (at most every EVERY
seconds), or after FORCE seconds whatever is going on, so cyclic garbage can never pile up for long.
Startup objects (modules, classes, the first screen) are frozen once, so later full passes skip them.

    gcpace.start()          once the app is up
    gcpace.poke()           a key or a click: not idle
    gcpace.tick(busy)       every second
"""
from __future__ import annotations

import gc
import time

IDLE = 2.0          # seconds without a key or click before a full pass may run
EVERY = 30.0        # at most one idle full pass this often
FORCE = 120.0       # a full pass this long after the last one, idle or not
FREEZE_AFTER = 5.0  # seconds after start: by then the startup objects exist; freeze them

_S = {"input": 0.0, "full": 0.0, "start": 0.0, "frozen": False, "on": False}


def start() -> None:
    """Take the automatic full pass away (young passes stay). Python 3.12 runs one when its count of middle passes
    goes over the third threshold, so that threshold goes out of reach."""
    if _S["on"]:
        return
    t0, t1, _ = gc.get_threshold()
    gc.set_threshold(t0, t1, 1_000_000_000)
    now = time.monotonic()
    _S.update(on=True, start=now, full=now, input=now)


def poke() -> None:
    _S["input"] = time.monotonic()


def tick(busy: bool) -> None:
    if not _S["on"]:
        return
    now = time.monotonic()
    if not _S["frozen"] and now - _S["start"] >= FREEZE_AFTER:
        gc.collect()
        gc.freeze()                       # what is alive now (mostly startup) is skipped by every later pass
        _S.update(frozen=True, full=time.monotonic())
        return
    since = now - _S["full"]
    idle = now - _S["input"] >= IDLE and not busy
    if (idle and since >= EVERY) or since >= FORCE:
        gc.collect()
        _S["full"] = time.monotonic()
