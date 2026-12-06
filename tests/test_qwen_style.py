"""tool_style: qwen (the default) or classic (AUTOGOD's own names, as before); qwen (Qwen Code tool names, why optional and last, XML examples)."""
import copy
import json
from unittest.mock import AsyncMock, Mock

from autogod_code import prompt, qwenstyle, tool_schemas, tools
from autogod_code.agent import Agent
from autogod_code.config import Config, Seat
from autogod_code.policy import Policy


def make_agent(tmp_path, style):
    seat = Seat("s", "S", "http://fixture.invalid")
    cfg = Config(seats={"s": seat}, default_seat="s", memory_dir=tmp_path, tool_style=style)
    return Agent(cfg, Mock(), Mock(), tmp_path, "s")


def payload(tmp_path, style):
    a = make_agent(tmp_path, style)
    return a.payload([{"role": "user", "content": "hi"}], "m")


def props(sch, name):
    return next(s["function"] for s in sch if s["function"]["name"] == name)["parameters"]


def test_config_switch(tmp_path):
    assert Config().tool_style == "qwen"
    from autogod_code import config
    assert config.Config(tool_style="qwen").tool_style == "qwen"


def test_classic_is_unchanged(tmp_path):
    before = json.dumps(tool_schemas.SCHEMAS)
    p = payload(tmp_path, "classic")
    assert json.dumps(p["tools"]) == json.dumps([*tool_schemas.SCHEMAS]) and json.dumps(tool_schemas.SCHEMAS) == before
    sysmsg = p["messages"][0]["content"]
    assert "# Tool use" not in sysmsg and "<function=" not in sysmsg
    assert prompt.system_prompt(tmp_path, tmp_path, ["bash"]) == prompt.system_prompt(tmp_path, tmp_path, ["bash"], False, "classic")
    first = list(props(p["tools"], "read")["properties"])[0]
    assert first == "why" and props(p["tools"], "read")["required"][0] == "why"


def test_qwen_names_and_params_in_schemas(tmp_path):
    before = json.dumps(tool_schemas.SCHEMAS)
    p = payload(tmp_path, "qwen")
    assert json.dumps(tool_schemas.SCHEMAS) == before           # the originals are not touched
    names = [s["function"]["name"] for s in p["tools"]]
    for n in ("read_file", "list_directory", "grep_search", "write_file", "edit", "run_shell_command", "todo_write",
              "web_search", "web_fetch"):
        assert n in names
    for n in ("read", "list", "grep", "write", "bash", "todo"):
        assert n not in names
    assert "file_path" in props(p["tools"], "read_file")["properties"] and "path" not in props(p["tools"], "read_file")["properties"]
    e = props(p["tools"], "edit")
    assert {"file_path", "old_string", "new_string", "replace_all", "edits"} <= set(e["properties"])
    assert "file_path" in props(p["tools"], "write_file")["properties"]
    assert "is_background" in props(p["tools"], "run_shell_command")["properties"]
    assert "wait" not in props(p["tools"], "run_shell_command")["properties"]
    assert "todos" in props(p["tools"], "todo_write")["properties"]
    assert "prompt" in props(p["tools"], "web_fetch")["properties"] and "focus" not in props(p["tools"], "web_fetch")["properties"]
    assert "gripe" in names and "agent" in names                # AUTOGOD-only tools stay


def test_why_optional_and_last(tmp_path):
    p = payload(tmp_path, "qwen")
    for s in p["tools"]:
        pr = s["function"]["parameters"]
        if "why" in pr["properties"]:
            assert list(pr["properties"])[-1] == "why" and "why" not in pr.get("required", [])
    assert props(p["tools"], "read_file")["required"] == ["file_path"]
    assert "required" not in props(p["tools"], "list_directory")


