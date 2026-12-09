"""The one permission: what needs the user's yes. No modes and nothing on screen; everything else just runs.

It asks only when an action can't be undone, leaves the box or reaches people, spends money, or breaks a machine
rule. Each check returns the reason in plain words ("" = run it). The file tools ask about secret files and writes
outside the project in tools.py; a shell command gets the same two checks here (command() reads the paths out of the
command line). Blocked folders are refused by policy.command_blocked before this runs. Rules, never a model: a judge
would cost seconds on every command.
"""
from __future__ import annotations

import fnmatch
import functools
import glob
import itertools
import os
import re
import shlex
import socket
import subprocess
import tempfile
from pathlib import Path

from . import policy as pol
from .site import GAMING_HOST, LOWLEVEL_WHY, OWN_SSH_ALIASES

# -- commands ------------------------------------------------------------------------------------------------------

_I = re.IGNORECASE
# (pattern, reason): checked in order on the whole command, first hit wins
_RULES: list[tuple[re.Pattern, str]] = [(re.compile(p, _I), why) for p, why in [
    (r"\b(wrmsr|rdmsr|flashrom|fwupdmgr|sensors-detect|i2cset|isaset|superiotool)\b",
     LOWLEVEL_WHY),
    (r"\bnvidia-smi\b.*\s(-pl|--power-limit|-lgc|--lock-gpu-clocks|-ac|--applications-clocks|-pm)\b",
     "this changes a GPU's power or clocks"),
    (r"\breg(\.exe)?\s+(add|delete|import|load|unload|restore|copy)\b|\bregedit\b"
     r"|(set|new|remove|rename)-item(property)?\b.*\b(hk(lm|cu|cr|u|cc)\b|registry::)",
     "this writes the Windows registry"),
    (r"\b(mkfs(\.\w+)?|diskpart|wipefs|sgdisk|parted|fdisk)\b|\bformat(\.com)?\s+[a-z]:|\bdd\b.*\bof=",
     "this rewrites a disk"),
    (r"\b(shutdown|reboot|poweroff|halt|stop-computer|restart-computer)\b", "this shuts down or restarts a machine"),
    (r"\b(pct|qm)\s+destroy\b|\bzfs\s+destroy\b|\blvremove\b"
     r"|\bdocker\s+(rm|rmi|volume\s+rm|(system|container|image|volume)\s+prune)\b|\bdocker[- ]compose\b.*\bdown\b.*\s-v\b"
     r"|\bdrop\s+(table|database|schema)\b|\btruncate\s+table\b|\bdelete\s+from\b",
     "this destroys a container, volume or database"),
    (r"\b(apt|apt-get|dnf|yum)\s+(remove|purge|autoremove)\b|\bpacman\s+-R|\b(winget|choco|scoop|brew)\s+uninstall\b"
     r"|\b(pip3?|pipx)\s+uninstall\b|\bpython[\d.]*(\.exe)?\s+-m\s+pip\s+uninstall\b|\buv\s+(pip\s+uninstall|tool\s+uninstall)\b"
     r"|\b(conda|mamba)\s+(remove|uninstall)\b|\bcargo\s+uninstall\b|\b(npm|pnpm|yarn)\s+(uninstall|remove|rm)\b.*\s(-g|--global)\b",
     "this uninstalls software"),
    (r"\bgit\s+push\b.*(\s(-\w*f\w*|--force\S*|--mirror)(\s|$)|\s\+\S)", "this force-pushes: it overwrites history on the remote"),
    (r"\bgit\s+push\b.*(\s--delete\b|\s:\S)", "this deletes a branch on the remote"),
    (r"\bgit\s+reset\b.*--hard\b", "this throws away uncommitted changes"),
    (r"\bgit\s+clean\b.*\s(-\w*f|--force)", "this deletes untracked files git can't bring back"),
    (r"\bgit\s+rm\b.*\s(-\w*f\w*|--force)(\s|$)", "this deletes files and throws away their uncommitted changes"),
    (r"\bgit\s+(checkout|switch)\b.*(\s(-f|--force|--discard-changes)(\s|$)|\s--(\s|$))|\bgit\s+checkout\s+\.(\s|$)"
     r"|\bgit\s+restore\b(?!.*--staged)|\bgit\s+restore\b.*(--worktree|\s-\w*W)",
     "this throws away uncommitted changes"),
    (r"\bgit\s+branch\b.*\s-D\b", "this deletes a branch that may not be merged"),
    (r"\bgit\s+stash\s+(drop|clear)\b", "this deletes stashed work"),
    (r"\bgit\s+(filter-branch|filter-repo|update-ref\s+-d|reflog\s+(expire|delete)|gc\b.*--prune=now)",
     "this rewrites or permanently deletes git history"),
    (r"\|\s*(sudo\s+)?(ba|z|da)?sh\b|\b(iex|invoke-expression)\b.*\b(iwr|irm|invoke-webrequest|invoke-restmethod|downloadstring)\b"
     r"|(<\(|\$\(|`)\s*(curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod)\b",     # bash <(curl ..), eval "$(curl ..)"
     "this runs code downloaded from the internet"),
    (r"\bgit\s+([^\s|;&]+\s+)*?(?-i:-c)\s+\S|\bgit\s+config\b.*(--global|--system"
     r"|\b(core\.(hookspath|pager|sshcommand|fsmonitor|editor|askpass|gitproxy)|alias\.|credential\.|\w+\.textconv))",
     "this changes a git setting that can run other programs (hooks, pager, ssh command)"),
    (r"\bfind\b.*\s-(exec|execdir|ok|okdir)\s+(?!(cat|grep|egrep|rg|head|tail|wc|ls|stat|file|echo|printf|md5sum"
     r"|sha\d*sum|basename|dirname|realpath|du)\b)",
     "this runs a command on every file find matches"),
    (r"\bsetx\b|\bschtasks(\.exe)?\s+/(create|delete|change)\b|\bsc(\.exe)?\s+(stop|delete|create|config)\b"
     r"|\bnet(\.exe)?\s+(stop|user|localgroup)\b|\bnetsh\b|\bbcdedit\b|\bcrontab\s+-r\b",
     "this changes system settings, services or users"),
    (r"\bgh\s+(pr|issue|release|repo|gist)\s+(create|merge|comment|delete|edit|close|review|upload|fork|rename)\b"
     r"|\bgh\s+api\b.*(\s-X\s*(POST|PUT|PATCH|DELETE)\b|\s(-f|-F|--field|--raw-field|--input)\s)",
     "this posts to GitHub"),
    (r"\b(npm|pnpm|yarn)\s+publish\b|\btwine\s+upload\b|\bcargo\s+publish\b|\bdocker\s+push\b|\bgh\s+release\b",
     "this publishes a package or image"),
    (r"\b(sendmail|mailx?)\s|\bsend-mailmessage\b", "this sends an email"),
    (r"\brsync\b.*\s--delete", "rsync --delete removes files at the destination"),
]]

