"""Pure helpers for write and edit: the diff shown back to the model, the parse check, and the exact
old_string match. Nothing here touches the disk or a Policy; tools.py re-exports every name."""
from __future__ import annotations

import ast
import difflib
import json
import os
import re
import tempfile
from pathlib import Path


def edit_context(before: str, after: str, pad: int = 3, cap: int = 40) -> str:
    """The changed lines of `after` with `pad` lines either side, numbered, so the model can see its own edit
    without reading the file back. Empty if nothing could be located."""
    a, b = before.split("\n"), after.split("\n")
    top = 0
    while top < len(a) and top < len(b) and a[top] == b[top]:
        top += 1
    tail = 0
    while tail < len(a) - top and tail < len(b) - top and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    lo, hi = max(0, top - pad), min(len(b), len(b) - tail + pad)
    if hi <= lo:
        return ""
    rows = [f"{i + 1}: {b[i]}" for i in range(lo, hi)]
    if len(rows) > cap:
        rows = rows[:cap] + [f"[... {len(rows) - cap} more lines]"]
    return "\nNow reads:\n" + "\n".join(rows)


def file_diff(before: str, after: str, ctx: int = 2, cap: int = 80) -> tuple[str, int, int]:
    """A real diff of the whole file (Jack, 2026-11-18): every changed region with `ctx` lines either side, each line
    numbered, `-` removed (its old number), `+` added (its new number), two spaces unchanged. Marks, never color alone.
    (text capped at `cap` lines, lines added, lines removed)."""
    a, b = before.split("\n"), after.split("\n")
    out: list[str] = []
    add = rem = 0
    for group in difflib.SequenceMatcher(None, a, b, autojunk=False).get_grouped_opcodes(ctx):
        if out:
            out.append("  ...")
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                out += [f"  {j + 1:>4}  {b[j]}" for j in range(j1, j2)]
                continue
            out += [f"- {i + 1:>4}  {a[i]}" for i in range(i1, i2)]
            out += [f"+ {j + 1:>4}  {b[j]}" for j in range(j1, j2)]
            rem, add = rem + i2 - i1, add + j2 - j1
    if len(out) > cap:
        out = out[:cap] + [f"[... {len(out) - cap} more lines]"]
    return "\n".join(out), add, rem


PARSED = (".py", ".json", ".toml", ".yaml", ".yml")     # file types a write or edit is parse-checked for


def parse_error(p: Path, text: str) -> str:
    """'' when text parses as its file's type, or the type is not one checked here (PARSED); else where and why it
    does not, in one line. Never raises."""
    ext = p.suffix.lower()
    if ext not in PARSED:
        return ""
    try:
        if ext == ".py":
            ast.parse(text, str(p))
        elif ext == ".json":
            json.loads(text)
        elif ext == ".toml":
            import tomllib
            tomllib.loads(text)
        elif ext in (".yaml", ".yml"):
            import yaml
            list(yaml.safe_load_all(text))
    except SyntaxError as e:
        return f"line {e.lineno}: {e.msg}"
    except Exception as e:       # JSONDecodeError, TOMLDecodeError, YAMLError: each says where
        return " ".join(str(e).split())[:200]
    return ""


def parse_note(p: Path, rel: str, before: str | None, after: str) -> str:
    """The line a write or edit result gets when the file no longer parses (or still does not)."""
    err = parse_error(p, after)
    if not err:
        return ""
    if before is not None and parse_error(p, before):
        return f"\nNote: {rel} still does not parse ({err}); it did not before this change either."
    return f"\nWarning: {rel} no longer parses ({err}). This change broke it: fix it before going on."


