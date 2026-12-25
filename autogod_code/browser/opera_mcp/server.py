"""Opera MCP: your own browser, driven as text. An MCP server on stdin and stdout; standard library only.

The tools are named and shaped like Chrome DevTools MCP's, so what works with that works with this. The difference: an
add-on does the work, inside the browser you already use, with its logins, tabs and VPN."""
from __future__ import annotations

import json
import sys

from . import __version__
from .link import Link, NoBrowser

WAIT = 32.0            # seconds for the add-on to find us: it looks at least every 30, and whenever they change tabs

_id = {"type": "string", "description": "the uid of the thing, from the newest snapshot"}
_page = {"type": "integer", "description": "a page's number from list_pages; the one in front when left out"}


def _tool(name, what, props=None, need=()):
    return {"name": name, "description": what, "inputSchema": {"type": "object", "properties": props or {}, "required": list(need)}}


TOOLS = [
    _tool("list_pages", "The open tabs, numbered."),
    _tool("select_page", "Bring a tab to the front.", {"pageId": _page}, ["pageId"]),
    _tool("new_page", "Open an address in a new tab.", {"url": {"type": "string"}, "background": {"type": "boolean"}}, ["url"]),
    _tool("close_page", "Close a tab.", {"pageId": _page}, ["pageId"]),
    _tool("navigate_page", "Go to an address in this tab, or back, forward, reload.",
          {"url": {"type": "string"}, "type": {"type": "string", "enum": ["url", "back", "forward", "reload"]}}),
    _tool("take_snapshot", "The page as text: every link, button and box with its uid, and its words. No picture."),
    _tool("find", "Only the things on the page that have these words in them, with their uids.", {"words": {"type": "string"}}, ["words"]),
    _tool("read_page", "The page's own words, without its menus."),
    _tool("click", "Press something.", {"uid": _id, "dblClick": {"type": "boolean"}, "button": {"type": "string", "enum": ["left", "right", "middle"]}}, ["uid"]),
    _tool("fill", "Put text in a box, or pick from a list by its words. A checkbox is pressed with click.", {"uid": _id, "value": {"type": "string"}}, ["uid", "value"]),
    _tool("press_key", "Press a key or keys, like Enter or ctrl+a.", {"key": {"type": "string"}}, ["key"]),
    _tool("scroll", "Move the page.", {"to": {"type": "string", "enum": ["up", "down", "top", "bottom"]}}, ["to"]),
    _tool("media", "Work the video or music on a page.", {"do": {"type": "string", "enum": ["state", "play", "pause", "mute", "unmute", "seek", "skip", "speed", "volume"]},
          "to": {"type": "number", "description": "seconds for seek and skip, times for speed, 0 to 100 for volume"}}, ["do"]),
    _tool("wait_for", "Wait until the page says one of these.", {"text": {"type": "array", "items": {"type": "string"}}, "timeout": {"type": "integer", "description": "ms"}}, ["text"]),
]
ACTS = {"select_page", "new_page", "close_page", "navigate_page", "click", "fill", "press_key", "scroll", "media"}


def _quote(s: str) -> str:
    return '"' + " ".join(str(s).split()).replace('"', "'") + '"'


def shown(snap: dict) -> str:
    """The page, in the form Chrome DevTools MCP writes it."""
    if snap.get("closed"):
        return f"uid=0_0 RootWebArea {_quote(snap.get('title') or '')} url={_quote(snap.get('url') or '')}\n  uid=0_900000 \"This is one of the browser's own pages: no add-on may read it.\""
    out = []
    for f in snap.get("frames") or []:
        deep = 0 if not f["frame"] else 1
        out.append(f"{'  ' * deep}uid={f['frame']}_0 {'RootWebArea' if not deep else 'Iframe'} {_quote(f['title'])} url={_quote(f['url'])}")
        for t in f["things"]:
            pad = "  " * (deep + min(int(t["d"]), 24))
            if "t" in t:
                out.append(f"{pad}uid={f['frame']}_{900000 + len(out)} {_quote(t['t'])}")
                continue
            bits = [f"uid={f['frame']}_{t['n']}", t["r"], _quote(t["name"] or (f"(no name, its code says {t['hint']})" if t.get("hint") else ""))]
            if t.get("v"):
                bits.append(f"value={_quote(t['v'])}")
            if t.get("url"):
                bits.append(f"url={_quote(t['url'][:300])}")
            if t.get("level"):
                bits.append(f'level="{t["level"]}"')
            for k, v in (t.get("s") or {}).items():
                bits.append(k if v is True else f'{k}="{str(v).lower()}"')
            out.append(pad + " ".join(bits))
        if f.get("cut"):
            out.append("  " * (deep + 1) + '"(there is more on this page than is listed)"')
    return "\n".join(out) or "uid=0_0 RootWebArea \"\" url=\"\""