_REMOTE = re.compile(r"\b(ssh|plink|pct\s+(exec|enter)|docker\s+exec|kubectl\s+exec|wsl)\b", _I)
_CD = re.compile(r"(^|[;&|]\s*|\b)(cd|pushd|set-location)\s", _I)
# a delete is rm & co. at the start of a command, also behind a wrapper that runs the next word (env, timeout 5, nice -n 5)
_WRAP = (r"\b(?:sudo|doas|xargs|env|nohup|time|nice|ionice|exec|busybox|command|builtin|stdbuf|timeout)"
         r"(?:\s+(?:-\S+|\w+=\S*|\d+[smhd]?))*\s+")
_DELETE = re.compile(r"(^|[;&|(`'\"]\s*|" + _WRAP + r")(rm|rmdir|del|erase|rd|remove-item|ri|unlink|shred|rimraf)\b"
                     r"|\bfind\b.*\s(-delete|-(exec|execdir)\s+(rm|shred|unlink|truncate)\b)|\brmtree\b|\bos\.(remove|unlink|rmdir)\b|\.unlink\(", _I)
_SEND = re.compile(r"\b(curl|wget|invoke-webrequest|invoke-restmethod|iwr|irm)\b", _I)
_SENDS_DATA = re.compile(r"\s(-[a-zA-Z]*X\s*(POST|PUT|PATCH|DELETE)|-[a-zA-Z]*[dFT]|--data\S*|--form|--upload-file|--json"   # case matters; -sd = -s -d
                         r"|(?i:-Method\s+(Post|Put|Patch|Delete)|-Body)|--post-data|--post-file)\b")
_SUBST = re.compile(r"\$\(|`|\$\{?[A-Za-z_]")              # command output or a variable spliced into the line
_LOOKUP = {"nslookup", "dig", "host", "ping", "ping6", "resolve-dnsname", "traceroute", "tracert"}   # a name lookup can carry data
_URL_HOST = re.compile(r"https?://([^/:\s'\"]+)", _I)
_MODELS = re.compile(r"\b(llama-server|llama-cli|ollama\s+(run|serve)|vllm|koboldcpp|text-generation-launcher|sglang"
                     r"|comfyui)\b", _I)
_SHELLS = {"bash", "sh", "zsh", "dash", "cmd", "powershell", "pwsh"}
_SHELL_Q = re.compile(r"\b(?:(?:ba|z|da)?sh|cmd|powershell|pwsh)(?:\.exe)?\s+(?:[-/]\w+\s+)*?[-/](?:\w*c|command|k)\s+"
                      r"""(["'])(.*)\1""", _I | re.S)
