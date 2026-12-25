"""What /voice says while it works and when a job is done. , "old info that already happened". So: while it works only what is news to them, never that it is still at it;
when it is done what they have now (voiceok.outcome), and for what they see happen a word or two. No jokes, nothing made up: every
line is written by hand here or is the fact itself."""
from __future__ import annotations

import re
from collections import deque
from pathlib import Path

from . import danger

FIRST = 5.0            # seconds into a job before a word on it: most are done by then
QUIET = 9.0            # and between two of them
LONG, OPENS = 12.0, 4.0           # a job this long may say where it has got to; an app or page this slow to come up is told
STALE = 3.0            # a word on what they have seen happen comes within this, or not at all
SLOW, STUCK = 14.0, 40.0        # nothing back from the card for this long: they are told that, once each

# {0} is the name out of the fact. Nothing in here may claim more than the fact
LINES = {
    "did": [
        (r"went to (.+)", ["{0}.", "Here's {0}.", "{0} is up."]),
        (r"searched (\S+\.\S+) for (.+)", ["{1}, on {0}.", "Here's {1} on {0}."]),
        (r"searched for (.+)", ["Here's {0}.", "Results for {0}."]),
        (r"opened (.+)", ["{0} is open.", "Here's {0}.", "{0} is up."]),
        (r"closed the tab", ["Closed.", "Tab's closed."]),
        (r"closed the window in front", ["Closed.", "It's closed."]),
        (r"closed (.+)", ["{0} is closed.", "Closed {0}."]),
        (r"opened a new tab", ["New tab.", "Fresh tab."]),
        (r"brought the tab back", ["It's back.", "Tab's back."]),
        (r"went back", ["Back.", "Went back."]),
        (r"went forward", ["Forward.", "Went forward."]),
        (r"refreshed the page", ["Refreshed.", "Reloaded."]),
        (r"scrolled down.*", ["Down.", "Lower."]),
        (r"scrolled up.*", ["Up.", "Higher."]),
        (r"went to the top", ["Top of the page.", "At the top."]),
        (r"went to the bottom", ["Bottom of the page.", "At the bottom."]),
        (r"paused it", ["Paused.", "It's paused."]),
        (r"(?:hit play|played it)", ["Playing.", "It's playing."]),
        (r"skipped (?:ahead|forward)", ["Skipped ahead.", "Ahead."]),
        (r"skipped back", ["Back a bit.", "Skipped back."]),
        (r"next track", ["Next one.", "Skipped."]),
        (r"turned (?:the volume|it) up", ["Louder.", "Volume's up."]),
        (r"turned (?:the volume|it) down", ["Quieter.", "Volume's down."]),
        (r"muted it", ["Muted.", "It's muted."]),
        (r"unmuted it", ["Unmuted.", "Sound's back."]),
        (r"went full screen", ["Full screen.", "It's full screen."]),
        (r"left full screen", ["Normal size.", "Out of full screen."]),
        (r"zoomed in", ["Bigger.", "Zoomed in."]),
        (r"zoomed out", ["Smaller.", "Zoomed out."]),
        (r"copied it", ["Copied.", "It's copied."]),
        (r"pasted it", ["Pasted.", "It's in."]),
        (r"backed out of that", ["Closed that.", "Out of it."]),
        (r"selected all of it", ["All selected.", "Selected."]),
        (r"turned on (.+)", ["{0} is on.", "{0}, on."]),
        (r"turned off (.+)", ["{0} is off.", "{0}, off."]),
        (r"did that", ["Done.", "Did it."]),
        (r"undid that", ["Undone.", "Took it back."]),
        (r"looked for (.+) on the page", ["Searched the page for {0}.", "Looked for {0} on the page."]),
        (r"pressed that one", ["Done.", "Did it."]),
        (r"pressed (.{2,60})", ["{0}.", "Pressed {0}."]),
        (r"typed .+", ["Typed.", "It's typed."]),
        (r"switched to (.+)", ["{0}.", "{0} is in front."]),
        (r"maximized .+", ["Full size.", "It's full size."]),
        (r"minimized .+", ["It's out of the way.", "Minimized."]),
    ],
}
# while it runs. Only what says where it is now: which button is being pressed is no news to them
NEWS = [(r"opening (.+)", "{0} is still opening."), (r"going to (.+)", "Still waiting for {0} to load."), (r"searching (?:\S+\.\S+ )?for (.+)", "Looking up {0}."),
        (r"((?:looking (?:for|through|up)|reading|checking|downloading|installing|comparing|writing|running|building|moving|copying|deleting|fixing|testing) (?!the (?:page|screen)$).+)", "{0}.")]
