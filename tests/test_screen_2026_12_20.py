"""What the chat shows, fixed (each found by reading ui/widgets.py and ui/transcript.py, reproduced first).

- copy on Windows fed clip.exe UTF-8, which it reads in the console's code page: mojibake over a good copy;
- an empty grep through the shell ("OK (no match)") counted as a failure in the fold line, on its card and for ctrl+f;
- a resumed chat showed every command as OK: a failed one lost its mark;
- a tool call with no saved result showed as running for good;
- "read N files" counted calls, not files;
- esc during a tool run turned the `● update` line back into a bubble."""
import asyncio
import json

import pytest

from autogod_code.ui import widgets
from autogod_code.ui.transcript import saved_status


def test_clip_exe_gets_utf16_with_a_byte_order_mark(monkeypatch):
    sent = {}
    monkeypatch.setattr("shutil.which", lambda name: "C:/Windows/System32/clip.exe" if name == "clip.exe" else None)
    monkeypatch.setattr("subprocess.run", lambda cmd, input=None, **k: sent.update(cmd=cmd, data=input))

    class App:
        def copy_to_clipboard(self, text): pass
        def notify(self, *a, **k): pass

    widgets.copy_text(App(), "naïve → “done” ●")
    assert sent["cmd"] == ["clip.exe"]
    assert sent["data"].startswith(b"\xff\xfe")                              # the mark clip.exe goes by
    assert sent["data"][2:].decode("utf-16-le") == "naïve → “done” ●"


def test_the_linux_tools_still_get_utf8(monkeypatch):
    sent = {}
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/wl-copy" if name == "wl-copy" else None)
    monkeypatch.setattr("subprocess.run", lambda cmd, input=None, **k: sent.update(cmd=cmd, data=input))

    class App:
        def copy_to_clipboard(self, text): pass
        def notify(self, *a, **k): pass

    widgets.copy_text(App(), "→ ok")
    assert sent["cmd"] == ["wl-copy"] and sent["data"] == "→ ok".encode()


@pytest.mark.parametrize("status,fine", [("OK", True), ("OK (no match)", True), ("running", True),
                                         ("FAILED (exit 2)", False), ("BLOCKED", False), ("DENIED", False), ("STOPPED", False)])
def test_which_statuses_are_fine(status, fine):
    assert widgets.ok_status(status) is fine


@pytest.mark.parametrize("name,text,status,summary", [
    ("bash", "boom\n[exit code 2]", "FAILED (exit 2)", "exit 2"),
    ("bash", "fine\n[exit code 0]", "OK", "exit 0"),
    ("bash", "(no output)\n[exit code 1: nothing matched or the files differ, not an error]", "OK (no match)", "exit 1"),
    ("bash", "x\n[exit code 3]\n\n[plan] Your plan still has open steps", "FAILED (exit 3)", "exit 3"),   # a nudge after it
    ("bash", "prints [exit code 9] in the middle of a line\n[exit code 0]", "OK", "exit 0"),
    ("bash", "[exit code 7]\nmore output\n[exit code 0]", "OK", "exit 0"),                      # the command's own line, then ours
    ("read", "     1\t[exit code 2]", "OK", None),                                             # only a command has an exit code
    ("bash", "Refused: that command touches a private, blocked folder.", "BLOCKED", None),
    ("edit", "Denied: the user said no.", "DENIED", None),
    ("write", "Error: no such folder", "FAILED", None),
    ("bash", "Interrupted by the user before this finished.", "FAILED", None),
])
def test_a_saved_result_gets_its_status_back(name, text, status, summary):
    got, extra = saved_status(name, text)
    assert got == status and extra.get("summary") == summary


