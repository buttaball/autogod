"""The web page in front as the Opera MCP add-on tells it, in the words desktop_linux.py lists a window with. The page itself is asked, not the accessibility bus: a look was a third of a second and only had what was on
the screen; this is a few hundredths and has the whole page. Without the add-on nothing here does anything."""
from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

HOME = Path(os.environ.get("OPERA_MCP_HOME") or Path.home() / ".opera-mcp")
MOST = 1.5             # seconds for one look; past it the old way does it
ROLES = {"textbox": "entry", "searchbox": "entry", "combobox": "combo box", "tab": "page tab", "checkbox": "check box", "radio": "radio button",
         "menuitem": "menu item", "menuitemcheckbox": "check menu item", "menuitemradio": "radio menu item", "option": "menu item",
         "treeitem": "tree item", "DisclosureTriangle": "toggle button", "spinbutton": "spin button", "columnheader": "column header", "cell": "table cell"}
TYPED = {"entry", "password text", "spin button"}
SAYS_YES = re.compile(r"^\W*(?:ok(?:ay)?|yes|continue|confirm|proceed|apply|accept|agree|allow|go ahead|do it|next|finish|done|place|complete|pay|buy|submit|subscribe|start|get|join|order|book|send)\b", re.I)
STARS = re.compile(r"\b\d(?:[.,]\d)? ?(?:stars?|out of 5|/ ?5)\b", re.I)
_link = None
_off = 0.0             # not asked again until then: the last look failed


class Thing:
    """One thing on a page, where an accessible stands in the list of a window."""
    __slots__ = ("tab", "frame", "n", "role", "raw", "same", "box", "wide", "doc")

    def __init__(self, tab, frame, n, role, raw, same, box=None, wide=0, doc=None):
        self.tab, self.frame, self.n, self.role, self.raw, self.same, self.box, self.wide, self.doc = tab, frame, n, role, raw, same, box, wide, doc

    def __eq__(self, o):
        return isinstance(o, Thing) and (self.tab, self.frame, self.n, self.doc) == (o.tab, o.frame, o.n, o.doc)

    def __hash__(self):
        return hash((self.tab, self.frame, self.n, self.doc))


def start():
    """Listen for the add-on, once, if this computer has the key for it."""
    global _link
    if _link is None and not os.environ.get("AUTOGOD_NO_WEB_LINK") and (HOME / "key").is_file() and (HOME / "lib/opera_mcp/link.py").is_file():
        sys.path.append(str(HOME / "lib"))
        try:
            from opera_mcp.link import Link
            _link = Link()
        except Exception as exc:
            print("web link: %s" % exc, file=sys.stderr)
            _link = False
    return _link or None


def call(do, **args):
    return _link.call(do, **args)


def same_page(window, page):
    """The window called that shows the page called this: "Shop - Opera", never "Shopping lists - Opera"."""
    flat = lambda x: " ".join(re.sub(r"^\(\d+\+?\)\s*", "", x or "").split()).casefold()
    w, p = flat(window), flat(page)
    return bool(p) and (w == p or w.startswith(p + " - "))


def look(title):
    """The page in front, None when the add-on isn't there, can't read it, or means another window than the one called title."""
    global _off
    if not _link or not _link.connected or time.monotonic() < _off:
        return None
    try:
        s = _link.call("snap", most=MOST, patience=250)
    except RuntimeError as exc:
        print("web link: %s" % exc, file=sys.stderr)
        _off = time.monotonic() + 2.0
        return None
    if not s or s.get("closed") or not s.get("frames") or not s["url"].startswith(("http://", "https://")):
        return None
    return s if same_page(title, s["title"]) else None


def _words(it, role, name):
    if it.get("secret") or it["r"] == "textbox" and it.get("v") == "(filled, hidden)":
        return ("%s = %s" % (name, "'••••'" if it.get("v") else "''")).strip()
    if role in TYPED or role == "combo box" and "v" in it and not it.get("select"):
        return ("%s = %r" % (name, it.get("v") or "")).strip()
    return name