_CDS = {"cd", "pushd", "chdir", "set-location", "sl"}
_CONNECT = {"telnet", "nc", "ncat", "ftp", "tftp"}                  # raw network tools: always ask
_OWN_ALIASES = set(OWN_SSH_ALIASES)                                 # ssh aliases for his own boxes (cluster_hosts adds more)
_REMOTE_ARG = re.compile(r"^(?:[\w.-]+@)?[\w.-]{2,}:")                # host:path for scp/rsync (not a C: drive)
# commands whose every path argument is written, moved or deleted (curl/wget write wherever -o points)
_WRITE_ALL = {"rm", "rmdir", "del", "erase", "rd", "remove-item", "ri", "unlink", "shred", "rimraf", "mv", "move",
              "move-item", "mi", "rename-item", "ren", "rni", "mkdir", "md", "touch", "tee", "truncate", "chmod", "chown",
              "chgrp", "new-item", "ni", "set-content", "add-content", "ac", "out-file", "clear-content", "ln", "mklink",
              "curl", "wget", "invoke-webrequest", "iwr", "invoke-restmethod", "irm"}
_WRITE_DEST = {"cp", "copy", "copy-item", "cpi", "xcopy", "robocopy", "install", "rsync", "scp", "pscp", "expand-archive"}   # last path
_REDIRECT = re.compile(r"""(?<![<>&\w])\d?>[>|]?\s*(?!&)("[^"]+"|'[^']+'|[^\s;|&<>]+)""")
_CODE_EXT = {".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".rs", ".go", ".c", ".h", ".cpp", ".java", ".cs", ".sh", ".ps1",
             ".bat", ".md", ".rst", ".html", ".css"}      # a source file named tokens.py is code, not a secret
_INLINE = re.compile(r"(?:^|[\s;&|(])(?:python[\d.]*|py|node|deno|bun|ruby|perl|php)(?:\.exe)?\s+(?:-[\w-]+\s+)*?(?:-[ce]|--eval)\s+(.*)$",
                     _I | re.S)
_INLINE_SEND = re.compile(r"\b\w*(requests|httpx|aiohttp|session|client|axios|http)\w*\.(post|put|patch|delete|request)\s*\("
                          r"|\burlopen\(\s*[^,()]+,|\bRequest\(.*\bdata\s*=|\bsmtplib\b|\bftplib\b|\bsocket\.\w*(connect|send)"
                          r"|\.sendall?\(|\bfetch\(.*\bmethod\b|XMLHttpRequest|\bsendmail\b", _I | re.S)
_INLINE_WRITE = re.compile(r"\bos\.(rename|replace|remove|unlink|rmdir|removedirs|makedirs|mkdir|symlink|link|chmod|truncate)\b"
                           r"|\bshutil\.\w+|\.(write_text|write_bytes|rename|replace|unlink|rmdir|mkdir|touch|symlink_to)\("
                           r"|\b(write|append|rename|rm|unlink|mkdir|copy)\w*(File|Sync)\b|\bfs\.\w+"
                           r"|\bopen\([^)]*,\s*(mode\s*=\s*)?[rbt]*['\"][^'\"]*[wax+]|\b(set|add)-content\b|\bout-file\b", _I | re.S)
_SCRATCH_NAME = re.compile(r"^_?(tmp|temp|scratch|junk|probe|debug)|[_.](tmp|temp|scratch|probe)([_.]|$)"
                           r"|\.(tmp|log|bak|orig|swp|pyc|out)$", _I)
JUNK = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "node_modules", "dist", "build"}
# command words that only read, or make something new without touching what's there
SAFE = {"ls", "dir", "cat", "type", "head", "tail", "less", "more", "wc", "grep", "egrep", "rg", "find", "echo", "printf",
        "pwd", "cd", "pushd", "popd", "which", "where", "whereis", "stat", "file", "du", "df", "tree", "sort", "uniq",
        "cut", "diff", "cmp", "comm", "jq", "yq", "date", "whoami", "hostname", "uname", "env", "printenv", "ps",
        "tasklist", "nvidia-smi", "ping", "tracert", "traceroute", "nslookup", "dig", "curl", "wget", "ssh", "git", "gh",
        "tailscale", "journalctl", "mkdir", "md", "touch", "true", "false", "sleep", "test", "[", "exit", "basename",
        "dirname", "realpath", "readlink", "nproc", "free", "uptime", "lsblk", "sensors", "get-childitem", "gci",
        "get-content", "gc", "select-string", "sls", "test-path", "get-item", "get-process", "get-service",
        "resolve-path", "measure-object", "write-output", "write-host", "get-date", "get-command", "format-table",
        "format-list", "out-string", "select-object", "where-object", "sort-object"}
