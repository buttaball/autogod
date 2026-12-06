"""What this chat changed in a git folder, for the compaction record: `git diff --stat` against the commit the chat
started on, the commits made since, and the (capped) hunks. All read-only git, a few seconds at most, "" when the
folder is not a repo or nothing changed."""
import subprocess
from pathlib import Path

RECORD_HEAD = "Changes in the working folder (git, exact):"
HUNK_CHARS = 3000      # the hunks' share of the record; the stat and the commit list are small and not cut by it
MAX_COMMITS = 10


def _git(cwd: Path, *a: str, t: int = 5) -> str | None:
    try:
        r = subprocess.run(["git", "-C", str(cwd), *a], capture_output=True, text=True, timeout=t, encoding="utf-8",
                           errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def head_of(cwd: Path) -> str:
    """The commit the folder is on now ("" when it is not a repo or has no commit yet): taken when a chat starts."""
    out = _git(cwd, "rev-parse", "HEAD")
    return out.strip() if out else ""


ORIENT_TAG = "[repo:"
ORIENT_FILES = 15


def orient(cwd: Path) -> str:
    """The folder's git state, put in front of a chat's first message so the model starts knowing where it is
    (Anthropic's long-running-agent post: every session opens on the branch, the changes and the recent log). One
    block with no blank line in it, so sessions.strip_blocks keeps it off the screen. "" outside a repo."""
    branch = _git(cwd, "branch", "--show-current")
    log = _git(cwd, "log", "-5", "--format=%h %s")
    if branch is None or log is None:              # not a repo, or no commit yet
        return ""
    status = (_git(cwd, "status", "--short") or "").splitlines()
    rows = [f"{ORIENT_TAG} {cwd.resolve().name} on {branch.strip() or 'a detached HEAD'} when this chat started, "
            f"{len(status)} uncommitted file(s)]"]
    rows += ["changed: " + s.strip() for s in status[:ORIENT_FILES]]
    if len(status) > ORIENT_FILES:
        rows.append(f"changed: ... and {len(status) - ORIENT_FILES} more")
    rows += ["commit: " + c[:100] for c in log.splitlines() if c.strip()]
    return "\n".join(rows)


def _files(diff: str) -> list[tuple[str, str]]:
    """A unified diff split per file: (path, text), in the order git printed them."""
    out: list[tuple[str, list[str]]] = []
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            out.append((line.rsplit(" b/", 1)[-1], [line]))
        elif out:
            out[-1][1].append(line)
    return [(p, "\n".join(ls)) for p, ls in out]


def record(cwd: Path, base: str, edited: list[str] = (), cap: int = HUNK_CHARS) -> str:
    """The record, or "". base = the commit the chat started on ("" = HEAD, no commit list). edited = paths the chat's
    own write/edit calls named, oldest first: their hunks come first, newest edit first, then the other files."""
    if _git(cwd, "rev-parse", "--is-inside-work-tree") is None:
        return ""
    ref = base or "HEAD"
    stat = _git(cwd, "diff", "--stat", "--no-color", ref)
    if stat is None:
        ref, stat = "HEAD", _git(cwd, "diff", "--stat", "--no-color", "HEAD") or ""
    commits = ""
    if base and ref == base and head_of(cwd) != base:
        log = (_git(cwd, "log", "--oneline", "--no-color", f"{base}..HEAD") or "").strip().splitlines()
        if log:
            commits = (f"Commits made since the chat started ({len(log)}):\n" + "\n".join("  " + x for x in log[:MAX_COMMITS])
                       + (f"\n  ... {len(log) - MAX_COMMITS} more" if len(log) > MAX_COMMITS else ""))
    untracked = [x for x in (_git(cwd, "ls-files", "--others", "--exclude-standard") or "").splitlines() if x][:20]
    if not stat.strip() and not commits and not untracked:
        return ""
    rows = [RECORD_HEAD, f"vs {ref[:9]}" + (" (where this chat started)" if base and ref == base else " (HEAD)") + ":"]
    if stat.strip():
        rows.append(stat.rstrip())
    if untracked:
        rows.append("New, not in git yet: " + ", ".join(untracked))
    if commits:
        rows.append(commits)
    files = _files(_git(cwd, "diff", "--no-color", "-U1", ref, t=10) or "")
    if files:
        mine = [str(Path(e).as_posix()) for e in edited]
        def rank(f: tuple[str, str]) -> int:
            hit = [i for i, e in enumerate(mine) if e.endswith(f[0]) or f[0].endswith(e)]
            return -(hit[-1] + 1) if hit else 1      # this chat's edits, newest first; everything else after them
        shown, used = [], 0
        for p, text in sorted(files, key=rank):
            left = cap - used
            if len(text) + 1 <= left:
                shown.append(text)
                used += len(text) + 1
            elif not shown and left > 200:        # one file bigger than the whole cap: its start, marked
                shown.append(text[:left] + f"\n[{p}: hunk cut at {left} chars, see git diff]")
                used = cap
        if shown:
            rows.append("Hunks:\n" + "\n".join(shown))
        if len(shown) < len(files):
            rows.append(f"{len(files) - len(shown)} more file(s) changed, see git diff {ref[:9]}")
    return "\n".join(rows)
