"""/undo and /diff: before a turn first changes a file, keep a copy of what it was.

Copies live next to the session file (~/.autogod/sessions/<session>/turn-N/). write and edit save a copy first.
Commands can touch any file, so in a git repo the turn's first command takes a git snapshot of the working tree
(`git stash create`: a commit object, nothing in the tree or the stash list changes); when the turn ends, the files
commands changed are noted with a fingerprint of how they were left. /undo puts those back from the snapshot,
skipping any file changed again since. Files a command made are listed, never deleted (a download or a build can be
big and wanted). Outside a git repo, command changes can't be undone, and /undo says so; the same when git cannot
take the snapshot (a merge with conflicts open, another git command holding the index): never a guess from HEAD.
Files git doesn't track are not covered.
"""
from __future__ import annotations

import difflib
import hashlib
import os
import subprocess
from pathlib import Path

from .config import make_private


def _git(root: str | Path, *args: str) -> bytes | None:
    """stdout of a git command in root, or None when it fails (no window flashes up on Windows)."""
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=20,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def _checked_out(root: str | Path, rev: str, rel: str) -> bytes | None:
    """A file from a commit as git would write it to disk. `git show` gives the stored form: with core.autocrlf (Git
    for Windows' default) /undo put a CRLF file back with every line ending changed."""
    return _git(root, "cat-file", "--filters", f"{rev}:{rel}")


def _text(b: bytes | None) -> str:
    return (b or b"").decode("utf-8", errors="replace")


def _key(p: str | Path) -> str:
    return os.path.normcase(str(Path(p).resolve()))


def _print(p: Path) -> str | None:
    """A fingerprint of a file as it is now; None when it isn't there."""
    try:
        if p.is_symlink():
            return "link:" + os.readlink(p)
        return hashlib.sha1(p.read_bytes()).hexdigest() if p.is_file() else None
    except OSError:
        return None


def _blob(copy) -> bytes:
    """A saved "before" copy: bytes when kept in memory (incognito), else the backup file's contents."""
    return copy if isinstance(copy, bytes) else Path(copy).read_bytes()