def apply_exact(body: str, old: str, new: str, replace_all: bool) -> tuple[str | None, str]:
    """An edit: old must match exactly, and appear exactly once unless replace_all. No fuzzy matching.
    Returns (new_body, "") or (None, error for the model)."""
    if not old:
        return None, "Error: old_string is empty. Use write to create a file."
    n = body.count(old)
    if n == 0:
        return None, ("Error: old_string was not found in the file. It must match exactly, including spaces and "
                      "indentation. Read the file again and copy the text as it is.")
    if n > 1 and not replace_all:
        return None, (f"Error: old_string appears {n} times in the file. Add a few lines of surrounding context so it "
                      "appears exactly once, or set replace_all to change every one.")
    return (body.replace(old, new) if replace_all else body.replace(old, new, 1)), ""


def near_line(body: str, old: str, note: str) -> str:
    """For an old_string that was not found: the closest line in the file, with its number, so the model can copy it.
    Nothing when the note already points at a line or the miss was not a miss (several matches)."""
    if "not found" not in note or "looks like line" in note:
        return ""
    first = next((x.strip() for x in old.split("\n") if x.strip()), "")
    if not first:
        return ""
    seen: dict[str, int] = {}
    for i, x in enumerate(body.split("\n")[:20000], 1):
        if x.strip():
            seen.setdefault(x.strip(), i)
    got = difflib.get_close_matches(first, list(seen), 1, 0.5)
    return f" Closest line in the file is line {seen[got[0]]}: {got[0][:160]}" if got else ""


def save_bytes(p: Path, data: bytes) -> None:
    """Put `data` in p so the file is never left half-written or empty. An existing file is replaced in one step (a
    temp file beside it, then os.replace), keeping its mode; a kill, a full disk or a crash mid-write leaves the old
    content. A new file, a hard-linked one, or a folder that will not take a temp file gets a plain write."""
    target = Path(os.path.realpath(p))
    try:
        st = target.stat()
    except OSError:
        st = None
    if st is None or st.st_nlink > 1:
        target.write_bytes(data)
        return
    tmp = ""
    try:
        fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, st.st_mode & 0o7777)
        os.replace(tmp, target)
    except OSError:               # no temp file here, or the swap was refused (Windows: the file is open elsewhere)
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        target.write_bytes(data)


_LINE = re.compile(r"[^\n]*\n|[^\n]+")
_SURROGATE = re.compile("[\ud800-\udfff]")


def broken_char(s: str) -> str:
    """Empty, or a sentence about the first lone surrogate in s (half of an emoji: it cannot be written to a file)."""
    m = _SURROGATE.search(s)
    if not m:
        return ""
    line = s.count("\n", 0, m.start()) + 1
    return (f"it holds a broken character on its line {line} (\\u{ord(m.group()):04x}: half of an emoji or other "
            "character pair). Send it again with the whole character, or leave that character out.")


def keep_endings(text: str, out: str) -> str:
    """`out` (the edited body, \\n only) with the line endings of `text` (the file as it was, CRLF and LF mixed): a
    line the edit did not touch keeps its own ending, a new or changed line takes the ending of the line it replaced
    or sits beside. So an edit to a mixed file changes only the lines it meant to."""
    lines = _LINE.findall(text)
    ends = ["\r\n" if x.endswith("\r\n") else "\n" if x.endswith("\n") else "" for x in lines]
    old = [x[:len(x) - len(e)] for x, e in zip(lines, ends)]
    main = "\r\n" if ends.count("\r\n") > ends.count("\n") else "\n"
    new = out.split("\n")
    last_open = not out.endswith("\n")          # the final line has no ending
    if not last_open:
        new.pop()
    if len(old) > 20000 or len(new) > 20000:     # too long to line up cheaply: the file's main ending everywhere
        got = [main] * len(new)
    else:
        got = []
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
            for k in range(j2 - j1):
                i = i1 + k if i1 + k < i2 else (i2 - 1 if i2 > 0 else 0)     # its own line, else the line just before
                got.append((ends[i] if i < len(ends) else "") or main)
    if last_open and got:
        got[-1] = ""
    return "".join(a + b for a, b in zip(new, got))