_SAFE_SUB = {"systemctl": {"status", "is-active", "is-enabled", "list-units", "show", "cat"},
             "docker": {"ps", "logs", "images", "inspect", "stats", "version", "info"},
             "pip": {"list", "show", "freeze", "--version"}, "python": {"--version", "-V"}, "node": {"-v", "--version"},
             "sed": {"-n"}}


def command(cmd: str, root: Path, policy: pol.Policy | None = None, made: frozenset[str] | set[str] = frozenset()) -> str:
    """Why this shell command needs a yes, or "" to run it. policy = the config's secret patterns (default patterns
    when None); made = files this session created itself (pol.norm form), which it may delete again unasked."""
    for rx, why in _RULES:
        if rx.search(cmd):
            return why
    policy = policy or _default_policy(root)
    remote = bool(_REMOTE.search(cmd))
    if why := _sends(cmd) or _inline(cmd, root) or _public_push(cmd, root):
        return why
    if GAMING_HOST and not remote and _MODELS.search(cmd) and socket.gethostname().upper() == GAMING_HOST.upper():
        return f"this runs a model on {GAMING_HOST}'s GPU (gaming box rule)"
    if _DELETE.search(cmd) and not (not remote and not _CD.search(cmd) and _deletes_only_junk(cmd, root, made)):
        return "this deletes files on another machine" if remote else "this deletes files git can't bring back"
    if why := _connects(cmd, policy) or _git_checkout_path(cmd, root) or _secrets(cmd, root, policy) or _outside_writes(cmd, root):
        return why
    if not remote and not in_git(root) and not _only_safe(cmd):
        return "this folder isn't in git, so nothing can undo what this does"
    return ""


@functools.lru_cache(maxsize=8)
def _default_policy(root: Path) -> pol.Policy:
    return pol.Policy([], [], root)


def _head(w: list[str]) -> str:
    return Path(w[0].replace("\\", "/")).name.lower().removesuffix(".exe")


def _commands(cmd: str, depth: int = 0):
    """Each simple command as (text, words), including the ones inside `bash -c "..."` and `cmd /c ...`."""
    for seg in _segments(cmd):
        w = _words(seg)
        if not w:
            continue
        yield seg, w
        i = next((i for i, x in enumerate(w) if i and re.fullmatch(r"[-/](\w*c|command|k)", x, _I)), 0)
        if depth < 2 and _head(w) in _SHELLS and i and i + 1 < len(w):
            yield from _commands(" ".join(w[i + 1:]), depth + 1)
    if depth < 2:
        for m in _SHELL_Q.finditer(cmd):
            yield from _commands(m[2], depth + 1)


def _args(words: list[str]) -> list[str]:
    """The path-like arguments of one command: no flags, URLs or /s style switches."""
    out = [x.replace("\\", "/") for x in words]
    return [x for x in out if x and not x.startswith("-") and "://" not in x and not re.fullmatch(r"/[a-z]", x, _I)]


def _scratch(t: str, q: Path, base: Path) -> bool:
    """Throwaway places a command may write: the null device, /tmp, the temp folder (unless the project lives in it)."""
    if t.lower() in ("/dev/null", "/dev/stdout", "/dev/stderr", "nul", "$null", "con"):
        return True
    if any(pol.under(base, s) for s in _scratch_dirs()):
        return False
    return t.startswith(("/tmp/", "/var/tmp/")) or any(pol.under(q, s) for s in _scratch_dirs())


@functools.lru_cache(maxsize=1)
def _scratch_dirs() -> tuple[Path, ...]:
    return (Path(tempfile.gettempdir()).resolve(), Path("~/.autogod/tmp").expanduser().resolve())


def _other_drive(t: str) -> bool:
    """A C:/... path on a machine that has no drive letters. Linux would read it as a folder named `C:` inside the
    project, so the outside check passed it; it is a Windows place, never the project, and it asks."""
    return os.name != "nt" and re.match(r"[a-z]:[\\/]", t, _I) is not None


def _real(root: Path) -> Path:
    return Path(os.path.realpath(root))


def _outside_writes(cmd: str, root: Path, also: tuple[Path, ...] = ()) -> str:
    """A command that writes, moves, copies into or deletes something outside the project folder (the file tools ask
    for the same). It follows `cd`, redirects (>, >>) and the usual writer commands. also = more folders that count
    as inside (a subagent's report folder)."""
    base = cwd = _real(root)
    for seg, w in _commands(cmd):
        head = _head(w)
        if head in _CDS:
            d = pol.resolve_token(w[1].replace("\\", "/"), cwd) if len(w) > 1 else None
            cwd = d or cwd
            continue
        args = _args(w[1:])
        targets: list[str] = []
        if head in _WRITE_ALL or (head == "sed" and any(re.fullmatch(r"-\w*i\S*", x) for x in w[1:])):
            targets = args
        elif head in _WRITE_DEST and args:
            targets = args[1:2] if head == "robocopy" else args[-1:]
        if head in ("scp", "pscp", "rsync"):
            targets = [t for t in targets if not _REMOTE_ARG.match(t)]      # the remote end isn't a local path
        targets += [_unquote(m[1]).replace("\\", "/") for m in _REDIRECT.finditer(seg)]
        for t in targets:
            if _other_drive(t):
                return f"this changes files outside the project folder ({t})"
            q = pol.resolve_token(t, cwd)
            if q is not None and not _scratch(t, q, base) and not pol.under(q, base) \
                    and not any(pol.under(q, a) for a in also):
                return f"this changes files outside the project folder ({q})"
    return ""


