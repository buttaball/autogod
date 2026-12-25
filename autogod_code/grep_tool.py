"""The grep tool's search, as free functions: ripgrep when it is here, else a Python walk. Tools.t_grep checks the
path and the pattern, then calls these with its Policy and root; each returns (text, matches) for it to wrap."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import IO, cast

from . import problems
from .config import HOME
from .policy import SECRET_DIRS, Policy, under

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache",
             ".tox", "dist", "build", ".next", ".cache", "target"}
GREP_CONTEXT_MAX = 20    # most context lines before or after a grep match
GREP_TIME_S = 10.0      # grep gives back what it has after this long instead of blocking the turn
GREP_FILE_MAX = 2_000_000   # bytes: a bigger file is not searched, by rg or by the walk


def _rg_exe() -> str | None:
    """ripgrep: AUTOGOD's own copy (~/.autogod/bin) first, then PATH.  None = the Python walk."""
    own = HOME / "bin" / ("rg.exe" if os.name == "nt" else "rg")
    return str(own) if own.is_file() else shutil.which("rg")


def _is_binary(p: Path) -> bool:
    try:
        with open(p, "rb") as f:
            return b"\0" in f.read(4096)
    except OSError:
        return False


def _rel(p: Path, root: Path) -> str:
    try:
        return str(p.relative_to(root))
    except ValueError:
        return str(p)


def _fmt_hit(rel: str, n: int, text: str, sep: str = ":") -> str:
    """One result line: path:N: text for a match, path-N- text for a context line."""
    return f"{rel}{sep}{n}{sep} {text.strip()[:240]}"


def grep(policy: Policy, root: Path, rg: str | None, rx, p: Path, glob: str, names: bool,
         ctx: tuple[int, int], cap: int) -> tuple[str, int]:
    """ripgrep when it is here (many threads, skips what .gitignore skips), else the Python walk.  On Windows the
    walk is slow: Defender scans every file it opens, ~5 ms each, so a big folder took 30 s to minutes. No ripgrep
    at all says so once: the walk then does every search, and that is never meant to be quiet."""
    if not rg:
        problems.warn("ripgrep (rg) is not installed, so grep uses the slow Python search. Install ripgrep "
                      "(winget install BurntSushi.ripgrep.MSVC, or your package manager).", "no-rg")
    if rg and not any(under(b, p) for b in policy.blocked):   # a blocked folder inside: the walk never opens it
        r = grep_rg(policy, root, rg, rx, p, glob, names, ctx, cap)
        if r is not None:
            return r
    return grep_walk(policy, root, rx, p, glob, names, ctx, cap)



def grep_rg(policy: Policy, root: Path, rg: str, rx, p: Path, glob: str, names: bool, ctx: tuple[int, int],
            cap: int) -> tuple[str, int] | None:
    """None = let the Python walk do it (rg would not start, or refused the pattern: Rust regex has no lookaround
    or backreferences)."""
    args = [rg, "--no-config", "--no-messages", "--hidden", "--glob-case-insensitive"]
    for d in SKIP_DIRS | SECRET_DIRS:
        args += ["-g", f"!{d}"]
    for pat in [*policy.secret, "*vaultwarden*"]:               # never even opened, like the walk
        args += ["-g", f"!{pat}"]
    if glob:
        args += ["-g", glob]
    if names:
        args += ["--files", "--", str(p)]
    else:
        args += ["--json", "--max-filesize", str(GREP_FILE_MAX)] + (["-i"] if rx.flags & re.IGNORECASE else [])
        if ctx[0]:
            args += ["-B", str(ctx[0])]
        if ctx[1]:
            args += ["-A", str(ctx[1])]
        args += ["-e", rx.pattern, "--", str(p)]
    hits, limit = [], 200
    found, last = 0, ("", 0)       # matches so far (context lines are not counted); the last line shown
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as e:
        problems.warn(f"ripgrep at {rg} would not start ({e}), so grep used the slow Python search.", "rg-start")
        return None
    fired = []

    def stop():
        fired.append(True)
        proc.kill()

    timer = threading.Timer(GREP_TIME_S, stop)
    timer.start()
    try:
        for raw in cast(IO[bytes], proc.stdout):
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if names:
                f = Path(line)
                if rx.search(f.name) and not policy.blocked_file(f):
                    hits.append(_rel(f, root))
            else:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                kind = ev.get("type")
                if kind not in ("match", "context"):
                    continue
                d = ev["data"]
                f = Path(d["path"].get("text") or "")
                if policy.blocked_file(f) or policy.is_secret(f):
                    continue
                text = d["lines"].get("text") or ""
                rel, n = _rel(f, root), d["line_number"]
                if (ctx[0] or ctx[1]) and hits and last != (rel, n - 1):
                    hits.append("--")
                last = (rel, n)
                hits.append(_fmt_hit(rel, n, text, ":" if kind == "match" else "-"))
                found += kind == "match"
            if (found if not names else len(hits)) >= limit:
                break
    finally:
        timer.cancel()
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    # exit 2 is any error, an unreadable file too; with --no-messages only a fatal one (the pattern) prints
    if not hits and proc.returncode == 2 and not fired and cast(IO[bytes], proc.stderr).read().strip():
        return None
    return grep_result(hits, limit, 0, bool(fired), len(hits) if names else found, cap)


