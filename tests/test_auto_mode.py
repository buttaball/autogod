"""Auto mode: low-risk asks run by themselves, anything else asks them, and is refused only
while they are away. Every call is logged."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from autogod_code import danger, site, tools
from autogod_code.policy import Policy


def test_auto_call_lets_low_risk_reasons_run():
    for why in ("OUTSIDE PROJECT", "HARD-LINKED FILE", "OUTSIDE PROJECT · HARD-LINKED FILE",
                "this changes files outside the project folder (/tmp/x)",
                "this code changes files outside the project folder (/tmp/y)",
                "this folder isn't in git, so nothing can undo what this does"):
        assert danger.auto_call(why) == "yes", why


def test_auto_call_refuses_everything_else():
    for why in ("this force-pushes: it overwrites history on the remote", "this deletes files git can't bring back",
                "this sends an email", "SECRET FILE", "OUTSIDE PROJECT · SECRET FILE",
                "this installs code from evil.example, and installing runs that code",
                "this runs code that is only built when it runs", "a reason nobody has written yet", ""):
        assert danger.auto_call(why) == "no", why


def _tools(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "AUTO_LOG", tmp_path / "auto-mode.jsonl")
    ask = AsyncMock(return_value="yes")
    t = tools.Tools(Policy([], [], tmp_path), tmp_path, ask)
    t.auto = lambda: True
    return t, ask


def _run(t, tool="bash", title="RUN git push -f", why="this force-pushes: it overwrites history", **kw):
    return asyncio.run(t._approve(tool, title, "detail", why, **kw))


def test_low_risk_runs_unasked_and_a_block_asks_him(tmp_path, monkeypatch):
    t, ask = _tools(tmp_path, monkeypatch)
    assert _run(t, "write", "WRITE /etc/x", "OUTSIDE PROJECT") == "yes"
    ask.assert_not_called()
    assert _run(t) == "yes"
    ask.assert_called_once()
    assert ask.call_args[0][0].allow_session                 # the card always offers "allow for the session"
    ask.return_value = "no:use a branch"
    assert _run(t) == "no:use a branch"                      # their reason reaches the model
    lines = [json.loads(x) for x in (tmp_path / "auto-mode.jsonl").read_text().splitlines()]
    assert [x["ran"] for x in lines] == [True, True, False] and "detail" not in json.dumps(lines)


def test_allow_covers_that_reason_or_that_file_only(tmp_path, monkeypatch):
    t, ask = _tools(tmp_path, monkeypatch)
    ask.return_value = "always"
    for _ in range(2):
        assert _run(t, sessionable=True) == "yes"
    assert ask.call_count == 1
    for _ in range(2):
        assert _run(t, "write", "WRITE .env", "SECRET FILE") == "yes"
    assert ask.call_count == 2
    ask.return_value = "no"
    assert _run(t, "write", "WRITE other.key", "SECRET FILE") == "no"
    assert _run(t, sessionable=True, why="this sends an email") == "no"


def test_one_unanswered_card_stops_the_asking_until_he_is_back(tmp_path, monkeypatch):
    t, ask = _tools(tmp_path, monkeypatch)
    ask.return_value = "timeout"
    first, second = _run(t), _run(t, why="this sends an email")
    assert first.startswith("auto:") and second == "auto:this sends an email"
    assert ask.call_count == 1                               # the second was refused at once, no second wait
    r = tools.denied(first, "Denied.", "RUN git push -f")
    assert r.status == "DENIED" and "auto mode" in r.text and "force-pushes" in r.text
    t.mark_here()                                            # a key, a click or a message
    ask.return_value = "yes"
    assert _run(t) == "yes" and ask.call_count == 2


def test_a_subagent_has_nobody_to_ask(tmp_path, monkeypatch):
    t, ask = _tools(tmp_path, monkeypatch)
    t.fence = lambda cmd: ""
    assert _run(t).startswith("auto:")
    ask.assert_not_called()


def test_bypass_still_wins_and_off_still_asks(tmp_path, monkeypatch):
    t, ask = _tools(tmp_path, monkeypatch)
    t.bypass = lambda: True
    assert asyncio.run(t._approve("bash", "RUN x", "d", "this sends an email")) == "yes"
    t.bypass, t.auto = (lambda: False), (lambda: False)
    asyncio.run(t._approve("bash", "RUN x", "d", "this sends an email"))
    ask.assert_called_once()


@pytest.mark.skipif(not site.OWN_SSH_ALIASES, reason="site.py names no machines of its own")
def test_ssh_to_his_own_boxes_runs_but_another_pc_does_not(tmp_path):
    for cmd in ('ssh -o ConnectTimeout=8 gamebox "echo connected"', "scp -q a.py gamebox:C:/x/", "ssh atlas nvidia-smi",
                "ssh saturn uptime", "ssh node7 ls"):
        assert "connects" not in danger.command(cmd, tmp_path), cmd
    assert "isn't one of your own" in danger.command("ssh somebox echo hi", tmp_path)
    assert "isn't one of your own" in danger.command("ssh example.com echo hi", tmp_path)


def test_log_keeps_no_command_file_site_or_button(tmp_path, monkeypatch):
    t, _ = _tools(tmp_path, monkeypatch)
    for title, why in (("RUN ssh gamebox 'cat D:/private/thing.txt'", "this sends command output to example.org"),
                       ("READ notes/private.md", "SECRET FILE (private.md): this may hold keys"),
                       ("CHROME click", "clicks Buy Private Thing: a buy button"),
                       ("RUN sed x", "this writes to a place only known when it runs (s/^private$/# private"),
                       ("RUN cp a /x/b", "this changes files outside the project folder (/x/b)")):
        asyncio.run(t._approve("bash", title, "detail", why))
    text = (tmp_path / "auto-mode.jsonl").read_text()
    for bit in ("private", "Private", "example.org", "/x/b", "ssh", "title", "detail"):
        assert bit not in text, bit
    whys = [json.loads(x)["why"] for x in text.splitlines()]
    assert whys == ["this sends command output to", "SECRET FILE: this may hold keys",
                    "clicks a button that buys, sends or deletes", "this writes to a place only known when it runs",
                    "this changes files outside the project folder"]


def test_public_ssh_files_are_not_secret_but_keys_are(tmp_path):
    p, ssh = Policy([], [], tmp_path), tmp_path / ".ssh"
    for name in ("id_ed25519.pub", "config", "known_hosts"):
        assert not p.is_secret(ssh / name), name
    for name in ("id_ed25519", "id_rsa", "authorized_keys"):
        assert p.is_secret(ssh / name), name
    assert "secret" not in danger.command(f"cat {ssh}/id_ed25519.pub", tmp_path, p)
    assert "secret" in danger.command(f"cat {ssh}/id_ed25519", tmp_path, p)