# keys and commands as they would say them: "pressed ctrl+w" is no news to anybody
KEYS = {"ctrl+w": "closed the tab", "ctrl+t": "opened a new tab", "ctrl+shift+t": "brought the tab back", "alt+left": "went back", "alt+right": "went forward",
        "ctrl+r": "refreshed the page", "f5": "refreshed the page", "home": "went to the top", "ctrl+home": "went to the top", "end": "went to the bottom",
        "ctrl+end": "went to the bottom", "pgdn": "scrolled down", "pgup": "scrolled up", "ctrl+=": "zoomed in", "ctrl+-": "zoomed out", "ctrl+c": "copied it",
        "ctrl+v": "pasted it", "ctrl+z": "undid that", "f11": "went full screen", "f": "went full screen", "escape": "backed out of that", "esc": "backed out of that", "ctrl+a": "selected all of it", "k": "hit play or pause", "ctrl+pgdn": "switched to the next tab",
        "ctrl+pgup": "switched to the previous tab", "right": "skipped ahead", "left": "skipped back", "m": "muted it",
        "media: pause": "paused it", "media: play": "hit play", "media: next": "next track", "volume: up": "turned it up", "volume: down": "turned it down",
        "volume: mute": "muted it", "volume: unmute": "unmuted it"}
SITES = {"youtube": "YouTube", "github": "GitHub", "gmail": "Gmail", "chatgpt": "ChatGPT", "ebay": "eBay", "espn": "ESPN", "bbc": "the BBC", "cnn": "CNN",
         "imdb": "IMDb", "linkedin": "LinkedIn", "tiktok": "TikTok", "stackoverflow": "Stack Overflow", "nytimes": "the New York Times",
         "steampowered": "the Steam store", "ycombinator": "Hacker News", "huggingface": "Hugging Face", "pcpartpicker": "PCPartPicker", "bestbuy": "Best Buy"}

# what they ask for by name most: those lines are ready beforehand too (a new one takes the voice 0.4 to 1 s)
OFTEN = {r"went to (.+)": ["YouTube", "Google", "Reddit", "GitHub", "Gmail", "Wikipedia", "Amazon", "Netflix", "ChatGPT", "Twitch"],
         r"opened (.+)": ["Files", "Settings", "Calculator", "Spotify", "Steam", "Text Editor", "Calendar", "Clocks", "Opera GX", "Discord"],
         r"closed (.+)": ["Files", "Settings", "Calculator", "Spotify", "Steam"]}

# a player's and a browser's own buttons, by what pressing one does
BUTTONS = [(r"(?:play|resume)", "hit play"), (r"pause", "paused it"), (r"mute", "muted it"), (r"unmute", "unmuted it"), (r"full ?screen|enter full ?screen", "went full screen"),
           (r"(?:exit|leave) full ?screen", "left full screen"), (r"next(?: video| track| song)?", "next track"), (r"(?:go )?back", "went back"),
           (r"(?:go )?forward", "went forward"), (r"reload|refresh", "refreshed the page"), (r"close tab", "closed the tab"), (r"(?:open )?(?:a )?new tab", "opened a new tab")]