# -- a subagent's fence --------------------------------------------------------------------------------------------
# A subagent works in one folder (its own git worktree, or the parent's folder) and nobody is there to say yes, so
# what would ask is refused. But with approvals skipped nothing asks, and even with them on a command could step
# outside without one of the writer commands above: `cd <main repo> && git commit -am x`, `git -C <main> apply`,
# `python gen.py --out <main>/a.py`, `git stash` (one stash list for every copy of the repository). fence() refuses
# those from the command's text. It is a fence, not a sandbox: a script can still open any path it likes.
# The main session never runs this (Tools.fence is None there).
_DIR_FLAGS = {"git": {"-C", "--git-dir", "--work-tree"}, "make": {"-C", "--directory"}, "gmake": {"-C", "--directory"},
              "tar": {"-C", "--directory"}, "bsdtar": {"-C", "--directory"}, "ninja": {"-C"},
              "patch": {"-d", "--directory", "-o", "--output"}, "unzip": {"-d"}, "7z": {"-o"}, "cmake": {"-B", "--build"},
              "npm": {"--prefix", "-C"}, "pnpm": {"-C", "--dir"}, "yarn": {"--cwd"}, "cargo": {"--manifest-path", "--target-dir"}}
_OUT_FLAG = re.compile(r"--?(o|out|output|outfile|out-file|output-file|outdir|out-dir|output-dir|dest|destination"
                       r"|target|target-dir|target-directory|directory|prefix|log-file|logfile|report)", _I)
_STASH_READS = {"list", "show"}


def fence(cmd: str, root: Path, also: tuple[Path, ...] = ()) -> str:
    """Why a subagent's shell command is refused, or "" to let it go on to the normal checks. root = the folder it
    works in; also = folders outside it that it may still write (its report folder). Reading outside is fine
    (`cat /other/file`); stepping outside to run things, or pointing a writer or an output flag outside, is not."""
    base = cwd = _real(root)
    extra = tuple(_real(a) for a in also)

    def out(t: str, at: Path) -> Path | None:
        """The real path of token t when it lies outside the fence, else None."""
        t = t.replace("\\", "/")
        q = pol.resolve_token(t, at)
        if q is None or _scratch(t, q, base) or pol.under(q, base) or any(pol.under(q, a) for a in extra):
            return None
        return q

    for _, w in _commands(cmd):
        head = _head(w)
        if head in _CDS:
            if len(w) > 1 and w[1] != "-":
                if q := out(w[1], cwd):
                    return (f"`{w[0]} {w[1]}` leaves your working folder ({q}). To read something outside, name it by "
                            "its full path instead")
                cwd = pol.resolve_token(w[1].replace("\\", "/"), cwd) or cwd
            continue
        dirs = _DIR_FLAGS.get(head, set())
        rest = w[1:]
        for i, x in enumerate(rest):
            if not x.startswith("-"):
                continue
            name, eq, val = x.partition("=")
            if not eq:
                val = rest[i + 1] if i + 1 < len(rest) and not rest[i + 1].startswith("-") else ""
                if not val and len(x) > 2 and x[:2] in dirs and not x.startswith("--"):
                    name, val = x[:2], x[2:]                      # -C/path glued together
            if not val or not (name in dirs or _OUT_FLAG.fullmatch(name)):
                continue
            if q := out(val, cwd):
                return f"`{head} {name} {val}` points outside your working folder ({q})"
        if head == "git":
            words, skip = [], False
            for x in rest:                                        # the subcommand: past git's own options
                if skip:
                    skip = False
                elif x in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"):
                    skip = True
                elif not x.startswith("-"):
                    words.append(x)
            if words[:1] == ["stash"] and not (len(words) > 1 and words[1] in _STASH_READS):
                return ("git stash is one list shared by every copy of the repository, so it would hide or move other "
                        "people's work. Commit on your branch instead")
    if why := _outside_writes(cmd, root, also):
        return why.replace("the project folder", "your working folder").removeprefix("this ")
    return ""


def _unquote(s: str) -> str:
    return s[1:-1] if len(s) > 1 and s[0] in "'\"" and s[-1] == s[0] else s