def test_incoming_names_translate_in_both_modes():
    assert qwenstyle.to_internal("read_file", {"file_path": "a", "limit": 3}) == ("read", {"path": "a", "limit": 3})
    assert qwenstyle.to_internal("read", {"path": "a"}) == ("read", {"path": "a"})
    assert qwenstyle.to_internal("read", {"file_path": "a"}) == ("read", {"path": "a"})      # either spelling, either name
    assert qwenstyle.to_internal("edit", {"file_path": "a", "old_string": "x", "new_string": "y"})[1]["path"] == "a"
    assert qwenstyle.to_internal("grep_search", {"pattern": "x"}) == ("grep", {"pattern": "x"})
    assert qwenstyle.to_internal("web_fetch", {"url": "u", "prompt": "p"}) == ("web_fetch", {"url": "u", "focus": "p"})
    n, a = qwenstyle.to_internal("run_shell_command", {"command": "ls", "is_background": True, "description": "list it",
                                                     "timeout": 120000, "directory": "/x"})
    assert n == "bash" and a["wait"] is False and a["why"] == "list it" and a["timeout"] == 120 and "description" not in a
    assert qwenstyle.to_internal("bash", {"command": "ls"}) == ("bash", {"command": "ls"})
    n, a = qwenstyle.to_internal("todo_write", {"todos": [{"content": "a", "status": "completed", "id": "1"}]})
    assert n == "todo" and a == {"steps": [{"text": "a", "status": "done"}]}
    assert qwenstyle.to_internal("gripe", {"text": "t"}) == ("gripe", {"text": "t"})


def test_run_accepts_qwen_calls(tmp_path, run_immediate):
    f = tmp_path / "a.txt"
    f.write_text("hello")
    r = tools.Tools(Policy([], [], tmp_path), tmp_path, AsyncMock(return_value="yes"))
    out = run_immediate(r.run("read_file", json.dumps({"file_path": str(f)})))
    assert out.ok and "hello" in out.text
    out = run_immediate(r.run("read", json.dumps({"file_path": str(f)})))
    assert out.ok


def test_why_falls_back_to_text_before_the_call(tmp_path, run_immediate):
    f = tmp_path / "a.txt"
    f.write_text("hello")
    r = tools.Tools(Policy([], [], tmp_path), tmp_path, AsyncMock(return_value="yes"))
    r.lead_why = qwenstyle.lead_why("\n  Checking the file first.\nmore text")
    run_immediate(r.run("read_file", json.dumps({"file_path": str(f)})))
    assert r.cur_why == "Checking the file first."
    run_immediate(r.run("read_file", json.dumps({"file_path": str(f), "why": "own words"})))
    assert r.cur_why == "own words"
    assert len(qwenstyle.lead_why("x" * 500)) == 160 and qwenstyle.lead_why("") == ""
    shown = json.loads(qwenstyle.with_why('{"file_path": "a"}', "because"))
    assert shown == {"file_path": "a", "why": "because"}
    assert qwenstyle.with_why('{"why": "mine"}', "because") == '{"why": "mine"}'


def test_prompt_section_only_in_qwen(tmp_path):
    q = prompt.system_prompt(tmp_path, tmp_path, ["bash"], False, "qwen")
    c = prompt.system_prompt(tmp_path, tmp_path, ["bash"])
    assert "<function=read_file>" in q and "<parameter=file_path>" in q and "<function=edit>" in q
    assert "<function=" not in c and q.startswith(c.split("\n\n")[0])
    assert len(qwenstyle.RULES) < 1500
    assert q.replace(qwenstyle.RULES.strip(), "").replace("\n\n\n", "\n\n") == c or qwenstyle.RULES.strip() in q
    assert "<function=read_file>" in payload(tmp_path, "qwen")["messages"][0]["content"]


def test_a_timeout_just_over_the_cap_is_seconds_not_zero():
    """900 used to be read as milliseconds and become 0, which bash takes as "no timeout given" (30 s)."""
    assert qwenstyle.to_internal("bash", {"command": "x", "timeout": 900})[1]["timeout"] == 600
    assert qwenstyle.to_internal("bash", {"command": "x", "timeout": 601})[1]["timeout"] == 600
    assert qwenstyle.to_internal("bash", {"command": "x", "timeout": 4999})[1]["timeout"] == 600
    assert qwenstyle.to_internal("bash", {"command": "x", "timeout": 600})[1]["timeout"] == 600
    assert qwenstyle.to_internal("bash", {"command": "x", "timeout": 5000})[1]["timeout"] == 5
    assert qwenstyle.to_internal("bash", {"command": "x", "timeout": 120000})[1]["timeout"] == 120
    assert qwenstyle.to_internal("bash", {"command": "x", "timeout": 5500.0})[1]["timeout"] == 5
