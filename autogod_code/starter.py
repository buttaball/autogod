"""Local model servers AUTOGOD starts by itself: a seat with a start_command.

The first request to such a seat runs the command and waits until the server answers, then sends. The server is
stopped again after idle_stop_minutes with no request (0 = only on exit), when you switch to another seat, and when
AUTOGOD exits, so a model nobody is using never holds the GPU. It lives only as long as AUTOGOD: it is not a service.
Only a server this run started is ever stopped; one that was already answering (started by hand) is used and left alone.

The command runs in its own process group (Ctrl+C in AUTOGOD never reaches it) and is stopped with SIGTERM to that
group, so a launcher script's trap can clean up after it (the laptop's seat.sh puts dictation back). On Linux it also gets
SIGTERM if AUTOGOD dies without cleaning up (PR_SET_PDEATHSIG). Its output goes to ~/.autogod/logs/seat-<id>.log.
"""
from __future__ import annotations

import asyncio
import atexit
import logging
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from . import problems
from .config import HOME, Seat, expand

log = logging.getLogger(__name__)

START_TIMEOUT_S = 300.0   # loading a model from disk; longer than this and something is wrong
STOP_WAIT_S = 30.0        # a launcher's own cleanup (seat.sh: stop the server, start dictation) before it is killed
POLL_S = 1.0
IDLE_CHECK_S = 15.0


class StartFailed(RuntimeError):
    pass


@dataclass
class _Run:
    seat: Seat
    proc: subprocess.Popen
    log: Path
    last: float = field(default_factory=time.monotonic)   # when a request last began or ended
    busy: int = 0                                          # requests open on it now


def _pdeathsig() -> None:
    import ctypes
    ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM)   # PR_SET_PDEATHSIG: AUTOGOD gone = stop


def _tail(p: Path, n: int = 12) -> str:
    try:
        return "\n".join(p.read_text(errors="replace").splitlines()[-n:])
    except OSError as e:
        return f"(can't read it: {e})"


async def _listening(url: str) -> bool:
    """Something already holds the seat's port (a server started by hand that is still loading)."""
    u = urlsplit(url)
    try:
        _, w = await asyncio.wait_for(asyncio.open_connection(u.hostname, u.port or 80), 2.0)
    except (OSError, asyncio.TimeoutError):
        return False
    w.close()
    return True


def _signal(proc: subprocess.Popen, kill: bool = False) -> None:
    try:
        if os.name == "nt":
            proc.kill() if kill else proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            os.killpg(proc.pid, signal.SIGKILL if kill else signal.SIGTERM)
    except OSError:
        pass


