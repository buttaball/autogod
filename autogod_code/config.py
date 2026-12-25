"""Config and private storage.

Everything personal (seat addresses, the memory folder, private folders to block) lives in
~/.autogod/config.yaml, never in this repo. The folder is created private: 700 / 600 on Linux and
macOS; on Windows it sits in the user profile, whose default ACLs are already per-user, and we
never widen them.
"""
from __future__ import annotations

import ipaddress
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from . import catalog, problems, site
from .site import POOL_PORT

HOME = Path(os.environ.get("AUTOGOD_HOME") or (Path.home() / ".autogod"))
CONFIG = Path(os.environ["AUTOGOD_CONFIG"]) if os.environ.get("AUTOGOD_CONFIG") else HOME / "config.yaml"
SESSIONS = HOME / "sessions"
KEYS = CONFIG.parent / "keys"   # API keys, one file per seat (<seat-id>.key); the config only holds the path

DEFAULT_YAML = """\
# autogod-code config. The seat addresses below are the ONLY network traffic this program makes
# (the update commands near the end are run by you, not by the program: it opens no connection to update).
# A seat address must be localhost, a Tailscale 100.64.0.0/10 address, or a bare / MagicDNS
# (*.ts.net) tailnet host name. Anything else is refused unless the seat says allow_remote: true.

default_seat: local

seats:
  local:
    label: "Local"
    url: "http://127.0.0.1:8080/v1"
    # may_wake: false means a sleeping or unloaded server is shown as DOWN and never woken
    # (a request to a sleeping llama-server router would load the model onto that GPU).
    may_wake: false
    # model: "qwen3:8b"   # which model to ask for, when the server holds several (Ollama, LM Studio); "" = its first
    # context: 32768      # its context window, when the server doesn't say (Ollama); match the server's own setting
    # start_command: ["~/my-model/start.sh"]   # AUTOGOD starts the server on the first message and stops it
    # idle_stop_minutes: 10                     # after this long with no request (0 = only when AUTOGOD closes)
    # autogod_pool: true  # only for the AUTOGOD pool: the system prompt goes as two messages (others get one)

# Folder holding SOUL.md, MEMORY.md and CODING.md (the system prompt). Read fresh every turn.
# Your own guides go in a guides/ folder inside it (name.md, or a folder with index.md and pages).
memory_dir: "~/AUTOGOD"
# The notes vault (open it in Obsidian). A fresh install uses the same folder for both.
vault_dir: "~/AUTOGOD"

# Folders no tool may ever read, list, search, write or run commands against. No approval overrides.
blocked_paths: []

# Extra secret-file name patterns (added to the built-in list); reading one always asks first.
secret_patterns: []

max_tokens: 65536
bash_timeout: 1800
compact_keep_turns: 2
# An auto compact keeps whole recent turns up to this many tokens (at least compact_keep_turns of them), and the summary
# request may write up to compact_max_tokens.
compact_keep_tokens: 12000
# The summary's own reply budget. Thinking counts against it: 3000 ran out mid-thinking on 11 of 23 first tries
# (compact torture, 2026-11-14), which cost a second full request for the same notes. It is a cap, not a cost, so the
# only thing a bigger one takes is window room in the size check (room = context - this - margin).
compact_max_tokens: 6000
context_warn: 0.8
# Compact by itself once the context is this full (0.8 = 80%), before the next request; 0 = only when you type /compact.
auto_compact: 0.8

# Your name for the greeting and chat notes.
name: ""

# Chats whose title, folder or first message holds any of these (case-insensitive) stay out of the new-chat
# screen's LOOSE ENDS and NEW PROJECTS suggestions.
welcome_skip: []

# Screen motion: full, lite (fewer frames) or off.
effects: lite

# The big AUTOGOD logo at the top; false = one plain line. Clicking the logo flips this.
banner: true

# After each reply: a guess at your next message as grey text in the input (Tab takes it). One quick extra
# request on the chat's own card while you read. Autocomplete (the rest of what you are typing) is separate.
predict: true

# After a few turns of real work, AUTOGOD may offer up to 3 short lines worth keeping in MEMORY.md as a small
# card with yes / no on each line; nothing is saved without your yes. Usually it offers nothing. One quick extra
# request while you read; it is dropped the moment you type.
memory_suggest: true

# How-to guides AUTOGOD writes for itself after a turn that took real work (5+ tool calls, a dead end and then
# the way that worked, or one you corrected). They are procedures it worked out, never facts about you, and they live in
# ~/.autogod/guides/learned/ (your guides/ folder in memory_dir is yours, nothing writes there). Every save keeps
# the version it replaced: /guides lists them, /guides undo puts the last one back. The look back is one hidden request
# in the same chat on the same seat (it asks only when nobody else is on it, and never shows).
learn: true

# After this many seconds with no key or click (and nothing running), AUTOGOD writes a short "where you left
# off" note and shows it above the right end of the chat bar; any key or click clears it, and it shows again
# when you resume the conversation. One quick extra request, and only if the server is already up. 0 = never.
recap_after: 300

# The update command (/update, and the UPDATES part of /settings). update_command is a local command run on THIS
# machine, with no shell, in the folder this copy lives in, to bring this copy up to date: a plain command line, or a
# YAML list. Empty = the default: a copy the one-line installer made runs the installer again (Linux and macOS);
# anything else has nothing to run, and /update says how to update by hand.
# update_check_command (optional) prints the newest version id; when it differs from this copy's id, /settings says
# "update ready". It is checked once at start, in the background.
# The program itself opens no connection for updates. It only runs these two commands, which may use ssh or git;
# the seat addresses above stay the only network traffic the program makes.
update_command: ""
update_check_command: ""

# A pool card this machine can lend (SETTINGS > POOL in the drawer): a local command, run with no shell, that takes
# on, off or status after it and prints on, starting or off. Empty = no switch. The pool itself never wakes the card.
pool_card_command: ""

# tool_style: qwen   # qwen = Qwen Code's names (the default); classic = AUTOGOD's own tool names (read_file, edit, run_shell_command...)

# Claude, Codex and Gemini models appear by themselves once their CLI is installed and logged in (/model lists them).
# effort: high        # one setting for all of them (/effort); low, medium, high, xhigh, max, ultra. Local models have none
# favorites: [opus]   # the seat ids shift+tab cycles through (/model, key f, toggles one); unset = local seats plus opus
# engines:            # add or change a model: same id = override those fields, new id = added
#   - {id: my-model, provider: claude, label: "MY MODEL", model: claude-my-model, efforts: [low, high]}
# A seat can have its own tool_style (qwen | classic) so switching seats switches the tool language.

# The agent tool: the brain hands a job to a helper on this seat, which works in the same folder (or, with
# git_copy, in its own git worktree in ~/.autogod/worktrees on a branch agent/N) and reports back. The defaults:
# subagents:
#   seat: ""          # empty = the seat you are on (the pool); name a seat id only to pin helpers elsewhere
#   max: 8            # running or waiting at once; a 9th is refused, not queued
#   max_working_minutes: 0    # minutes of WORKING time per agent (time parked in line does not count); 0 = no limit (the default)
#   max_rounds: 0     # model replies per agent; 0 = no limit
"""

