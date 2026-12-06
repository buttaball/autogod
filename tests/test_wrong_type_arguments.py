"""A text argument sent as an object or a list (a JSON file's content as an object, a command as argv) raised
AttributeError inside the tool. Tools.run only caught TypeError, ValueError and OSError, so the whole turn died."""
import json
from unittest.mock import AsyncMock

import pytest

from autogod_code import tools
from autogod_code.policy import Policy


@pytest.fixture
def runner(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "find_shell", lambda _: ["fake-shell"])
    r = tools.Tools(Policy([], [], tmp_path), tmp_path, AsyncMock(return_value="yes"))
    monkeypatch.setattr(r, "_exec", AsyncMock(return_value=(0, "")))
    return r


def test_write_content_as_an_object_is_an_error_the_model_can_fix(tmp_path, runner, run_immediate):
    result = run_immediate(runner.run("write", json.dumps({"path": "a.json", "content": {"a": 1}})))

    assert not result.ok and result.status == "FAILED"
    assert "content must be one string" in result.text and "an object" in result.text
    assert not (tmp_path / "a.json").exists()


def test_bash_command_as_a_list_is_an_error_not_a_crash(runner, run_immediate):
    result = run_immediate(runner.run("bash", json.dumps({"command": ["ls", "-la"]})))

    assert not result.ok and "command must be one string" in result.text and "a list" in result.text
    runner._exec.assert_not_awaited()


def test_any_other_exception_inside_a_tool_comes_back_as_an_error(runner, run_immediate, monkeypatch):
    async def t_read(self, path: str):
        return path.no_such_thing

    monkeypatch.setattr(tools.Tools, "t_read", t_read)

    result = run_immediate(runner.run("read", json.dumps({"path": 7})))

    assert not result.ok and "AttributeError" in result.text and "Shape" in result.text
