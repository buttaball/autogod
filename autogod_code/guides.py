"""Guides: knowledge the model opens on demand instead of carrying it in the system prompt.

Three roots: the user's own (<memory_dir>/guides/), the ones the agent wrote itself (~/.autogod/guides/learned/)
and the ones that ship with the app (autogod_code/guides/). A guide is name.md, or a folder name/ with index.md
plus page files. The first lines carry `description: ...` (one line, what it covers: the model matches on it).
A personal guide beats a learned one, a learned one beats a built-in one of the same name.
None of it is in the system prompt: a message that a guide fits carries its name + description (hint()), and the guide
tool finds, loads, saves or patches.

Learned guides keep every version they replace in .journal.json next to them, so any of it can be put back
(undo_learned). Nothing here ever writes in memory_dir: that folder is the user's brain.

Learned guides are shared across machines: the AUTOGOD core on the server owns them (shared.py
is the wire). Every read here is of the local copy in ~/.autogod/guides/learned/, which sync() refreshes from the
core; every change goes to the core first and, when it does not answer, is made locally and waits in the outbox
(.outbox.jsonl in that folder) until it does. The first contact uploads what the core does not have yet."""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
from pathlib import Path

from . import problems, shared
from .config import HOME, machine_name, make_private

BUILTIN = Path(__file__).parent / "guides"
LEARNED = HOME / "guides" / "learned"   # the agent's own guides, never in memory_dir
_DEFAULT = LEARNED                      # sharing is only for the real folder (a check that points LEARNED elsewhere stays local)
OUTBOX = ".outbox.jsonl"                # changes the core has not heard yet, oldest first
SYNCED = ".synced.json"                 # what each one read when it last matched the core: anything else is a hand edit
JOURNAL = ".journal.json"               # every version of them, oldest first
REVIEWS = ".reviews.json"              # what the look back at a turn did, per day: {"": {"saved": 1, ...}}
CAP = 12000      # characters in one load
NAME_MAX = 48    # a guide name, as a file name
DESC_MAX = 200
BODY_MAX = 8000
KEEP = 20        # versions kept per guide
KEEP_ALL = 200   # entries kept in the journal
KEEP_DAYS = 14   # days of review counts kept
HINT_MIN = 6.0   # match(): the least score that names a guide on a message by itself


def roots(memory_dir: Path | None) -> list[Path]:
    """Search order, first wins: personal, then learned, then built-in."""
    return ([Path(memory_dir) / "guides"] if memory_dir else []) + [LEARNED, BUILTIN]


def _slug(name: str) -> str:
    """A guide name as a file name: lowercase words joined by single dashes ('' when nothing is left)."""
    # cut, then strip: cut last, a long name could end on its 48th character with a dash, and every later call
    # (which slugs the name again) then looked for a different file
    return re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9]+", "-", str(name).strip().lower())).strip("-")[:NAME_MAX].strip("-")


def _read(p: Path, blocked=None, missing_ok: bool = False) -> str:
    """A guide's text. A blocked folder reads as "" on purpose; a file that can't be read raises with its path."""
    try:
        rp = p.resolve()
        if blocked and (blocked(p) or blocked(rp)):
            return ""
        return p.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        if missing_ok:
            return ""
        raise RuntimeError(f"can't read guide {p}: it is gone") from None
    except (OSError, UnicodeDecodeError, ValueError) as e:
        raise RuntimeError(f"can't read guide {p}: {e}") from e


def _described(p: Path, blocked=None) -> str:
    """The description line of a guide; a guide that can't be read shows why in its place."""
    try:
        return _description(_read(p, blocked))
    except RuntimeError as e:
        return f"({e})"


def _description(text: str) -> str:
    for line in text.splitlines()[:8]:
        if line.lower().startswith("description:"):
            return line.split(":", 1)[1].strip().strip("\"'")
    return ""


def _pages(folder: Path) -> list[str]:
    try:
        return sorted(f.stem for f in folder.glob("*.md") if f.stem != "index")
    except FileNotFoundError:
        return []
    except OSError as e:
        problems.warn(f"Can't list the guide pages in {folder}: {e}", f"guides {folder}")
        return []


