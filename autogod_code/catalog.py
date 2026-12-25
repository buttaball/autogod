"""The built-in model list for the engine CLIs (claude, codex, gemini) and what it takes to use one.

A new user installs a CLI, logs in once, opens AUTOGOD, and its models show up: config.load turns every entry here into
a Seat (provider claude|codex|gemini, model = the argument the CLI takes), and the seat's state comes from detect()
below (installed? logged in?). Nothing here is needed to run a local seat. config.yaml can override or add models with
an `engines:` list using the same fields (id, provider, label, model, efforts), so a new model never needs a code change.

This module must not import config (config imports it)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

from . import updater

EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra")   # weakest to strongest; a model takes a slice of these
DEFAULT_EFFORT = "high"
PROVIDERS = ("claude", "codex", "gemini")
GROUPS = ("local", *PROVIDERS)                                  # the order /model lists them in
GROUP_TITLE = {"local": "LOCAL", "claude": "CLAUDE", "codex": "CODEX", "gemini": "GEMINI"}
DEFAULT_FAVORITE_ENGINES = ("opus",)                            # shift+tab starts with the local seats plus these
CODEX_CACHE = Path("~/.codex/models_cache.json")                # the model list codex itself keeps (slug, display_name, ...)
GEMINI_ACCOUNTS = Path("~/.gemini/google_accounts.json")
GEMINI_FLASH_MODEL = "gemini-3.8-flash"   # UNCONFIRMED: the name the gemini CLI takes is still to be checked; override it
                                          # with an `engines:` entry in config.yaml until it is

_CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
_CODEX_EFFORTS = EFFORTS
_LUNA_EFFORTS = ("low", "medium", "high", "xhigh", "max")


@dataclass
class EngineModel:
    id: str
    provider: str
    label: str            # the model's own name: this is what the seat shows in shift+tab, /model and the bar
    model: str            # the model argument the CLI takes
    efforts: tuple = ()   # the efforts it allows; () = no effort setting
    error: str = ""       # why it cannot be used at all (a catalog slug the CLI no longer lists)


CATALOG = (
    EngineModel("opus", "claude", "OPUS 5.5", "claude-opus-5-5", _CLAUDE_EFFORTS),
    EngineModel("sonnet", "claude", "SONNET 5.5", "claude-sonnet-5-5", _CLAUDE_EFFORTS),
    EngineModel("fable", "claude", "FABLE 5.1", "claude-fable-5-1", _CLAUDE_EFFORTS),
    EngineModel("gpt-sol", "codex", "GPT-6.2 SOL", "gpt-6.2-sol", _CODEX_EFFORTS),
    EngineModel("gpt-astra", "codex", "GPT-6.2 ASTRA", "gpt-6.2-astra", _CODEX_EFFORTS),
    EngineModel("gpt-luna", "codex", "GPT-6 LUNA", "gpt-6-luna", _LUNA_EFFORTS),
    EngineModel("gemini-flash", "gemini", "GEMINI 3.8 FLASH", GEMINI_FLASH_MODEL, ()),
)

CLI = {"claude": "claude", "codex": "codex", "gemini": "gemini"}
INSTALL = {   # the one line shown when the CLI is not on PATH
    "claude": "Install: npm i -g @anthropic-ai/claude-code",
    "codex": "Install: npm i -g @openai/codex",
    "gemini": "Install: npm i -g @google/gemini-cli",
}
LOGIN = {     # the one line shown when it is installed but not signed in
    "claude": "Run: claude auth login",
    "codex": "Run: codex login",
    "gemini": "Run gemini once and sign in",
}


# -- the catalog, with the codex list and config.yaml merged in --------------------------------------------------
def load_codex_models(path: Path | None = None) -> dict[str, tuple] | None:
    """slug -> the efforts codex lists for it, from codex's own models_cache.json. None = no such file (codex never
    ran here). A file that is there but unreadable raises ValueError saying so."""
    p = (path or CODEX_CACHE).expanduser()
    try:
        raw = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as e:
        raise ValueError(f"can't read {p}: {e.strerror or e}") from e
    try:
        models = json.loads(raw)["models"]
        out: dict[str, tuple] = {}
        for m in models:
            levels = []
            for lv in m.get("supported_reasoning_levels") or []:
                name = lv.get("effort") if isinstance(lv, dict) else lv
                if name in EFFORTS:
                    levels.append(name)
            out[str(m["slug"])] = tuple(levels)
        return out
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise ValueError(f"{p} isn't the model list codex writes ({type(e).__name__}: {e})") from e


def _efforts(v, where: str) -> tuple:
    if not isinstance(v, (list, tuple)) or any(str(x).lower() not in EFFORTS for x in v):
        raise ValueError(f"{where}: efforts must be a list of {', '.join(EFFORTS)}, got {v!r}")
    return tuple(str(x).lower() for x in v)


def engine_models(extra=None, codex_path: Path | None = None) -> list[EngineModel]:
    """The catalog plus the user's `engines:` entries (same id = override those fields, new id = added). Codex models
    are checked against codex's own list: its efforts are used, and a slug it no longer has gets an error that says
    so. Raises ValueError, in plain words, for a bad `engines:` entry."""
    models = {m.id: replace(m) for m in CATALOG}
    pinned: set[str] = set()      # efforts the user wrote down: the codex list does not override those
    for n, e in enumerate(extra or []):
        where = f"engines[{n}]"
        if not isinstance(e, dict) or not str(e.get("id") or "").strip():
            raise ValueError(f"{where} needs an id")
        sid = str(e["id"]).strip()
        old = models.get(sid)
        provider = str(e.get("provider") or (old.provider if old else "")).lower()
        if provider not in PROVIDERS:
            raise ValueError(f"{where} ({sid}): provider must be one of {', '.join(PROVIDERS)}, got {provider!r}")
        if old is None and e.get("model") is None:
            raise ValueError(f"{where} ({sid}): a new model needs `model:` (the argument the {CLI[provider]} CLI takes)")
        m = EngineModel(sid, provider, str(e.get("label") or (old.label if old else sid)),
                        str(e["model"]) if e.get("model") is not None else old.model,
                        old.efforts if old else ())
        if e.get("efforts") is not None:
            m.efforts = _efforts(e["efforts"], f"{where} ({sid})")
            pinned.add(sid)
        models[sid] = m
    out = list(models.values())
    try:
        listed = load_codex_models(codex_path) if any(m.provider == "codex" for m in out) else None
        problem = ""
    except ValueError as e:
        listed, problem = None, str(e)
    for m in out:
        if m.provider != "codex":
            continue
        if problem:
            m.error = f"{problem}. Run codex once to rebuild it."
        elif listed is not None and m.model not in listed:
            m.error = (f"codex does not list {m.model} (see {CODEX_CACHE}). Update codex (npm i -g @openai/codex), "
                       "or set the right model in config.yaml under engines:.")
        elif listed is not None and listed[m.model] and m.id not in pinned:
            m.efforts = listed[m.model]
    return out


# -- is the CLI there, and signed in ---------------------------------------------------------------------------
@dataclass
class Detected:
    state: str            # ready | missing (not installed) | login (installed, not signed in)
    word: str = ""        # the state in words: "not installed", "not logged in"
    fix: str = ""         # the one line that fixes it

    @property
    def note(self) -> str:
        return f"{self.word}. {self.fix}" if self.fix else self.word


def _run(cmd: list[str], timeout: float = 8) -> subprocess.CompletedProcess:
    """One short CLI call. Past the timeout it is stopped with everything it started: an npm install's codex.cmd leaves
    its node child holding the output open, and subprocess.run then waited for that child for as long as it lived."""
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True,
                         creationflags=updater.NOWINDOW, start_new_session=os.name != "nt")
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        updater._kill_tree(p)
        try:
            p.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        raise
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def detect(provider: str) -> Detected:
    """Blocking: shutil.which plus one short login check. Never call it on the UI thread (detect_cached from a worker)."""
    path = shutil.which(CLI[provider])
    if not path:
        return Detected("missing", "not installed", INSTALL[provider])
    login = Detected("login", "not logged in", LOGIN[provider])
    if provider == "gemini":
        if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
            return Detected("ready")
        try:
            active = json.loads(GEMINI_ACCOUNTS.expanduser().read_text(encoding="utf-8")).get("active")
        except (OSError, ValueError, AttributeError):
            return login
        return Detected("ready") if active else login
    cmd = [path, "login", "status"] if provider == "codex" else [path, "auth", "status"]
    try:
        r = _run(cmd)
    except subprocess.TimeoutExpired:
        return Detected("login", "login check timed out", f"`{' '.join(cmd[1:])}` took over 8 s. Run it yourself to see why.")
    except OSError as e:
        return Detected("login", "login check failed", f"couldn't run {path}: {e.strerror or e}")
    out = f"{r.stdout}\n{r.stderr}".lower()
    if provider == "claude":
        if r.returncode != 0 and ("unknown command" in out or "unknown option" in out):
            return Detected("ready")      # an older claude with no auth status: installed is enough, the first run reports a login error
        try:
            logged = json.loads(r.stdout).get("loggedIn")
        except (ValueError, AttributeError):
            logged = None
        if logged is not None:
            return Detected("ready") if logged else login
    return Detected("ready") if r.returncode == 0 else login


_cache: dict[str, tuple[float, Detected]] = {}
_lock = threading.Lock()
_asking: dict[str, threading.Lock] = {}      # one per provider: a slow codex check never holds up claude's
TTL = 120.0     # seconds a result is trusted: the app re-probes every seat every few seconds, the CLIs are not asked that often


def detect_cached(provider: str, now: float | None = None) -> Detected:
    """detect() at most once per TTL per provider (the three claude seats share one answer)."""
    with _lock:
        mine = _asking.setdefault(provider, threading.Lock())
    with mine:
        with _lock:
            hit = _cache.get(provider)
        t = time.monotonic() if now is None else now
        if hit and t - hit[0] < TTL:
            return hit[1]
        res = detect(provider)
        with _lock:
            _cache[provider] = (time.monotonic() if now is None else now, res)
        return res


def forget() -> None:
    """Drop the cached answers (tests; and after the user logs in, so /model shows it at once)."""
    with _lock:
        _cache.clear()


# -- how a seat reads in a list ------------------------------------------------------------------------------------
def state_word(seat, st) -> tuple[str, str]:
    """(state in words, the one line that explains or fixes it). Words, never colour alone."""
    if seat.error:
        return "unavailable", seat.error
    if st is None or st.status == "?":
        return "checking", ""
    if st.up:
        return "ready", ""
    if st.asleep:
        return "asleep", st.note
    if st.status == "REFUSED":
        return "refused", st.note
    if getattr(seat, "provider", "local") != "local":
        word, _, fix = st.note.partition(". ")
        return word or "down", fix
    return "down", st.note


# -- favourites (shift+tab) --------------------------------------------------------------------------------------
def default_favorites(seat_ids: list[str], providers: dict[str, str]) -> list[str]:
    """Unset `favorites:`: the local seats plus the default engine models."""
    return [s for s in seat_ids if providers.get(s, "local") == "local" or s in DEFAULT_FAVORITE_ENGINES]


def favorites_of(cfg) -> list[str]:
    """The seat ids shift+tab cycles: the saved `favorites`, or (never set) the local seats plus the default engines.
    The terminal (ui/seats.py favorites) and the web app both take the cycle from here, so the two cannot drift."""
    from .config import FREE                      # config imports catalog, so this one goes inside the function
    seats = [s for s in cfg.seats.values() if s.id != FREE]
    if cfg.favorites is None:
        return default_favorites([s.id for s in seats], {s.id: s.provider for s in seats})
    return [f for f in cfg.favorites if f in cfg.seats]


def next_in_cycle(order: list[str], favs, current: str, usable) -> str:
    """The next favourite after `current` in `order` that usable(id) accepts, or "" when there is none."""
    i = order.index(current) if current in order else -1
    for k in range(1, len(order) + 1):
        sid = order[(i + k) % len(order)]
        if sid != current and sid in favs and usable(sid):
            return sid
    return ""


# -- effort -------------------------------------------------------------------------------------------------------
def clamp_effort(allowed, level: str) -> str:
    """The effort a model with these allowed efforts will really run: the level itself, else the strongest allowed
    one below it, else its weakest."""
    if level in allowed:
        return level
    below = [e for e in allowed if EFFORTS.index(e) < EFFORTS.index(level)]
    return below[-1] if below else allowed[0]


def effort_report(seat, level: str) -> str:
    """What /effort with no argument says."""
    if getattr(seat, "provider", "local") == "local":
        return f"{seat.label} is a local model: local models have no effort setting. Engine models use {level}."
    if not seat.efforts:
        return f"{seat.label} has no effort setting."
    shown = ", ".join(f"{e} (set)" if e == level else e for e in seat.efforts)
    tail = "" if level in seat.efforts else f" The set effort {level} is not one of them: it runs at {clamp_effort(seat.efforts, level)}."
    return f"{seat.label} efforts: {shown}.{tail} Change it with /effort <level>."


def effort_note(seat, level: str) -> str:
    """After /effort <level>: "" when the current model allows it, else the plain sentence saying what it will do."""
    if getattr(seat, "provider", "local") == "local" or not seat.efforts or level in seat.efforts:
        return ""
    return f"{seat.label} has no {level} (it allows {', '.join(seat.efforts)}); it will run at {clamp_effort(seat.efforts, level)}."
