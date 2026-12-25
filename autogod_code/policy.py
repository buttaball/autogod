"""What the tools may touch.

Three layers, checked before every tool runs:
  1. Blocked: configured private folders and all image/video files. Refused outright, no prompt,
     no approval can override. Searches and listings skip them silently. One narrow exception: the look
     tool (and @file.png in a prompt) may open png/jpg/gif/webp/bmp that really sit inside the launch
     folder (symlinks resolved) and never under a blocked folder; see image_refusal.
  2. Secret: key / token / .env style files. Reading one always asks first, with a warning.
  3. Outside project: write/edit outside the launch folder always asks, with a warning, even if
     write/edit were allowed for the session.
  4. Runs by itself: a file that makes programs run later with nobody typing a command (git hooks and config, login and
     shell start files, autostart entries), and AUTOGOD's own settings folder (what it may do, what it starts). A
     change to one always asks, inside the project too: the desktop app opens in the home folder, so there the
     "project" holds all of them. See Policy.autorun.

Names are compared the way the file systems AUTOGOD runs on compare them: case and Unicode form ignored for the
blocked folders (macOS and Windows fold both), and a trailing dot or space or an NTFS stream suffix (`.env::$DATA`,
`.git.`) dropped before a name is matched, because Windows opens the plain file for those.
"""
from __future__ import annotations

import fnmatch
import os
import re
import unicodedata
from pathlib import Path

from . import problems

MEDIA_EXT = {
    # images
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif", ".avif",
    ".jfif", ".ico", ".psd", ".raw", ".cr2", ".nef", ".dng", ".exr", ".tga",
    # video
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".wmv", ".flv", ".mpg", ".mpeg", ".3gp",
}
# .ts is two things: TypeScript source, and an MPEG transport stream (a video). Listed with the videos, every
# TypeScript file was refused for every tool as "a video" and left out of grep. Told apart by what is in the file.
TS_EXT = ".ts"


def _is_media(p: Path) -> bool:
    ext = p.suffix.lower()
    if ext != TS_EXT:
        return ext in MEDIA_EXT
    try:                                 # a transport stream is 188-byte packets, each starting with 0x47
        with open(p, "rb") as f:
            head = f.read(377)
    except OSError:
        return False                     # not there yet (a new source file being written), or not readable here
    return len(head) > 188 and head[0] == 0x47 and head[188] == 0x47 and (len(head) < 377 or head[376] == 0x47)
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}   # the only media the look tool may open
# what they attach in the app (the + button, a paste): the page's upload route writes here and nothing else does, so a
# picture in it is one they handed over themselves, and the look tool may open it wherever the chat was started
UPLOADS = Path(os.environ.get("AUTOGOD_HOME") or (Path.home() / ".autogod")) / "uploads"
SECRET_PATTERNS = [
    ".env", ".env.*", "*.env", "*.key", "*.pem", "*.p12", "*.pfx", "*.kdbx", "id_rsa*", "id_ed25519*",
    "id_ecdsa*", "id_dsa*", "*token*", ".netrc", "credentials*", "*.secret", "*secrets*",
    ".git-credentials", ".npmrc", ".pypirc", ".pgpass", ".bash_history", ".zsh_history", "authorized_keys",
    "kubeconfig", "*.tfstate", "*.tfstate.*", "application_default_credentials.json", "service-account*.json",
    # browser profiles: saved passwords, cookies and the key that unlocks them
    "login data", "login data for account", "cookies", "cookies.sqlite*", "cookies.txt", "logins.json", "key3.db",
    "key4.db", "signons.sqlite", "local state", "web data", "*.keyring", "*.keystore", "*.jks", ".htpasswd",
    # direnv's env file and every shell's or REPL's history (typed passwords and tokens land there)
    ".envrc", "*_history", ".histfile",
]
def _public_ssh(p: Path, names: set[str]) -> bool:
    """A public key (*.pub) anywhere, or ~/.ssh's config and known_hosts: no keys or passwords in them, and auto mode
    refused them as secrets. The private keys beside them stay secret."""
    if any(n.endswith(".pub") for n in names):
        return True
    return p.parent.name.lower() == ".ssh" and bool(names & {"config", "known_hosts", "known_hosts.old"})


