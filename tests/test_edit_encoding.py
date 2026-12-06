from unittest.mock import AsyncMock

from autogod_code import tools
from autogod_code.policy import Policy


def test_edit_preserves_unrelated_non_utf8_bytes(tmp_path, monkeypatch, run_immediate):
    monkeypatch.setattr(tools, "find_shell", lambda _: ["fake-shell"])
    path = tmp_path / "sample.txt"
    original = b"caf\xe9\nold\n"
    path.write_bytes(original)
    runner = tools.Tools(Policy([], [], tmp_path), tmp_path, AsyncMock(return_value="yes"))

    result = run_immediate(runner.t_edit("sample.txt", "old", "new"))

    expected = b"caf\xe9\nnew\n" if result.ok else original
    assert path.read_bytes() == expected
