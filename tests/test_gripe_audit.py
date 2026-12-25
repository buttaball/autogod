"""Fixes from the gripe audit: gripes AUTOGOD filed about itself that were still true in the code.

- a subagent's first write of its own report.md was refused ("you have not read report.md yet"): the start emptied the
  file instead of removing it
- an agent launch said "on pool", and its result never named the card it ran on
- an edit batch with an edit meant for another file failed as "old_string not found", not naming the file
- the gripe tool said "Noted." even when nothing was saved
- waits by design (job, ask, a bash the model gave a long timeout) filed "took N s" gripes
- web_fetch said "It may be gone or need a login" for every HTTP error, and a bare exception class name otherwise
- gripe evidence showed "web_fetch" with no address"""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from autogod_code import config, gripes, search, subagents, tools
from autogod_code.config import Seat
from autogod_code.jobs import Jobs
from autogod_code.policy import Policy
from autogod_code.subagents import Agents, Sub


def _agents(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path / "home")
    repo = tmp_path / "repo"
    repo.mkdir()
    parent = Mock()
    parent.cwd = repo
    seat = Seat(config.FREE, "Pool", "http://test.invalid/v1")
    parent.cfg = config.Config(seats={config.FREE: seat}, subagents=config.Subagents(seat=config.FREE, max=2))
    parent.seat_id = config.FREE
    parent.session = Mock(path=tmp_path / "sess.jsonl")
    parent.jobs = Jobs(tmp_path / "jobs", lambda j: None)
    parent.client = Mock(working_secs=Mock(return_value=3.0), card_of=Mock(return_value="one-a"))
    return Agents(parent), repo


def test_agent_start_removes_old_report_and_says_the_pool_picks(tmp_path, monkeypatch):
    agents, repo = _agents(tmp_path, monkeypatch)
    old = config.HOME / "jobs" / "sess" / "agent-1" / "report.md"
    old.parent.mkdir(parents=True)
    old.write_text("an older run's report", encoding="utf-8")
    gate = asyncio.Event()

    async def fake_run(sub):
        await gate.wait()
    agents._run = fake_run

    async def fake_git(cwd, *args, **kwargs):
        return 1, ""                        # not a repo: works in the folder, no copy

    monkeypatch.setattr(subagents, "git", fake_git)

    async def go():
        r = await agents.start("task", "title", git_copy=False)
        gate.set()
        return r
    r = asyncio.run(go())
    assert r.ok, r.text
    sub = agents.subs[1]
    assert sub.report == old
    assert not old.exists()                 # gone, not emptied: its first write needs no read first
    assert "on the pool (pool: the pool picks the card" in r.text and "on pool." not in r.text


def test_agent_result_names_its_card(tmp_path, monkeypatch):
    agents, repo = _agents(tmp_path, monkeypatch)
    sub = Sub(1, "title", "task", None, None, "", "", "", git_copy=False, cwd=repo, sid="agent-1-sess",
              home=tmp_path / "home" / "jobs" / "sess")
    sub.seat, sub.state = config.FREE, "done"
    r = asyncio.run(agents._finish(None, sub))
    assert "It ran on seat pool, card one-a." in r.text
    agents.parent.client.card_of.return_value = ""          # no pool in front of the seat: no card named
    r = asyncio.run(agents._finish(None, sub))
    assert "It ran on seat pool." in r.text


def test_report_write_is_not_refused_after_start(tmp_path):
    # the strict read-before-write rule only guards files that exist: with the report removed, the first write goes
    def fresh():
        t = tools.Tools(Policy([], [], tmp_path), tmp_path, AsyncMock(return_value="yes"))
        t.strict = True
        return t
    rep = tmp_path / "agent-1" / "report.md"
    r = asyncio.run(fresh().run("write", json.dumps({"path": str(rep), "content": "# report\n"})))
    assert r.ok, r.text
    rep.write_text("", encoding="utf-8")    # the old start: an empty file was left there for a new helper
    r = asyncio.run(fresh().run("write", json.dumps({"path": str(rep), "content": "# report\n"})))
    assert not r.ok and "have not read" in r.text


