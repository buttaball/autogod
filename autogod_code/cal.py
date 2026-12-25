"""The calendar: your Obsidian calendar (the Full Calendar plugin), read from your vault (the idea: a calendar that
pulls from your Obsidian calendar, so you can manage your whole calendar from the harness itself).

The sources are the plugin's own list (`.obsidian/plugins/full-calendar-remastered/data.json`, calendarSources), so
AUTOGOD shows what Obsidian shows. Only that list is read: the same file holds the plugin's Google login, which is
never touched. Two kinds are read:
- local: a folder of event notes, one per event, the plugin's front matter (`type: single` with date / endDate /
  allDay / startTime / endTime, `type: recurring` with daysOfWeek / startRecur / endRecur / startTime / endTime).
  These are the ones AUTOGOD will write (Obsidian event notes are the home calendar).
- ical: an .ics file in the vault, read-only. Only weekly repeats (RRULE FREQ=WEEKLY with BYDAY / UNTIL / COUNT /
  INTERVAL, plus EXDATE): that is all the usual files use. Anything else is reported, never guessed.
google sources need the plugin's login and are left out (said in `skipped`).

No UI here: week() hands back the events of one week and every problem it met, so the page can say what it
could not read instead of quietly showing less.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import yaml

from .site import CAL_SCHOOL_KIND

PLUGIN = Path(".obsidian") / "plugins" / "full-calendar-remastered" / "data.json"
DAYS = "MTWRFSU"                     # the plugin's daysOfWeek letters, Monday first (R = Thursday, U = Sunday)
ICS_DAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")


@dataclass(frozen=True)
class Event:
    title: str
    day: date                        # the day this occurrence starts
    start: time | None               # None = all day
    end: time | None
    last: date                       # the last day it covers (an all-day span runs day..last)
    source: str                      # the calendar's name in Obsidian
    path: Path | None = None         # the event note (writable); None for an .ics event
    recurring: bool = False
    task: str = ""                   # an AUTOGOD job: what the agent does at the start time (the note's `autogod`)


DEADLINE_WORDS = ("due", "deadline", "exam", "quiz", "final", "do it now")


def kind(e: Event) -> str:
    """What an event is, for its colour and glyph (color coded: an agentic job, plain work, a deadline, or something
    from the school site): job (an AUTOGOD task), site.CAL_SCHOOL_KIND (its title
    names the school site: work handed in there; none when that is ""), deadline (due, exam, quiz, final, deadline),
    class (a weekly repeat), mine (the rest: your own events)."""
    t = e.title.lower()
    if e.task:
        return "job"
    if CAL_SCHOOL_KIND and CAL_SCHOOL_KIND in t:
        return CAL_SCHOOL_KIND
    if any(w in t for w in DEADLINE_WORDS):
        return "deadline"
    if e.recurring:
        return "class"
    return "mine"


@dataclass
class Week:
    events: list[Event] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)    # what could not be read, one line each
    skipped: list[str] = field(default_factory=list)     # sources left out on purpose (google)


def sources(vault: Path) -> list[dict]:
    """The plugin's calendar list. Raises OSError / ValueError naming the file when it is missing or unreadable."""
    p = vault / PLUGIN
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except OSError as e:
        raise OSError(f"no Full Calendar settings at {p}: {e.strerror or e}") from e
    except ValueError as e:
        raise ValueError(f"can't read {p}: {e}") from e
    got = d.get("calendarSources") if isinstance(d, dict) else None
    if not isinstance(got, list):
        raise ValueError(f"no calendarSources list in {p}")
    return [s for s in got if isinstance(s, dict)]


def week(vault: Path, monday: date) -> Week:
    """Every event occurrence from monday to the Sunday after, sorted by day then time (all-day first)."""
    out = Week()
    end = monday + timedelta(days=6)
    for s in sources(vault):
        kind, name = s.get("type"), str(s.get("name") or s.get("id") or "?")
        try:
            if kind == "local":
                out.events += _local(vault / str(s.get("directory") or ""), name, monday, end, out.problems)
            elif kind == "ical":
                out.events += _ical(vault / str(s.get("url") or ""), name, monday, end, out.problems)
            else:
                out.skipped.append(f"{name} ({kind}: AUTOGOD can't reach it)")
        except (OSError, ValueError) as e:
            out.problems.append(f"{name}: {e}")
    out.events.sort(key=lambda e: (e.day, e.start is not None, e.start or time(0), e.title.lower()))
    return out


