from unittest.mock import AsyncMock

from autogod_code import recipes, tools
from autogod_code.policy import Policy


def test_declining_recipe_runs_no_shell_commands(tmp_path, monkeypatch, run_immediate):
    monkeypatch.setattr(tools, "find_shell", lambda _: ["fake-shell"])
    ask = AsyncMock(return_value="no")
    shell = AsyncMock(return_value=(False, ""))
    runner = tools.Tools(Policy([], [], tmp_path), tmp_path, ask)
    runner.recipe = recipes.Recipe("demo", done_if="mock preflight")
    runner.recipe.steps.append(recipes.Step("Check fixture", check="mock check"))
    monkeypatch.setattr(runner, "_sh", shell)

    result = run_immediate(runner.t_recipe("start", "demo"))

    assert result.status == "DENIED"
    ask.assert_awaited_once()
    shell.assert_not_awaited()
