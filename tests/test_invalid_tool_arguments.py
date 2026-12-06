from unittest.mock import AsyncMock

from autogod_code import tools
from autogod_code.policy import Policy


def test_invalid_bash_timeout_returns_a_tool_error(tmp_path, monkeypatch, run_immediate):
    monkeypatch.setattr(tools, "find_shell", lambda _: ["fake-shell"])
    shell = AsyncMock(return_value=(0, ""))
    runner = tools.Tools(Policy([], [], tmp_path), tmp_path, AsyncMock(return_value="yes"))
    monkeypatch.setattr(runner, "_exec", shell)

    result = run_immediate(runner.run("bash", '{"command":"echo fixture","timeout":"invalid"}'))

    assert not result.ok
    shell.assert_not_awaited()