MEMORY_FILES = (("SOUL", "SOUL.md", 6000), ("MEMORY", "MEMORY.md", 24000), ("CODING", "CODING.md", 6000))


def make_private(p: Path, is_dir: bool) -> None:
    """chmod 700 / 600 on POSIX. Windows: leave the profile's per-user ACLs alone."""
    if os.name == "posix":
        try:
            os.chmod(p, 0o700 if is_dir else 0o600)
        except OSError:
            pass


def ensure_home() -> None:
    for d in (HOME, SESSIONS):
        d.mkdir(parents=True, exist_ok=True)
        make_private(d, True)
    CONFIG.parent.mkdir(parents=True, exist_ok=True)   # AUTOGOD_CONFIG may live elsewhere
    if not CONFIG.exists():
        CONFIG.write_text(first_yaml(), encoding="utf-8")
        vault = expand("~/AUTOGOD")   # brand-new install only: starter vault if that folder is not there yet
        if not vault.exists():
            try:
                from .starter_vault import make
                make(vault, "")
            except OSError:
                pass
    make_private(CONFIG, False)


LLAMA_URL, OLLAMA_URL = "http://127.0.0.1:8080/v1", "http://127.0.0.1:11434/v1"


def _answers(url: str, timeout: float = 0.4) -> bool:
    """A model server on this machine answers GET {url}/models (loopback only, a fraction of a second)."""
    import urllib.request
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # never through a proxy
        with opener.open(url + "/models", timeout=timeout) as r:
            return r.status == 200
    except Exception:       # noqa: BLE001 - refused, timed out, not HTTP: nothing there
        return False


def first_yaml() -> str:
    """The config a brand-new install starts with. The seat points at llama-server's default port; when nothing is
    there but Ollama is running on its own port, the seat points at Ollama instead, so the first screen is not DOWN."""
    if _answers(LLAMA_URL) or not _answers(OLLAMA_URL):
        return DEFAULT_YAML
    return DEFAULT_YAML.replace('label: "Local"', 'label: "Ollama"', 1).replace(f'url: "{LLAMA_URL}"', f'url: "{OLLAMA_URL}"', 1)


def expand(p: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(str(p))))


class SeatRefused(ValueError):
    pass


def check_address(url: str, allow_remote: bool) -> None:
    """Privacy gate: only loopback, Tailscale CGNAT addresses and tailnet host names, unless the
    config explicitly says allow_remote: true for that seat."""
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise SeatRefused(f"not an http address: {url}")
    if allow_remote:
        return
    host = u.hostname.lower()
    if host == "localhost":
        return
    refused = SeatRefused(f"{host} is not a local or tailnet address (set allow_remote: true to permit it)")
    # a host that is only a number (3232235777, 0xC0A80101, 0300...) is an IPv4 address to the system that connects,
    # written without dots: read as "a bare tailnet name" it went through the gate to any address at all
    num = None
    if re.fullmatch(r"0x[0-9a-f]+|[0-9]+", host):
        num = int(host, 16 if host.startswith("0x") else 8 if re.fullmatch("0[0-7]+", host) else 10)
        if num >= 2 ** 32:
            raise refused
    try:
        ip = ipaddress.ip_address(host) if num is None else ipaddress.IPv4Address(num)
    except ValueError:
        if "." not in host or host.endswith(".ts.net"):
            return  # bare tailnet name (MagicDNS) or a *.ts.net name
        raise refused
    if ip.is_loopback or ip in ipaddress.ip_network("100.64.0.0/10"):
        return
    raise refused


