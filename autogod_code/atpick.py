"""The @ file picker's brains (no UI): list the files under the working folder, rank them against what was typed,
and turn @mentions in a sent message into attachments. Blocked (private) paths never get in the list."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

CAP = 20000
MAX_ROWS = 8
STALE_S = 10.0
SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"}
TOKEN = re.compile(r"(?:^|\s)@(\S*)$")
MENTION = re.compile(r"(?:^|(?<=\s))@(\S+)")


def build_index(root: Path, blocked_file=None, blocked_dir=None) -> list[str]:
    """Relative paths (forward slashes); folders end in '/'. Files with spaces in the name are left out
    (a space ends a mention). Honors .gitignore inside a git repo."""
    root = Path(root)
    files: list[str] = []
    try:
        r = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=root,
                           capture_output=True, text=True, timeout=8, encoding="utf-8", errors="replace")
        if r.returncode == 0:
            files = [x for x in r.stdout.splitlines() if x]
    except (OSError, subprocess.SubprocessError):
        files = []
    if not files:
        for dp, dn, fn in os.walk(root):
            dn[:] = [d for d in dn if d not in SKIP and not d.startswith(".")]
            rel = Path(dp).relative_to(root).as_posix()
            for f in fn:
                files.append(f if rel == "." else f"{rel}/{f}")
            if len(files) >= CAP * 2:
                break
    out: set[str] = set()
    bad_dirs: dict[str, bool] = {}
    for f in files:
        if " " in f or "\t" in f:
            continue
        parts = f.split("/")
        ok = True
        for i in range(1, len(parts)):
            d = "/".join(parts[:i])
            if d not in bad_dirs:
                bad_dirs[d] = bool(blocked_dir and blocked_dir(root / d))
            if bad_dirs[d]:
                ok = False
                break
            out.add(d + "/")
        if ok and not (blocked_file and blocked_file(root / f)):
            out.add(f)
    res = sorted(out, key=lambda p: (p.count("/"), len(p), p))
    return res[:CAP]


def _subseq(q: str, s: str) -> bool:
    it = iter(s)
    return all(c in it for c in q)


def rank(index: list[str], query: str, limit: int = MAX_ROWS) -> list[str]:
    q = query.lower()
    if q.endswith("/"):                                  # drilling into a folder: show what is under it
        under = [p for p in index if p.lower().startswith(q) and p.lower() != q]
        return sorted(under, key=lambda p: (p.count("/"), len(p), p))[:limit]
    if not q:
        return index[:limit]
    scored = []
    for p in index:
        pl = p.lower()
        base = pl.rstrip("/").rsplit("/", 1)[-1]
        if base.startswith(q):
            t = 0
        elif q in base:
            t = 1
        elif _subseq(q, pl):
            t = 2
        else:
            continue
        scored.append((t, len(p), p))
    scored.sort()
    return [p for _, _, p in scored[:limit]]


def mentions(text: str, root: Path, blocked_file=None, blocked_dir=None):
    """(files, folders) mentioned as @path that exist under root and are not blocked: absolute paths, each once."""
    root = Path(root).resolve()
    files, dirs, seen = [], [], set()
    for m in MENTION.finditer(text):
        rel = m.group(1).rstrip(".,;:!?)")
        if not rel or rel in seen:
            continue
        seen.add(rel)
        try:
            p = (root / rel).resolve()
            p.relative_to(root)
        except (OSError, ValueError):
            continue
        if p.is_dir():
            if not (blocked_dir and blocked_dir(p)):
                dirs.append(p)
        elif p.is_file() and not (blocked_file and blocked_file(p)):
            files.append(p)
    return files, dirs


def listing(d: Path, blocked_file=None, blocked_dir=None, limit: int = 60) -> str:
    names = []
    try:
        for e in sorted(d.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
            if e.is_dir():
                if blocked_dir and blocked_dir(e):
                    continue
                names.append(e.name + "/")
            elif not (blocked_file and blocked_file(e)):
                names.append(e.name)
    except OSError:
        return f"{d.name}/ (could not be listed)"
    more = f"\n... and {len(names) - limit} more" if len(names) > limit else ""
    return f"Folder {d.name}/ contains:\n" + "\n".join(names[:limit]) + more