def _inline(cmd: str, root: Path) -> str:
    """A python/node one-liner (-c / -e) that posts data to a web address or writes somewhere outside the project."""
    m = _INLINE.search(cmd)
    if not m:
        return ""
    code = m[1]
    if _INLINE_SEND.search(code):
        hosts = _URL_HOST.findall(code)
        if not hosts:
            return "this code sends data to a web address it can't check"
        for h in hosts:
            if not _own_host(h):
                return f"this code sends data to {h}"
    if _INLINE_WRITE.search(code):
        base = _real(root)
        for t in pol.command_tokens(code):
            if "/" in t or t.startswith("~"):
                if _other_drive(t):
                    return f"this code changes files outside the project folder ({t})"
                q = pol.resolve_token(t, base)
                if q is not None and not _scratch(t, q, base) and not pol.under(q, base):
                    return f"this code changes files outside the project folder ({q})"
    return ""


def _connects(cmd: str, policy: pol.Policy) -> str:
    """Talking to a machine that isn't one of his own: ssh/scp/sftp/rsync to any other host, and the raw network tools
    (nc, telnet, ftp) always. His own boxes (cluster_hosts, the site.OWN_SSH_ALIASES aliases, the tailnet) run
    unasked; what the remote command reads or deletes is still checked as text by the other rules."""
    own = {h.rpartition("@")[2].lower() for h in policy.own_hosts} | _OWN_ALIASES
    for _, w in _commands(cmd):
        head = _head(w)
        hosts: list[str] = []
        if head in ("ssh", "plink", "mosh", "sftp", "ssh-copy-id"):
            args, skip = [], False
            for x in w[1:]:
                if skip:
                    skip = False
                elif re.fullmatch(r"-[iploJFLRDbcEeSWwPm]", x):   # option with a separate value
                    skip = True
                elif not x.startswith("-"):
                    args.append(x)
            hosts = args[:1]
        elif head in ("scp", "pscp") or (head == "rsync" and any(_REMOTE_ARG.match(x) for x in w[1:])):
            hosts = [x.split(":")[0] for x in w[1:] if _REMOTE_ARG.match(x)]
            if head != "rsync" and not hosts:
                continue                                   # a local copy: the outside-the-project check handles it
        elif head in _CONNECT:
            return "this connects to another machine"
        else:
            continue
        for h in hosts or [""]:
            h = h.strip("[]").rpartition("@")[2].lower()
            if not (h in own or _tailnet(h)):
                return f"this connects to {h or 'another machine'}, which isn't one of your own"
    return ""


def _tailnet(h: str) -> bool:
    m = re.fullmatch(r"100\.(\d+)\.\d+\.\d+", h)
    return bool(m and 64 <= int(m.group(1)) <= 127)


def _git_checkout_path(cmd: str, root: Path) -> str:
    """`git checkout somefile` (no --) overwrites the file with the committed one."""
    for _, w in _commands(cmd):
        if _head(w) == "git" and "checkout" in w[1:4]:
            rest = [x for x in w[w.index("checkout") + 1:] if not x.startswith("-")]
            if any((root / x).exists() for x in rest[:3] if len(x) < 260 and not re.search(r"[:*?<>|]", x)):
                return "this throws away uncommitted changes"
    return ""


def _is_secret(p: Path, policy: pol.Policy) -> bool:
    """policy.is_secret, minus things that only look like one: source files with `token` in the name, .env.example."""
    if not policy.is_secret(p):
        return False
    name = p.name.lower()
    if name.endswith((".example", ".sample", ".template", ".dist", ".tpl")):
        return False
    if p.suffix.lower() in _CODE_EXT:
        extra = policy.secret[len(pol.SECRET_PATTERNS):]
        return any(fnmatch.fnmatch(name, x.lower()) for x in extra) or any(
            part.lower() in pol.SECRET_DIRS or "vaultwarden" in part.lower() for part in p.parts)
    return True


def _secrets(cmd: str, root: Path, policy: pol.Policy) -> str:
    """A command line that names a secret file (.env, keys, tokens, the config's secret_patterns): it would read it."""
    base = _real(root)
    for t in pol.command_tokens(cmd):
        if not ("/" in t or t.startswith(("~", ".")) or re.search(r"[*?]", t) or _exists(base, t)):
            continue                                  # a bare word only counts when it is a file here (not `echo token`)
        q = pol.resolve_token(t, base)
        if q is None:
            continue
        found = [Path(g) for g in itertools.islice(glob.iglob(str(q)), 200)] if re.search(r"[*?]", t) else [q]
        for f in found:
            if _is_secret(f, policy):
                return f"this touches a secret file ({f.name}): keys or passwords could reach the model"
    return ""


def _exists(base: Path, t: str) -> bool:
    try:
        return (base / t).exists()
    except (OSError, ValueError):
        return False