# The free-card route: the seat id of
# the pool's own address, no /card/ in it. Not a chat seat: chats are pinned to one card (site.POOL_CARDS) and wait in
# that card's line. Subagents and the new-chat welcome go here, and the pool places each one once on a free card (else
# the shortest line) where it stays. Hidden from every seat list and from shift+tab.
FREE = "pool"


@dataclass
class Seat:
    id: str
    label: str
    url: str
    may_wake: bool = False
    allow_remote: bool = False
    api_key_file: str = ""
    vision: bool = False  # the server accepts images; only then are images ever sent to it
    error: str = ""  # set when the address is refused
    # An engine seat runs a vendor's own CLI (catalog.py) instead of a server: provider is claude | codex | gemini,
    # model is the argument that CLI takes, efforts the levels it allows. A local seat has provider "local" and none of these.
    provider: str = "local"
    model: str = ""
    context: int = 0      # the model's context window in tokens, for servers that don't report it (Ollama); 0 = ask it
    efforts: tuple = ()
    tool_style: str = ""   # "" = follow the global tool_style; qwen | classic = this seat's own tool language (local seats only)
    # A local server AUTOGOD starts itself on the first message and stops when idle (starter.py); () = it runs on its own.
    start_command: tuple = ()
    idle_stop_minutes: float = 10.0   # with a start_command: stop it after this long with no request; 0 = only on exit
    autogod_pool: bool | None = None  # config `autogod_pool:`: the seat is the AUTOGOD pool (or is not); None = not said (through_pool)

    @property
    def root(self) -> str:
        u = self.url.rstrip("/")
        return u[:-3] if u.endswith("/v1") else u


def through_pool(seat: Seat) -> bool:
    """Does a chat on this seat go through the AUTOGOD pool (autogod_pool.py in the autogod-pool repo)? Only then does Agent.payload send
    the system prompt as two messages (the pool pins the first on the card); Ollama, llama-server and LM Studio
    templates can refuse a second system message ("System message must be at the beginning"). The seat's own
    `autogod_pool: true/false` decides when it is set; unset, a seat on this setup's pool port (site.POOL_PORT, 0 in
    the public build) is the pool. Anything else is a server we know nothing about: False, one system message."""
    if seat.autogod_pool is not None:
        return seat.autogod_pool
    u = urlparse(seat.url)
    if u.path.startswith("/api/relay/card/"):       # a guest PC: the site's relay hands every request to the pool
        return True
    return bool(POOL_PORT) and u.port == POOL_PORT


@dataclass
class Subagents:
    """The `subagents:` block: where the agent tool's helpers run and how far each may go."""
    seat: str = ""           # "" = the parent's own seat (the pool); a seat id pins helpers there, and if it is down the job fails with a plain reason
    max: int = 8             # running or waiting at once; one more is refused, never queued (3 to 4 is the sweet spot)
    max_rounds: int = 0      # model replies per subagent before it is stopped; 0 = no limit
    max_working_minutes: float = 0    # time the seat spent on its requests; time parked in line does not count; 0 = no limit

    @property
    def max_minutes(self) -> float:      # the old name of max_working_minutes
        return self.max_working_minutes