def find(memory_dir: Path | None, blocked=None) -> dict[str, Path]:
    """name -> the guide's file (name.md) or its index.md."""
    found: dict[str, Path] = {}
    for root in reversed(roots(memory_dir)):          # built-in first, then personal overwrites
        try:
            items = sorted(root.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            continue                       # no such guides folder (yet)
        except OSError as e:
            problems.warn(f"Can't list the guides in {root}: {e}", f"guides {root}")
            continue
        for p in items:
            try:
                rp = p.resolve()
            except OSError:
                continue
            if blocked and (blocked(p) or blocked(rp)):
                continue
            if p.suffix == ".md" and p.is_file():
                for k in list(found.keys()):
                    if k.lower() == p.stem.lower():
                        del found[k]
                found[p.stem] = p
            elif p.is_dir() and (p / "index.md").is_file():
                for k in list(found.keys()):
                    if k.lower() == p.name.lower():
                        del found[k]
                found[p.name] = p / "index.md"
    return found


def index(memory_dir: Path | None, blocked=None) -> list[tuple[str, str, list[str]]]:
    """[(name, description, page names)], sorted by name."""
    out = []
    for name, p in sorted(find(memory_dir, blocked).items()):
        pages = _pages(p.parent) if p.name == "index.md" else []
        out.append((name, _described(p, blocked) or "(no description)", pages))
    return out


# Words that say nothing about which guide fits.
_COMMON = frozenset("""a about after again all also an and any are as at back be been before but by can check checking could did do does
doing done dont each every find for from get getting give go going good got had has have he help her here him his how i if in into
is isnt it its ive just keep know let lets like look looking make makes making me more my need new no not now of off ok okay
on one only or other our out over please put right run running same see set she should show so some start still stop take tell than that
thats the their them then there these they thing things think this those to too try trying up us use used user using very via want
wants was way we were what whats when where which while who why will with work working would yeah yes you your""".split())
HINT_TAG = "[guides:"     # starts the block hint() puts in front of a message (sessions.BLOCKS keeps it off the screen)
HINTS = 3                 # guides named on one message at most


def _words(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z0-9]+", text.lower().replace("'", "")):
        if len(w) < 3 or w in _COMMON:
            continue
        for end in ("ing", "ed", "es", "s"):       # scraping / scraped / scrapes: one word
            if w.endswith(end) and len(w) - len(end) >= 4:
                w = w[:-len(end)]
                break
        out.add(w[:-1] if w.endswith("e") and len(w) > 4 else w)
    return out


def match(memory_dir: Path | None, text: str, blocked=None, n: int = HINTS, loose: bool = False) -> list[tuple[str, str]]:
    """[(name, description)] of the guides that fit text, best first. A word few guides have counts for more, one in
    the guide's name counts double. loose (the model searched on purpose): one shared word is enough."""
    want = _words(text)
    rows = [(name, desc, _words(name), _words(desc)) for name, desc, _ in index(memory_dir, blocked)] if want else []
    have = {w: sum(w in a or w in b for _, _, a, b in rows) for w in want}
    scored = []
    for name, desc, a, b in rows:
        hit = want & (a | b)
        score = sum(math.log(1 + len(rows) / have[w]) * (2 if w in a else 1) for w in hit)
        if hit and (loose or (len(hit) >= 2 and hit & a and score >= HINT_MIN)):
            scored.append((score, name, desc))
    scored.sort(key=lambda r: (-r[0], r[1]))
    if not loose and scored:
        scored = [r for r in scored if r[0] >= scored[0][0] * 0.6]      # far behind the best one: noise
    return [(name, desc) for _, name, desc in scored[:n]]


def hint(memory_dir: Path | None, text: str, blocked=None, seen: str = "") -> str:
    """The block that goes in front of a message a guide fits ('' when none does), with no blank line in it. The guides
    used to be listed in the system prompt: 15,000 characters in every chat, and every guide learned changed it, so the
    card read the whole prompt again. seen: what the chat already holds, so none is named twice."""
    rows = [(n, d) for n, d in match(memory_dir, text, blocked) if f"\n{n}: " not in seen]
    if not rows:
        return ""
    return f"{HINT_TAG} these may fit; open one with the guide tool if it does]\n" + "\n".join(
        f"{n}: {' '.join(d.split())}" for n, d in rows) + "\n\n"


def lookup(memory_dir: Path | None, text: str, blocked=None) -> str:
    """The guide tool's action find: the closest guides, or the names there are."""
    rows = match(memory_dir, text, blocked, 8, loose=True)
    if rows:
        return "\n".join(f"{n}: {d}" for n, d in rows)
    return f"No guide matches {text!r}. Guides: " + (", ".join(n for n, _, _ in index(memory_dir, blocked)) or "(none)")


def load(memory_dir: Path | None, name: str, page: str = "", blocked=None) -> tuple[bool, str]:
    """(found, text). Unknown name or page: the text lists what exists."""
    found = find(memory_dir, blocked)
    target_name = (name or "").strip().lower()
    hit_key = next((k for k in found if k.lower() == target_name), None)
    if hit_key is None:
        return False, f"No guide named {name!r}. Closest:\n" + lookup(memory_dir, str(name or ""), blocked)
    p = found[hit_key]
    pages = _pages(p.parent) if p.name == "index.md" else []
    _used(p, hit_key)
    target_page = (page or "").strip().lower().removesuffix(".md")
    if target_page:
        page_hit = next((pg for pg in pages if pg.lower() == target_page), None)
        if not page_hit:
            return False, f"No page {page!r} in guide {hit_key}. Pages: " + (", ".join(pages) or "(none)")
        target_file = p.parent / f"{page_hit}.md"
        try:
            rp = target_file.resolve()
        except OSError:
            return False, f"Guide file {target_file} cannot be accessed."
        if blocked and (blocked(target_file) or blocked(rp)):
            return False, "Refused: that guide is in a private, blocked folder."
        try:
            text = _read(target_file, blocked)
        except RuntimeError as e:
            return False, str(e)
    else:
        try:
            rp = p.resolve()
        except OSError:
            return False, f"Guide file {p} cannot be accessed."
        if blocked and (blocked(p) or blocked(rp)):
            return False, "Refused: that guide is in a private, blocked folder."
        try:
            text = _read(p, blocked)
        except RuntimeError as e:
            return False, str(e)
        if pages:
            text += "\n\nPages (ask for one with page): " + ", ".join(pages)
    if len(text) > CAP:
        text = text[:CAP].rstrip() + "\n[trimmed to the first %d characters]" % CAP
    return True, text


def topic(memory_dir: Path | None, word: str, blocked=None) -> tuple[bool, str]:
    """/help <word> for the user: the page of AUTOGOD's own manual (or any guide, or a page of one) that matches word,
    the same text the model reads (one source for them and the model). An exact page or guide name
    wins, then one that starts with word, then one that contains it. Not counted as a use. (found, text)."""
    w = _slug(word)
    found = find(memory_dir, blocked)
    cands: list[tuple[str, Path]] = []                 # (shown name, file): pages of a folder guide, then the guides
    for name, p in sorted(found.items()):
        if p.name == "index.md":
            cands += [(pg, p.parent / f"{pg}.md") for pg in _pages(p.parent)]
        cands.append((name, p))
    for test in (lambda n: n == w, lambda n: n.startswith(w), lambda n: w in n):
        hits = [c for c in cands if w and test(_slug(c[0]))]
        if len({h[0] for h in hits}) == 1:              # one name (a page and a guide can share it: the page wins)
            name, p = hits[0]
            try:
                text = _read(p, blocked)
            except RuntimeError as e:
                return False, str(e)
            body = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S).strip()     # the description front matter
            if p.name == "index.md" and _pages(p.parent):
                body += "\n\nPages: " + ", ".join(_pages(p.parent)) + " (/help <page>)"
            return True, body
        if len(hits) > 1:
            return False, f"Several topics match {word!r}: " + ", ".join(sorted({h[0] for h in hits})) + "."
    return False, f"No topic {word!r}. Topics: " + ", ".join(sorted({c[0] for c in cands})) + "."


