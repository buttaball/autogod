from types import SimpleNamespace
from unittest.mock import AsyncMock

from autogod_code import tools
from autogod_code.policy import Policy


def test_vault_search_does_not_expose_a_secret_note_without_approval(tmp_path, monkeypatch, run_immediate):
    monkeypatch.setattr(tools, "find_shell", lambda _: ["fake-shell"])
    note = tmp_path / "credentials-fixture.md"
    marker = "synthetic-fixture-marker"
    note.write_text(marker, encoding="utf-8")
    ask = AsyncMock(return_value="no")
    policy = Policy([], ["credentials-*.md"], tmp_path)
    runner = tools.Tools(policy, tmp_path, ask)
    runner.vault_dir = tmp_path

    assert policy.is_secret(note)
    async def run_inline(fn, *args):
        return fn(*args)

    async def wait_inline(coro, timeout):
        return await coro

    monkeypatch.setattr(tools, "asyncio", SimpleNamespace(to_thread=run_inline, wait_for=wait_inline, TimeoutError=TimeoutError))
    result = run_immediate(runner.t_vault_search(marker))

    assert marker not in result.text