@dataclass
class Config:
    seats: dict[str, Seat] = field(default_factory=dict)
    default_seat: str = ""
    memory_dir: Path = Path(".")
    blocked_paths: list[Path] = field(default_factory=list)
    secret_patterns: list[str] = field(default_factory=list)
    max_tokens: int = 65536
    bash_timeout: int = 1800      # hard cap (s) on a command the model waits on, background included: kills real hangs only
    bg_after: int = 30      # seconds a waited command or tool runs before it moves to the background
    compact_keep_turns: int = 2   # the fewest real user turns an auto compact leaves word for word
    compact_keep_tokens: int = 12000   # recent turns are kept whole up to this many tokens (estimate)
    compact_max_tokens: int = 6000   # the summary request's own reply budget (thinking counts against it; 3000 ran out
                                     # on 11 of 23 first tries, measured)
    context_warn: float = 0.8
    auto_compact: float = 0.8   # squash older turns by itself past this share of the context; 0 = off
    shell: str = ""
    tool_style: str = "qwen"   # qwen | classic (Qwen Code tool names, XML call examples; see qwenstyle.py); a seat's own tool_style wins
    effort: str = catalog.DEFAULT_EFFORT   # one setting for every engine model (/effort); local models have none
    favorites: list | None = None   # seat ids shift+tab cycles through; None = never set (local seats plus opus)
    effects: str = "lite"   # full | lite | off (screen motion)
    banner: bool = True     # the big logo at the top; False = one plain line (a click on it flips this)
    walkup: bool = False   # a screen anyone can walk up to: private chats, no slash commands, a privacy rule (walkup.py)
    banner_pin: bool = False  # keep the logo up during a chat too (it normally fades with the welcome); for a shared screen
    memory_suggest: bool = True   # offer lasting facts for MEMORY.md after a few turns of work (yes / no each)
    learn: bool = True   # write a how-to guide for itself after a turn that took real work (learn.py)
    speak_url: str = ""     # talk back: read finished answers aloud via a Kokoro-style server (POST .../v1/audio/speech); "" = off
    speak_voice: str = ""   # that server's voice name; "" = its default
    speaker_device: str = ""  # where talk back plays: a sounddevice device name (part of it is enough) or number; "" = the system default
    mic_device: str = ""      # which mic hold-space voice reads, same form; "" = the system default
    eye_events: str = ""      # the rack camera: rackeye's events.jsonl; a walk-in greeting shows in the chat, then the mic listens hands-free (ui/eyewatch.py); "" = off
    voice_server: str = ""  # hold-space talk: a Kyutai speech server (socket path or host:port); "" = find one (voice.py)
    autocomplete_server: str = ""  # grey guess at the rest of what they are typing: a server (http://host:port, POST /complete); "" = off
    predict: bool = True    # grey guess at the next message in the empty input (always on, no tl;dr: the user)
    done_ping: bool = True          # flash the taskbar + one soft sound when a long turn ends and you are in another window
    done_ping_after_s: float = 20   # only turns at least this many seconds long
    done_sound: str = "SystemNotification"   # a Windows sound alias, or the path of a .wav
    done_ping_in_games: bool = False         # stay silent while a full-screen game or app is in front
    telegram: bool = False          # pings to the user's phone: plan started, long turn done or failed, waiting on them, a loop
    core_url: str = ""            # the AUTOGOD core: pings go out through its POST /text; empty = no core
    core_token_file: str = "~/.config/autogod/core.token"  # the core's API token (config: core.url, core.token_file)
    telegram_approvals: bool = True  # permission asks also go to the phone with 👍/👎 buttons (needs telegram and the core); first answer wins
    telegram_after_s: float = 120   # a turn at least this long pings when it ends
    mcp_servers: dict = field(default_factory=dict)   # name -> {command, tools, trust}: see mcp_link.py
    recap_after: int = 300  # idle seconds before the "where you left off" recap; 0 = off
    fresh_after: int = 0    # idle seconds before it starts a new chat by itself (a shared screen: the next person gets a clean one); 0 = off
    bypass_permissions: bool = False   # nothing asks for approval, every rule's ask included
    auto_judge: bool = False  # auto mode: the chat's local model may pass a stopped command they asked for (autojudge.py)
    auto_mode: bool = True    # low-risk asks run, the rest ask; refused while they are away (tools._auto; the user)
    voice_asks: str = site.VOICE_ASKS  # /voice on their screen: "money" = only a press that pays asks them, "all" = sends and deletes they didn't name too
    hide_secrets: bool = True  # secret-shaped text in AUTOGOD's tool output is hidden before a cloud model sees it (redact.py)
    web_search: bool = False   # the web_search tool may reach the internet (the one non-seat network call)
    searxng_url: str = ""      # optional own SearXNG for web_search; empty = DuckDuckGo's HTML page
    home_token_file: str = ""   # home tool: the Alexa refresh token file (config home.token_file); empty = no home tool
    home_room: str = ""         # home tool: the room "the lights" means (config home.room)
    vault_dir: Path = Path("~/AUTOGOD")   # what vault_search reads
    brain_search_url: str = ""          # brain-embed (hybrid search over the brain notes); empty = vault scan only
    name: str = ""          # optional: "Welcome back, <name>." on the new-chat screen; "you" in notes when empty
    full_name: str = ""     # optional: the banner's name line (falls back to name)
    welcome_skip: list[str] = field(default_factory=list)   # substrings of a chat's title, folder or first message;
    # a chat holding one stays out of the new-chat LOOSE ENDS and NEW PROJECTS suggestions (ui/welcome.py)
    family: bool = False    # a family copy: updates on every start and takes its settings from the pool (family.py)
    update_branch: str = "stable"   # the branch a family copy follows
    update_command: object = ""                       # str or list: run locally (no shell) to update this copy; "" = none
    update_check_command: object = ""                 # str or list: prints the newest version id (optional)
    pool_card_command: object = ""                    # str or list: + on / off / status, lends this box to the pool
    subagents: Subagents = field(default_factory=Subagents)
    cluster_hosts: list = field(default_factory=list)   # /server asks these over ssh; empty = no cluster, no GPU feed

    @property
    def user(self) -> str:
        """What notes and prompts call the person at the keyboard."""
        return self.name or "you"


OVERRIDES: dict = {}   # set for this run only (family.py); never written to the file


class ConfigError(ValueError):
    """config.yaml holds something that can't be used; the message names the key."""


_TRUE = ("true", "yes", "on", "1")
_FALSE = ("false", "no", "off", "0")


def _flag(raw: dict, key: str, default: bool) -> bool:
    """A true/false setting. Missing or empty is the default; anything that isn't a real boolean raises."""
    v = raw.get(key)
    if v is None or v == "":
        return default
    t = str(v).strip().lower()
    if t in _TRUE:
        return True
    if t in _FALSE:
        return False
    raise ConfigError(f"config.yaml: {key} must be true or false, got {v!r}")


def _num(raw: dict, key: str, kind=float, group: str = ""):
    """A numeric setting, or None when it isn't set. A value that isn't a number raises."""
    v = raw.get(key)
    if v is None:
        return None
    try:
        return kind(float(v)) if kind is int else kind(v)
    except (TypeError, ValueError, OverflowError):
        raise ConfigError(f"config.yaml: {group}{key} must be a number, got {v!r}") from None