def kinds(memory_dir: Path | None, blocked=None) -> list[tuple[str, str, str]]:
    """Every guide the model can open, as (kind, name, description): yours, learned, built-in (the winner of a name)."""
    out = []
    personal = Path(memory_dir) / "guides" if memory_dir else None
    for name, p in sorted(find(memory_dir, blocked).items()):
        kind = ("yours" if personal and personal in p.parents else "learned" if LEARNED in p.parents else "built-in")
        out.append((kind, name, _described(p, blocked) or "(no description)"))
    return out


# -- learned guides: the agent's own, in ~/.autogod/guides/learned/ ---------------------------------


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


def _write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    make_private(p.parent, True)
    p.write_text(text.rstrip() + "\n", encoding="utf-8", newline="\n")   # newline=: this machine turns \n into \r\n
    make_private(p, False)


def _name_in(root: Path, slug: str) -> bool:
    """Does this root hold a guide with that name (a file or a folder, any letter case)?"""
    try:
        return any(p.stem.lower() == slug for p in root.iterdir())
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as e:               # "not there" would let a save overwrite what is there
        raise RuntimeError(f"can't list the guides in {root}: {e}") from e


def _taken(slug: str, memory_dir: Path | None) -> str:
    """Why the name is not free for a learned guide: "personal", "built-in", or "" when it is free."""
    for root in roots(memory_dir):
        if root != LEARNED and _name_in(root, slug):
            return "built-in" if root == BUILTIN else "personal"
    return ""