def test_edit_batch_names_the_other_file(tmp_path):
    t = tools.Tools(Policy([], [], tmp_path), tmp_path, AsyncMock(return_value="yes"))
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("y = 2\n", encoding="utf-8")
    r = asyncio.run(t.run("edit", json.dumps({"path": "a.py", "edits": [
        {"old_string": "x = 1", "new_string": "x = 3"},
        {"path": "b.py", "old_string": "y = 2", "new_string": "y = 4"}]})))
    assert r.ok
    assert "edit 2: is for b.py, but one edit call changes one file (a.py)" in r.text
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "x = 3\n"
    assert (tmp_path / "b.py").read_text(encoding="utf-8") == "y = 2\n"
    # the same file named again (or named the long way) is fine
    r = asyncio.run(t.run("edit", json.dumps({"path": "a.py", "edits": [
        {"file_path": str(tmp_path / "a.py"), "old_string": "x = 3", "new_string": "x = 5"}]})))
    assert r.ok and (tmp_path / "a.py").read_text(encoding="utf-8") == "x = 5\n"


def test_gripe_tool_says_when_nothing_was_saved(tmp_path):
    t = tools.Tools(Policy([], [], tmp_path), tmp_path, AsyncMock(return_value="yes"))
    r = asyncio.run(t.t_gripe("x"))                  # nothing wired to keep it
    assert not r.ok and "not saved" in r.text
    t.on_gripe = lambda text: "Error: the gripe could not be saved (the problems line says why)."
    r = asyncio.run(t.t_gripe("x"))
    assert not r.ok and r.status == "FAILED"
    t.on_gripe = lambda text: "Noted with your last 1 call, seat v100."
    r = asyncio.run(t.t_gripe("x"))
    assert r.ok and r.text.startswith("Noted with")


def test_waits_by_design_are_not_slow_gripes():
    assert {"job", "ask", "bash"} <= gripes.SLOW_SKIP
    assert "web_fetch" not in gripes.SLOW_SKIP and "read" not in gripes.SLOW_SKIP


def test_what_names_the_address():
    assert subagents.what("web_fetch", json.dumps({"url": "https://example.com/a"})) == "web_fetch https://example.com/a"
    assert subagents.what("web_search", json.dumps({"query": "pipefail"})) == "web_search pipefail"


class _H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/empty":
            body = b"<html><head><script>render()</script></head><body><div id=root></div></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
        else:
            body = b"no"
            self.send_response(int(self.path.strip("/")))
            self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def site():
    s = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    th = threading.Thread(target=s.serve_forever, daemon=True)
    th.start()
    yield f"http://127.0.0.1:{s.server_address[1]}"
    s.shutdown()
    s.server_close()


def test_web_fetch_says_what_each_http_error_means(site):
    got = {c: asyncio.run(search.fetch(f"{site}/{c}"))[0] for c in (401, 403, 404, 429, 503, 418)}
    assert "needs a login" in got[401]
    assert "refused this fetch" in got[403] and "Do not retry" in got[403] and "gone" not in got[403]
    assert "no page at this address" in got[404]
    assert "rate limiting" in got[429]
    assert "server had trouble" in got[503]
    assert "may be gone or need a login" in got[418]
    assert all(t.startswith("The page answered") for t in got.values())   # t_web_fetch reads these as failures
    t = tools.Tools(Policy([], [], tools.Path(".")), tools.Path("."), AsyncMock(return_value="yes"))
    t.web = True
    r = asyncio.run(t.t_web_fetch(f"{site}/403"))
    assert not r.ok and r.status == "FAILED"


def test_web_fetch_empty_page_and_failure_say_why(site):
    text, _ = asyncio.run(search.fetch(f"{site}/empty"))
    assert "builds its text with JavaScript" in text
    text, _ = asyncio.run(search.fetch("http://127.0.0.1:1/"))      # nothing listens there
    assert text.startswith("Fetch failed: ConnectError (") and text.endswith("Say you could not open it.")
