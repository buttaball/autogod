"""Engine runners: the parsers against real recorded CLI output, the argv builders, and the loud failures.
No model calls: the recordings in tests/fixtures/engines were made once by hand."""
import asyncio
import json
import sys
from pathlib import Path

import pytest

from autogod_code.engines import EngineError, EngineRun, EngineResult
from autogod_code.engines import claude as cl
from autogod_code.engines import codex as cx

FIX = Path(__file__).parent / "fixtures" / "engines"


class FakeHooks:
    def __init__(self):
        self.log = []
        self.text_parts = []
        self.stat = None

    def step_start(self): self.log.append("step")
    def text(self, d): self.text_parts.append(d)
    def reasoning(self, d): self.log.append(("reasoning", d))
    def tool_start(self, name, args):
        self.log.append(("start", name, args))
        return len(self.log)
    def tool_end(self, handle, result): self.log.append(("end", handle, result))
    def stats(self, s): self.stat = s
    def notice(self, text, level="info"): self.log.append(("notice", level, text))

    def ends(self):
        return [e for e in self.log if isinstance(e, tuple) and e[0] == "end"]


def feed(parser, name):
    for line in (FIX / name).read_text(encoding="utf-8").splitlines():
        if line.strip():
            parser.feed(json.loads(line))
    return parser.finish()


def test_claude_recording():
    h = FakeHooks()
    r = feed(cl.ClaudeParser(hooks=h, seat="claude", model="sonnet"), "claude-read-file.jsonl")
    assert r.session_id == "a94c417a-0727-49c1-a03e-a6d94eb4946d"
    assert "pineapple" in r.text
    assert "pineapple" in "".join(h.text_parts)
    starts = [e for e in h.log if isinstance(e, tuple) and e[0] == "start"]
    assert len(starts) == 1 and starts[0][1] == "Read"
    assert json.loads(starts[0][2])["file_path"].endswith("note.txt")
    (end,) = h.ends()
    assert end[2].head == "Read note.txt" and end[2].ok and "pineapple" in end[2].text
    assert r.output_tokens == 101 and r.cached_tokens == 140978 and r.input_tokens == 4 + 141108
    assert h.stat is not None and h.stat.seat == "claude" and h.stat.requests == 2


def test_codex_recording():
    h = FakeHooks()
    r = feed(cx.CodexParser(hooks=h, seat="codex", model="gpt"), "codex-read-file.jsonl")
    assert r.session_id == "01a1f062-54b8-7d03-a316-4d12b8661072"
    assert r.text == "pineapple"
    starts = [e for e in h.log if isinstance(e, tuple) and e[0] == "start"]
    assert len(starts) == 1 and starts[0][1] == "bash"
    assert "Get-Content" in json.loads(starts[0][2])["command"]
    (end,) = h.ends()
    assert end[2].ok and "pineapple" in end[2].text and "Get-Content" in end[2].head
    assert r.input_tokens == 57289 - 35712 and r.cached_tokens == 35712 and r.output_tokens == 53


def test_codex_failure_events():
    h = FakeHooks()
    p = cx.CodexParser(hooks=h)
    p.feed({"type": "thread.started", "thread_id": "t"})
    p.feed({"type": "turn.failed", "error": {"message": "401 Unauthorized"}})
    with pytest.raises(EngineError, match="401"):
        p.finish()
    p = cx.CodexParser(hooks=FakeHooks())
    p.feed({"type": "error", "message": "boom"})
    with pytest.raises(EngineError, match="boom"):
        p.finish()


def test_claude_is_error_and_unknown_events():
    p = cl.ClaudeParser(hooks=FakeHooks())
    p.feed({"type": "something_new"})
    p.feed({"type": "result", "is_error": True, "result": "Not logged in", "session_id": "s"})
    with pytest.raises(EngineError, match="Not logged in"):
        p.finish()