def _guide_text(slug: str, description: str, body: str) -> str:
    """A learned guide as a file: the description line the index reads, then the text."""
    desc = " ".join(str(description).split())[:DESC_MAX] or slug.replace("-", " ")
    return f"---\ndescription: {desc}\n---\n\n{str(body).strip()[:BODY_MAX]}"


def _load_json(p: Path, kind: type):
    """A small JSON file of the given type: missing is empty; unreadable or the wrong shape raises with the path
    (the next write would otherwise replace it with a blank one)."""
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return kind()
    except (OSError, ValueError) as e:
        raise RuntimeError(f"can't read {p}: {e}; fix or move it, it will not be overwritten") from e
    if not isinstance(d, kind):
        raise RuntimeError(f"{p} must hold a JSON {kind.__name__}, got {type(d).__name__}; it will not be overwritten")
    return d


def _journal() -> list[dict]:
    return [e for e in _load_json(LEARNED / JOURNAL, list) if isinstance(e, dict)]


def _journal_add(entry: dict) -> None:
    """Record one change with the text it replaced, keeping the newest KEEP versions of each guide."""
    entry = {**entry, "who": machine_name()}
    entries, seen, keep = [*_journal(), entry], {}, []
    for e in reversed(entries):
        n = str(e.get("name") or "")
        seen[n] = seen.get(n, 0) + 1
        if seen[n] <= KEEP:
            keep.append(e)
    _write(LEARNED / JOURNAL, json.dumps(keep[:KEEP_ALL][::-1], ensure_ascii=False))


def save(name: str, description: str, body: str, memory_dir: Path | None = None) -> tuple[bool, str]:
    """Write a new learned guide. (False, why) when the name is empty or already a personal, learned or
    built-in guide: a learned guide never overwrites one the user or the app owns."""
    slug = _slug(name)
    if not slug:
        return False, "a guide name needs letters or digits, lowercase, words joined by dashes."
    if not str(body).strip():
        return False, f"{slug} has no text to save."
    kind = _taken(slug, memory_dir)
    if kind:
        return False, f"{slug} is a {kind} guide; learned guides cannot overwrite those."
    with _sync_lock:
        if _share():
            r = _ask("/guides/save", {"name": slug, "description": description, "body": body})
            if r is not None:
                if not r.get("ok"):
                    return False, str(r.get("error") or "the core refused it.")
                sync(True)
                return True, slug
        if (LEARNED / f"{slug}.md").is_file():
            return False, f"{slug} is already a learned guide. Patch it instead of saving it again."
        text = _guide_text(slug, description, body)
        _write(LEARNED / f"{slug}.md", text)
        _journal_add({"at": _now(), "name": slug, "action": "save", "prev": None, "text": text})
        _queue({"op": "put", "name": slug, "description": description, "body": body})
        return True, slug


def patch(name: str, description: str, body: str, memory_dir: Path | None = None) -> tuple[bool, str]:
    """Rewrite a learned guide (an empty description keeps the one it has). The version it replaces goes in the
    journal, so /guides undo puts it back."""
    slug = _slug(name)
    p = LEARNED / f"{slug}.md"
    with _sync_lock:
        if slug and _share():
            r = _ask("/guides/patch", {"name": slug, "description": description, "body": body})
            if r is not None:
                if not r.get("ok"):
                    return False, str(r.get("error") or "the core refused it.")
                sync(True)
                return True, slug
        if not slug or not p.is_file():
            return False, f"there is no learned guide {slug or name} to patch. Save it as a new one instead."
        prev = _read(p)
        text = _guide_text(slug, description or _description(prev), body)
        _write(p, text)
        _journal_add({"at": _now(), "name": slug, "action": "patch", "prev": prev, "text": text})
        _queue({"op": "put", "name": slug, "description": description, "body": body})
        return True, slug


