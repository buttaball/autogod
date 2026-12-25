"""The instant lane's reading of a sentence: is it nothing but
opening an app and pressing named things? No model: a few verbs, the apps really installed, and anything else is the
big model's. Pure, apart from reading the .desktop files."""
from __future__ import annotations

import os
import re
import time
from pathlib import Path

from .convo import plain

OPEN = ("switch over to", "switch to", "open up", "open", "launch", "start up", "start", "pull up", "bring up",
        "go back to", "back to", "go to", "go into", "head to", "show me", "show")
PRESS = ("click on", "click", "press on", "press", "tap on", "tap", "hit", "select", "choose")
GOES = {"go to", "go into", "head to"}                 # these name a page as readily as an app
EARLY_NOT = {"show me", "show", "go back to", "back to"}     # a question, or something already open: not on half a sentence
LEADS = ("ok", "okay", "hey", "yo", "so", "um", "uh", "alright", "all right", "now", "and", "then", "autogod", "can you",
         "could you", "would you", "will you", "please", "go ahead and", "just", "i want you to", "i need you to",
         "let's")
TAILS = ("please", "for me", "real quick", "really quick", "quickly", "dude", "bro", "man", "now", "thanks",
         "thank you")
# any of these and the sentence may not mean what its start says
TURNS = set("no not don't dont never stop wait cancel nevermind actually instead unless without but or if when after "
            "before until nah".split())
# pointing at something, or a sentence going on: not a label
REFERS = set("it that this those these them there here one me what which whatever something anything everything how why "
             "i you we".split())
KEYS = set("enter return escape esc tab space spacebar delete backspace control ctrl alt shift super up down left right "
           "home end".split())
ARTICLES = {"the", "a", "an", "my"}
APP_WORDS = ("app", "application")
LABEL_WORDS = ("page", "tab", "button", "section", "menu", "option")
VENDORS = {"gnome", "google", "mozilla", "microsoft", "kde", "the"}
MAX_LABEL = 5

_cache: tuple[float, tuple, dict] = (0.0, (), {})


def app_dirs() -> list[Path]:
    home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    rest = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    rest += ["/var/lib/flatpak/exports/share", str(home / "flatpak" / "exports" / "share")]
    return [Path(d) / "applications" for d in [str(home), *rest] if d]


def _key(s: str) -> str:
    return re.sub(r"[\W_]", "", s.casefold())


def apps(dirs: list[Path] | None = None) -> dict[str, tuple[str, set[str]]]:
    """{spoken key: (the app whose full name it is or "", apps it is a short name of)} for every app they can see."""
    global _cache
    dirs = app_dirs() if dirs is None else dirs
    if _cache[1] == tuple(dirs) and time.monotonic() - _cache[0] < 60:
        return _cache[2]
    seen: set[str] = set()
    out: dict[str, tuple[str, set[str]]] = {}
    for d in dirs:
        for f in sorted(d.glob("**/*.desktop")):
            if f.name in seen:                       # their own copy overrides the system's
                continue
            seen.add(f.name)
            try:
                text = f.read_text("utf-8", "replace")
            except OSError:
                continue
            e, inside = {}, False
            for ln in text.splitlines():
                if ln.startswith("["):
                    inside = ln.strip() == "[Desktop Entry]"
                elif inside and "=" in ln:
                    k, v = ln.split("=", 1)
                    e.setdefault(k.strip(), v.strip())
            name = e.get("Name", "")
            if e.get("Type") != "Application" or not name or "true" in (e.get("NoDisplay"), e.get("Hidden")):
                continue
            full = _key(name)
            out[full] = (name, out.get(full, ("", set()))[1])
            words = plain(name).split()
            short = [" ".join(words[1:])] if len(words) > 1 and words[0] in VENDORS else []
            if f.stem.count(".") >= 2:
                short.append(f.stem.rsplit(".", 1)[1])
            for s in short:
                if (k := _key(s)) and k != full:
                    out.setdefault(k, ("", set()))[1].add(name)
    _cache = (time.monotonic(), tuple(dirs), out)
    return out


_browser = ""


def browser() -> str:
    """The name of their default browser, "" when there is none to be found."""
    global _browser
    if not _browser:
        import subprocess
        try:
            stem = subprocess.run(["xdg-settings", "get", "default-web-browser"], capture_output=True, text=True,
                                  timeout=3).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            stem = ""
        for f in (d / stem for d in app_dirs()) if stem.endswith(".desktop") else ():
            if f.is_file() and (m := re.search(r"^Name=(.+)$", f.read_text("utf-8", "replace"), re.M)):
                _browser = m[1].strip()
                break
    return _browser


def match(words: list[str], known: dict) -> str:
    """The one installed app these words name, "" for none or more than one."""
    words = _strip(words, APP_WORDS)
    full, short = known.get(_key(" ".join(words)), ("", set()))
    return full or (next(iter(short)) if len(short) == 1 else "")


def _longer(words: list[str], known: dict) -> bool:
    """A longer app name starts like this: they may still be saying it."""
    k = _key(" ".join(words))
    return any(o != k and o.startswith(k) for o in known)


def _strip(words: list[str], tails: tuple) -> list[str]:
    while words and words[0] in ARTICLES:
        words = words[1:]
    while len(words) > 1 and words[-1] in tails:
        words = words[:-1]
    return words


