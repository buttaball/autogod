"""A Chrome DevTools page snapshot, read as records: what a label points at, what a click
there could set off, and a short view for the model (a Wikipedia article is 513K characters as sent). The rules keep
reading the whole snapshot (mcp_link.Server.page); only the model's copy is shortened.

A name can hold a newline, so page text can imitate a snapshot line. A record therefore runs on over every line that
doesn't start with uid=, and a uid that shows up twice is never picked by name."""
from __future__ import annotations

import re

_LINE = re.compile(r"^( *)uid=(\S+) ?(.*)$")
_HEAD = re.compile(r'^([A-Za-z]+)?(?: ?"(.*?)"(?=$| [A-Za-z]+(?:=|$| )))?(.*)$', re.S)
_ATTR = re.compile(r'([A-Za-z]+)(?:="(.*?)"(?=$| [A-Za-z]))?', re.S)

PRESSABLE = {"link", "button", "tab", "menuitem", "menuitemcheckbox", "menuitemradio", "option", "checkbox", "radio",
             "switch", "combobox", "textbox", "searchbox", "treeitem", "DisclosureTriangle"}
FIELDS = {"textbox", "searchbox", "combobox", "spinbutton", "slider", "checkbox", "radio", "switch", "listbox"}
_BOXES = {"", "generic", "none", "ignored", "paragraph", "list", "listitem", "group", "section", "LineBreak", "figure",
          "navigation", "main", "banner", "contentinfo", "complementary", "region", "article", "form", "search",
          "table", "row", "rowgroup", "cell", "gridcell", "tooltip", "tabpanel", "toolbar", "menu", "menubar", "tablist"}
_KEEP = ("value", "selected", "expanded", "focused", "disabled", "checked", "pressed", "required")
NAME_CHARS = 140


class Node:
    __slots__ = ("uid", "role", "name", "attrs", "depth", "parent", "kids", "raw")

    def __init__(self, uid: str, depth: int, rest: str):
        self.uid, self.depth, self.raw = uid, depth, rest
        self.parent: Node | None = None
        self.kids: list[Node] = []
        self.role, self.name, self.attrs = "", "", {}

    def read(self) -> None:
        m = _HEAD.match(self.raw.rstrip())
        if not m:
            return
        role, name, tail = m.groups()
        self.role, self.name = role or "", name or ""
        self.attrs = {k: v for k, v in _ATTR.findall(tail or "")}