def undo_learned(name: str = "") -> tuple[bool, str]:
    """Put back the version before the last learned change (undoing a save deletes the guide); with a name, the
    last change of that guide. A toggle: calling it again re-applies what it removed. (False, why) when there is
    nothing to put back."""
    slug = _slug(name)
    with _sync_lock:
        if _share():
            r = _ask("/guides/undo", {"name": slug})
            if r is not None:
                if not r.get("ok"):
                    return False, str(r.get("error") or "the core refused it.")
                sync(True)
                return True, str(r.get("name") or slug)
        entries = [e for e in _journal() if not slug or str(e.get("name") or "") == slug]
        if not entries:
            return False, (f"nothing learned about {slug}." if slug else "nothing learned to undo.")
        e = entries[-1]
        slug = str(e.get("name") or "")
        p = LEARNED / f"{slug}.md"
        now = _read(p) if p.is_file() else None
        back = e.get("prev")
        if back is None:
            try:
                p.unlink()
            except OSError:
                pass
        else:
            _write(p, str(back))
        _journal_add({"at": _now(), "name": slug, "action": "undo", "prev": now, "text": back})
        _queue({"op": "undo", "name": slug})
        return True, slug


def _used(p: Path, name: str) -> None:
    """A learned guide was opened: tell the core (the nightly dream drops guides nobody opens). Fire and forget, through
    the outbox like every other change, so it never waits and never fails a load."""
    try:
        if p.parent == LEARNED and _share():
            _queue({"op": "used", "name": name})
            refresh_async(0)
    except OSError:
        pass


def review_log(kind: str) -> None:
    """Count what a self-review did today: "saved", "patched" or "none". Raises when the counts can't be read or written."""
    if kind not in ("saved", "patched", "none"):
        return
    try:
        with _sync_lock:
            d = _reviews()
            day = d.setdefault(time.strftime("%Y-%m-%d"), {})
            day[kind] = int(day.get(kind) or 0) + 1
            _write(LEARNED / REVIEWS, json.dumps(dict(sorted(d.items())[-KEEP_DAYS:])))
            if _share():
                _queue({"op": "review", "kind": kind})   # sent by a background thread: this runs inside a turn
                refresh_async(0)
    except OSError as e:
        raise RuntimeError(f"can't write {LEARNED / REVIEWS}: {e}") from e


def review_today() -> dict[str, int]:
    """{saved, patched, none} for today's self-reviews."""
    day = _reviews().get(time.strftime("%Y-%m-%d")) or {}
    return {k: int(day.get(k) or 0) for k in ("saved", "patched", "none")}


def _reviews() -> dict:
    return {k: v for k, v in _load_json(LEARNED / REVIEWS, dict).items() if isinstance(v, dict)}


def learned_path(name: str) -> Path:
    """The file of a learned guide (the screen opens it to read or edit)."""
    return LEARNED / f"{_slug(name)}.md"


def learned_description(name: str) -> str:
    """One line: what a learned guide covers ('' when there is no such guide)."""
    return _description(_read(LEARNED / f"{_slug(name)}.md", missing_ok=True))


def learned_index() -> list[tuple[str, str]]:
    """[(name, description)] of the learned guides only (the look back may patch one of these)."""
    out = []
    for p in _items(LEARNED):
        out.append((p.stem, _described(p / "index.md" if p.is_dir() else p) or "(no description)"))
    return sorted(out)


def learned_list() -> list[dict]:
    """The learned guides, newest change first: {name, description, at, action, versions}. A guide with no journal
    entry (one the user wrote by hand in that folder) is listed too, with no time."""
    refresh(10)
    counts: dict[str, int] = {}
    for e in _journal():
        n = str(e.get("name") or "")
        counts[n] = counts.get(n, 0) + 1
    rows, seen = [], set()
    for e in reversed(_journal()):
        n = str(e.get("name") or "")
        if not n or n in seen:
            continue
        seen.add(n)
        p = LEARNED / f"{n}.md"
        if not p.is_file():
            continue                 # removed (deleted, or a save that was undone): not listed, its history stays
        rows.append({"name": n, "at": str(e.get("at") or ""), "action": str(e.get("action") or ""),
                     "who": str(e.get("who") or ""), "versions": counts.get(n, 0),
                     "description": _described(p)})
    for p in _items(LEARNED):
        if p.stem.lower() not in seen:
            rows.append({"name": p.stem, "at": "", "action": "", "who": "", "versions": 0,
                         "description": _described(p)})
    return rows


