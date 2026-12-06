"""The map tool: a folder's own structure at a glance, so the model need not grep a dozen files to learn where a
class lives. Every Python module with its top-level classes and functions (and the method names of each class),
with line numbers, read with the ast module; other files are listed by path only. Read only."""
import ast
import fnmatch
import os
from pathlib import Path
from typing import Callable

MAP_CHARS = 8000
SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache", ".tox", "dist", "build",
        ".next", ".cache", "target", "worktrees"}
MAX_PARSE = 1_000_000          # bytes: a bigger .py file is listed, not parsed
_cache: dict[str, tuple[int, int, str]] = {}      # path -> (mtime_ns, size, its map lines): per process, by modification time


def _py_body(p: Path) -> str:
    """Line count, then one line per top-level class (with its methods) and function; cached by modification time."""
    st = p.stat()
    hit = _cache.get(str(p))
    if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return hit[2]
    rows: list[str] = []
    n = 0
    if st.st_size > MAX_PARSE:
        rows.append("  (too big to parse)")
    else:
        src = p.read_bytes()
        n = src.count(b"\n") + 1
        try:
            tree = ast.parse(src, filename=str(p))
        except (SyntaxError, ValueError) as e:
            tree = None
            rows.append(f"  (cannot parse: {getattr(e, 'msg', e)} at line {getattr(e, 'lineno', '?')})")
        for node in (tree.body if tree else []):
            if isinstance(node, ast.ClassDef):
                meths = [f"{m.name}:{m.lineno}" for m in node.body
                         if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
                         and not (m.name.startswith("__") and m.name != "__init__")]
                rows.append(f"  class {node.name}:{node.lineno}" + (" -> " + ", ".join(meths) if meths else ""))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                rows.append(f"  def {node.name}:{node.lineno}")
    text = "".join(f"  ({n} lines)" if n else "") + "".join("\n" + r for r in rows)
    _cache[str(p)] = (st.st_mtime_ns, st.st_size, text)
    return text


def build(root: Path, base: Path, pattern: str = "", blocked_dir: Callable[[Path], bool] = lambda p: False,
          blocked_file: Callable[[Path], bool] = lambda p: False, cap: int = MAP_CHARS) -> str:
    """The map of base (a folder or one file), paths relative to root. pattern = a glob over those relative paths
    (fnmatch, so `autogod_code/*.py` and `*/ui/*` both work) that narrows it. Cut at cap with a note saying how much
    was left."""
    def rel(p: Path) -> str:
        try:
            return p.relative_to(root).as_posix()
        except ValueError:
            return p.as_posix()

    paths: list[Path] = []
    if base.is_file():
        paths.append(base)
    else:
        for dp, dn, fn in os.walk(base):
            dpp = Path(dp)
            dn[:] = sorted(d for d in dn if d not in SKIP and not blocked_dir(dpp / d))
            for f in sorted(fn):
                paths.append(dpp / f)
    if pattern:
        pat = pattern.replace("\\", "/")
        paths = [p for p in paths if fnmatch.fnmatch(rel(p), pat) or fnmatch.fnmatch(p.name, pat)]
    paths = [p for p in paths if not blocked_file(p)]
    py = [p for p in paths if p.suffix == ".py"]
    other = [p for p in paths if p.suffix != ".py"]
    if not paths:
        return f"Nothing under {rel(base) or '.'}" + (f" matches {pattern}." if pattern else ".")
    items: list[str] = []
    for p in py:
        try:
            items.append(rel(p) + _py_body(p))
        except OSError:
            continue
    items += [rel(p) for p in other]
    head = f"Map of {rel(base) or '.'}: {len(py)} Python modules, {len(other)} other files (path, then name:line)"
    out, size = [head], len(head)
    for i, it in enumerate(items):
        if len(it) > cap:
            it = it[:cap] + "\n  [this module's list cut]"
        if size + len(it) + 1 > cap and i:
            left = items[i:]
            lp = sum(1 for x in left if x.splitlines()[0].split("  (", 1)[0].endswith(".py"))
            out.append(f"[cut at {cap} chars: {lp} Python module(s) and {len(left) - lp} other file(s) not shown; "
                       'give a narrower path or a glob, e.g. path="autogod_code/ui" or "*/ui/*.py"]')
            break
        out.append(it)
        size += len(it) + 1
    return "\n".join(out)
