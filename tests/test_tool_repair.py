import json
from unittest.mock import AsyncMock

from autogod_code import tools, toolrepair
from autogod_code.policy import Policy

SCHEMAS = [{"type": "function", "function": {"name": "read", "parameters": {"properties": {
    "path": {"type": "string"}, "limit": {"type": "integer"}}}}}]


def test_cut_off_json_is_closed():
    out = toolrepair.repair_json('{"path": "a.py", "opts": {"x": [1, 2')
    assert json.loads(out) == {"path": "a.py", "opts": {"x": [1, 2]}}
    assert json.loads(toolrepair.repair_json('{"path": "a.p')) == {"path": "a.p"}
    assert toolrepair.repair_json("no json here") is None


def test_fenced_json_is_stripped():
    assert json.loads(toolrepair.repair_json('```json\n{"path": "a.py"}\n```')) == {"path": "a.py"}
    assert json.loads(toolrepair.repair_json('Here: {"path": "a.py"} done')) == {"path": "a.py"}


def test_run_repairs_cut_off_args(tmp_path, run_immediate):
    f = tmp_path / "a.txt"
    f.write_text("hello")
    runner = tools.Tools(Policy([], [], tmp_path), tmp_path, AsyncMock(return_value="yes"))
    result = run_immediate(runner.run("read", '{"path": "%s"' % str(f).replace("\\", "/")))
    assert runner.repaired
    assert result.ok
    run_immediate(runner.run("read", "garbage"))
    assert not runner.repaired


def test_json_form_in_text():
    text = 'Sure.\n<tool_call>{"name": "read", "arguments": {"path": "a.py"}}</tool_call>'
    clean, calls = toolrepair.text_calls(text, SCHEMAS)
    assert clean == "Sure." and calls == [{"name": "read", "args": {"path": "a.py"}}]


def test_xml_form_in_text_with_and_without_wrapper():
    body = "<function=read>\n<parameter=path>\na.py\n</parameter>\n<parameter=limit>\n5\n</parameter>\n</function>"
    want = [{"name": "read", "args": {"path": "a.py", "limit": 5}}]
    assert toolrepair.text_calls(f"<tool_call>{body}</tool_call>", SCHEMAS) == ("", want)
    assert toolrepair.text_calls(body, SCHEMAS) == ("", want)


def test_unknown_name_is_ignored():
    text = '<tool_call>{"name": "nuke", "arguments": {}}</tool_call> <function=nuke></function>'
    assert toolrepair.text_calls(text, SCHEMAS) == (text, [])


def test_orphaned_call_gets_a_placeholder_and_duplicates_drop():
    msgs = [{"role": "user", "content": "go"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "a"}, {"id": "b"}]},
            {"role": "tool", "tool_call_id": "a", "content": "first"},
            {"role": "tool", "tool_call_id": "a", "content": "second"},
            {"role": "user", "content": "next"}]
    out = toolrepair.fill_orphans(msgs)
    assert [(m["role"], m.get("tool_call_id")) for m in out] == [
        ("user", None), ("assistant", None), ("tool", "a"), ("tool", "b"), ("user", None)]
    assert out[2]["content"] == "first" and "no result" in out[3]["content"]
    assert len(msgs) == 5


def test_clean_args_keeps_good_and_fixes_cut():
    from autogod_code.toolrepair import clean_args
    assert clean_args('{"path": "a"}') == '{"path": "a"}'
    assert clean_args("") == "{}"
    assert json.loads(clean_args('{"path": "a')) == {"path": "a"}