def _items(root: Path) -> list[Path]:
    """The guide files and folders in a root (a dot file like the journal is never a guide)."""
    try:
        return [p for p in sorted(root.iterdir())
                if not p.name.startswith(".") and (p.is_dir() and (p / "index.md").is_file()
                                                   or p.suffix == ".md" and p.is_file())]
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError as e:
        raise RuntimeError(f"can't list the guides in {root}: {e}") from e


# -- shared with the other machines (the core on the server owns the guides) -----------------------

_sync_lock = threading.RLock()
_last_sync = 0.0
_busy = False
_sync_error = ""        # why the last sync broke (a core that is merely down is not an error); shown once by take_sync_error


def _share() -> bool:
    return LEARNED == _DEFAULT and shared.enabled()


def source() -> str:
    """Where the list on screen came from: "shared" (the core answered), "offline copy" (it did not, this machine's own
    copy), or "" (no core set up on this machine)."""
    if not _share():
        return ""
    return "shared" if shared.online else ("offline copy" if shared.tried else "")


def _ask(path: str, body: dict) -> dict | None:
    """One change, to the core. Anything still waiting in the outbox goes first, so the order is kept."""
    if (LEARNED / OUTBOX).is_file() and not sync(True):
        return None
    return shared.call("POST", path, {**body, "who": machine_name(), "at": _now(), "id": _op_id()})


def _op_id() -> str:
    return f"{machine_name()}-{time.time_ns()}"


def _queue(op: dict) -> None:
    """A change made while the core did not answer: kept until it does (never lost, never blocks)."""
    if _share():
        shared.outbox_add(LEARNED / OUTBOX, {**op, "who": machine_name(), "at": _now(), "id": _op_id()})


def _flush() -> bool:
    """Send the outbox, oldest first. True when it is empty. A change the core refuses on purpose is dropped."""
    box = LEARNED / OUTBOX
    with shared.lock():
        rows = shared.outbox_read(box)
    sent = set()
    ok = True
    for op in rows:
        path = {"put": "/guides/put", "undo": "/guides/undo", "review": "/guides/review",
                "used": "/guides/used"}.get(str(op.get("op")))
        r = shared.call("POST", path, op) if path else {"ok": False}
        if r is None:
            ok = False
            break
        sent.add(op.get("id"))
    with shared.lock():
        shared.outbox_write(box, [d for d in shared.outbox_read(box) if d.get("id") not in sent])
    return ok


def _local_state() -> tuple[dict, list]:
    return ({p.stem: _read(p) for p in _items(LEARNED) if p.suffix == ".md"}, _journal())


def _migrate() -> bool:
    """First contact: give the core the learned guides (and their history) it does not have yet. Safe to repeat."""
    if shared.state().get("migrated"):
        return True
    gs, journal = _local_state()
    r = shared.call("POST", "/guides/import", {"guides": gs, "journal": journal, "who": machine_name()})
    if r is None or r.get("ok") is False:
        return False
    shared.set_state(migrated=True)
    return True


def _sum(text: str) -> str:
    return hashlib.sha1(text.strip().encode("utf-8")).hexdigest()


def _take_hand_edits() -> None:
    """A learned guide changed or added by hand in its folder (the /guides editor, Obsidian) goes in the outbox like
    any other change. The core never heard of those, so the next sync put its older text back over them."""
    known = _load_json(LEARNED / SYNCED, dict)
    waiting = {_slug(d.get("name") or "") for d in shared.outbox_read(LEARNED / OUTBOX)}
    last = {str(e.get("name") or ""): e.get("text") for e in _journal()}
    changed = False
    for p in _items(LEARNED):
        name, text = _slug(p.stem), _read(p) if p.suffix == ".md" else ""
        if not text or not name or name in waiting or known.get(p.stem) == _sum(text):
            continue
        if str(last.get(name) or "").strip() == text:       # AUTOGOD's own change (it is in the history), or a plain copy
            continue
        if not known and name not in last:                  # the first run of this check, and no history to go by: the
            continue                                        # core's list says what it is (_apply keeps it if it's new)
        m = re.match(r"---\n.*?\n---\n*", text, re.S)
        body = text[m.end():].strip() if m else text
        if not body:
            continue
        if len(body) > BODY_MAX:
            problems.warn(f"The guide {p.stem} is {len(body):,} characters; shared guides hold {BODY_MAX:,}. Your version "
                          f"stays in {p} on this machine only until it is shorter.", f"guide-long {p.stem}")
            continue
        _queue({"op": "put", "name": name, "description": _description(text), "body": body})
        known[p.stem] = _sum(text)
        changed = True
    if changed:
        _write(LEARNED / SYNCED, json.dumps(known))