# -- local event notes ----------------------------------------------------------------------------------------------
def _front(p: Path) -> dict | None:
    """The note's front matter, or None when it has none (a plain note in the folder, not an event)."""
    parts = _split(p.read_text(encoding="utf-8"))
    if parts is None:
        return None
    d = yaml.safe_load(parts[0])
    return d if isinstance(d, dict) else None


def _split(text: str) -> tuple[str, str] | None:
    """(front matter, the rest) of a note, or None. The dashes that end it are a line of their own: a `---` inside a
    title or a task used to cut the header there, and a paused job came back on without its folder."""
    m = re.match(r"---[ \t]*\r?\n(.*?)^---[ \t]*(?=\r?\n|\Z)", text, re.S | re.M)
    return (m[1], text[m.end():]) if m else None


def _day(v) -> date:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v).strip())


def _clock(v) -> time | None:
    if v in (None, ""):
        return None
    if isinstance(v, int):                    # YAML reads 12:40 as sexagesimal 760 (minutes)
        return time(v // 60 % 24, v % 60)
    h, _, m = str(v).strip().partition(":")
    return time(int(h), int(m or 0))


def _local(folder: Path, name: str, lo: date, hi: date, problems: list[str]) -> list[Event]:
    if not folder.is_dir():
        raise OSError(f"no event folder at {folder}")
    out = []
    for p in sorted(folder.glob("*.md")):
        try:
            d = _front(p)
            if not d or "type" not in d:
                continue                          # not an event note (the folder's overview page)
            title = str(d.get("title") or p.stem)
            task = str(d.get("autogod") or "").strip()
            all_day = bool(d.get("allDay")) or d.get("startTime") in (None, "")
            st, en = (None, None) if all_day else (_clock(d.get("startTime")), _clock(d.get("endTime")))
            if d["type"] == "single":
                first = _day(d["date"])
                last = _day(d.get("endDate") or first)
                if first <= hi and last >= lo:
                    out.append(Event(title, first, st, en, last, name, p, task=task))
            elif d["type"] == "recurring":
                days = d.get("daysOfWeek") or []
                want = {DAYS.index(str(x).upper()) for x in days if str(x).upper() in DAYS}
                if not want:
                    raise ValueError("a recurring event with no daysOfWeek")
                start_r = _day(d["startRecur"]) if d.get("startRecur") else lo
                end_r = _day(d["endRecur"]) if d.get("endRecur") else hi
                for i in range(7):
                    day = lo + timedelta(days=i)
                    if day.weekday() in want and start_r <= day <= end_r:
                        out.append(Event(title, day, st, en, day, name, p, recurring=True, task=task))
            else:
                problems.append(f"{p.name}: type '{d['type']}' isn't read yet")
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as e:
            problems.append(f"{p.name}: {e}")
    return out


# -- .ics files -----------------------------------------------------------------------------------------------------
def _lines(text: str) -> list[str]:
    """Unfold: a line starting with a space or tab continues the one before."""
    out: list[str] = []
    for ln in text.splitlines():
        if ln[:1] in (" ", "\t") and out:
            out[-1] += ln[1:]
        elif ln:
            out.append(ln)
    return out


def _when(key: str, value: str) -> tuple[date, time | None]:
    """DTSTART / DTEND / EXDATE as (day, time); time None for a VALUE=DATE. UTC (…Z) turns into this machine's
    local time; a TZID time is taken as written (the files seen so far are all one zone, America/New_York)."""
    v = value.strip()
    if "VALUE=DATE" in key and "VALUE=DATE-TIME" not in key or len(v) == 8:
        return date(int(v[:4]), int(v[4:6]), int(v[6:8])), None
    dt = datetime.strptime(v[:15], "%Y%m%dT%H%M%S")
    if v.endswith("Z"):
        dt = dt.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
    return dt.date(), dt.time()


def _on(prop: tuple[str, str] | None, first: date, d: date) -> time | None:
    """The local clock time a UTC start or end has on day d of its series. The series keeps its UTC time, so ours moves
    an hour when the clocks change. None when it is not a UTC time (or lands on another day: the first one is kept)."""
    if not prop or not prop[1].strip().endswith("Z") or len(prop[1].strip()) == 8:
        return None
    dt = datetime.strptime(prop[1].strip()[:15], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
    got = (dt + timedelta(days=(d - first).days)).astimezone()
    return got.time().replace(tzinfo=None) if got.date() == d else None


def _ical(p: Path, name: str, lo: date, hi: date, problems: list[str]) -> list[Event]:
    evs: list[dict] = []
    ev: dict | None = None
    for ln in _lines(p.read_text(encoding="utf-8")):
        if ln == "BEGIN:VEVENT":
            ev = {}
        elif ln == "END:VEVENT" and ev is not None:
            evs.append(ev)
            ev = None
        elif ev is not None and ":" in ln:
            key, _, value = ln.partition(":")
            base = key.split(";", 1)[0]
            if base == "EXDATE":
                ev.setdefault("EXDATE", []).extend((key, x) for x in value.split(","))
            else:
                ev[base] = (key, value) if base in ("DTSTART", "DTEND", "RECURRENCE-ID") else value
    # One moved or cancelled day of a repeating event is a VEVENT of its own, with the series' UID and the day it
    # replaces (RECURRENCE-ID): that day leaves the series, and a cancelled one is not shown at all.
    moved: dict[str, list] = {}
    for e in evs:
        if "RECURRENCE-ID" in e and e.get("UID"):
            moved.setdefault(e["UID"], []).append(e["RECURRENCE-ID"])
    out: list[Event] = []
    for e in evs:
        if e.get("STATUS", "").strip().upper() == "CANCELLED":
            continue
        if "RRULE" in e and "RECURRENCE-ID" not in e:
            e.setdefault("EXDATE", []).extend(moved.get(e.get("UID", ""), []))
        try:
            out += _expand(e, name, lo, hi)
        except (ValueError, KeyError) as err:
            problems.append(f"{name}: '{e.get('SUMMARY', '?')}': {err}")
    return out


def _expand(ev: dict, name: str, lo: date, hi: date) -> list[Event]:
    title = ev.get("SUMMARY", "(no title)").replace("\\,", ",").replace("\\;", ";")
    day, st = _when(*ev["DTSTART"])
    if "DTEND" in ev:
        eday, en = _when(*ev["DTEND"])
    else:
        eday, en = day, st
    if st is None:                                # an all-day DTEND is the day after the last one
        span = max(0, (eday - day).days - 1)
    else:
        span = max(0, (eday - day).days)
    skip = {_when(k, v)[0] for k, v in ev.get("EXDATE", [])}
    rule = ev.get("RRULE")
    if not rule:
        last = day + timedelta(days=span)
        return [Event(title, day, st, en, last, name)] if day <= hi and last >= lo else []
    r = dict(x.split("=", 1) for x in rule.split(";") if "=" in x)
    if r.get("FREQ") != "WEEKLY":
        raise ValueError(f"repeat rule {rule} isn't read yet")
    every = int(r.get("INTERVAL", "1"))
    until = _when("UNTIL", r["UNTIL"])[0] if "UNTIL" in r else None
    count = int(r["COUNT"]) if "COUNT" in r else None
    want = sorted(ICS_DAYS.index(x[-2:]) for x in r.get("BYDAY", "").split(",") if x[-2:] in ICS_DAYS) \
        or [day.weekday()]
    out, n = [], 0
    week0 = day - timedelta(days=day.weekday())
    w = 0
    while True:
        base = week0 + timedelta(weeks=w * every)
        if base > hi or (until and base > until):
            break
        for wd in want:
            d = base + timedelta(days=wd)
            if d < day:
                continue
            if (until and d > until) or (count is not None and n >= count):
                return out
            n += 1
            if lo <= d <= hi and d not in skip:
                at, to = _on(ev["DTSTART"], day, d) or st, _on(ev.get("DTEND"), eday, d + timedelta(days=span)) or en
                out.append(Event(title, d, at, to, d + timedelta(days=span), name, recurring=True))
        w += 1
    return out


# -- writing event notes (Obsidian event notes are the home calendar) ------------------------
# New notes go to the plugin's first local calendar ("My Events"), in the plugin's own front matter, so Obsidian shows
# them the same as one made there. A change rewrites the front matter only: the note's text and any key AUTOGOD does
# not know about stay as they were. Times are written as "HH:MM" strings (quoted, or YAML reads 12:40 as a number).
BAD_NAME = set('\\/:*?"<>|#^[]')


def home(vault: Path) -> tuple[str, Path]:
    """(name, folder) of the calendar AUTOGOD writes to: the plugin's first local one. Raises naming what is wrong."""
    for s in sources(vault):
        if s.get("type") == "local" and s.get("directory"):
            folder = vault / str(s["directory"])
            if not folder.is_dir():
                raise OSError(f"the {s.get('name') or 'local'} calendar's folder {folder} is missing")
            return str(s.get("name") or "My Events"), folder
    raise ValueError("Full Calendar has no local calendar to write to: add one in Obsidian first")


@dataclass
class Draft:
    """One event note's fields, as the form edits them. days empty = a one-off on `day`; else it repeats on those
    weekdays (0 = Monday) from `day` on, until `until` when set."""
    title: str
    day: date
    start: time | None = None        # None = all day
    end: time | None = None
    last: date | None = None         # a one-off all-day span's last day
    days: tuple[int, ...] = ()
    until: date | None = None
    task: str = ""                   # set = an AUTOGOD job
    cwd: str = ""
    on: bool = True
    path: Path | None = None         # the note it came from (None = new)


def _hhmm(t: time) -> str:
    return f"{t.hour:02d}:{t.minute:02d}"


def read(path: Path) -> Draft:
    """The note at path as a Draft. Raises ValueError when it is not an event note AUTOGOD can edit."""
    d = _front(path)
    if not d or d.get("type") not in ("single", "recurring"):
        raise ValueError(f"{path.name} isn't an event note AUTOGOD can edit")
    all_day = bool(d.get("allDay")) or d.get("startTime") in (None, "")
    st, en = (None, None) if all_day else (_clock(d.get("startTime")), _clock(d.get("endTime")))
    task, cwd, on = str(d.get("autogod") or ""), str(d.get("autogod_cwd") or ""), d.get("autogod_on", True) is not False
    title = str(d.get("title") or path.stem)
    if d["type"] == "single":
        first = _day(d["date"])
        last = _day(d["endDate"]) if d.get("endDate") else None
        return Draft(title, first, st, en, last if last and last != first else None, (), None, task, cwd, on, path)
    days = tuple(sorted(DAYS.index(str(x).upper()) for x in d.get("daysOfWeek") or [] if str(x).upper() in DAYS))
    first = _day(d["startRecur"]) if d.get("startRecur") else date.today()
    until = _day(d["endRecur"]) if d.get("endRecur") else None
    return Draft(title, first, st, en, None, days, until, task, cwd, on, path)


def _name(folder: Path, dr: Draft) -> Path:
    stem = "".join(c for c in dr.title if c not in BAD_NAME).strip() or "event"
    stem = (f"{dr.day.isoformat()} {stem}" if not dr.days else f"(Every {' '.join(DAYS[i] for i in dr.days)}) {stem}")
    p, n = folder / f"{stem}.md", 2
    while p.exists():
        p, n = folder / f"{stem} {n}.md", n + 1
    return p


def write(vault: Path, dr: Draft) -> Path:
    """Save the draft: a new note in the home calendar, or the note it came from with its front matter changed.
    Returns the note's path. Raises OSError / ValueError in plain words."""
    if not dr.title.strip():
        raise ValueError("give it a title")
    if dr.start is None and dr.task:
        raise ValueError("a job needs a start time: that is when it runs")
    if dr.start and dr.end and dr.end <= dr.start:
        raise ValueError("the end time is before the start time")
    if dr.path is None:
        _, folder = home(vault)
        path, front, body = _name(folder, dr), {}, "\n"
    else:
        path = dr.path
        text = path.read_text(encoding="utf-8")
        parts = _split(text)
        if parts is None:
            raise ValueError(f"{path.name} has no front matter to change")
        front = yaml.safe_load(parts[0]) or {}
        body = parts[1]
    for k in ("date", "endDate", "daysOfWeek", "startRecur", "endRecur", "startTime", "endTime",
              "autogod", "autogod_cwd", "autogod_on"):
        front.pop(k, None)
    front["title"] = dr.title.strip()
    front["allDay"] = dr.start is None
    if dr.start is not None:
        front["startTime"] = _hhmm(dr.start)
        if dr.end is not None:
            front["endTime"] = _hhmm(dr.end)
    if dr.days:
        front["type"] = "recurring"
        front["daysOfWeek"] = [DAYS[i] for i in dr.days]
        front["startRecur"] = dr.day
        if dr.until:
            front["endRecur"] = dr.until
    else:
        front["type"] = "single"
        front["date"] = dr.day
        if dr.last and dr.last != dr.day:
            front["endDate"] = dr.last
    if dr.task.strip():
        front["autogod"] = dr.task.strip()
        if dr.cwd.strip():
            front["autogod_cwd"] = dr.cwd.strip()
        if not dr.on:
            front["autogod_on"] = False
    out = "---\n" + yaml.safe_dump(front, sort_keys=False, allow_unicode=True, width=1000) + "---" + body
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:      # newline='': stays LF on Windows (Syncthing, Obsidian)
        f.write(out)
    tmp.replace(path)
    return path


def set_on(vault: Path, path: Path, on: bool) -> None:
    """Pause or resume a job by its note (the service reads the note, so that is where it has to change)."""
    dr = read(path)
    dr.on = on
    write(vault, dr)


def move(vault: Path, path: Path, day: date, start: time | None = None) -> Path:
    """Move a one-off event to another day, its span and length kept; with start, to that time too (the end moves with
    it). A weekly repeat has no single day to move (the plugin's notes hold no per-day exceptions): change its days."""
    dr = read(path)
    if dr.days:
        raise ValueError("it repeats every week: change its days instead")
    if dr.last:
        dr.last = dr.last + (day - dr.day)
    dr.day = day
    if start is not None:
        if dr.start is not None and dr.end is not None:
            length = datetime.combine(day, dr.end) - datetime.combine(day, dr.start)
        else:
            length = timedelta(minutes=30)
        dr.start, dr.last = start, None
        end = datetime.combine(day, start) + max(length, timedelta(minutes=5))
        dr.end = end.time() if end.date() == day else time(23, 59)
    return write(vault, dr)


def remove(path: Path) -> None:
    """Delete an event note. Only notes inside a local calendar folder are ever passed here."""
    path.unlink()


# -- jobs: the notes with an `autogod` task, for the automations service on the server ---------------------------
def jobs(vault: Path) -> tuple[list[dict], list[str]]:
    """([job], problems) from the home calendar's folder. A job: note (its path inside the vault, the key), name,
    task, cwd, on, when ({date, days, at, from, until}: what next_fire needs) and label (the schedule in words)."""
    out, problems = [], []
    _, folder = home(vault)
    for p in sorted(folder.glob("*.md")):
        try:
            d = _front(p)
            if not d or not str(d.get("autogod") or "").strip():
                continue
            dr = read(p)
            if dr.start is None:
                problems.append(f"{p.name}: a job needs a start time")
                continue
            when = {"date": None if dr.days else dr.day.isoformat(), "days": list(dr.days),
                    "at": _hhmm(dr.start), "from": dr.day.isoformat(),
                    "until": dr.until.isoformat() if dr.until else None}
            out.append({"note": p.relative_to(vault).as_posix(), "name": dr.title, "task": dr.task,
                        "cwd": dr.cwd, "on": dr.on, "when": when, "label": label(when)})
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as e:
            problems.append(f"{p.name}: {e}")
    return out, problems


def label(when: dict) -> str:
    """'Mon Wed Fri 9:00 AM' / 'Nov 20 9:00 AM' / 'daily 9:00 AM'."""
    h, m = (int(x) for x in when["at"].split(":"))
    at = f"{h % 12 or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"
    if when.get("date"):
        d = date.fromisoformat(when["date"])
        return f"{d:%b} {d.day} {at}"
    days = when.get("days") or []
    if len(days) == 7:
        return f"daily {at}"
    if days == [0, 1, 2, 3, 4]:
        return f"weekdays {at}"
    return " ".join(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[i] for i in days) + f" {at}"


def next_fire(when: dict, after: datetime) -> datetime | None:
    """The first start strictly after `after` (local time), or None when there is none left."""
    h, m = (int(x) for x in when["at"].split(":"))
    if when.get("date"):
        t = datetime.combine(date.fromisoformat(when["date"]), time(h, m))
        return t if t > after else None
    first = date.fromisoformat(when["from"]) if when.get("from") else after.date()
    until = date.fromisoformat(when["until"]) if when.get("until") else None
    days = set(when.get("days") or [])
    d = max(first, after.date())
    for _ in range(8):
        if until and d > until:
            return None
        t = datetime.combine(d, time(h, m))
        if d.weekday() in days and t > after:
            return t
        d += timedelta(days=1)
    return None