def _strings(raw: dict, key: str) -> list[str]:
    """A list-of-text setting. One value written without the dash is one item: read letter by letter (what a
    plain loop over a string does), blocked_paths became the folders "C", ":" and "/" and secret_patterns the
    pattern "*", which matches every file."""
    v = raw.get(key)
    if v is None or v == "":
        return []
    if isinstance(v, str):
        return [v]
    if not isinstance(v, list) or not all(isinstance(x, (str, int, float)) and not isinstance(x, bool) for x in v):
        raise ConfigError(f"config.yaml: {key} must be a list of text lines (one per '- ' line), got {v!r}")
    return [str(x) for x in v]


def load() -> Config:
    import yaml  # small, but only needed here

    ensure_home()
    try:
        raw = yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f", line {mark.line + 1}" if mark is not None else ""
        raise ConfigError(f"{CONFIG}{where}: not valid YAML ({getattr(e, 'problem', None) or e}). A Windows path "
                          "goes in single quotes ('C:\\Users\\me'), and lines are indented with spaces, never "
                          "tabs.") from None
    if not isinstance(raw, dict):
        raise ConfigError(f"{CONFIG} must be a mapping (key: value lines), got {type(raw).__name__}")
    cfg = Config()
    for sid, s in (raw.get("seats") or {}).items():
        if not isinstance(s, dict) or not s.get("url"):
            raise ConfigError(f"config.yaml: seats.{sid} needs a url")
        seat = Seat(id=str(sid), label=str(s.get("label") or sid), url=str(s["url"]).rstrip("/"),
                    may_wake=_flag(s, "may_wake", False), allow_remote=_flag(s, "allow_remote", False),
                    api_key_file=str(s.get("api_key_file") or ""), vision=_flag(s, "vision", False),
                    model=str(s.get("model") or "").strip(),
                    context=max(0, _num(s, "context", int, f"seats.{sid}.") or 0),
                    autogod_pool=None if s.get("autogod_pool") in (None, "") else _flag(s, "autogod_pool", False))
        if "fallback_url" in s:
            problems.warn(f"config.yaml: seats.{sid}.fallback_url is no longer read (no fallbacks: a down pool is an "
                          "error now). Delete that line.", f"fallback_url {sid}")
        ts = str(s.get("tool_style") or "").strip().lower()
        if ts not in ("", "qwen", "classic"):
            raise ConfigError(f"config.yaml: seats.{sid}.tool_style must be qwen or classic, got {s['tool_style']!r}")
        seat.tool_style = ts
        sc = s.get("start_command")
        if sc:
            if isinstance(sc, str):
                from .updater import split_command      # Windows rules on Windows: shlex ate every backslash of a path
                sc = split_command(sc)
            if not isinstance(sc, list) or not sc or not all(isinstance(x, str) for x in sc):
                raise ConfigError(f"config.yaml: seats.{sid}.start_command must be a command line or a list of words")
            seat.start_command = tuple(sc)
            seat.may_wake = True    # off is its normal state: the first message starts it
            idle = s.get("idle_stop_minutes", 10)
            if isinstance(idle, bool) or not isinstance(idle, (int, float)) or idle < 0:
                raise ConfigError(f"config.yaml: seats.{sid}.idle_stop_minutes must be 0 or more, got {idle!r}")
            seat.idle_stop_minutes = float(idle)
        if not seat.api_key_file and (KEYS / f"{sid}.key").is_file():
            seat.api_key_file = str(KEYS / f"{sid}.key")   # `autogod-code join` writes the key here without touching the config
        try:
            check_address(seat.url, seat.allow_remote)
        except SeatRefused as e:
            seat.error = str(e)
        cfg.seats[seat.id] = seat
    local_ids = list(cfg.seats)
    try:
        engines = catalog.engine_models(raw.get("engines"))
    except ValueError as e:
        raise ConfigError(f"config.yaml: {e}") from e
    for m in engines:
        if m.id in cfg.seats:
            continue    # a seat the user wrote under seats: wins over a catalog entry with the same id
        cfg.seats[m.id] = Seat(id=m.id, label=m.label, url="", provider=m.provider, model=m.model,
                               efforts=m.efforts, error=m.error)
    ds = str(raw.get("default_seat") or "")
    if ds in cfg.seats:
        cfg.default_seat = ds
    elif local_ids:
        cfg.default_seat = local_ids[0]     # never an engine model by accident
    elif cfg.seats:
        cfg.default_seat = next(iter(cfg.seats))
    else:
        cfg.default_seat = ds
    if ds and ds != cfg.default_seat:
        problems.warn(f"config.yaml: default_seat {ds!r} is not a seat here, so {cfg.default_seat!r} is used. Fix "
                      "that line.", "default_seat")
    cfg.memory_dir = expand(raw.get("memory_dir") or "~/AUTOGOD")
    cfg.blocked_paths = [expand(p) for p in _strings(raw, "blocked_paths")]
    cfg.secret_patterns = _strings(raw, "secret_patterns")
    for k in ("max_tokens", "bash_timeout", "bg_after", "compact_keep_turns", "compact_keep_tokens", "compact_max_tokens"):
        if raw.get(k) is not None:
            setattr(cfg, k, _num(raw, k, int))
    if raw.get("context_warn") is not None:
        cfg.context_warn = _num(raw, "context_warn")
    if raw.get("auto_compact") is not None:
        cfg.auto_compact = _num(raw, "auto_compact")
    cfg.shell = str(raw.get("shell") or "")
    cfg.tool_style = "classic" if str(raw.get("tool_style") or "").strip().lower() == "classic" else "qwen"
    eff = str(raw.get("effort") or catalog.DEFAULT_EFFORT).strip().lower()
    if eff not in catalog.EFFORTS:
        raise ConfigError(f"config.yaml: effort must be one of {', '.join(catalog.EFFORTS)}, got {raw.get('effort')!r}")
    cfg.effort = eff
    if raw.get("favorites") is not None:
        if not isinstance(raw["favorites"], list):
            raise ConfigError(f"config.yaml: favorites must be a list of seat ids, got {raw['favorites']!r}")
        cfg.favorites = [str(x) for x in raw["favorites"]]
    effects = "off" if raw.get("effects") is False else str(raw.get("effects") or "").lower()   # YAML reads a bare off as false
    if effects in ("full", "lite", "off"):
        cfg.effects = effects
    cfg.name = " ".join(str(raw.get("name") or "").split())[:40]
    cfg.full_name = " ".join(str(raw.get("full_name") or "").split())[:60]
    ws = raw.get("welcome_skip")
    if isinstance(ws, str):
        ws = [ws]
    elif ws is None:
        ws = []
    elif not isinstance(ws, list) or not all(isinstance(x, str) for x in ws):
        raise ConfigError("config.yaml: welcome_skip must be a list of strings (or one string)")
    cfg.welcome_skip = [p.strip() for p in ws if p.strip()]
    if raw.get("memory_suggest") is not None:
        cfg.memory_suggest = _flag(raw, "memory_suggest", True)
    if raw.get("learn") is not None:
        cfg.learn = _flag(raw, "learn", True)
    cfg.voice_server = str(raw.get("voice_server") or "").strip()
    cfg.speak_url = str(raw.get("speak_url") or "").strip()
    cfg.speak_voice = str(raw.get("speak_voice") or "").strip()
    cfg.speaker_device = str(raw.get("speaker_device") or "").strip()
    cfg.mic_device = str(raw.get("mic_device") or "").strip()
    cfg.eye_events = str(raw.get("eye_events") or "").strip()
    if raw.get("autocomplete_server") is not None:
        cfg.autocomplete_server = str(raw["autocomplete_server"]).strip()
    elif os.environ.get("AUTOGOD_AUTOCOMPLETE_SERVER"):
        cfg.autocomplete_server = os.environ["AUTOGOD_AUTOCOMPLETE_SERVER"].strip()
    if raw.get("walkup") is not None:
        cfg.walkup = _flag(raw, "walkup", False)
    if raw.get("banner_pin") is not None:
        cfg.banner_pin = _flag(raw, "banner_pin", False)
    if raw.get("banner") is not None:
        cfg.banner = _flag(raw, "banner", True)
    if raw.get("predict") is not None:
        cfg.predict = _flag(raw, "predict", True)
    if raw.get("done_ping") is not None:
        cfg.done_ping = _flag(raw, "done_ping", True)
    if raw.get("done_ping_in_games") is not None:
        cfg.done_ping_in_games = _flag(raw, "done_ping_in_games", False)
    if raw.get("done_ping_after_s") is not None:
        cfg.done_ping_after_s = max(0.0, _num(raw, "done_ping_after_s"))
    if isinstance(raw.get("mcp_servers"), dict):
        cfg.mcp_servers = {str(k): v for k, v in raw["mcp_servers"].items() if isinstance(v, dict)}
    if raw.get("telegram") is not None:
        cfg.telegram = _flag(raw, "telegram", True)
    if raw.get("telegram_approvals") is not None:
        cfg.telegram_approvals = _flag(raw, "telegram_approvals", True)
    core = raw.get("core") if isinstance(raw.get("core"), dict) else {}
    if core.get("url"):
        cfg.core_url = str(core["url"]).strip()
    if core.get("token_file"):
        cfg.core_token_file = str(core["token_file"]).strip()
    if raw.get("telegram_after_s") is not None:
        cfg.telegram_after_s = max(0.0, _num(raw, "telegram_after_s"))
    if raw.get("done_sound"):
        cfg.done_sound = str(raw["done_sound"]).strip()
    if raw.get("recap_after") is not None:
        cfg.recap_after = max(0, _num(raw, "recap_after", int))
    if raw.get("fresh_after") is not None:
        cfg.fresh_after = max(0, _num(raw, "fresh_after", int))
    cfg.bypass_permissions = _flag(raw, "bypass_permissions", False)
    asks = str(raw.get("voice_asks") or "").strip().lower()
    cfg.voice_asks = asks if asks in ("all", "money") else site.VOICE_ASKS
    cfg.auto_judge = _flag(raw, "auto_judge", False)
    cfg.auto_mode = _flag(raw, "auto_mode", True)    # the default for now
    cfg.hide_secrets = _flag(raw, "hide_secrets", True)
    cfg.web_search = _flag(raw, "web_search", False)
    cfg.searxng_url = str(raw.get("searxng_url") or "").strip()
    home = raw.get("home") if isinstance(raw.get("home"), dict) else {}
    cfg.home_token_file = str(home.get("token_file") or "").strip()
    cfg.home_room = str(home.get("room") or "").strip()
    cfg.vault_dir = expand(raw.get("vault_dir") or "~/AUTOGOD")
    cfg.brain_search_url = str(raw.get("brain_search_url") or "").strip()
    for k in ("update_command", "update_check_command", "pool_card_command"):
        v = raw.get(k)
        setattr(cfg, k, [str(x) for x in v if str(x).strip()] if isinstance(v, list) else str(v or "").strip())
    if isinstance(raw.get("cluster_hosts"), list) and raw["cluster_hosts"]:
        cfg.cluster_hosts = [str(h) for h in raw["cluster_hosts"]]
    sub = raw.get("subagents")
    if isinstance(sub, dict):
        if str(sub.get("seat") or "").strip():
            cfg.subagents.seat = str(sub["seat"]).strip()
        for k, name, low, kind in (("max", "max", 1, int), ("max_rounds", "max_rounds", 0, int),
                                   ("max_minutes", "max_working_minutes", 0, float),     # the old name: a fallback
                                   ("max_working_minutes", "max_working_minutes", 0, float)):   # 0 = no limit
            if sub.get(k) is not None:
                setattr(cfg.subagents, name, max(low, _num(sub, k, kind, "subagents.")))
    cfg.family = _flag(raw, "family", False)
    cfg.update_branch = str(raw.get("update_branch") or "").strip() or "stable"
    for k, v in OVERRIDES.items():
        setattr(cfg, k, v)
    return cfg