def _too_long(p: Path) -> bool:
    """A hand edit too long to share: _take_hand_edits said so, and the core's copy does not go over it."""
    text = _read(p, missing_ok=True)
    m = re.match(r"---\n.*?\n---\n*", text, re.S)
    return len(text[m.end():].strip() if m else text) > BODY_MAX


def _apply(st: dict) -> None:
    """Make the local copy match the core's: its guides, their history, today's counts. A file the core never had
    stays (it was dropped in by hand and is still on its way there); one the core deleted goes here too."""
    gs = st.get("guides") if isinstance(st.get("guides"), dict) else {}
    known = _load_json(LEARNED / SYNCED, dict)
    had = {str(e.get("name") or "") for e in _journal()} | set(known)
    for n, text in gs.items():
        p = LEARNED / f"{_slug(n)}.md"
        if _read(p, missing_ok=True) != str(text).strip() and not _too_long(p):
            _write(p, str(text))
    for p in _items(LEARNED):
        if p.suffix != ".md" or p.stem in gs or _too_long(p):
            continue
        twin = LEARNED / f"{_slug(p.stem)}.md"
        if _slug(p.stem) in gs and p.samefile(twin):        # Foo.md is foo.md on Windows
            continue
        if p.stem in had or _slug(p.stem) in gs:
            try:
                p.unlink()
            except OSError:
                pass
    _write(LEARNED / SYNCED, json.dumps({_slug(n): _sum(str(t)) for n, t in gs.items()}))
    _write(LEARNED / JOURNAL, json.dumps(st.get("journal") or [], ensure_ascii=False))
    _write(LEARNED / REVIEWS, json.dumps(st.get("reviews") or {}))


def sync(force: bool = False) -> bool:
    """Bring this machine and the core together: send what waited in the outbox, upload what the core lacks (once),
    then copy the core's guides here. True when the core answered. Never raises: a sync that breaks (a file here
    that can't be read or written, bad settings) is kept for take_sync_error, which the next turn shows."""
    global _last_sync, _sync_error
    try:
        with _sync_lock:
            if not _share():
                return False
            if force:
                shared.forget_down()
            _last_sync = time.monotonic()
            if shared.state().get("migrated"):        # before that, _migrate uploads everything here anyway
                _take_hand_edits()
            if not _flush() or not _migrate():
                return False
            r = shared.call("GET", "/guides/state", params={"etag": "" if force else shared.state().get("guides_etag", "")})
            if r is None or not r.get("ok"):
                return False
            if not r.get("same"):
                _apply(r)
            shared.set_state(guides_etag=r.get("etag", ""))
            return True
    except Exception as e:
        _sync_error = f"guide sync failed: {e}"
        return False


def take_sync_error() -> str:
    """The reason the last guide sync broke, once ("" when it did not or was already shown)."""
    global _sync_error
    e, _sync_error = _sync_error, ""
    return e


def refresh(min_gap: float = 10.0) -> bool:
    """sync(), unless it ran in the last min_gap seconds (then: did the core answer last time?)."""
    if not _share():
        return False
    if time.monotonic() - _last_sync < min_gap:
        return shared.online
    return sync()


def refresh_async(min_gap: float = 60.0) -> None:
    """refresh() on a background thread, for the places a turn is waiting (building the prompt, a review that just
    ended). Never blocks, never raises."""
    global _busy
    if _busy or not _share() or time.monotonic() - _last_sync < min_gap:
        return
    _busy = True

    def go():
        global _busy
        try:
            sync()
        finally:
            _busy = False

    threading.Thread(target=go, daemon=True, name="guides-sync").start()