_SIGNS = {"\u2039": "back", "\u203a": "next", "\u25b6": "play", "\u23f8": "pause", "\u23ed": "next", "\u23ee": "previous", "\u2699": "settings", "\u2606": "star", "\u2605": "star", "\U0001f50a": "sound", "\U0001f507": "mute",
          "\u2190": "back", "\u2192": "forward", "\u00d7": "close", "\u2715": "close", "\u22ee": "the menu", "\u22ef": "the menu", "\u2630": "the menu", "\U0001f6d2": "the cart", "\U0001f50d": "search",
          "\u2661": "like", "\u2665": "like", "\u2764": "like", "\U0001f44d": "like", "+": "plus", "\u2212": "minus", "-": "minus"}


def short(name: str) -> str:
    """A button or a link by the part of its name somebody would say: "Exit full screen keyboard shortcut f" and a video's
    whole title with its length were read out loud."""
    if sign := _SIGNS.get(re.sub(r"\ufe0f|(?<=.)[\s·(]+\d+\)?$", "", name.strip())):
        return sign
    name = re.sub(r"^\d{1,3}[.)] (?=\w)", "", name)         # its place in the list
    x = re.sub(r"\s*(?:keyboard shortcut\b.*|\((?:[\w+]{1,3}|(?:ctrl|alt|shift)\+\S+)\)$|\d[\d,.]*[KMB]? views\b.*|\d+ (?:seconds?|minutes?|hours?|days?|weeks?|months?|years?) ago\b.*)", "", name, flags=re.I)
    x = re.sub(r"\s+(?:www\.|https?:|https?$).*", "", " ".join(re.sub(r"[\U0001F000-\U0001FFFF\u25a0-\u27BF\uFE0F]", " ", x).split()))
    for cut in (r" [-|\u2013\u2014\u00b7\u2022] ", r"[:\[(]", r"[.!?] ", r", "):
        if len(x.split()) > 5 and len((head := re.split(cut, x)[0].strip()).split()) > 1:
            x = head
    x = re.sub(r"\s+(?:Verified\b|@\w).*", "", x)           # a channel's name, its handle and its followers were all read out
    words = x.split()
    if len(words) > 7:                                  # no place to cut it. The start of it was "Make use of Microsoft is
        return "that one"                               # making it is."
    return " ".join(words).strip(" ,;:-") or name


def fill(line: str, *names: str) -> str:
    """"Clocks's closed." was said out loud."""
    return re.sub(r"(\w+s)'s\b", r"\1 is", line.format(*names))


def usual() -> list[str]:
    """The lines with no name in them: their sound can be ready beforehand."""
    plain = [x for _, lines in LINES["did"] for x in lines if "{" not in x]
    return plain + [fill(x, name) for rx, names in OFTEN.items() for r, lines in LINES["did"] if r == rx for name in names for x in lines]


def news(fact: str) -> str:
    """What a job is at, when that tells them something, else ""."""
    fact = " ".join(str(fact or "").split()).rstrip(".")
    for rx, line in NEWS:
        if m := re.fullmatch(rx, fact, re.I):
            name = site(m[1]).strip(" .\"'")
            return "" if len(name) > 70 or len(name.split()) > 12 else (got := fill(line, name))[:1].upper() + got[1:]
    return ""


def at(title: str) -> str:
    """The page or window that is in front, by its short name, "" when nobody would say it."""
    x = short(re.sub(r"\s+[-\u2013\u2014|] (?:Opera|Google Chrome|Mozilla Firefox)$", "", title.strip()))
    return "" if x in ("", "that one") or len(x) > 45 or "/" in x else x


_SAME = re.compile(r"[a-z0-9]{3,}")


# what somebody is about to do, said to themselves: they hear what came of it instead
PLANS = re.compile(r"\W*(?:(?:ok|okay|alright|right|sure|got it|cool|yeah|first|now|so)\b[\s,.!]*)*(?:let me|i'?ll|i will|i'?m going to|i'?m gonna|let's|i need to|i should)\b"
                   r"(?! (?:know|be honest|say|guess)\b)(?=.*\b(?:look|check|see|open|pull|find|search|try|read|grab|go|get|scroll|click|press|start|dig|take|run|use|clear)\b)", re.I)


