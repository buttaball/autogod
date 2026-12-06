"""The one door: every reader of a saved or live tool call goes through qwenstyle.call, so Qwen Code's names
(read_file, run_shell_command, todo_write...) never reach code that checks for read, bash or todo (Jack, 2026-11-18)."""
import json
import re
from pathlib import Path

from autogod_code import qwenstyle
from autogod_code.compaction import _ledger

PKG = Path(__file__).resolve().parents[1] / "autogod_code"


def fn(name, **args):
    return {"name": name, "arguments": json.dumps(args)}


def test_call_translates_name_and_args():
    assert qwenstyle.call(fn("read_file", file_path="a.py")) == ("read", json.dumps({"path": "a.py"}))
    name, args = qwenstyle.call(fn("run_shell_command", command="ls", description="look", is_background=True))
    assert name == "bash" and json.loads(args) == {"command": "ls", "why": "look", "wait": False}
    name, args = qwenstyle.call(fn("todo_write", todos=[{"content": "x", "status": "completed"}]))
    assert name == "todo" and json.loads(args) == {"steps": [{"text": "x", "status": "done"}]}
    assert qwenstyle.call(fn("bash", command="ls")) == ("bash", json.dumps({"command": "ls"}))


def test_call_never_raises():
    assert qwenstyle.call({"name": "read_file", "arguments": "{cut off"}) == ("read", "{cut off")
    assert qwenstyle.call({"name": "write_file", "arguments": "[1]"}) == ("write", "[1]")
    assert qwenstyle.call({"name": "edit", "arguments": {"file_path": "a"}}) == ("edit", json.dumps({"path": "a"}))
    assert qwenstyle.call(None) == ("", "{}")
    assert qwenstyle.call({}) == ("", "{}")


def test_ledger_reads_qwen_calls():
    def call(i, name, **a):
        return {"role": "assistant", "content": "", "tool_calls": [{"id": f"c{i}", "type": "function", "function": fn(name, **a)}]}
    msgs = [{"role": "user", "content": "go"},
            call(1, "read_file", file_path="src/a.py"),
            call(2, "write_file", file_path="src/b.py", content="x"),
            call(3, "edit", file_path="src/c.py", old_string="a", new_string="b"),
            call(4, "run_shell_command", command="pytest -q", description="test")]
    t = _ledger(msgs)
    assert "src/a.py" in t and "src/b.py" in t and "src/c.py" in t and "pytest -q" in t


# Lines that read a call's raw name on purpose: tools.run translates for itself, and the stream assembly joins name
# chunks before there is a whole name to translate. tool_schemas.py reads the schemas, which are not calls.
RAW_OK = (re.compile(r"tools\.run\("), re.compile(r'^\s*if f\.get\("name"\):\s*$'),
          re.compile(r'^\s*slot\["name"\] \+= f\["name"\]\s*$'))
SKIP = ("qwenstyle.py", "tool_schemas.py")
# a call's name by .get("name") or ["name"] (subscripts since v1.152.6: agent._can_overlap read fn["name"] unseen)
RAW_NAME = re.compile(r'(\bfn\b|\bf\b|\.get\("function"\) or \{\}\))(\.get\(["\']name["\']|\[["\']name["\']\])')
# Qwen Code's own argument names: only qwenstyle.py turns them into ours, so no reader may look for them
QWEN_ARG = re.compile(r'(\.get\(|\[)["\'](file_path|is_background|todos)["\']')


def _skippers(pkg: Path, pattern: re.Pattern) -> list[str]:
    bad = []
    for p in pkg.rglob("*.py"):
        if p.name in SKIP:
            continue
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line) and "qwenstyle" not in line and not any(r.search(line) for r in RAW_OK):
                bad.append(f"{p.relative_to(pkg)}:{i}: {line.strip()}")
    return bad


def test_no_reader_skips_the_door():
    bad = _skippers(PKG, RAW_NAME)
    assert not bad, "read the call through qwenstyle.call instead:\n" + "\n".join(bad)


def test_no_reader_looks_for_qwen_arguments():
    bad = _skippers(PKG, QWEN_ARG)
    assert not bad, "read the arguments through qwenstyle.call instead:\n" + "\n".join(bad)


def test_the_guards_catch_a_skipper(tmp_path):
    """A guard that matches nothing passes forever: plant raw reads and make sure both guards see them."""
    (tmp_path / "planted.py").write_text('if fn["name"] == "guide":\n'
                                         '    x = f.get("name")\n'
                                         '    y = (tc.get("function") or {}).get("name")\n'
                                         'p = args.get("file_path")\n'
                                         'bg = args["is_background"]\n', encoding="utf-8")
    assert len(_skippers(tmp_path, RAW_NAME)) == 3
    assert len(_skippers(tmp_path, QWEN_ARG)) == 2