SECRET_DIRS = {"vaultwarden", ".ssh", ".gnupg", ".kube", ".aws", ".azure", ".docker", ".password-store", "keyrings"}
# app logins kept in files with ordinary names (gh's hosts.yml holds the GitHub token); matched on the end of the path
SECRET_TAILS = ("/.config/gh/hosts.yml", "/.config/hub", "/.config/rclone/rclone.conf", "/.codex/auth.json",
                "/.config/gcloud/", "/.config/github-copilot/", "/.local/share/keyrings/", "/.netrc")
# Files and folders under the home folder that run programs by themselves (Policy.autorun): at login, in every new
# shell, on every git command. Lower case, / separated, relative to home; a trailing / means everything inside.
AUTORUN_HOME = (
    ".bashrc", ".bash_profile", ".bash_login", ".bash_logout", ".profile", ".zshrc", ".zprofile", ".zshenv", ".zlogin",
    ".zlogout", ".kshrc", ".mkshrc", ".cshrc", ".tcshrc", ".login", ".xprofile", ".xinitrc", ".xsession",
    ".xsessionrc", ".pam_environment", ".gitconfig", ".bashrc.d/", ".config/git/config", ".config/fish/config.fish",
    ".config/fish/conf.d/", ".config/autostart/", ".config/systemd/user/", ".config/environment.d/",
    ".config/powershell/", "library/launchagents/", "documents/powershell/", "documents/windowspowershell/",
    "appdata/roaming/microsoft/windows/start menu/programs/startup/")
# what may be written inside AUTOGOD's own folder unasked: scratch files, job logs and a subagent's report, its worktrees
AUTOGOD_FREE = ("tmp", "jobs", "worktrees")
SEGMENT = "@@seg:"     # marks a needle that is only a folder name, matched as a path segment
GENERIC_NAMES = {"outputs", "output", "prompts", "images", "data", "app", "root", "auto", "videos"}


def _unresolved(p: Path | str, e: BaseException) -> None:
    """A path's real location could not be worked out. Nothing is dropped: the path as written still counts (a
    blocked one stays blocked), and the user is told once."""
    problems.warn(f"Could not resolve {p} ({e}); the path as written is used instead, and a blocked one stays blocked.",
                  f"policy {p}")