# the same behind what it just saw: "The page only shows the grading, so let me check the People tab"
ON_TO = re.compile(r"[,;:.]? *\b(?:so|and|now|but|then)?,? *(?:let me|i'?ll|i'?m going to|i'?m gonna) (?:now |just |also |quickly )?(?:look|check|see|open|pull|find|search|try|read|grab|go|get|scroll|click|press|dig|take)\b", re.I)


def plans(x: str) -> bool:
    return bool(PLANS.match(x) or ON_TO.search(x) and not x.rstrip().endswith("?"))


def he_said_it(fact: str, asked: str) -> bool:
    """The button that was pressed is the one they named: its name is no news."""
    name = set(_SAME.findall(fact.removeprefix("pressed ").lower())) - {"the", "and", "for", "all"}
    his = {w[:5] for w in _SAME.findall(asked.lower())}
    return bool(name) and sum(w[:5] in his for w in name) * 2 >= len(name)


def site(x: str) -> str:
    """"en.wikipedia.org/wiki/Moon" as they would say it: "Wikipedia"."""
    if own := re.match(r"(?:https?://)?(?:www\.)?(?:google\.com/(maps)|(mail|maps|docs|drive|calendar)\.google\.com)", x.strip(), re.I):
        name = (own[1] or own[2]).lower()
        return "Gmail" if name == "mail" else "Google " + name.capitalize()
    m = re.fullmatch(r"(?:https?://)?(?:[\w-]+\.)*?([\w-]+)\.(?:com|org|net|io|co|gov|edu|tv|app|dev|ai|me|gg|co\.uk)(?:[/:?#].*)?", x.strip(), re.I)
    return SITES.get(m[1].lower(), m[1].capitalize()) if m else x


# what a window calls itself inside: "Gnome-calculator's closed." was said out loud
_INSIDE = re.compile(r"\b(?:org\.gnome\.|gnome-)([A-Za-z]+(?:-[A-Za-z]+)*)")
_OWN = {"nautilus": "Files", "control-center": "Settings", "ptyxis": "the terminal", "loupe": "Image Viewer", "papers": "Document Viewer"}


def last(done: str) -> str:
    """The part of what was done that they asked it for, in their words: the last step, not the ones on the way."""
    done = _INSIDE.sub(lambda m: _OWN.get(m[1].lower()) or m[1].replace("-", " ").title(), done[:1].lower() + done[1:])
    parts = re.split(r", (?=(?:pressed|typed|opened|scrolled|went|searched|closed|media:|volume:|double-clicked|right-clicked|minimized|maximized|moved)\b)", done.strip().rstrip("."))
    while len(parts) > 1 and parts[-1] in ("pressed enter", "pressed esc", "pressed ctrl+a"):
        parts.pop()
    x = re.sub(r"^pressed (?=media:|volume:)", "", re.sub(r"\. (?:Folder|File)$", "", parts[-1]))       # Files calls them "Documents. Folder"
    x = re.sub(r"^volume (?=up|down|mute|unmute)", "volume: ", x)
    x = re.sub(r"^volume (\d+)$", r"set the volume to \1", x)
    x, _, many = re.sub(r" (twice|\d+ times)$", r"\n\1", x).partition("\n")
    if x.startswith(("pressed ", "media:", "volume:")):
        key = re.sub(r"^pressed ", "", x)
        if key in KEYS:
            return KEYS[key]
        if re.fullmatch(r"(?:(?:ctrl|alt|shift|super)\+)+\S+", key):
            return "did that"                            # "Clicked ctrl+l."
        name = short(key)
        return next((did for rx, did in BUTTONS if re.fullmatch(rx, name, re.I)), f"pressed {name}")
    return x


