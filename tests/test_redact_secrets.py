"""Secret-shaped text is hidden in tool output going to a cloud model; a local seat is left alone; edit and write
refuse text that holds the marker."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from autogod_code import redact, tools
from autogod_code.agent import Agent
from autogod_code.engines.turn import _render
from autogod_code.policy import Policy
from autogod_code.sessions import Session
from autogod_code.tools import Result

M = redact.MARKER


@pytest.mark.parametrize("raw", [
    "-----BEGIN RSA PRIVATE KEY-----\nMIIEabc\ndef\n-----END RSA PRIVATE KEY-----",
    "key sk-ant-api03-" + "a1B2c3D4" * 4,
    "token ghp_" + "a1B2c3D4e5" * 4,
    "github_pat_" + "A1b2C3d4E5" * 4,
    "xoxb-1234567890-abcdefghij",
    "id AKIAIOSFODNN7EXAMPLE",
    "bot 123456789:" + "AbC_dEf-GhI" * 3 + "xy",
    "Authorization: Bearer abcdef123456.xyz",
    "MY_API_KEY=supersecretvalue1",
    'password: "hunter2hunter2"',
])
def test_hides_secret_shapes(raw):
    out, n = redact.hide(raw)
    assert n >= 1 and M in out


def test_keeps_the_name_and_hides_the_value():
    out, n = redact.hide("DB_PASSWORD=correcthorse\nHOME=/home/user")
    assert out == f"DB_PASSWORD={M}\nHOME=/home/user" and n == 1


def test_leaves_hashes_and_code_alone():
    text = ("commit 9fceb02d0ae598e95dc970b74767f19372d61af8\n"
            "sha256 " + "ab12" * 16 + "\nmax_tokens: 4096\nx = compute(token_count)\n")
    assert redact.hide(text) == (text, 0)


@pytest.mark.parametrize("raw, value", [
    ('password: "hunter2"', "hunter2"),
    ("DB_PASSWORD=abc123", "abc123"),
    ("passwd='p4ss'", "p4ss"),
    ('{"password": "x9"}', "x9"),
])
def test_short_passwords_are_hidden(raw, value):
    out, n = redact.hide(raw)
    assert n == 1 and value not in out and M in out


@pytest.mark.parametrize("code", [
    'api_key = os.environ["API_KEY"]',
    "token = os.environ.get('TOKEN')",
    "password = getpass()",
    "api_key = config.api_key",
    "self.token = self.token_cache[user]",
    "def login(password: str, remember: bool = False):",
    "password_required: true",
    "PASSWORD=None",
])
def test_code_that_reads_a_secret_is_left_alone(code):
    assert redact.hide(code) == (code, 0)


def test_a_mixed_case_jwt_is_still_hidden():
    out, n = redact.hide("token=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.SflKxwRJSMeKKF2QT4fwpM")
    assert n == 1 and "SflKxw" not in out


def test_a_hidden_value_is_not_counted_twice():
    once, _ = redact.hide("API_KEY=abcdefgh12345")
    assert redact.hide(once) == (once, 0)


def _agent(tmp_path, provider, hide=True):
    a = Agent.__new__(Agent)
    a.cfg = SimpleNamespace(hide_secrets=hide, seats={"s": SimpleNamespace(provider=provider)})
    a.seat_id = "s"
    a.session = Session(tmp_path / "s.jsonl", incognito=True)
    a.hooks = Mock()
    a.jobs = Mock()
    return a


def _run(a, text):
    async def one(call):
        return Result(text, True, "OK", "BASH")
    a._run_one = one
    a._can_overlap = lambda call: False
    call = {"id": "c1", "function": {"name": "bash", "arguments": "{}"}}
    asyncio.run(a._run_tools([call]))
    return a.session.messages[-1]["content"]


def test_cloud_seat_gets_masked_result_and_a_note(tmp_path):
    out = _run(_agent(tmp_path, "claude"), "TOKEN=abcdefghijk")
    assert "abcdefghijk" not in out and M in out and "unchanged" in out


def test_local_seat_is_untouched(tmp_path):
    assert _run(_agent(tmp_path, "local"), "TOKEN=abcdefghijk") == "TOKEN=abcdefghijk"


def test_switch_off_leaves_cloud_untouched(tmp_path):
    assert _run(_agent(tmp_path, "claude", hide=False), "TOKEN=abcdefghijk") == "TOKEN=abcdefghijk"


def test_handoff_to_a_cloud_model_hides_local_tool_output():
    msgs = [{"role": "tool", "content": "ghp_" + "a1B2c3D4e5" * 4}]
    assert "a1B2c3D4e5" not in _render(msgs) and M in _render(msgs)
    assert "a1B2c3D4e5" in _render(msgs, hide=False)


@pytest.fixture
def runner(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "find_shell", lambda _: ["fake-shell"])
    return tools.Tools(Policy([], [], tmp_path), tmp_path, AsyncMock(return_value="yes"))


def test_edit_and_write_refuse_the_marker(tmp_path, runner, run_immediate):
    f = tmp_path / "a.conf"
    f.write_text("KEY=real\n", encoding="utf-8")
    r = run_immediate(runner.run("edit", json.dumps({"path": "a.conf", "old_string": "real", "new_string": M})))
    assert not r.ok and M in r.text
    r = run_immediate(runner.run("edit", json.dumps({"path": "a.conf", "edits": [{"old_string": "KEY=" + M, "new_string": "x"}]})))
    assert not r.ok and M in r.text
    r = run_immediate(runner.run("write", json.dumps({"path": "b.conf", "content": f"KEY={M}\n"})))
    assert not r.ok and M in r.text
    assert f.read_text(encoding="utf-8") == "KEY=real\n" and not (tmp_path / "b.conf").exists()