# -- saving seats (the /settings screen) -----------------------------------------------------------
class SaveFailed(RuntimeError):
    pass


_backed_up = False   # one config.yaml.bak-<time> per run, taken just before the first write


def slug(name: str, taken=()) -> str:
    """A seat id from a display name: lower case, letters/digits/dashes, unique among `taken`."""
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:32].strip("-") or "server"
    sid, n = base, 2
    while sid in taken:
        sid, n = f"{base}-{n}", n + 1
    return sid


def _lock_down(p: Path, is_dir: bool) -> None:
    """Private as far as the OS allows: chmod on POSIX; on Windows icacls drops inherited access so only
    this user (and the files created under the folder) can read it."""
    if os.name == "posix":
        make_private(p, is_dir)
        return
    user = os.environ.get("USERNAME")
    if not user:
        return
    grant = f"{user}:(OI)(CI)F" if is_dir else f"{user}:F"
    try:
        subprocess.run(["icacls", str(p), "/inheritance:r", "/grant:r", grant], capture_output=True,
                       timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        pass


def key_path(seat_id: str) -> Path:
    return KEYS / f"{seat_id}.key"


def write_key(seat_id: str, key: str) -> str:
    """Store a seat's API key in KEYS/<id>.key (private) and return the path for api_key_file."""
    key = key.strip()
    if not key:
        raise SaveFailed("The key is empty.")
    new_dir = not KEYS.exists()
    try:
        KEYS.mkdir(parents=True, exist_ok=True)
        if new_dir:
            _lock_down(KEYS, True)
        p = key_path(seat_id)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(key)
        make_private(p, False)
    except OSError as e:
        raise SaveFailed(f"Couldn't store the key: {e.strerror or e}") from e
    return str(p)


def _comment_tok(entry, key):
    it = entry.ca.items.get(key)
    return it[2] if it and len(it) > 2 else None


def _take_rest(entry, key) -> str:
    """Lift the blank lines and comments that follow entry[key] (everything after the end of its own line)."""
    tok = _comment_tok(entry, key)
    if tok is None:
        return ""
    rest = tok.value.partition("\n")[2]
    if rest:
        _set_rest(entry, key, "")
    return rest


def _set_rest(entry, key, rest: str) -> None:
    """Make `rest` (blank lines / comments) follow entry[key], keeping its own end-of-line comment."""
    from ruamel.yaml.error import CommentMark
    from ruamel.yaml.tokens import CommentToken
    tok = _comment_tok(entry, key)
    eol = tok.value.partition("\n")[0] if tok is not None else ""
    it = entry.ca.items.get(key)
    if not eol and not rest:
        if it:
            it[2] = None
            if not any(it):
                entry.ca.items.pop(key)
        return
    value = eol + "\n" + rest
    if tok is not None:
        tok.value = value
    elif it:
        it[2] = CommentToken(value, CommentMark(0))
    else:
        entry.ca.items[key] = [None, None, CommentToken(value, CommentMark(0)), None]


def save_seats(seats: dict[str, Seat], default_seat: str) -> None:
    """Write the seats and default_seat back into config.yaml. ruamel's round trip keeps every comment, the
    order and the style of everything else in the file; only the seat entries that changed are touched.
    The first write of a run copies the file to config.yaml.bak-<YYYYMMDD-HHMMSS> first."""
    global _backed_up
    seats = {sid: s for sid, s in seats.items() if s.provider == "local"}   # engine models come from the catalog, never the file
    try:
        from ruamel.yaml import YAML
        from ruamel.yaml.comments import CommentedMap
        from ruamel.yaml.scalarstring import DoubleQuotedScalarString as DQ
    except ImportError as e:
        raise SaveFailed("Saving needs the ruamel.yaml package (pip install ruamel.yaml).") from e
    import io

    ensure_home()
    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    try:
        data = y.load(CONFIG.read_text(encoding="utf-8")) or CommentedMap()
    except Exception as e:
        raise SaveFailed(f"config.yaml isn't valid YAML, so nothing was changed ({e}).") from e
    if not isinstance(data.get("seats"), dict):
        data["seats"] = CommentedMap()
    node = data["seats"]
    # ruamel hangs the blank lines and comments that FOLLOW a block on the block's last value. Adding a key or a
    # seat would put the new lines after them, so that text is lifted off first and put back on the new end.
    held, old_last = "", None
    try:
        if node and isinstance(list(node.values())[-1], dict) and list(node.values())[-1]:
            old_last = list(node.values())[-1]
            held = _take_rest(old_last, list(old_last)[-1])
    except Exception:
        held, old_last = "", None
    for sid in [k for k in node if str(k) not in seats]:
        del node[sid]
    for sid, seat in seats.items():
        entry = node.get(sid)
        if not isinstance(entry, dict):
            entry = node[sid] = CommentedMap()
        want = {"label": seat.label, "url": seat.url, "may_wake": bool(seat.may_wake)}
        if seat.allow_remote or "allow_remote" in entry:
            want["allow_remote"] = bool(seat.allow_remote)
        if seat.api_key_file:
            want["api_key_file"] = seat.api_key_file
        if seat.vision:
            want["vision"] = True      # never removed here: only a hand edit of the file turns it off
        for k, v in want.items():
            if k in entry:
                if entry[k] != v:
                    entry[k] = DQ(v) if isinstance(v, str) else v
            else:
                last = list(entry)[-1] if entry else None
                rest = _take_rest(entry, last) if last is not None else ""
                entry[k] = DQ(v) if isinstance(v, str) else v
                if rest:
                    _set_rest(entry, k, rest)   # what followed the old last key now follows the new one
        if not seat.api_key_file and "api_key_file" in entry:
            del entry["api_key_file"]
    try:
        if node:
            new_last = list(node.values())[-1]
            if old_last is not None and old_last is not new_last and any(v is old_last for v in node.values()):
                _set_rest(old_last, list(old_last)[-1], "\n")   # a blank line between it and the new seat
            if held and new_last:
                _set_rest(new_last, list(new_last)[-1], held)
    except Exception:
        pass
    if default_seat and data.get("default_seat") != default_seat:
        data["default_seat"] = default_seat
    buf = io.StringIO()
    y.dump(data, buf)
    if not _backed_up and CONFIG.exists():
        try:
            shutil.copy2(CONFIG, CONFIG.with_name(f"{CONFIG.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}"))
        except OSError as e:
            raise SaveFailed(f"Couldn't back up config.yaml first, so nothing was changed ({e.strerror or e}).") from e
        _backed_up = True
    tmp = CONFIG.with_name(CONFIG.name + ".tmp")
    try:
        tmp.write_text(buf.getvalue(), encoding="utf-8")
        make_private(tmp, False)
        os.replace(tmp, CONFIG)
    except OSError as e:
        raise SaveFailed(f"Couldn't write config.yaml: {e.strerror or e}") from e


def save_theme(name: str) -> None:
    """Write `theme: <name>` into config.yaml (theme.py reads it at the next start). Same round trip as above."""
    _round_trip(lambda data: data.__setitem__("theme", name))


def save_seat_model(seat_id: str, model: str) -> None:
    """Write `model: <name>` into seats.<seat_id> (the /model picker's pick of one model on an Ollama-style server).
    Same round trip as the rest; the comments under the seat stay under it."""
    from ruamel.yaml.scalarstring import DoubleQuotedScalarString as DQ

    def apply(data) -> None:
        entry = (data.get("seats") or {}).get(seat_id)
        if not isinstance(entry, dict):
            raise SaveFailed(f"config.yaml has no seat called {seat_id}.")
        if "model" in entry:
            entry["model"] = DQ(model)
            return
        last = list(entry)[-1] if entry else None
        rest = _take_rest(entry, last) if last is not None else ""
        entry["model"] = DQ(model)
        if rest:
            _set_rest(entry, "model", rest)    # what followed the old last key now follows the new one
    _round_trip(apply)


def save_values(values: dict) -> None:
    """Write plain top-level settings (telegram, effects, bash_timeout...) into config.yaml: the drawer's Settings."""
    _round_trip(lambda data: data.update(values))


def _round_trip(apply) -> None:
    """Load config.yaml keeping its comments, let apply(data) change it, write it back atomically. The first write
    of a run copies the file to config.yaml.bak-<time> first."""
    global _backed_up
    try:
        from ruamel.yaml import YAML
        from ruamel.yaml.comments import CommentedMap
    except ImportError as e:
        raise SaveFailed("Saving needs the ruamel.yaml package (pip install ruamel.yaml).") from e
    import io

    ensure_home()
    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    try:
        data = y.load(CONFIG.read_text(encoding="utf-8")) or CommentedMap()
    except Exception as e:
        raise SaveFailed(f"config.yaml isn't valid YAML, so nothing was changed ({e}).") from e
    apply(data)
    buf = io.StringIO()
    y.dump(data, buf)
    if not _backed_up and CONFIG.exists():
        try:
            shutil.copy2(CONFIG, CONFIG.with_name(f"{CONFIG.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}"))
        except OSError as e:
            raise SaveFailed(f"Couldn't back up config.yaml first, so nothing was changed ({e.strerror or e}).") from e
        _backed_up = True
    tmp = CONFIG.with_name(CONFIG.name + ".tmp")
    try:
        tmp.write_text(buf.getvalue(), encoding="utf-8")
        make_private(tmp, False)
        os.replace(tmp, CONFIG)
    except OSError as e:
        raise SaveFailed(f"Couldn't write config.yaml: {e.strerror or e}") from e


def machine_name() -> str:
    import platform
    return (platform.node() or "this machine").split(".")[0]