def rows(s, words=None, opened=None, list_max=300, text_max=120, further=14, headings=30, late_max=14):
    """[(thing, kind, role, text, states)] as desktop_linux._walk gives them: what is on the screen, and when words is a list, what
    of them the page has further up or down. opened: a list they pressed, whose choices are told."""
    out, late, texts, listed = [], [], 0, 0
    heads, hits = [], []
    want = {re.sub(r"(?:es|s)$", "", w.lower()) for w in words or () if len(w) > 2}
    modal = None
    for f in s["frames"]:
        for i, it in enumerate(f["things"]):
            if it.get("modal") and it.get("view") and not f["frame"]:      # an ad's own "dialog" in its frame covers nothing
                modal = f, i

    def text(t):
        nonlocal texts, late
        if out and out[-1][3] == t:
            return
        if texts < text_max:
            out.append((object(), "app-text", "static", t, {"showing"}))
            texts += 1
        else:
            late = [*late[-(late_max - 1):], t]
    dropped = False
    for f in s["frames"]:
        things = f["things"]
        if modal is not None:                          # what lies under a window of the page's own can't be pressed
            if f is modal[0]:                          # the frames are kept: the box to pay in may be one, inside that window
                i, d = modal[1], things[modal[1]]["d"]
                end = next((j for j in range(i + 1, len(things)) if things[j]["d"] <= d), len(things))
                things = things[i:end]
        for i, it in enumerate(things):
            if "t" in it:
                if it.get("view"):
                    text(it["t"])
                continue
            r, name = it["r"], " ".join((it.get("name") or "").split())
            follows = things[i + 1] if i + 1 < len(things) else {}
            if r == "heading":
                if not name:
                    continue
                if it.get("view"):
                    if not (follows.get("n") and follows["d"] > it["d"] and (follows.get("name") or "").startswith(name[:40])):       # a headline that is a link: the link says it
                        text(name)
                elif words is not None and len(heads) < headings * 2 and name not in [h[3] for h in heads]:
                    heads.append((Thing(s["tab"], f["frame"], it["n"], "heading", r, it.get("name"), doc=f.get("doc")), "app", "further heading", name, {"sensitive"}))
                continue
            if r == "image":
                if it.get("view") and STARS.search(name[:60]):
                    text(name[:60])
                continue
            if r in ("dialog", "alertdialog", "status", "alert", "video", "audio"):
                continue
            role = "section" if it.get("soft") and r == "button" else ROLES.get(r, r)
            st = it.get("s") or {}
            if role == "button" and "pressed" in st:
                role = "toggle button"
            if it.get("secret") and role == "entry":
                role = "password text"
            is_list = r == "combobox" and follows.get("r") == "option"
            thing = Thing(s["tab"], f["frame"], it["n"], role, "select" if is_list else r, it.get("name"), it.get("b"), f["wide"], f.get("doc"))
            if r == "option" and (opened is None or opened.tab != s["tab"] or opened.frame != f["frame"]):
                continue
            if r == "option":
                mine = next((x["n"] for x in reversed(things[:i]) if x.get("r") == "combobox" and x["d"] < it["d"]), None)
                if mine != opened.n:
                    continue
            if not name and role not in TYPED:
                if role == "link" and it.get("url"):
                    name = "(no name, goes to %s)" % (re.sub(r"^\w+://[^/]*|[?#].*$", "", it["url"])[-60:] or "/")
                elif it.get("hint"):
                    name = "(no name: %s)" % it["hint"]
                elif role in ("button", "toggle button", "slider", "combo box"):
                    name = "(no name)"
                else:
                    continue
            said = _words({**it, "select": is_list}, role, name)
            states = {"showing", *(k for k in ("checked", "selected", "pressed", "expanded", "focused") if st.get(k) is True)}
            if not st.get("disabled"):
                states.add("sensitive")
            if role == "slider" and it.get("v"):
                said = ("%s = %r" % (name, it["v"])).strip()
            if not it.get("view") and r != "option":
                if want:
                    has = {re.sub(r"(?:es|s)$", "", w) for w in re.findall(r"[a-z0-9.]+", name.lower())}
                    if n := len(want & has):
                        hits.append((n / (1 + 0.05 * len(has)), (thing, "app", "further " + role, said, {"sensitive"})))
                continue
            if listed >= list_max:
                dropped = True
                continue
            if late and SAYS_YES.match(name) and "button" in role:      # past the most a page may list: what it is a yes to is still read
                out.extend((object(), "app-text", "static", t, {"showing"}) for t in late)
                late = []
            out.append((thing, "app", role, said, states))
            listed += 1
            if is_list and it.get("v"):
                out.append((object(), "app-text", "static", "set to %s" % it["v"], {"showing"}))
    seen, best = {x[3] for x in out}, []
    for _, h in sorted(hits, key=lambda h: -h[0]):
        if h[3] not in seen and (h[2], h[3]) not in [(b[2], b[3]) for b in best]:
            best.append(h)
        if len(best) >= further:
            break
    return out, heads[:headings] + best, dropped or bool(late) or any(f.get("cut") for f in s["frames"])


def blocks(title):
    """The page's words as [(kind, words)], None when the add-on can't say."""
    if not _link or not _link.connected:
        return None
    try:
        r = _link.call("read", most=MOST)
    except RuntimeError:
        return None
    if not same_page(title, r["title"]):
        return None
    return [(k if k in ("h", "p") else "x", t) for k, t in r["blocks"] if re.search(r"\w", t)]


def press(a, count=1, button="left", force=False):
    """{"ok"} or {"err"}, or {"gesture"} when only a real click will do."""
    return _link.call("press", most=6, tab=a.tab, frame=a.frame, n=a.n, same=a.same, doc=a.doc, count=max(1, count), button=button,
                      scroll=a.role == "heading", quick=True, real=False, force=force)


def fill(a, text):
    """Only what is typed in. A switch, a box to tick or a list is pressed, and judged as a press: typing "on" at "Delete my account" went by
    every rule."""
    if a.role not in TYPED and not (a.role == "combo box" and a.raw != "select") and a.role != "slider":
        return {"err": "it isn't something to type in: press it instead"}
    return _link.call("fill", most=6, tab=a.tab, frame=a.frame, n=a.n, same=a.same, doc=a.doc, text=text)