def norm(p: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


_DRIVE = re.compile(r"[A-Za-z]:[\\/]?")


def clean_name(part: str) -> str:
    """One path name as Windows opens it: an NTFS stream suffix (`.env::$DATA`, `x:stream`) and trailing dots and
    spaces (`.git.`, `.env `) dropped, Unicode in one form, lower case. Only for matching rules, never for opening."""
    if ":" in part and not _DRIVE.fullmatch(part):
        part = part.split(":", 1)[0]
    part = part.rstrip(" .") or part                      # . and .. stay what they are
    return unicodedata.normalize("NFC", part).casefold()


def fold(p: Path | str) -> str:
    """A whole path in clean_name form, / separated: two spellings of one place on macOS or Windows fold the same."""
    s = "/".join(clean_name(x).replace("\\", "/") for x in Path(os.path.normpath(str(p))).parts)
    return re.sub(r"/{2,}", "/", s)


def under_folded(p: Path | str, root: Path | str) -> bool:
    a, b = fold(p), fold(root).rstrip("/")
    return a == b or a.startswith(b + "/")


def resolve(path: str, cwd: Path) -> Path:
    p = Path(os.path.expandvars(os.path.expanduser(path or ".")))
    if not p.is_absolute():
        p = cwd / p
    try:
        return Path(os.path.realpath(p))  # follows symlinks and junctions so they can't dodge the block list
    except OSError as e:
        _unresolved(p, e)
        return Path(os.path.abspath(p))


_TOKEN_SPLIT = re.compile(r"""[\s'"`=(),;|<>&{}\[\]]+""")
_QUOTED = re.compile(r"""(['"])([^'"]*[/~][^'"]*)\1""")


def command_tokens(cmd: str) -> list[str]:
    """Everything in a shell line that could be a path: words, quoted paths with spaces, paths inside quoted code.
    Backslashes become slashes; flags and URLs are left out. Best effort: a shell can always build a path at run time."""
    c = re.sub(r"(?<!:)/{2,}", "/", cmd.replace("\\", "/"))
    raw = _TOKEN_SPLIT.split(c) + [m[2].strip() for m in _QUOTED.finditer(c) if " " in m[2]]
    out: list[str] = []
    for t in raw:
        if t and not t.startswith("-") and "://" not in t and len(t) < 400 and not re.fullmatch(r"/[a-z]", t, re.I) \
                and t not in out:
            out.append(t)
    return out


def resolve_token(tok: str, cwd: Path) -> Path | None:
    """A command-line token as a real path (None when it can't be one). Git Bash /c/x and WSL /mnt/c/x mean C:/x."""
    if os.name == "nt":
        m = re.match(r"^/(?:mnt/)?([a-z])(/.+)$", tok, re.I)
        if m:
            tok = f"{m[1]}:{m[2]}"
    try:
        return resolve(tok, cwd)
    except (OSError, ValueError):
        return None


def under(p: Path, root: Path) -> bool:
    a, b = norm(p), norm(root)
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def code_root() -> Path:
    """AUTOGOD's own code, for a fix chat's hard block. The autogod_code package folder; when its parent is a git checkout holding it, the whole
    checkout, so a fix chat cannot edit the tests, the server or the docs beside it either. Symlinks followed."""
    pkg = Path(os.path.realpath(Path(__file__).parent))
    return pkg.parent if (pkg.parent / ".git").exists() else pkg


def autorun(p: Path) -> str:
    """The warning for a change to p that makes programs run later by themselves, or changes AUTOGOD's own
    settings; "" for an ordinary file. Asked wherever p is, the project included (rule 4 above). p is already
    resolved (symlinks followed)."""
    if any(".git" in (x.lower(), clean_name(x)) for x in p.parts):
        return "GIT HOOKS/CONFIG"            # hooks and config run programs on the next git command
    own = Path(os.environ.get("AUTOGOD_HOME") or (Path.home() / ".autogod"))
    for h in {own, Path(os.path.realpath(own))}:
        if under_folded(p, h):
            rel = fold(p)[len(fold(h).rstrip("/")) + 1:]
            if rel.split("/", 1)[0] not in AUTOGOD_FREE:
                return "AUTOGOD SETTINGS"    # config.yaml (approvals, MCP servers it starts), automations, its rg...
            return ""
    home = Path(os.path.realpath(Path.home()))
    if under_folded(p, home):
        rel = fold(p)[len(fold(home).rstrip("/")) + 1:]
        if any(rel == t.rstrip("/") or (t.endswith("/") and rel.startswith(t)) for t in AUTORUN_HOME):
            return "RUNS BY ITSELF"          # login and shell start files, autostart, global git config
    return ""


class Policy:
    def __init__(self, blocked: list[Path], extra_secret: list[str], project: Path, own_hosts: list[str] | tuple = ()):
        self.own_hosts = list(own_hosts)     # cluster_hosts: their own boxes, which ssh/scp may reach unasked
        self._base = list(blocked)
        self.secret = SECRET_PATTERNS + list(extra_secret)
        self.project = project
        self.blocked = []
        for b in self._base:
            self.blocked.append(Path(os.path.abspath(b)))
            try:
                rb = Path(os.path.realpath(b))
                if norm(rb) != norm(b):
                    self.blocked.append(rb)
            except OSError as e:
                _unresolved(b, e)             # the abspath is already in the list above
        self._cmd_needles = self._needles()
        self._folded = [fold(b) for b in self.blocked]

    # -- path checks -------------------------------------------------------------------------
    def blocked_dir(self, p: Path) -> bool:
        try:
            rp = Path(os.path.realpath(p))
        except OSError as e:
            _unresolved(p, e)
            rp = p
        if any(under(p, b) or under(rp, b) for b in self.blocked):
            return True
        if not self._folded:
            return False
        fp, frp = fold(p), fold(rp)       # the same folder spelled in another case or Unicode form (macOS, Windows)
        return any(x == b or x.startswith(b.rstrip("/") + "/") for b in self._folded for x in (fp, frp))

    def blocked_file(self, p: Path) -> bool:
        try:
            rp = Path(os.path.realpath(p))
        except OSError as e:
            _unresolved(p, e)
            rp = p
        return self.blocked_dir(p) or _is_media(p) or (rp != p and _is_media(rp))

    def why_blocked(self, p: Path) -> str:
        if self.blocked_dir(p):
            return "that folder is private and blocked for every tool"
        return "image and video files are blocked for every tool"

    def image_refusal(self, p: Path) -> str:
        """Why the look tool may not open `p` (already resolved, symlinks followed); "" = allowed. Every other tool
        still goes through blocked_file, which refuses all images."""
        if self.blocked_dir(p):
            return "that folder is private and blocked for every tool"
        if p.suffix.lower() not in IMAGE_EXT:
            return "only png, jpg, gif, webp and bmp images can be looked at; other media files are blocked"
        try:
            home = Path(os.path.realpath(self.project))
        except OSError as e:
            _unresolved(self.project, e)
            home = self.project
        if not under(p, home) and not under(p, UPLOADS):
            return "images outside the folder AUTOGOD was opened in are blocked"
        return ""

    def is_secret(self, p: Path) -> bool:
        names = {p.name.lower(), clean_name(p.name)}       # as written, and as Windows opens it (.env::$DATA, .env.)
        if _public_ssh(p, names):
            return False
        if any(fnmatch.fnmatch(n, pat.lower()) for pat in self.secret for n in names):
            return True
        for part in p.parts:
            for x in (part.lower(), clean_name(part)):
                if x in SECRET_DIRS or "vaultwarden" in x:
                    return True
        for tail in (str(p).replace("\\", "/").lower(), fold(p)):
            if any(tail.endswith(t) or (t.endswith("/") and t in tail + "/") for t in SECRET_TAILS):
                return True
        keys = Path(os.environ.get("AUTOGOD_HOME") or (Path.home() / ".autogod")) / "keys"     # the model servers' keys
        return under(p, keys)

    def outside(self, p: Path) -> bool:
        return not under(p, self.project)

    def autorun(self, p: Path) -> str:
        return autorun(p)

    # -- command check (best effort: a shell can always build a path at run time) -------------
    def _needles(self) -> list[str]:
        out = set()
        for b in self.blocked:
            s = str(b).replace("\\", "/").lower().rstrip("/")
            out.add(s)
            m = re.match(r"^([a-z]):/(.*)$", s)
            if m:  # D:/x -> /d/x (Git Bash), /mnt/d/x (WSL), d:x
                out.update({f"/{m[1]}/{m[2]}", f"/mnt/{m[1]}/{m[2]}"})
            last = Path(s).name
            if last and last not in GENERIC_NAMES and len(last) >= 5:
                out.add(SEGMENT + last)     # short needle: only counts as a whole path segment (see command_blocked)
        return sorted(out, key=len, reverse=True)

    def command_blocked(self, cmd: str) -> str:
        c = cmd.replace("\\", "/").lower()
        c = re.sub(r"/+", "/", c)
        for n in self._cmd_needles:
            if n.startswith(SEGMENT):
                # a bare folder name only counts after a path separator, with a word boundary at the end
                name = re.escape(n[len(SEGMENT):])
                if re.search(r"/" + name + r"(?![\w-])", c) or re.search(r"(?:^|[\s\"'=])" + name + r"(?:/|\s*[;&|])", c):
                    return n[len(SEGMENT):]
            elif n in c:
                return n
        if self.blocked:       # paths built with .., ~, symlinks or a relative name are caught by where they land
            for t in command_tokens(cmd):
                p = resolve_token(t, self.project)
                if p is not None and self.blocked_dir(p):
                    return t
        return ""