class Server:
    def __init__(self, link: Link):
        self.link = link
        self.names: dict[str, str] = {}               # uid -> what it was called when it was listed

    def _snap(self) -> str:
        s = self.link.call("snap", wait=WAIT)
        self.docs = {f["frame"]: f.get("doc") for f in s.get("frames") or []}
        self.names = {f"{f['frame']}_{t['n']}": t["name"] for f in s.get("frames") or [] for t in f["things"] if "n" in t}
        return shown(s)

    def _where(self, uid: str) -> dict:
        frame, _, n = str(uid).partition("_")
        if not (frame.isdigit() and n.isdigit()):
            raise ValueError(f"{uid!r} isn't a uid from a snapshot")
        if uid not in self.names:
            raise ValueError(f"{uid} isn't in the newest snapshot: take one first")
        return {"frame": int(frame), "n": int(n), "same": self.names[uid], "doc": self.docs.get(int(frame))}

    def _tabs(self) -> list[dict]:
        return self.link.call("tabs", wait=WAIT)

    def _done(self, r: dict) -> str:
        if r.get("err"):
            raise RuntimeError(f"Nothing was done: {r['err']}.")
        return str(r["ok"])

    def call(self, name: str, a: dict) -> str:
        call = self.link.call
        if name == "list_pages":
            return "## Pages\n" + "\n".join(f"{t['id']}: {t['title']} ({t['url']}){' [selected]' if t['front'] else ''}" for t in self._tabs())
        if name == "take_snapshot":
            return self._snap()
        if name == "find":
            want = [w for w in str(a["words"]).lower().split() if w]
            lines = [x for x in self._snap().split("\n") if "uid=" in x and all(w in x.lower() for w in want)]
            return "\n".join(x.strip() for x in lines[:40]) or "Nothing on the page says that."
        if name == "read_page":
            r = call("read", wait=WAIT)
            return f"{r['title']}\n{r['url']}\n\n" + "\n".join(("## " if k == "h" else "") + t for k, t in r["blocks"])
        if name == "select_page":
            r = call("show", wait=WAIT, tab=int(a["pageId"]))
            return f"In front: {r['title']}"
        if name == "close_page":
            call("close", wait=WAIT, tab=int(a["pageId"]))
            return "Closed."
        if name in ("new_page", "navigate_page"):
            how = a.get("type") if a.get("type") in ("back", "forward", "reload") else None
            url = str(a.get("url") or "")
            if not how and not url.startswith(("https://", "http://", "about:blank")):
                raise ValueError("url must start with https:// or http://")
            r = call("go", wait=WAIT, url=None if how else url, how=how, fresh=name == "new_page", background=bool(a.get("background")))
            return f"Now at {r['title']} ({r['url']})" + (f". It didn't load: {r['error']}" if r.get("error") else "")
        if name == "click":
            return self._done(call("press", wait=WAIT, **self._where(a["uid"]), count=2 if a.get("dblClick") else 1, button=a.get("button") or "left"))
        if name == "fill":
            return self._done(call("fill", wait=WAIT, **self._where(a["uid"]), text=str(a["value"])))
        if name == "press_key":
            return self._done(call("key", wait=WAIT, keys=str(a["key"])))
        if name == "scroll":
            r = call("scroll", wait=WAIT, how=a["to"])
            return f"{self._done(r)}: at {r['y']} of {r['of']}"
        if name == "media":
            r = call("media", wait=WAIT, what=a["do"], to=a.get("to"))
            self._done(r)
            return f"{'Paused' if r['paused'] else 'Playing'} at {r['at']} of {r['length']} s, speed {r['speed']}, volume {r['volume']}{', muted' if r['muted'] else ''} ({r['title']})"
        if name == "wait_for":
            most = int(a.get("timeout") or 5000)
            return "It says: " + self._done(call("wait", wait=WAIT, most=most / 1000 + 5, ms=most, texts=[str(t) for t in a["text"]]))
        raise ValueError(f"unknown tool {name!r}")


def main() -> None:
    out, sys.stdout = sys.stdout, sys.stderr
    link = Link()
    server = Server(link)

    def send(m: dict) -> None:
        out.write(json.dumps(m, ensure_ascii=False) + "\n")
        out.flush()
    for line in sys.stdin:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if "id" not in m:
            continue
        what, p = m.get("method"), m.get("params") or {}
        if what == "initialize":
            r = {"protocolVersion": p.get("protocolVersion") or "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "opera-mcp", "version": __version__}}
        elif what == "ping":
            r = {}
        elif what == "tools/list":
            r = {"tools": TOOLS}
        elif what == "tools/call":
            try:
                text, bad = server.call(str(p.get("name")), p.get("arguments") or {}), False
            except NoBrowser as e:
                text, bad = (f"Error: {e}. " + ("Is Opera open, with the Opera MCP add-on on?" if link.key else "Run the installer first: python3 -m opera_mcp.install")), True
            except (KeyError, ValueError, TypeError, RuntimeError) as e:
                text, bad = f"Error: {e if not isinstance(e, KeyError) else f'{e} is missing'}", True
            r = {"content": [{"type": "text", "text": text}], "isError": bad}
        else:
            send({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32601, "message": f"no method {what}"}})
            continue
        send({"jsonrpc": "2.0", "id": m["id"], "result": r})


if __name__ == "__main__":
    main()