class Starter:
    def __init__(self) -> None:
        self.runs: dict[str, _Run] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self._hooked = False

    def ours(self, sid: str) -> bool:
        r = self.runs.get(sid)
        return bool(r and r.proc.poll() is None)

    async def ensure(self, seat: Seat, probe, say=None) -> None:
        """Make sure the seat's server answers, starting it if nothing is there. Raises StartFailed with the reason
        and the end of the command's log. probe(seat) -> SeatState; say(text) shows a line in the chat."""
        lock = self.locks.setdefault(seat.id, asyncio.Lock())
        async with lock:
            if self.ours(seat.id):
                self.runs[seat.id].last = time.monotonic()     # a message is here: the idle clock starts over before
            if (await probe(seat)).up:                         # the probe, or it could stop the server under it
                return
            r: _Run | None = None
            if self.ours(seat.id):
                r = self.runs[seat.id]
            elif not await _listening(seat.url):
                self.runs.pop(seat.id, None)
                r = self._spawn(seat)
                if say:
                    say(f"Starting {seat.label}: loading the model.")
            t0 = time.monotonic()
            while True:
                if r is not None:
                    r.last = time.monotonic()      # loading is not idle: a short idle_stop_minutes stopped it mid-load
                if r is not None and r.proc.poll() is not None:
                    self.runs.pop(seat.id, None)
                    raise StartFailed(f"{seat.label}'s start command exited (code {r.proc.returncode}) before the "
                                      f"server answered. Last lines of {r.log}:\n{_tail(r.log)}")
                if (await probe(seat)).up:
                    problems.forget(f"seat-exit {seat.id}")
                    if r is not None:
                        log.info("%s up %.1f s after its start", seat.id, time.monotonic() - t0)
                        if say:
                            say(f"{seat.label} is up ({time.monotonic() - t0:.0f} s).")
                    return
                if time.monotonic() - t0 > START_TIMEOUT_S:
                    if r is not None:
                        await asyncio.to_thread(self.stop, seat.id, "it never answered")
                        raise StartFailed(f"{seat.label} did not answer within {START_TIMEOUT_S:.0f} s of starting, "
                                          f"so it was stopped. Last lines of {r.log}:\n{_tail(r.log)}")
                    raise StartFailed(f"Something holds {seat.url} but has not answered as a model server for "
                                      f"{START_TIMEOUT_S:.0f} s (AUTOGOD did not start it, so it left it alone).")
                await asyncio.sleep(POLL_S)

    def _spawn(self, seat: Seat) -> _Run:
        cmd = [str(expand(seat.start_command[0])), *seat.start_command[1:]]
        logp = HOME / "logs" / f"seat-{seat.id}.log"
        logp.parent.mkdir(parents=True, exist_ok=True)
        kw: dict = {}
        if os.name == "nt":
            kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kw["start_new_session"] = True
            if sys.platform.startswith("linux"):
                kw["preexec_fn"] = _pdeathsig
        with open(logp, "ab") as f:
            f.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} AUTOGOD starts: {' '.join(cmd)}\n".encode())
            f.flush()
            try:
                proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, **kw)
            except OSError as e:
                raise StartFailed(f"{seat.label}: can't run its start command {cmd[0]}: {e}") from e
        r = self.runs[seat.id] = _Run(seat, proc, logp)
        asyncio.get_running_loop().create_task(self._watch(seat.id, r))
        if not self._hooked:
            atexit.register(self.stop_all)
            self._hooked = True
        log.info("started %s: pid %d, log %s", seat.id, proc.pid, logp)
        return r

    async def _watch(self, sid: str, r: _Run) -> None:
        """Stop it after its idle minutes; say so loudly if it dies by itself."""
        while self.runs.get(sid) is r:
            await asyncio.sleep(IDLE_CHECK_S)
            if self.runs.get(sid) is not r:
                return                                     # stopped on purpose
            if r.proc.poll() is not None:
                self.runs.pop(sid, None)
                problems.warn(f"{r.seat.label}'s server stopped by itself (code {r.proc.returncode}); the next "
                              f"message starts it again. Last lines of {r.log}:\n{_tail(r.log)}", f"seat-exit {sid}")
                return
            idle = r.seat.idle_stop_minutes
            if idle > 0 and r.busy == 0 and time.monotonic() - r.last > idle * 60:
                await asyncio.to_thread(self.stop, sid, f"{idle:g} minutes with no message")
                return

    def begin(self, sid: str) -> None:
        r = self.runs.get(sid)
        if r is not None:
            r.busy += 1
            r.last = time.monotonic()

    def end(self, sid: str) -> None:
        r = self.runs.get(sid)
        if r is not None:
            r.busy = max(0, r.busy - 1)
            r.last = time.monotonic()

    def stop(self, sid: str, why: str = "") -> bool:
        """Stop a server this run started and wait for its command's cleanup. Blocks: call it in a thread."""
        r = self.runs.pop(sid, None)
        if r is None or r.proc.poll() is not None:
            return False
        log.info("stopping %s (%s)", sid, why)
        _signal(r.proc)
        try:
            r.proc.wait(STOP_WAIT_S)
        except subprocess.TimeoutExpired:
            _signal(r.proc, kill=True)
            problems.warn(f"{r.seat.label}'s start command did not finish its cleanup within {STOP_WAIT_S:.0f} s and "
                          f"was killed, so whatever its script puts back may not be back. Log: {r.log}", f"seat-kill {sid}")
        try:
            with open(r.log, "ab") as f:
                f.write(f"=== {time.strftime('%Y-%m-%d %H:%M:%S')} AUTOGOD stopped it: {why}\n".encode())
        except OSError:
            pass
        return True

    def leave(self, sid: str) -> bool:
        """You switched off this seat: stop its server now if this run started it and nothing is using it (a helper
        still working on it keeps it; the idle timer stops it after). True when a stop was started."""
        r = self.runs.get(sid)
        if r is None or r.busy or r.proc.poll() is not None:
            return False
        asyncio.get_running_loop().create_task(asyncio.to_thread(self.stop, sid, "you switched to another seat"))
        return True

    def stop_all(self) -> None:
        """AUTOGOD is closing: tell every server this run started to stop. Doesn't wait; the command's own cleanup
        runs after AUTOGOD is gone."""
        for sid in list(self.runs):
            r = self.runs.pop(sid)
            if r.proc.poll() is None:
                _signal(r.proc)


STARTER = Starter()