class Snapshots:
    def __init__(self, base: Path, memory: bool = False):
        self.base = base
        self.memory = memory          # incognito: the "before" copies are kept as bytes, nothing goes to disk
        self.turns: list[dict] = []   # {"n": int, "files": {path: saved copy or None (file was new)}}

    def start_turn(self) -> None:
        self.turns.append({"n": (self.turns[-1]["n"] + 1) if self.turns else 1, "files": {}})

    def save(self, p: Path) -> None:
        if not self.turns:
            self.start_turn()
        t = self.turns[-1]
        key = str(p)
        if key in t["files"]:
            return
        data = self._turn_start(t, p)
        if data is None and p.is_file():
            data = p.read_bytes()
        if data is not None and self.memory:
            t["files"][key] = data
        elif data is not None:
            d = self.base / f"turn-{t['n']}"
            for x in (self.base, d):
                x.mkdir(parents=True, exist_ok=True)
                make_private(x, True)
            copy = d / f"{len(t['files'])}.bak"
            copy.write_bytes(data)
            make_private(copy, False)
            t["files"][key] = str(copy)
        else:
            t["files"][key] = None

    @staticmethod
    def _turn_start(t: dict, p: Path) -> bytes | None:
        """The file as the turn began, if a command may have changed it since: from the turn's git snapshot, and only for
        a file inside that repo (a same-named file elsewhere is not the one in the snapshot)."""
        g = t.get("git") or {}
        if not g.get("snap"):
            return None
        try:
            rel = p.resolve().relative_to(Path(g["root"]).resolve()).as_posix()
        except (OSError, ValueError):
            return None
        return _checked_out(g["root"], g["snap"], rel)

    def save_after(self, p: Path) -> None:
        if not self.turns:
            return
        t = self.turns[-1]
        t.setdefault("after", {})
        key = str(p)
        if p.is_file():
            try:
                t["after"][key] = p.read_bytes()
            except OSError:
                t["after"][key] = None
        else:
            t["after"][key] = None

    def before_command(self, cwd: Path) -> None:
        """Right before a command runs: the turn's git snapshot, once a turn."""
        if not self.turns:
            self.start_turn()
        t = self.turns[-1]
        if "git" in t:
            return
        root = _text(_git(cwd, "rev-parse", "--show-toplevel")).strip()
        if not root:
            t["git"] = {}                         # not a repo: command changes can't be undone
            return
        made = _git(root, "stash", "create")
        if made is None:
            # git could not take the snapshot: a merge with conflicts still open, another git command holding the
            # index lock, no commits yet. HEAD is NOT a stand-in for it: against HEAD every file they had already
            # changed counts as "changed by a command", and /undo wrote HEAD over that work.
            t["git"], t["nosnap"] = {}, True
            return
        snap = _text(made).strip() or _text(_git(root, "rev-parse", "HEAD")).strip()   # nothing to stash: the tree is HEAD
        if not snap:
            t["git"], t["nosnap"] = {}, True
            return
        others = _text(_git(root, "ls-files", "--others", "--exclude-standard", "-z")).split("\0")
        t["git"] = {"root": root, "snap": snap, "untracked": sorted(x for x in others if x)}

    def end_turn(self) -> None:
        """When a turn ends: which files its commands changed (write/edit keep their own copies) and how they were left."""
        t = self.turns[-1] if self.turns else None
        g = (t or {}).get("git") or {}
        if not g.get("snap"):
            return
        root, mine = Path(g["root"]), {_key(k) for k in t["files"]}
        cmd: dict[str, str | None] = {}
        # --no-renames: a renamed file is its old name gone and its new name made. Paired up as one rename, only the
        # new name was listed, so /undo never put the old file back
        for rel in _text(_git(root, "diff", "--name-only", "--no-renames", "-z", g["snap"])).split("\0"):
            if rel and _key(root / rel) not in mine:
                cmd[str(root / rel)] = _print(root / rel)
        now = {x for x in _text(_git(root, "ls-files", "--others", "--exclude-standard", "-z")).split("\0") if x}
        t["cmd"] = cmd
        t["cmd_new"] = [str(root / x) for x in sorted(now - set(g["untracked"])) if _key(root / x) not in mine]

    def _last(self) -> dict | None:
        return next((t for t in reversed(self.turns) if t["files"] or t.get("cmd") or t.get("cmd_new")
                     or ("git" in t and not t["git"])), None)

    def undo(self) -> list[str]:
        t = self._last()
        if not t:
            return []
        out = []
        after_map = t.get("after") or {}
        for path, copy in list(t["files"].items()):
            p = Path(path)
            key = str(p)
            if key in after_map:
                expected = after_map[key]
                if expected is None:
                    if p.exists():
                        out.append(f"skipped {p} (modified since edit)")
                        continue
                else:
                    if not p.is_file() or p.read_bytes() != expected:
                        out.append(f"skipped {p} (modified since edit)")
                        continue
            else:
                if p.is_file() and copy is not None and p.read_bytes() != _blob(copy):
                    out.append(f"skipped {p} (modified since edit)")
                    continue
            if copy is None:
                if p.exists():
                    p.unlink()
                out.append(f"removed {p} (it was new)")
            else:
                p.write_bytes(_blob(copy))
                out.append(f"restored {p}")
        g = t.get("git") or {}
        for key, left in (t.get("cmd") or {}).items():
            p = Path(key)
            if _print(p) != left:
                out.append(f"skipped {p} (changed again since that turn)")
                continue
            rel = p.relative_to(g["root"]).as_posix() if Path(g["root"]) in p.parents else p.name
            mode = _text(_git(g["root"], "ls-tree", g["snap"], "--", rel)).split()[:1]
            data = (_git(g["root"], "show", f"{g['snap']}:{rel}") if mode == ["120000"]
                    else _checked_out(g["root"], g["snap"], rel))
            if data is None:
                out.append(f"skipped {p} (no copy from before)")
                continue
            p.parent.mkdir(parents=True, exist_ok=True)
            if mode == ["120000"]:                  # a symlink: put the link back, never write through the current one
                if p.is_symlink() or p.exists():
                    p.unlink()
                p.symlink_to(data.decode("utf-8", errors="replace"))
            else:
                if p.is_symlink():
                    p.unlink()                      # it was a file before: don't write into the link's target
                existed = p.is_file()
                p.write_bytes(data)                 # in place, so an existing file keeps its permissions
                if not existed and mode == ["100755"] and os.name == "posix":
                    p.chmod(p.stat().st_mode | 0o111)
            out.append(f"restored {p} (a command changed it)")
        for key in t.get("cmd_new") or []:
            out.append(f"left {key} (a command made it; not deleted)")
        if "git" in t and not g:
            out.append("git could not take its snapshot before this turn's commands ran (a merge with conflicts open, "
                       "another git command running, or no commits yet): what they changed can't be undone"
                       if t.get("nosnap") else "commands ran outside a git repo: what they changed can't be undone")
        self.turns.remove(t)
        return out

    def diff(self, current: bool = False) -> str:
        t = (self.turns[-1] if self.turns and (self.turns[-1]["files"] or self.turns[-1].get("cmd")) else None) \
            if current else self._last()
        if not t:
            return ""
        chunks = []
        for path, copy in t["files"].items():
            p = Path(path)
            before = _blob(copy).decode("utf-8", errors="replace") if copy else ""
            after = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
            d = difflib.unified_diff(before.splitlines(), after.splitlines(),
                                     "before/" + p.name if copy else "/dev/null", "after/" + p.name, lineterm="", n=2)
            chunks.append(f"{p}\n" + ("\n".join(d) or "(no change)"))
        g = t.get("git") or {}
        for key in t.get("cmd") or {}:                     # what commands changed, against the turn's git snapshot
            p = Path(key)
            rel = p.relative_to(g["root"]).as_posix() if Path(g["root"]) in p.parents else p.name
            before = _text(_git(g["root"], "show", f"{g['snap']}:{rel}"))
            after = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
            d = difflib.unified_diff(before.splitlines(), after.splitlines(), "before/" + p.name, "after/" + p.name,
                                     lineterm="", n=2)
            chunks.append(f"{p}  (changed by a command)\n" + ("\n".join(d) or "(no change)"))
        for key in t.get("cmd_new") or []:
            chunks.append(f"{key}  (made by a command)")
        return "\n\n".join(chunks)