def _app(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100"\n    url: "http://127.0.0.1:9/v1"\neffects: "off"\n'
        'predict: false\nlearn: false\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    from autogod_code.ui.app import CodeApp
    return CodeApp()


def _call(i, name, **args):
    return {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": json.dumps({"why": "t", **args})}}


def test_a_resumed_chat_keeps_its_failures_and_shows_no_false_ones(tmp_path, monkeypatch):
    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.pause(0.5)
            app.render_history([
                {"role": "user", "content": "run the checks"},
                {"role": "assistant", "content": "", "tool_calls": [
                    _call(1, "bash", command="pytest -q"), _call(2, "bash", command="grep -rn TODO src"),
                    _call(3, "read", path="a.py"), _call(4, "read", path="a.py"), _call(5, "read", path="b.py"),
                    _call(6, "read", path="c.py"), _call(7, "bash", command="sleep 999")]},
                {"role": "tool", "tool_call_id": "c1", "content": "1 failed\n[exit code 1]"},
                {"role": "tool", "tool_call_id": "c2",
                 "content": "(no output)\n[exit code 1: nothing matched or the files differ, not an error]"},
                {"role": "tool", "tool_call_id": "c3", "content": "     1\tx"},
                {"role": "tool", "tool_call_id": "c4", "content": "     1\tx"},
                {"role": "tool", "tool_call_id": "c5", "content": "     1\ty"},
                {"role": "tool", "tool_call_id": "c6", "content": "     1\tz"},
                # c7 has no saved result: the app was closed while it ran
            ])
            await pilot.pause(0.4)
            cards = {w.raw and json.loads(w.raw).get("command", json.loads(w.raw).get("path")): w
                     for w in app.query(widgets.ToolCard)}
            fold = list(app.query(widgets.Fold))[-1]
            line, failed = fold.summary()
            return {k: v.status for k, v in cards.items()}, str(line), bool(failed)

    status, line, failed = asyncio.run(run())
    assert status["pytest -q"] == "FAILED (exit 1)"                   # was OK
    assert status["grep -rn TODO src"] == "OK (no match)"
    assert status["sleep 999"] == "STOPPED"                           # was running, for good
    assert failed and "ok (no match)" not in line.lower()             # the empty grep is not among the failures
    assert "read 3 files" in line                                     # a.py twice, b.py, c.py: three files, not 4 calls


def test_esc_during_a_tool_run_leaves_the_update_line_alone(tmp_path, monkeypatch):
    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.pause(0.5)
            a = app._mount(widgets.Answer())
            a.add("checking the config")
            a.as_update()
            await pilot.pause(0.2)
            before = str(a.bubble.render())
            a.done()                                   # what a stop does to every open stream
            await pilot.pause(0.2)
            return before, str(a.bubble.render()), a.has_class("update")

    before, after, still = asyncio.run(run())
    assert before.startswith("●") and after == before and still


def test_a_click_under_a_wrapped_memory_line_picks_the_line_clicked(tmp_path, monkeypatch):
    long = "he prefers that every long explanation is broken into short lines " * 4      # wraps at any sane width
    kept: list[str] = []

    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(100, 44)) as pilot:
            await pilot.pause(0.5)
            card = app._mount(widgets.MemCard([long.strip(), "second line", "third line"], kept.append, lambda: None))
            await pilot.pause(0.3)
            rows_first = len(widgets.Text("> [y/n] " + long.strip()).wrap(app.console, card.content_size.width))
            assert rows_first >= 2                                   # the first line really takes more than one row
            # the row right under the first line's last row is "second line"
            await pilot.click(widgets.MemCard, offset=(12, 1 + rows_first))
            await pilot.pause(0.2)
            second_row_of_first = card.line_at(2)
            return list(kept), second_row_of_first

    kept_now, second_row = asyncio.run(run())
    assert kept_now == ["second line"]            # was "third line" (or nothing): row counted as line
    assert second_row == 0                        # the wrapped part of line one still belongs to line one


@pytest.mark.parametrize("before,after", [
    (b"# Soul\n- be kind\n", b"# Soul\n- be kind\n- new line\n"),            # an LF file stays LF (it became CRLF on Windows)
    (b"# Soul\r\n- be kind\r\n", b"# Soul\r\n- be kind\r\n- new line\r\n"),  # a CRLF file stays CRLF
])
def test_the_memory_editor_keeps_the_files_line_ends(tmp_path, monkeypatch, before, after):
    from textual.widgets import TextArea

    from autogod_code.ui.screens import MemoryScreen
    f = tmp_path / "SOUL.md"
    f.write_bytes(before)

    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.4)
            screen = MemoryScreen("SOUL", f, 10_000)
            app.push_screen(screen)
            await pilot.pause(0.3)
            area = screen.query_one(TextArea)
            area.text = area.text + "- new line\n"
            screen.action_save()
            await pilot.pause(0.2)

    asyncio.run(run())
    assert f.read_bytes() == after