def _sends(cmd: str) -> str:
    """Data sent to a host that isn't his own (his machines, the tailnet, this box): it leaves."""
    for seg in _segments(cmd):
        w = _words(seg)
        if w and _head(w) in _LOOKUP and _SUBST.search(seg):
            return "this looks up a name built from command output, which can carry data out"
        if not _SEND.search(seg):
            continue
        if not _SENDS_DATA.search(seg):
            if not _SUBST.search(seg):
                continue
            for h in _URL_HOST.findall(seg) or ["?"]:      # a GET can carry data too: https://host/$(cat file)
                if h == "?" or not _own_host(h):
                    return f"this sends command output to {h if h != '?' else 'a web address it can not check'}"
            continue
        hosts = _URL_HOST.findall(seg)
        if not hosts:
            return "this sends data to a web address it can't check"
        for h in hosts:
            if not _own_host(h):
                return f"this sends data to {h}"
    return ""


def _public_push(cmd: str, root: Path) -> str:
    """A git push whose remote isn't one of his own machines (the server is; GitHub isn't)."""
    for seg in _segments(cmd):
        w = _words(seg)
        if len(w) < 2 or Path(w[0]).name.lower().removesuffix(".exe") != "git" or "push" not in w[1:4]:
            continue
        rest = [x for x in w[w.index("push") + 1:] if not x.startswith("-")]
        name = rest[0] if rest else _git(root, "rev-parse", "--abbrev-ref", "@{u}").partition("/")[0]
        url = name if re.match(r"\w+://|[\w.-]+@", name) else _git(root, "remote", "get-url", "--push", name)
        host = re.sub(r"^\w+://|^[^@/]*@|[:/].*$", "", re.sub(r"^\w+://[^@/]*@", "", url))
        if not url or not _own_host(host):
            return f"this pushes to {host or 'a remote it can not check'}"
    return ""


def _git(root: Path, *a: str) -> str:
    try:
        r = subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True, timeout=5,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _own_host(h: str) -> bool:
    h = h.lower()
    if "." not in h or h.endswith((".ts.net", ".local", ".lan", ".home.arpa")) or h == "localhost":
        return True
    if re.fullmatch(r"(127|10)\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+", h):
        return True
    m = re.fullmatch(r"100\.(\d+)\.\d+\.\d+", h)             # the tailnet: 100.64.0.0/10
    return bool(m and 64 <= int(m.group(1)) <= 127)


def _segments(cmd: str) -> list[str]:
    return [s.strip() for s in re.split(r"&&|\|\||[;\n]|(?<!>)\|", cmd) if s.strip()]     # >| is a redirect, not a pipe


def _words(seg: str) -> list[str]:
    try:
        w = shlex.split(seg, posix=False)
    except ValueError:
        return []
    w = [x.strip("'\"") for x in w]
    while w and (re.fullmatch(r"\w+=.*", w[0]) or w[0] in ("sudo", "command", "&")):
        w = w[1:]
    return w


def _deletes_only_junk(cmd: str, root: Path, made=frozenset()) -> bool:
    """Every delete here is a plain local rm/del/Remove-Item of named paths, and each one is gone already, junk
    (temp, caches, build output), tracked by git with no uncommitted changes, or the model's own untracked scratch
    file inside the project. Anything it can't check: False."""
    for seg in _segments(cmd):
        if not _DELETE.search(seg):
            continue
        w = _words(seg)
        if not w or w[0].lower() not in ("rm", "rmdir", "del", "erase", "rd", "remove-item", "ri", "unlink"):
            return False
        cmd_style = w[0].lower() in ("del", "erase", "rd", "rmdir")        # their /s /q switches
        targets = [x for x in w[1:] if not x.startswith("-") and not (cmd_style and re.fullmatch(r"/[a-z]", x, _I))]
        if not targets or any(re.search(r"[*?\[$`%]", t) for t in targets):
            return False
        for t in targets:
            t = re.sub(r"^/([a-z])(/|$)", r"\1:/", t, flags=_I)           # Git Bash /c/... is C:/...
            q = Path(t).expanduser()
            if not _recoverable(q if q.is_absolute() else root / q, root, made):
                return False
    return True


