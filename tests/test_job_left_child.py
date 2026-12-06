"""`server & echo started`: the shell exits but the child it left holds the output pipe open. The job used to stay
"running" until that child ended (the turn sat out the whole wait and bash_timeout later killed the server). Now the
job ends when the shell does, the child lives on, and it is stopped with the chat or by job stop."""
import asyncio
import os
import sys
import time

import pytest

from autogod_code import jobs as J
from autogod_code.jobs import Jobs

pytestmark = pytest.mark.skipif(sys.platform.startswith("win"), reason="runs a real bash with &")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:                                   # a zombie still answers kill 0
        return open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


async def _gone(pid: int, secs: float = 3.0) -> bool:
    t0 = time.monotonic()
    while _alive(pid) and time.monotonic() - t0 < secs:
        await asyncio.sleep(0.05)
    return not _alive(pid)


def test_job_ends_with_the_shell_and_the_child_lives_on(tmp_path):
    async def run():
        done = []
        jobs = Jobs(tmp_path / "jobs", done.append)
        t0 = time.monotonic()
        job = await jobs.start_bash("(sleep 30; echo late) & echo started $!", tmp_path, ["bash", "-c"], max_secs=5)
        job.notify = True
        assert await jobs.wait(job, 4), "the job waited for the background child"
        assert time.monotonic() - t0 < 3
        assert job.status == "done" and job.code == 0
        out = jobs.output(job)
        assert "started" in out and "still running in the background" in out
        pid = int(out.split("started ", 1)[1].split()[0])
        assert _alive(pid), "the child it left was killed"
        assert done == [job]                       # one note, at the shell's exit
        await asyncio.sleep(5.2)                   # past the hard cap: it no longer kills what was left
        assert _alive(pid)
        await jobs.stop(job)                       # job stop on the finished job stops what it left
        assert await _gone(pid)
        assert job.status == "done"
    asyncio.run(run())


def test_stop_all_stops_what_a_finished_command_left(tmp_path):
    async def run():
        jobs = Jobs(tmp_path / "jobs", lambda j: None)
        job = await jobs.start_bash("sleep 30 & echo started $!", tmp_path, ["bash", "-c"])
        assert await jobs.wait(job, 4)
        pid = int(jobs.output(job).split("started ", 1)[1].split()[0])
        assert _alive(pid)
        jobs.stop_all()                            # a new chat or quit: nothing a chat started outlives it
        assert await _gone(pid)
    asyncio.run(run())


def test_output_the_child_prints_later_still_reaches_the_log(tmp_path):
    async def run():
        jobs = Jobs(tmp_path / "jobs", lambda j: None)
        job = await jobs.start_bash("(sleep 1; echo late-line) & echo first", tmp_path, ["bash", "-c"])
        assert await jobs.wait(job, 4)
        assert "late-line" not in job.log.read_text()
        await asyncio.wait_for(job._drain, 5)      # the child ends by itself: the copying ends with it
        assert "late-line" in job.log.read_text() and "late-line" in jobs.output(job)
    asyncio.run(run())


def test_an_ordinary_command_is_unchanged(tmp_path):
    async def run():
        jobs = Jobs(tmp_path / "jobs", lambda j: None)
        job = await jobs.start_bash("echo a; sleep 0.3; echo b; exit 3", tmp_path, ["bash", "-c"])
        assert await jobs.wait(job, 4)
        assert job.status == "failed" and job.code == 3 and job._drain is None
        assert jobs.output(job).split() == ["a", "b"] and job.log.read_text().split() == ["a", "b"]
        big = await jobs.start_bash("head -c 300000 /dev/zero | tr '\\\\0' x; echo; echo END", tmp_path, ["bash", "-c"])
        assert await jobs.wait(big, 10)
        assert big.status == "done" and big.log.stat().st_size == 300000 + 5 and jobs.output(big, 1) == "END"
        assert "still running" not in jobs.output(big, 5)
    asyncio.run(run())