def _trim(text: str) -> list[str]:
    t = plain(text)
    while True:
        was = t
        for x in LEADS:
            if t.startswith(x + " "):
                t = t[len(x) + 1:]
        for x in TAILS:
            if t.endswith(" " + x):
                t = t[:-len(x) - 1]
        if t == was:
            return t.split()


def _verb(words: list[str]) -> tuple[str, list[str]]:
    for v in (*OPEN, *PRESS):
        n = len(v.split())
        if words[:n] == v.split():
            return v, words[n:]
    return "", words


def _clauses(words: list[str]) -> list[list[str]]:
    """Split at "and" / "then" only where another verb follows: "date and time" is one label."""
    out, start, i = [], 0, 0
    while i < len(words):
        if words[i] in ("and", "then"):
            j = i
            while j < len(words) and words[j] in ("and", "then"):
                j += 1
            if _verb(words[j:])[0]:
                out.append(words[start:i])
                start = i = j
                continue
        i += 1
    return [*out, words[start:]]


def _label(words: list[str], verb: str) -> str:
    words = _strip(words, LABEL_WORDS)
    if not words or len(words) > MAX_LABEL or REFERS & set(words):
        return ""
    if verb in ("press", "press on", "hit") and KEYS & set(words):     # a key, not a thing on screen
        return ""
    return " ".join(words)


def parse(text: str, known: dict) -> list[tuple[str, str]] | None:
    """[("app", name), ("press", label), ...] when the whole sentence is that and nothing else, else None."""
    words = _trim(text)
    if not words or TURNS & set(words):
        return None
    steps: list[tuple[str, str]] = []
    for clause in _clauses(words):
        verb, rest = _verb(clause)
        if not verb or not rest:
            return None
        opened = any(k == "app" for k, _ in steps)
        if verb in OPEN and (app := match(rest, known)):
            steps.append(("app", app))
            continue
        cut = max((i for i, w in enumerate(rest) if w in ("in", "on", "inside")), default=0)
        app = match(rest[cut + 1:], known) if cut else ""
        if app:
            rest = rest[:cut]
            steps.append(("app", app))
        elif verb in OPEN and not (verb in GOES or (opened and verb in ("open", "show me", "show"))
                                   or rest[-1] in LABEL_WORDS):
            return None
        if not (label := _label(rest, verb)):
            return None
        steps.append(("press", label))
    return steps


_IN_APP = re.compile(r"^(?:\w+ ){0,3}?(?:in|on|using) (?:the |my )?([\w .+-]{2,30}?)(?: app)?,"
                     r"|\b(?:in|on|using) the ([\w .+-]{2,30}?) app\b", re.I)


def named(text: str, known: dict) -> str:
    """The installed app a job was asked for in ("in files, make a folder"), "" for none. Only where it can't be about
    code: "in files like a.py" and "fix it in files" are not the Files app."""
    m = _IN_APP.search(" ".join(text.split()))
    return match(plain(m[1] or m[2]).split(), known) if m else ""


# where GNOME keeps what people switch by voice: (how they say it, where it is)
_PLACES = (
    (r"dark (?:mode|theme)", "the Settings app: Appearance, Dark"),
    (r"light (?:mode|theme)", "the Settings app: Appearance, Default"),
    (r"night ?light|blue light(?: filter)?", "the Settings app: Displays, Night Light, Night Light"),
    (r"(?:do not|don't) disturb|dnd", "the Settings app: Notifications, Do Not Disturb"),
    (r"power saver|battery saver|performance mode", "the Settings app: Power"),
    (r"hdr", "the Settings app: Displays"),
)
_SWITCH = r"^(?:turn|switch|flip|put|set|go|enable|disable|activate|kill|change)\b(?: \w+){0,4}? (?:%s)(?: \w+){0,2}$"
_OFF = re.compile(r"^(?:shut|turn|power)(?: (?:the|this|my))?(?: (?:computer|laptop|pc|machine))? (?:down|off)"
                  r"(?: (?:the|this|my) (?:computer|laptop|pc|machine))?$")


def place(text: str) -> str:
    """Where on this computer the switch they named is, "" for none. The whole sentence must be that and short: "add dark
    mode to the site" is work, not a switch."""
    said = " ".join(_trim(text))
    if _OFF.match(said) and re.search(r"computer|laptop|\bpc\b|machine", said):
        return "the System menu in the top bar: Power Off"
    if re.search(r"\b(?:to|in|for|of) (?:the|my|this|our) \w+", said):
        return ""
    return next((where for words, where in _PLACES if re.match(_SWITCH % words, said)), "")


def opener(text: str, known: dict) -> str:
    """From half a sentence: the app it is already sure to want open, "" for not yet. Only opening: wrong is cheap."""
    words = _trim(text)
    if not words or TURNS & set(words):
        return ""
    whole = not words[-1] in ("and", "then")
    while words and words[-1] in ("and", "then"):
        words = words[:-1]
    clauses = _clauses(words)
    verb, rest = _verb(clauses[0]) if clauses else ("", [])
    if verb not in OPEN or verb in EARLY_NOT:
        return ""
    app = match(rest, known)
    if app and whole and len(clauses) == 1 and _longer(_strip(rest, ()), known):
        return ""
    return app