def plain(fact: str) -> str:
    """The fact itself, as a sentence. Always there, always true."""
    fact = fact.strip().rstrip(".")
    return fact[:1].upper() + fact[1:] + "." if fact else ""


def now(told: str) -> str:
    """"pressed Sign in" as it is being done: "pressing Sign in"."""
    head, _, rest = told.strip().partition(" ")
    if head == "pressed" and (rest in KEYS or re.fullmatch(r"(?:(?:ctrl|alt|shift|super)\+)*(?:[a-z]|enter|esc(?:ape)?|tab|space|f\d+|up|down|left|right|home|end|pg(?:up|dn)|delete|backspace)", rest)):
        return ""                                      # "Pressing ctrl+l right now" is nothing to them
    if head == "pressed":
        rest = short(rest)
    ing = {"pressed": "pressing", "typed": "typing", "opened": "opening", "scrolled": "scrolling", "went": "going", "searched": "searching",
           "closed": "closing", "switched": "switching", "clicked": "clicking", "looked": "looking", "turned": "turning", "set": "setting",
           "played": "playing", "paused": "pausing", "muted": "muting", "moved": "moving", "put": "putting", "double-clicked": "double-clicking",
           "right-clicked": "right-clicking"}.get(head.lower())
    return f"{ing} {rest}".strip() if ing else told.strip()


def _worst(command: str) -> str:
    """The command as it is said: all of a short one, else the parts that do something, never the harmless start of it."""
    parts = [" ".join(x.split()) for x in danger._segments(command) if x.strip()] or [command]
    line = " ".join(command.split())
    if len(line) <= 70 and "\n" not in command.strip():
        return line
    does = [x for x in parts if not danger._only_safe(x)] or parts
    does.sort(key=lambda x: not danger.command(x, Path("/"), None))
    return f"{does[0][:110].rstrip()}{', and ' + str(len(does) - 1) + ' more' if len(does) > 1 else ''}"


def asks(warning: str, title: str, command: str = "", total: str = "") -> str:
    """What it needs a yes for, as they would be told, with nothing left out: "It clicks Place order: this may spend money. The
    total is $8.00." Every reason is said, and a command is said itself, so they know what the yes is to."""
    # what it costs in the same breath: their "yeah" came while the total was still being said, and they were asked
    # again
    if total and not command.strip() and (one := re.fullmatch(r"(clicks [^:·]+): (?:this )?may spend money", warning.strip().rstrip("."))):
        return f"It {one[1]}, {total} in all."
    out = []
    for one in warning.split(" · "):
        why = re.sub(r"\s*\([^)]*\)", "", one).strip().rstrip(".") if not one.startswith("clicks ") else one.strip().rstrip(".")
        why = re.sub(r"^(?:this|it) ", "", why)
        if why:
            out.append(f"It {why}." if re.match(r"(?:clicks|presses|types|opens|runs|deletes|changes|may|drags|touches|does|is|sends|saves|calls)\b", why) else f"{why}.")
    if command.strip():
        out.append(f"The command: {_worst(command)}.")
    if total:
        out.append(f"The total is {total}.")
    return " ".join(out) or f"{title}."


class Quips:
    """Remembers what it said, so it doesn't say the same line twice in a row."""
    def __init__(self):
        self.said = deque(maxlen=3)

    def done(self, fact: str) -> str:
        """The line for what was done."""
        fact = " ".join(str(fact or "").split())[:200]
        for rx, lines in sorted(LINES["did"], key=lambda x: "(.+)" in x[0]):        # "went to the top" is no place
            if m := re.fullmatch(rx, fact, re.I):
                names = [site(re.sub(r"\s+", " ", x)).strip(" .\"'") for x in m.groups()]
                if any(len(x) > 45 or len(x.split()) > 7 for x in names):
                    continue                           # a whole headline: nobody says that
                pick = next((x for x in lines if x not in self.said), lines[0])
                self.said.append(pick)
                got = fill(pick, *names)
                return got[:1].upper() + got[1:]
        return plain(fact)
