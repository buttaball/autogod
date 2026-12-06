import asyncio
import os
import stat
import sys

import pytest
from textual.app import App
from textual.widgets import TextArea

from autogod_code.ui.screens import MemoryScreen


def _save(path, text):
    app = App()
    screen = MemoryScreen("MEMORY", path, 6000)

    async def run():
        async with app.run_test() as pilot:
            await app.push_screen(screen)
            await pilot.pause()
            screen.query_one(TextArea).text = text
            screen.action_save()
            await pilot.pause()

    asyncio.run(run())


def test_saving_a_symlinked_memory_file_keeps_the_link(tmp_path):
    real = tmp_path / "shared" / "MEMORY.md"
    real.parent.mkdir()
    real.write_text("before", encoding="utf-8")
    link = tmp_path / "MEMORY.md"
    try:
        os.symlink(real, link)
    except OSError:
        pytest.skip("symlinks not allowed")
    _save(link, "after")
    assert link.is_symlink()
    assert real.read_text(encoding="utf-8") == "after"
    assert not list(real.parent.glob("*.tmp"))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_saving_keeps_a_private_file_private(tmp_path):
    path = tmp_path / "MEMORY.md"
    path.write_text("before", encoding="utf-8")
    path.chmod(0o600)
    old = os.umask(0o022)
    try:
        _save(path, "after")
    finally:
        os.umask(old)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_a_new_memory_file_is_private(tmp_path):
    path = tmp_path / "NEW.md"
    old = os.umask(0o022)
    try:
        _save(path, "hello")
    finally:
        os.umask(old)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