def parse(page: str) -> list[Node]:
    """The snapshot's nodes in page order, each knowing its parent and children."""
    nodes: list[Node] = []
    for line in (page or "").split("\n"):
        m = _LINE.match(line)
        if m and (m.group(1) or not nodes):             # only the page itself is not indented
            nodes.append(Node(m.group(2), len(m.group(1)) // 2, m.group(3)))
        elif nodes and line and not line.startswith("#"):
            nodes[-1].raw += "\n" + line
    up: list[Node] = []
    for n in nodes:
        n.read()
        while up and up[-1].depth >= n.depth:
            up.pop()
        if up:
            n.parent = up[-1]
            up[-1].kids.append(n)
        up.append(n)
    return nodes


def same(text: str) -> str:
    """A label as it is compared: case and spacing don't count."""
    return " ".join(str(text).split()).casefold()


def _under(n: Node):
    for k in n.kids:
        yield k
        yield from _under(k)


def _target(n: Node, roles: set) -> Node:
    """What a match stands for: itself, or the link or button its words sit in."""
    up = n
    while up is not None:
        if up.role in roles:
            return up
        up = up.parent
    return n


def find(page: str, label: str, fill: bool = False) -> tuple[str, str]:
    """(uid, "") of the one thing called label, else ("", why not). "" as why = nothing by that name (yet)."""
    nodes = parse(page)
    seen: dict[str, int] = {}
    for n in nodes:
        seen[n.uid] = seen.get(n.uid, 0) + 1
    want = same(label)
    roles = FIELDS if fill else PRESSABLE
    if label.strip() in seen:                           # a uid, as printed in the page it was given
        uid = label.strip()
        return (uid, "") if seen[uid] == 1 else ("", f"the page shows {uid} twice: it can't be told which is real")
    hits = [n for n in nodes if want and same(n.name) == want]
    if not hits and len(want) >= 12:                    # a long title with "27 minutes" after it, or one short() cut
        start = want[:-1] if want.endswith("…") else want + " "
        hits = [n for n in nodes if same(n.name).startswith(start)]
    if not hits and fill and "search" in want:          # Wikipedia's search box has no name at all
        boxes = [n for n in nodes if n.role in ("searchbox", "combobox") and not n.name]
        hits = boxes if len(boxes) == 1 else []
    found: dict[str, Node] = {}
    for n in hits:
        t = _target(n, roles)
        if not fill or t.role in roles:
            found.setdefault(t.uid, t)
    if any(t.role in roles for t in found.values()):
        found = {u: t for u, t in found.items() if t.role in roles}
    for u, t in list(found.items()):                    # a link around a button of the same name is one thing
        up = t.parent
        while up is not None:
            if same(up.name) == want:
                found.pop(up.uid, None)
            up = up.parent
    got = list(found.values())
    if not got:
        return "", ""
    urls = {t.attrs.get("url") for t in got}
    if len(got) > 1 and not (all(t.role == "link" for t in got) and len(urls) == 1 and None not in urls):
        return "", f"{len(got)} things are called {label!r}: use one of these uids instead: " + ", ".join(
            f"{t.uid} ({t.role or 'text'}{_after(nodes, t)})" for t in got[:6])
    if seen[got[0].uid] != 1:
        return "", f"the page shows {got[0].uid} twice: it can't be told which is real"
    return got[0].uid, ""


def _after(nodes: list[Node], t: Node) -> str:
    """The nearest other name above it, so two same-named things can be told apart."""
    for n in reversed(nodes[:nodes.index(t)]):
        if n.name and same(n.name) != same(t.name) and n.role in ("heading", "link"):
            return f", after {n.name[:50]!r}"
    return ""


def box(page: str, uid: str) -> str:
    """What the dialog this one sits in says, "" when it isn't in one."""
    for n in parse(page):
        if n.uid == uid:
            up = n.parent
            while up is not None and "dialog" not in up.role.lower():
                up = up.parent
            return "" if up is None else " ".join(x.name for x in (up, *_under(up)) if x.name)
    return ""


def related(page: str, uid: str) -> list[str]:
    """Every other uid a click on this one could really press: the links and buttons around it and inside it (a click
    lands in the middle, and bubbles up). Each meets the rules as a click of its own."""
    out: list[str] = []
    for n in parse(page):
        if n.uid != uid:
            continue
        up = n.parent
        while up is not None:
            if up.role in PRESSABLE:
                out.append(up.uid)
            up = up.parent
        out += [k.uid for k in _under(n) if k.role in PRESSABLE or (not n.name and k.name)]
    return list(dict.fromkeys(u for u in out if u != uid))[:60]


def labels(page: str, uid: str) -> str:
    """Role and name of every record with this uid, digits left out (counters tick), to see if it changed."""
    return " | ".join(f"{n.role} {re.sub(r'[0-9]+', '', same(n.name))}" for n in parse(page) if n.uid == uid)


def focused(page: str) -> str:
    """The uid the keyboard is on, "" when none is."""
    got = [n for n in parse(page) if "focused" in n.attrs and n.role != "RootWebArea"]
    return got[-1].uid if got else ""


def short(page: str, limit: int = 0) -> str:
    """The model's view: no addresses or shortcut notes, no empty boxes, no words said twice, text runs joined."""
    nodes = parse(page)
    if not nodes:
        return page
    out: list[str] = []
    level: dict[int, int] = {}                          # id(node) -> indent of the lines under it
    text_at = -1                                        # indent of the text line being added to
    for n in nodes:
        indent = level.get(id(n.parent), 0) if n.parent is not None else 0
        level[id(n)] = indent
        name = " ".join(n.name.split())
        if n.role in ("LineBreak",) or name in ("•", "·", "|"):
            continue
        attrs = [f'{k}="{" ".join(v.split())[:NAME_CHARS]}"' if v else k
                 for k, v in n.attrs.items() if k in _KEEP]
        if n.role in _BOXES and not attrs and (not name or n.role in ("generic", "tooltip")):
            if not name or n.role == "tooltip":
                continue
        up = n.parent
        while up is not None and up.role in _BOXES:
            up = up.parent
        if (n.role in ("", "heading", "image") and name and up is not None and up.role != "RootWebArea"
                and same(name) in same(up.name)):
            continue
        if n.role == "image" and not name:
            continue
        if not n.role and not attrs:                    # plain words
            if not name:
                continue
            if text_at == indent and len(out[-1]) < 300:
                out[-1] = out[-1][:-1] + " " + name[:NAME_CHARS] + '"'
            else:
                out.append(f'{" " * indent}"{name[:NAME_CHARS]}"')
                text_at = indent
            continue
        text_at = -1
        bits = [f"uid={n.uid}", n.role]
        if name:
            bits.append(f'"{name[:NAME_CHARS]}{"…" if len(name) > NAME_CHARS else ""}"')
        elif (hint := n.attrs.get("description") or n.attrs.get("url", "")) and n.role in PRESSABLE:
            bits.append(f"({hint[:80]})")
        if n.role == "RootWebArea":
            bits.append(f'url="{n.attrs.get("url", "")[:200]}"')
        out.append(" " * indent + " ".join(b for b in bits + attrs if b))
        level[id(n)] = min(indent + 1, 8)
    text = "\n".join(out)
    if limit and len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        text = text[:cut if cut > 0 else limit] + (f"\n[page goes on, {len(text) - limit:,} more characters. click and "
                                                   "fill by label still reach it; take_snapshot shows more]")
    return text


def drawing(page: str) -> bool:
    """Not all there yet: nothing to press, or only a few names among blank buttons (YouTube's empty frame). A small
    finished page must not wait: waiting cost 1.6 s on every click."""
    press = [n for n in parse(page) if n.role in PRESSABLE]
    named = sum(1 for n in press if n.name)
    return not named or (named < 10 and named < len(press))