def _recoverable(p: Path, root: Path, made=frozenset()) -> bool:
    try:
        p, root = p.resolve(), root.resolve()
    except OSError:
        return False
    if not p.exists():                       # can't be sure the shell sees the same path: ask
        return False
    if JUNK & set(p.parts):
        return True
    scratch = (Path(tempfile.gettempdir()).resolve(), Path("~/.autogod/tmp").expanduser().resolve())
    if not p.is_relative_to(root) and any(p.is_relative_to(s) for s in scratch):   # scratch, not a project in Temp
        return True
    where = p.parent if p.is_file() else p
    try:
        def git(*a: str) -> str:
            r = subprocess.run(["git", "-C", str(where), *a, "--", str(p)], capture_output=True, text=True, timeout=5,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return r.stdout if r.returncode == 0 else "?"
        tracked = git("ls-files").strip()
        if tracked not in ("", "?"):
            return git("status", "--porcelain", "--ignored") == ""
        # untracked file inside the project that is the model's own scratch (made this session, or named like it)
        return p.is_file() and p.is_relative_to(root) and (pol.norm(p) in made or bool(_SCRATCH_NAME.search(p.name)))
    except (OSError, subprocess.SubprocessError):
        return False


def _only_safe(cmd: str) -> bool:
    """Every part of the command only reads (or makes a folder or empty file), and nothing writes over a file."""
    if re.search(r"(^|[^>&2])>(?!>|&)\s*(?!/dev/null|nul\b)\S", cmd, _I):
        return False
    for seg in _segments(cmd):
        w = _words(seg)
        if not w:
            return False
        head = Path(w[0]).name.lower().removesuffix(".exe")
        if head == "find" and re.search(r"\s-(exec|ok|fprint)", seg):
            return False
        if head == "sed" and re.search(r"\s-i", seg):
            return False
        if head in SAFE and head != "sed":
            continue
        if not (head in _SAFE_SUB and len(w) > 1 and w[1] in _SAFE_SUB[head]):
            return False
    return True


@functools.lru_cache(maxsize=64)
def in_git(root: Path) -> bool:
    return any((d / ".git").exists() for d in (root, *root.parents))


# -- MCP tools ------------------------------------------------------------------------------------------------------

_MONEY = re.compile(r"\b(buy|pay|purchase|checkout|check out|place (your )?order|order now|subscribe|donate"
                    r"|add payment|complete (purchase|order)|confirm (and|&) pay|book now|rent)\b", _I)
_POSTS = re.compile(r"\b(send|post|publish|tweet|reply|comment|submit|upload|sign up|register|invite)\b", _I)
_GONE = re.compile(r"\b(delete|remove|unsubscribe|deactivate|close account|transfer|withdraw"
                   r"|cancel (my )?(subscription|order|account|membership))\b", _I)
_PRIVATE = re.compile(r"\b(password|passcode|pin|cvv|cvc|security code|card number|ssn|social security)\b", _I)
_GMAIL_SENDS = {"send_message", "send", "reply", "forward", "send_draft"}


def mcp(server: str, tool: str, args: dict, page: str) -> str | None:
    """Why this MCP call needs a yes; "" = run it; None = a server these rules don't know (mcp_link decides).
    page = the newest snapshot of the browser page, where a uid's button or field label is read."""
    s = server.lower()
    if "chrome" in s or "browser" in s or "playwright" in s:
        return _browser(tool, args, page)
    if "gmail" in s:
        return "this sends an email" if tool in _GMAIL_SENDS or tool.startswith("send") else ""
    if "desktop" in s or "windows" in s:
        return _desktop(tool, args)
    return None


# The desktop (Windows-MCP, Jack 2026-11-30: "we need to add real desktop control with screenshots and stuff"). Looking
# runs freely; anything that moves the mouse, types, or opens an app asks, and "allow for this session" in the ask lets
# the rest of the chat run (the ask is per server). The server's own consent countdown still shows before it takes over.
_DESKTOP_LOOKS = {"Screenshot", "Snapshot", "DisplayInventory", "ControlStatus", "Wait", "WaitFor",
                  "screenshot"}   # the laptop's Linux desktop server (GNOME/Wayland, uinput); its other tools all act


def _desktop(tool: str, args: dict) -> str:
    if tool in _DESKTOP_LOOKS or (tool == "Clipboard" and str(args.get("mode") or "get").lower() == "get"):
        return ""
    if tool == "App":
        return "this opens, moves or switches an app on your screen"
    return "this uses your mouse and keyboard"


def _browser(tool: str, args: dict, page: str) -> str:
    if tool == "upload_file":
        return "this uploads a file from this computer to a website"
    if tool == "click":
        label = _label(page, args.get("uid"))
        for rx, why in ((_MONEY, "this may spend money"), (_POSTS, "this sends or posts something"),
                        (_GONE, "this may delete or cancel something")):
            if rx.search(label):
                return f"clicks {label[:60]}: {why}"
    if tool in ("fill", "fill_form"):
        uids = [args.get("uid")] + [e.get("uid") for e in args.get("elements") or [] if isinstance(e, dict)]
        if any(_PRIVATE.search(_label(page, u)) for u in uids if u):
            return "this types into a password or payment field"
    return ""


def _label(page: str, uid) -> str:
    """The rest of the snapshot line for this uid (role and name), "" when it isn't there."""
    if not uid or not page:
        return ""
    m = re.search(rf"uid={re.escape(str(uid))}\s+(.*)", page)
    return m.group(1).strip() if m else ""