def grep_walk(policy: Policy, root: Path, rx, p: Path, glob: str, names: bool, ctx: tuple[int, int],
              cap: int) -> tuple[str, int]:
    import fnmatch
    hits: list[str] = []
    skipped_secret, limit, found = 0, 200, 0
    deadline, timed_out = time.monotonic() + GREP_TIME_S, False

    def files():
        if p.is_file():
            yield p
            return
        for dp, dn, fn in os.walk(p):
            dpp = Path(dp)
            dn[:] = [d for d in dn if d not in SKIP_DIRS and not policy.blocked_dir(dpp / d)]
            for f in fn:
                yield dpp / f

    for f in files():
        if (found if not names else len(hits)) >= limit:
            break
        if time.monotonic() > deadline:
            timed_out = True
            break
        try:
            rf = Path(os.path.realpath(f))
        except OSError:
            rf = f
        if policy.blocked_file(f) or policy.blocked_file(rf) or (glob and not fnmatch.fnmatch(f.name, glob)):
            continue
        if names:
            if rx.search(f.name):
                hits.append(_rel(f, root))
            continue
        if policy.is_secret(f) or policy.is_secret(rf):
            skipped_secret += 1
            continue
        try:
            if f.stat().st_size > GREP_FILE_MAX or _is_binary(f):
                continue
            with open(f, encoding="utf-8", errors="replace") as fh:
                if ctx[0] or ctx[1]:
                    found += grep_context(root, rx, f, fh.read().split("\n"), ctx, hits, limit - found)
                    continue
                for i, line in enumerate(fh, 1):
                    if time.monotonic() > deadline:
                        timed_out = True
                        break
                    if rx.search(line):
                        hits.append(_fmt_hit(_rel(f, root), i, line))
                        found += 1
                        if found >= limit:
                            break
                if timed_out:
                    break
        except OSError:
            continue
    return grep_result(hits, limit, skipped_secret, timed_out, len(hits) if names else found, cap)


def grep_context(root: Path, rx, f: Path, lines: list[str], ctx: tuple[int, int], hits: list[str], room: int) -> int:
    """One file with context lines: appends match lines (path:N: text), context lines (path-N- text) and a -- between
    groups that do not touch. Returns how many matches it found (at most room)."""
    rel, shown = _rel(f, root), -1               # shown = the last line (0-based) already printed
    found = [i for i, line in enumerate(lines) if rx.search(line)][:room]
    mset = set(found)
    for i in found:
        lo, hi = max(shown + 1, i - ctx[0]), min(len(lines) - 1, i + ctx[1])
        if hi < lo:                                   # inside the window of the match before it
            continue
        if hits and (shown < 0 or shown != lo - 1):
            hits.append("--")
        for j in range(lo, hi + 1):
            m = ":" if j in mset else "-"
            hits.append(_fmt_hit(rel, j + 1, lines[j], m))
        shown = hi
    return len(found)


def grep_result(hits: list, limit: int, skipped_secret: int, timed_out: bool, count: int, cap: int) -> tuple[str, int]:
    body = "\n".join(hits) if hits else "No matches."
    if len(body) > cap:      # the size budget every other tool has (200 matches x 41 context lines had none)
        cut = body.rfind("\n", 0, cap)
        cut = cut if cut > 0 else cap
        per: dict[str, int] = {}     # matches a file, so the model can narrow to the file it wants
        for h in hits:
            m = re.match(r"(.+?):(\d+): ", h)
            if m:
                per[m.group(1)] = per.get(m.group(1), 0) + 1
        top = sorted(per.items(), key=lambda kv: -kv[1])[:15]
        files = ", ".join(f"{f} {n}" for f, n in top) + (f", +{len(per) - len(top)} more files" if len(per) > len(top) else "")
        body = (body[:cut] + f"\n[cut at {cap:,} characters: {body.count(chr(10), 0, cut) + 1} of "
                f"{len(hits)} lines shown. Narrow the search: a smaller path, a glob, less context, or names: true "
                "to list only the files]" + (f"\n[matches by file: {files}]" if files else ""))
    if count >= limit:
        body += f"\n[stopped at {limit} matches; narrow the search]"
    elif timed_out:
        body += f"\n[stopped after {GREP_TIME_S:.0f} s, so this is only part of the folder; narrow the search " \
                f"(a smaller path or a glob)]"
    if skipped_secret:
        body += f"\n[{skipped_secret} secret-looking files not searched; read one directly to ask the user]"
    return body, count
