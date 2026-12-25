"""Jobs: every command or slow tool call is a numbered job. A job that outlives its wait moves to the background
instead of being killed, and when it ends the agent hears about it (see Agent._job_done)."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from collections.abc import Callable

from . import problems, winjob

TAIL_BYTES = 64 * 1024     # how much of a job's output is kept in memory (the full output is in its log file)
MAX_BASH = 4               # running shell jobs at once
LINGER = 0.5               # seconds the output is still read after the shell exits while something holds the pipe
LEFT_NOTE = (b"\n[this command ended, but a process it started is still running in the background. It runs until "
             b"this chat ends; job stop with this job's number stops it now.]\n")


def is_bash(shell: list[str]) -> bool:
    return bool(shell) and Path(shell[0]).stem.lower() == "bash"


def shell_args(shell: list[str], command: str, env: dict | None = None) -> tuple[list[str], dict | None]:
    """The full argv for the shell and the environment to start it with.
    bash reports the LAST pipe member's exit code, so `check.py | tail` said 0 when check.py crashed: pipefail makes
    the pipe fail when any member does. Other shells: the command as it is.
    On Windows, Git Bash re-parses its command line and eats one of every two backslashes in a -c string (a heredoc
    body with \\\\ came out with \\), whatever the quoting. A command with a backslash in it travels in an environment
    variable instead, which nothing re-parses, and bash evals it. (A huge command stays on the command line.)"""
    if not is_bash(shell):
        return [*shell, command], env
    if sys.platform.startswith("win") and "\\" in command and len(command) < 30000:
        return [*shell, 'set -o pipefail; eval "$AUTOGOD_CMD"'], {**(os.environ if env is None else env), "AUTOGOD_CMD": command}
    return [*shell, "set -o pipefail; " + command], env


def exit_code(shell: list[str], code: int | None) -> int | None:
    """With pipefail, `big | head` ends 141 (SIGPIPE: head closed early). That is not a failure."""
    return 0 if code == 141 and is_bash(shell) else code


@dataclass
class Job:
    id: int
    kind: str                  # "bash" or the tool's name
    title: str                 # short, e.g. "RUN npm test"
    why: str = ""              # what the call that started it said it was for (the chat note shows it)
    started: float = 0.0       # time.monotonic()
    ended: float = 0.0
    code: int | None = None    # exit code (bash)
    status: str = "running"    # running / done / failed / stopped
    log: Path | None = None    # bash: the full output
    result: object = None      # tool jobs: the tools.Result
    notify: bool = False       # tell the agent when it ends (true once it is in the background)
    shell: list[str] = field(default_factory=list, repr=False)   # bash: the shell that ran it
    capped: int = 0            # bash: seconds it ran before the hard cap (bash_timeout) killed it; 0 = not killed
    _proc: asyncio.subprocess.Process | None = field(default=None, repr=False)
    _task: asyncio.Task[Any] | None = field(default=None, repr=False)
    _watch: asyncio.Task[Any] | None = field(default=None, repr=False)
    _tail: bytearray = field(default_factory=bytearray, repr=False)
    _done: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    _drain: asyncio.Future[Any] | None = field(default=None, repr=False)   # bash: still copying leftovers' output (see _read)

    def secs(self) -> int:
        return int((self.ended or time.monotonic()) - self.started)


class Jobs:
    def __init__(self, log_dir: Path, on_done: Callable[[Job], None], on_change: Callable[[], None] | None = None):
        self.log_dir, self.on_done, self.on_change = log_dir, on_done, on_change   # on_change: a job started or ended
        self._jobs: dict[int, Job] = {}
        self._start_lock = asyncio.Lock()
        self._next = 1

    def _new(self, kind: str, title: str) -> Job:
        job = Job(self._next, kind, title, started=time.monotonic())
        self._next += 1
        self._jobs[job.id] = job
        self._changed()
        return job

    def _changed(self) -> None:
        if self.on_change:
            try:
                self.on_change()
            except Exception as e:
                problems.warn(f"The jobs line could not update: {type(e).__name__}: {e}", "jobs_changed")

    # -- starting ------------------------------------------------------------------------------
    async def start_bash(self, command: str, cwd: Path, shell: list[str], max_secs: int = 0) -> Job:
        async with self._start_lock:
            if sum(1 for j in self._jobs.values() if j.kind == "bash" and j.status == "running") >= MAX_BASH:
                raise RuntimeError(f"{MAX_BASH} commands are already running in the background. "
                                   "Wait for one or stop one (job tool) first.")
            kw: dict[str, Any] = {}
            if sys.platform.startswith("win"):
                kw["creationflags"] = (subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                                       | winjob.suspended_flag())
            else:
                kw["start_new_session"] = True
            argv, env = shell_args(shell, command)
            proc = await asyncio.create_subprocess_exec(
                *argv, cwd=str(cwd), env=env, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, **kw)
            winjob.adopt(proc)
            job = self._new("bash", "RUN " + (command.strip().splitlines()[0][:120] if command.strip() else ""))
            job._proc = proc
            job.shell = shell
            self.log_dir.mkdir(parents=True, exist_ok=True)
            job.log = self.log_dir / f"job-{job.id}.log"
            job._task = asyncio.create_task(self._read(job))
            if max_secs > 0:
                job._watch = asyncio.create_task(self._cap(job, max_secs))
            return job

    async def _cap(self, job: Job, secs: int) -> None:
        """The hard cap: a command still running after `secs` is killed, foreground or background."""
        await asyncio.sleep(secs)
        if job.status == "running" and job._proc is not None:
            job.capped = secs
            job._tail += f"\n[killed: ran longer than {secs} s (bash_timeout)]\n".encode()
            kill(job._proc)

    async def _read(self, job: Job) -> None:
        """Copy the command's output to its log until it ends. "Ends" is the shell exiting, not the pipe closing:
        `server & echo started` leaves a child holding the pipe open, and waiting for the pipe kept the job
        "running" (the turn sat out the whole wait, and the hard cap later killed the server). Once the shell is
        gone the output already written is read for LINGER seconds, the job finishes, and whatever still holds the
        pipe is left running with _drain copying its output on. It is stopped with the chat (stop_all) or by job
        stop."""
        proc = job._proc
        if proc is None or proc.stdout is None or job.log is None:
            return
        f = None
        rd: asyncio.Task | None = None
        ended: asyncio.Task | None = None
        left = False
        try:
            f = open(job.log, "wb")
            ended = asyncio.ensure_future(_exited(proc))
            gone = 0.0                      # when the shell was first seen to have exited
            while True:
                if rd is None:
                    rd = asyncio.ensure_future(proc.stdout.read(4096))
                if ended.done():
                    gone = gone or time.monotonic()
                    wait = LINGER - (time.monotonic() - gone)
                    if wait <= 0:
                        left = True         # the shell is gone and something else holds the pipe
                        break
                    await asyncio.wait({rd}, timeout=wait)
                else:
                    await asyncio.wait({rd, ended}, return_when=asyncio.FIRST_COMPLETED)
                if rd.done():
                    chunk, rd = rd.result(), None
                    if not chunk:
                        break
                    self._keep(job, f, chunk)
            await ended
            winjob.release(proc)
        except asyncio.CancelledError:
            kill(proc)
            _drop(rd, ended)
            if f is not None:
                f.close()
            if job.status == "running":
                job.status = "stopped"
            self._finish(job)
            raise
        except Exception as e:
            job._tail += (f"\n[AUTOGOD stopped this command: copying its output failed "
                          f"({type(e).__name__}: {e})]\n").encode()
            kill(proc)
            _drop(rd)
            try:
                await proc.wait()
            except Exception:
                pass
        if left and rd is not None and f is not None:
            job._tail += LEFT_NOTE
            job._drain = asyncio.ensure_future(self._drain_on(job, rd, f))
        elif f is not None:
            f.close()
        if job.status == "running":
            job.code = exit_code(job.shell, proc.returncode)
            job.status = "done" if job.code == 0 else "failed"
        self._finish(job)

    def _keep(self, job: Job, f, chunk: bytes) -> None:
        f.write(chunk)
        f.flush()
        job._tail += chunk
        if len(job._tail) > TAIL_BYTES:
            del job._tail[:len(job._tail) - TAIL_BYTES]

    async def _drain_on(self, job: Job, rd: asyncio.Task, f) -> None:
        """After the job itself finished: keep copying what the processes it left behind print, so their pipe never
        fills up and blocks them. Ends when they close it, or when they are stopped."""
        proc = job._proc
        try:
            while proc is not None and proc.stdout is not None:
                chunk = await rd
                if not chunk:
                    break
                self._keep(job, f, chunk)
                rd = asyncio.ensure_future(proc.stdout.read(4096))
            if proc is not None:
                winjob.release(proc)
        except asyncio.CancelledError:
            _drop(rd)
            raise
        except Exception as e:                  # the job already ended: say so where its output is read, and stop
            job._tail += (f"\n[AUTOGOD stopped copying the background process's output ({type(e).__name__}: {e}); "
                          f"it may block once its output pipe fills. job stop stops it.]\n").encode()
            problems.warn(f"Job {job.id}: copying a leftover process's output failed: {type(e).__name__}: {e}",
                          f"job drain {job.id}")
        finally:
            f.close()

    def _stop_left(self, job: Job) -> None:
        """Stop the processes a finished command left running (and the copying of their output)."""
        if job._drain is not None and not job._drain.done():
            if job._proc is not None:
                kill(job._proc)
            job._drain.cancel()

    def start_task(self, kind: str, title: str, coro) -> Job:
        job = self._new(kind, title)
        job._task = asyncio.create_task(self._run_task(job, coro))
        return job

    async def _run_task(self, job: Job, coro) -> None:
        try:
            job.result = await coro
            if job.status == "running":
                job.status = "done" if getattr(job.result, "ok", True) else "failed"
        except asyncio.CancelledError:
            if job.status == "running":
                job.status = "stopped"
            self._finish(job)
            raise
        except Exception as e:
            from .tools import Result
            job.result = Result(f"Error: {e}", False, "FAILED", job.title)
            job.status = "failed"
        self._finish(job)

    def _finish(self, job: Job) -> None:
        if job.ended:
            return
        job.ended = time.monotonic()
        if job._watch is not None:
            job._watch.cancel()
        job._done.set()
        if job.notify:
            self.on_done(job)
        self._changed()

    # -- waiting, reading, stopping --------------------------------------------------------------
    async def wait(self, job: Job, secs: float) -> bool:
        """True when the job has finished (within secs)."""
        if job._done.is_set():
            return True
        try:
            await asyncio.wait_for(job._done.wait(), max(0.0, secs))
        except asyncio.TimeoutError:
            return False
        return True

    def output(self, job: Job, lines: int = 40) -> str:
        from .tools import CUT_HINT, OUT_CHARS, _clip
        if job.kind == "bash":
            text = bytes(job._tail).decode("utf-8", errors="replace").replace("\r\n", "\n")
        else:
            text = getattr(job.result, "text", "") if job.result is not None else ""
        rows = text.rstrip("\n").split("\n") if text.strip() else []
        hint = CUT_HINT if job.kind == "bash" else ""
        return _clip("\n".join(rows[-max(1, lines):]), OUT_CHARS, hint) if rows else "(no output yet)"

    def ends(self, job: Job) -> str:
        """A finished command's output for the model. Only TAIL_BYTES are kept in memory: past that the start comes
        from the log, and the cut says where the whole thing is (the tail alone read as if the output began there)."""
        from .tools import OUT_CHARS
        try:
            size = job.log.stat().st_size if job.log else 0
            if size <= TAIL_BYTES:
                return self.output(job, 10**6)
            half = OUT_CHARS // 2 - 500
            with open(job.log, "rb") as f:
                head = f.read(half)
        except OSError:
            return self.output(job, 10**6)
        head, tail = (bytes(b).decode("utf-8", errors="replace").replace("\r\n", "\n") for b in (head, job._tail[-half:]))
        return (f"{head}\n\n[... the middle is not shown. The whole output ({size:,} bytes) is in {job.log}: read it "
                f"in slices or grep it. ...]\n\n{tail.rstrip()}")

    async def stop(self, job: Job) -> None:
        job.notify = False       # they asked for it to stop: no note about it
        self._stop_left(job)     # a finished command's leftovers (a server it started with &)
        if job.status == "running":
            job.status = "stopped"
            if job._proc is not None:
                kill(job._proc)
            if job._task is not None and job.kind != "bash":
                job._task.cancel()
            if job.kind == "bash" and job._proc is not None:
                job.code = exit_code(job.shell, job._proc.returncode)
                try:
                    await asyncio.wait_for(job._done.wait(), 5)
                except asyncio.TimeoutError:
                    pass
        self._changed()

    def stop_all(self) -> None:
        """For quit or a new chat: nothing a chat started outlives it."""
        for job in list(self._jobs.values()):
            self._stop_left(job)
            if job.status == "running":
                job.status = "stopped"
                job.notify = False
                if job._proc is not None:
                    kill(job._proc)
                if job._task is not None:
                    job._task.cancel()
                if job._watch is not None:
                    job._watch.cancel()
        self._jobs.clear()
        self._changed()

    # -- looking ---------------------------------------------------------------------------------
    def running(self) -> list[Job]:
        return [j for j in self._jobs.values() if j.status == "running"]

    def all(self) -> list[Job]:
        """Every job of this chat, running ones first."""
        return sorted(self._jobs.values(), key=lambda j: j.status != "running")

    def get(self, id: int) -> Job | None:
        return self._jobs.get(id)

    def line(self, job: Job) -> str:
        if job.status == "running":
            tail = f"running {job.secs()} s"
        elif job.capped:
            tail = f"killed after {job.capped} s (bash_timeout)"
        elif job.kind == "bash" and job.status in ("done", "failed"):
            tail = f"{job.status} exit {job.code} in {job.secs()} s"
        else:
            tail = f"{job.status} in {job.secs()} s"
        return f"job {job.id} · {job.title} · {tail}"

    def summary(self, only_running: bool = False) -> str:
        js = self.running() if only_running else list(self._jobs.values())
        return "\n".join(self.line(j) for j in js)


async def _exited(proc) -> int:
    """The shell's own exit. Before Python 3.13, Process.wait() on Linux and macOS also waits for every pipe to close,
    so a child the shell left holding stdout (`server &`) kept it waiting; returncode is set at the exit itself."""
    while proc.returncode is None:
        await asyncio.sleep(0.02)
    return proc.returncode


def _drop(*tasks) -> None:
    for t in tasks:
        if t is not None and not t.done():
            t.cancel()


def kill(proc) -> None:
    try:
        if sys.platform.startswith("win"):
            if winjob.terminate(proc):
                return
            res = subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
            if res.returncode != 0:
                proc.kill()
        else:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