def test_claude_rate_limit_notice():
    h = FakeHooks()
    p = cl.ClaudeParser(hooks=h)
    p.feed({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed"}})
    assert not h.log
    p.feed({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 1795050600,
                                                            "rateLimitType": "five_hour"}})
    assert h.log[0][0] == "notice" and "five hour" in h.log[0][2]


def test_claude_argv():
    cfg = Path("x.json")
    a = cl.build_argv("claude", "sonnet", "low", mcp_config=cfg)
    assert a[:2] == ["claude", "-p"] and "--include-partial-messages" in a
    assert a[a.index("--model") + 1] == "sonnet" and a[a.index("--effort") + 1] == "low"
    assert a[a.index("--permission-mode") + 1] == "auto"
    assert "--strict-mcp-config" in a and a[a.index("--mcp-config") + 1] == "x.json"
    assert "--resume" not in a
    b = cl.build_argv("claude", "opus", "high", session_id="abc", bypass=True, mcp_config=cfg)
    assert b[b.index("--resume") + 1] == "abc"
    assert b[b.index("--permission-mode") + 1] == "bypassPermissions"
    with pytest.raises(EngineError, match="effort"):
        cl.build_argv("claude", "m", "ultra")


def test_claude_empty_mcp_file():
    assert json.loads(cl.empty_mcp_config().read_text(encoding="utf-8")) == {"mcpServers": {}}


def test_claude_gets_the_config_servers():
    """config.yaml's mcp_servers go to the Claude seat too (Jack, 2026-11-30); tools/trust are AUTOGOD's own keys."""
    servers = {"chrome": {"command": ["cmd", "/c", "C:\\bin\\chrome-mcp.cmd"], "tools": ["click"], "trust": ["click"]},
               "desktop": {"command": "uvx windows-mcp", "env": {"A": "1"}}}
    got = json.loads(cl.mcp_config(servers).read_text(encoding="utf-8"))
    assert got == {"mcpServers": {"chrome": {"command": "cmd", "args": ["/c", "C:\\bin\\chrome-mcp.cmd"]},
                                  "desktop": {"command": "uvx", "args": ["windows-mcp"], "env": {"A": "1"}}}}
    assert cl.mcp_config({}) == cl.empty_mcp_config()
    with pytest.raises(EngineError, match="no command"):
        cl.mcp_config({"bad": {}})


def test_codex_argv():
    a = cx.build_argv("codex", "gpt-5", "low")
    assert a[:3] == ["codex", "exec", "--json"] and a[-1] == "-"
    assert "resume" not in a
    assert 'model_reasoning_effort="low"' in a and a[a.index("-m") + 1] == "gpt-5"
    assert 'sandbox_mode="workspace-write"' in a and 'approval_policy="never"' in a
    assert "--dangerously-bypass-approvals-and-sandbox" not in a
    b = cx.build_argv("codex", "gpt-5", "high", session_id="tid", bypass=True)
    assert b[1:4] == ["exec", "resume", "tid"]
    assert "--dangerously-bypass-approvals-and-sandbox" in b and "sandbox_mode" not in " ".join(b)
    with pytest.raises(EngineError, match="effort"):
        cx.build_argv("codex", "m", "turbo")


def test_missing_cli_is_loud(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda n: None)
    with pytest.raises(EngineError, match="not found on PATH"):
        cl.claude_run("hi", ".", FakeHooks(), "sonnet", "low")
    with pytest.raises(EngineError, match="npm i -g"):
        cx.codex_run("hi", ".", FakeHooks(), "m", "low")


def pid_alive(pid):
    import os
    import subprocess
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def run_script(tmp_path, code, parser):
    """Run a tiny python script as a stand-in CLI through the real EngineRun."""
    return EngineRun("fake", [sys.executable, "-c", code], parser, "prompt text", tmp_path, login_cmd="fake login")


def test_bad_exit_and_non_json_kept_in_message(tmp_path):
    code = "import sys; print('not json at all'); sys.stderr.write('Not logged in'); sys.exit(3)"
    run = run_script(tmp_path, code, cl.ClaudeParser(hooks=FakeHooks()))
    with pytest.raises(EngineError) as ei:
        asyncio.run(run.run())
    msg = str(ei.value)
    assert "code 3" in msg and "not json at all" in msg and "Not logged in" in msg and "fake login" in msg


def test_good_run_reads_stdin_and_events(tmp_path):
    code = ("import sys, json; sys.stdin.read()\n"
            "print(json.dumps({'type':'thread.started','thread_id':'T1'}))\n"
            "print(json.dumps({'type':'item.completed','item':{'id':'i','type':'agent_message','text':'ok'}}))\n"
            "print(json.dumps({'type':'turn.completed','usage':{'input_tokens':5,'cached_input_tokens':1,'output_tokens':2}}))")
    h = FakeHooks()
    r = asyncio.run(run_script(tmp_path, code, cx.CodexParser(hooks=h)).run())
    assert isinstance(r, EngineResult) and r.session_id == "T1" and r.text == "ok"


def test_cancel_kills_the_process(tmp_path):
    pidfile = tmp_path / "pid"
    code = f"import os, time; open(r'{pidfile}', 'w').write(str(os.getpid())); time.sleep(60)"

    async def go():
        t = asyncio.ensure_future(run_script(tmp_path, code, cx.CodexParser(hooks=FakeHooks())).run())
        for _ in range(100):
            if pidfile.exists() and pidfile.read_text():
                break
            await asyncio.sleep(0.05)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        return int(pidfile.read_text())

    pid = asyncio.run(go())
    assert not pid_alive(pid)


FAKE_LIVE = r"""
import json, os, sys
for line in sys.stdin:
    msg = json.loads(line)["message"]["content"]
    if msg == "die":
        sys.exit(4)
    print(json.dumps({"type": "system", "subtype": "init", "session_id": "S1"}), flush=True)
    print(json.dumps({"type": "result", "session_id": "S1", "result": f"{os.getpid()}:{msg}"}), flush=True)
"""


def live_turn(tmp_path, prompt, sid="", chat="c1", argv=None):
    argv = argv or [sys.executable, "-c", FAKE_LIVE]
    return cl.LiveTurn(chat, argv, str(tmp_path), sid, cl.ClaudeParser(hooks=FakeHooks()), prompt)


def test_live_process_takes_turn_after_turn(tmp_path):
    """One process per chat: the second turn reuses it; a changed command line starts a new one (Jack, 2026-11-30)."""
    async def go():
        try:
            a = await live_turn(tmp_path, "one").run()
            b = await live_turn(tmp_path, "two", sid=a.session_id).run()
            c = await live_turn(tmp_path, "three", sid=b.session_id,
                                argv=[sys.executable, "-c", FAKE_LIVE, "--model", "x"]).run()
            return a, b, c
        finally:
            cl.close_all()
    a, b, c = asyncio.run(go())
    assert a.session_id == "S1" and a.text.endswith(":one") and b.text.endswith(":two")
    assert a.text.split(":")[0] == b.text.split(":")[0]           # same pid
    assert c.text.split(":")[0] != b.text.split(":")[0]           # new argv, new process
    assert not cl.LIVE


def test_live_process_that_dies_is_loud_and_dropped(tmp_path):
    async def go():
        await live_turn(tmp_path, "one").run()
        pid = int(next(iter(cl.LIVE.values())).proc.pid)
        with pytest.raises(EngineError, match="code 4"):
            await live_turn(tmp_path, "die", sid="S1").run()
        return pid
    asyncio.run(go())
    assert not cl.LIVE


def test_claude_stats_window_cost_plan():
    cl._real_window.clear()
    h = FakeHooks()
    p = cl.ClaudeParser(hooks=h, seat="claude", model="sonnet")
    p.feed({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "resetsAt": 1795050600,
                                                            "rateLimitType": "five_hour"}})
    assert h.stat.plan.startswith("plan: ok, five hour resets ") and h.stat.n_ctx == cl.CLAUDE_CONTEXT_WINDOW == 1_000_000
    r = feed(cl.ClaudeParser(hooks=h, seat="claude", model="sonnet"), "claude-read-file.jsonl")
    assert r.cost_usd > 0 and h.stat.n_ctx == 1_000_000 and h.stat.plan.startswith("plan: ok")
    assert cl._real_window["claude"] == 1_000_000      # the result event's modelUsage window
