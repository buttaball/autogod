"""MCP servers as tools (Claude Code's plug-ins: Chrome, Gmail...). Opt-in: only the servers listed under mcp_servers in
config.yaml, and only the tools each lists (small local models pick tools worse from a long list):

    mcp_servers:
      chrome:
        command: ["cmd", "/c", "C:\\\\Users\\\\you\\\\bin\\\\chrome-mcp.cmd"]   # a stdio server (the same launcher Claude Code uses)
        tools: [list_pages, navigate_page, take_snapshot, click, fill]  # leave out = every tool it has
        trust: [take_snapshot, navigate_page]                           # run without asking

The browser and mail follow danger.py's rules: Chrome (or Playwright) runs freely except a click on Buy / Send /
Delete-style buttons, typing into a password or card field, an upload, or running its own script in the page; a
browser tool those rules don't know is treated like any other server's. Gmail asks to send, to delete for good, and to
change where mail goes (filters, forwarding, auto-reply). A path in any call's arguments meets the file rules first: a
blocked folder or image is refused and a secret file asks (Tools._mcp), whatever the server says about the tool. Any other server's tool runs when the
server marks it read-only or the config trusts it, and asks otherwise. The model reaches them through the one use tool (ondemand.py);
inside the app each is mcp__<server>__<tool>.

Each server is held open by its own task for the app's life (the SDK's contexts must close in the task that opened
them), started in the background: a slow server never holds up the chat, and its tools join once it's ready. The
server's stderr goes to ~/.autogod/mcp-<name>.log, never the screen. A picture that comes back (a screenshot) goes to
a seat that can see, held in memory only (vision.mem_ref); a seat that can't is told to use a text tool instead.
"""
from __future__ import annotations

import asyncio
import copy
import json
import re
import time
from pathlib import Path
from typing import Any

from . import danger, webpage

PREFIX = "mcp__"
START_TIMEOUT = 90          # seconds a server may take to start (npx may fetch the package first)
WATCH_S = 2.0               # how often a running server is checked for having ended by itself
RESTART_WAITS = (2.0, 15.0) # a server that was up and ended: seconds before each new try, then it stays failed
STEADY_S = 600.0            # up this long: the tries start over
CALL_TIMEOUT = 120          # seconds one tool call may take
NAV_RETRY_WAIT = 1.0        # seconds to let a page settle before one retry of a call a navigation broke
NAV_RETRY_MARK = "Execution context was destroyed"   # what chrome-devtools MCP says when a navigation lands mid-call
                                                     # (75 of them in one day: the retry after settling works)
OUT_CHARS = 12_000   # what the model sees of one result: a browser page read at 30K chars filled a 131K context in a
                     # few steps. The whole result is kept in a file it can read on from (save_full).
NOT_ON_SCREEN = ("For code and projects. Not for what the user asks for on their own computer: a job in an app they name, a "
                 "computer setting, turning the computer off. Those are the use tool's (the desktop), first try. ")
WEB_DO = "do"        # AUTOGOD's own browser tool: several steps in one call, run by tools.Tools._steps
_WEB_SNAPSHOT = re.compile(r"^uid=\d+_\d+ RootWebArea", re.M)     # how a Chrome DevTools snapshot starts
_DO_STEP = {"type": "object", "properties": {
    "go": {"type": "string", "description": "web address to open"},
    "tab": {"type": "string", "description": "part of the title or address of a tab to switch to"},
    "click": {"type": "string", "description": "exact label of what to click, or its uid, as a string"},
    "fill": {"type": "string", "description": "exact label or uid of a box, list or checkbox"},
    "text": {"type": "string", "description": "what to put in the fill box"},
    "key": {"type": "string", "description": "a key to press, like Enter"}}}
DO_SCHEMA = {
    "description": ("Do a whole job on a web page in one call: steps run in order, each one of go, tab, click, fill with "
                    "text, or key. Name things by their label; one that isn't there yet is waited for. The answer ends "
                    "with the new page, so take no snapshot after it. Use this before any other browser tool."),
    "properties": {"steps": {"type": "array", "items": _DO_STEP}}}


def tool_name(server: str, tool: str) -> str:
    return f"{PREFIX}{server}__{tool}"


def split_name(name: str) -> tuple[str, str]:
    """mcp__chrome__click -> ("chrome", "click")."""
    rest = name[len(PREFIX):]
    server, _, tool = rest.partition("__")
    return server, tool


def is_mcp(name: str) -> bool:
    return name.startswith(PREFIX)


def squeeze(text: str) -> str:
    """Page text without the padding: trailing spaces, runs of spaces and tabs, and runs of blank lines. A browser
    snapshot is often a third whitespace (indentation is kept, so code results survive), and every character of it is paid for in context."""
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"(?<=\S)[ \t]{2,}(?=\S)", " ", text)     # inside a line only: indentation is left alone
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def save_full(text: str, name: str) -> str:
    """Keep a result that was cut, whole, in ~/.autogod/out (private, the newest 50 kept). Its path, or "" on trouble."""
    from . import config
    try:
        d = config.HOME / "out"
        d.mkdir(parents=True, exist_ok=True)
        config.make_private(d, True)
        f = d / f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 1000:03d}-{re.sub(r'[^A-Za-z0-9_.-]+', '_', name)[:60]}.txt"
        f.write_text(text, encoding="utf-8")
        config.make_private(f, False)
        for old in sorted(d.glob("*.txt"))[:-50]:
            old.unlink(missing_ok=True)
        return str(f)
    except OSError:
        return ""


class Server:
    def __init__(self, name: str, cfg: dict):
        self.name, self.cfg = name, cfg
        self.session: Any = None
        self.tools: list[Any] = []
        self.error = ""
        self.page = ""        # the newest browser or desktop snapshot, so a click can be checked by its button's label
        self.can_focus = False    # it can say where the keyboard goes right now (desktop_linux.py's focus)
        self.scale = (1.0, 1.0)   # screen pixels per picture pixel of this server's newest screenshot (see to_screen)
        self.ready = asyncio.Event()

    @property
    def state(self) -> str:
        return "up" if self.session is not None else ("failed" if self.error else "starting")


LOOK_MARK = "GNOME on Wayland. Open windows: "       # how a desktop_linux.py snapshot starts
_SIGNS = str.maketrans({"*": "×", "/": "÷", "-": "−"})


def _same_label(text: str) -> str:
    """A label as it is compared: case and spacing don't count, and a lone * / - is the sign a calculator shows."""
    t = re.sub(r"\. (folder|file)$", "", " ".join(str(text).split()).casefold())        # Files' rows: "notes. Folder"
    return t.translate(_SIGNS) if len(t) == 1 else t


def presses_labels(t) -> bool:
    return t.name == "click" and "names" in ((getattr(t, "input_schema", None) or {}).get("properties") or {})


SPOT = 160_000                   # square pixels: anything bigger is a page or a pane, not a thing to press
HIDDEN = {"focus", "boxes"}      # AUTOGOD's own desktop server's tools that only AUTOGOD calls, never shown to the model
XY_KEYS = ("x", "y", "x1", "y1", "x2", "y2")      # comet's Linux server
LOC_KEYS = ("loc", "from_loc", "to_loc")            # Windows-MCP: [x, y], or a label string (left alone)


def to_screen(args: dict, scale: tuple[float, float]) -> dict:
    """Click where you see: vision shrinks a big screenshot (2560x1600 -> 1568x980)
    before the model sees it, so the model's coordinates are picture pixels. Scale them back to the screen's before the
    server gets them; Qwen4 clicked 39% short of every target without this and gave up on the mouse."""
    kx, ky = scale
    if (kx, ky) == (1.0, 1.0):
        return args
    out = dict(args)

    def pt(v: Any) -> Any:
        if isinstance(v, (list, tuple)) and len(v) == 2 and all(isinstance(n, (int, float)) for n in v):
            return [round(v[0] * kx), round(v[1] * ky)]
        return v

    for i, k in enumerate(XY_KEYS):
        if isinstance(out.get(k), (int, float)) and not isinstance(out[k], bool):
            out[k] = round(out[k] * (kx if i % 2 == 0 else ky))
    for k in LOC_KEYS:
        if k in out:
            out[k] = pt(out[k])
    if isinstance(out.get("locs"), list):
        out["locs"] = [pt(v) for v in out["locs"]]
    return out


def warm() -> None:
    """Import the MCP SDK (the launch agreement starts this on its preload thread, so it is usually done by YES)."""
    import mcp  # noqa: F401
    import mcp.client.stdio  # noqa: F401


async def _roots(_ctx) -> Any:
    """The working folder is the server's root. Without one, chrome-devtools-mcp kept its file tools (screenshots,
    downloads) in the temp folder."""
    from mcp import types
    here = Path.cwd()
    return types.ListRootsResult(roots=[types.Root(uri=here.as_uri(), name=here.name or str(here))])


class MCP:
    def __init__(self, servers: dict[str, dict], log_dir: Path):
        self.servers = {n: Server(n, c) for n, c in (servers or {}).items() if isinstance(c, dict)}
        self.log_dir = log_dir
        self.stop_event = asyncio.Event()
        self.tasks: list[asyncio.Task] = []

    # -- life ----------------------------------------------------------------------------------------------------------
    def start(self) -> None:
        for s in self.servers.values():
            self.tasks.append(asyncio.create_task(self._hold(s)))

    async def _hold(self, s: Server) -> None:
        """Keep one server up. One that ends by itself (Chrome's does) is started again, a couple of times; its tools
        are gone from the list meanwhile. One that never came up is not tried again: its command is wrong."""
        tries = 0
        while True:
            t0 = time.monotonic()
            was_up = await self._run_one(s)
            if not was_up or self.stop_event.is_set():
                return
            if time.monotonic() - t0 > STEADY_S:
                tries = 0
            if tries >= len(RESTART_WAITS):
                return
            try:
                await asyncio.wait_for(self.stop_event.wait(), RESTART_WAITS[tries])
                return
            except asyncio.TimeoutError:
                tries += 1

    async def _run_one(self, s: Server) -> bool:
        """One life of the server's process. True when it got as far as being up."""
        was_up = False
        try:
            await asyncio.to_thread(warm)            # the SDK takes ~1 s to import: on the loop it froze the first draw
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
            cmd = s.cfg.get("command")
            cmd = cmd.split() if isinstance(cmd, str) else list(cmd or [])
            if not cmd:
                raise ValueError("no command in its config")
            self.log_dir.mkdir(parents=True, exist_ok=True)
            params = StdioServerParameters(command=str(cmd[0]), args=[str(x) for x in cmd[1:]],
                                           env=s.cfg.get("env") if isinstance(s.cfg.get("env"), dict) else None)
            with open(self.log_dir / f"mcp-{s.name}.log", "a", encoding="utf-8") as err:
                async with stdio_client(params, errlog=err) as (r, w),                         ClientSession(r, w, list_roots_callback=_roots) as session:
                    await asyncio.wait_for(session.initialize(), START_TIMEOUT)
                    listed = (await asyncio.wait_for(session.list_tools(), START_TIMEOUT)).tools
                    allow = s.cfg.get("tools")
                    s.can_focus = danger.is_desktop(s.name) and any(t.name == "focus" for t in listed)
                    s.tools = [t for t in listed if (not allow or t.name in allow) and not (s.can_focus and t.name in HIDDEN)]
                    s.session, s.error, was_up = session, "", True
                    s.ready.set()
                    while not self.stop_event.is_set():
                        try:
                            await asyncio.wait_for(self.stop_event.wait(), WATCH_S)
                        except asyncio.TimeoutError:
                            if r.statistics().open_send_streams == 0:      # its output closed: the process is gone
                                raise ConnectionError("it stopped by itself") from None
        except Exception as e:                       # a server that won't start must never take the app down
            while isinstance(e, BaseExceptionGroup) and e.exceptions:   # the SDK's task groups wrap the real error
                e = e.exceptions[0]
            s.error = (f"{type(e).__name__}: {e}" if str(e) else type(e).__name__)[:300]
        finally:
            s.session, s.page = None, ""             # a new process numbers its page from the start again
            s.ready.set()
        return was_up

    async def stop(self) -> None:
        self.stop_event.set()
        for t in self.tasks:
            try:
                await asyncio.wait_for(t, 5)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                t.cancel()

    async def wait_ready(self, secs: float) -> None:
        """Give starting servers up to secs to come up (a slow one is simply left out until it does)."""
        pending = [s.ready.wait() for s in self.servers.values() if not s.ready.is_set()]
        if pending:
            try:
                await asyncio.wait_for(asyncio.gather(*pending), secs)
            except asyncio.TimeoutError:
                pass

    # -- the model's side -------------------------------------------------------------------------------------------------
    def schemas(self, why: dict) -> list[dict]:
        """Every ready server's allowed tools as function schemas, each with the why every call carries."""
        out = []
        for s in self.servers.values():
            if s.session is None:
                continue
            if self.web(s.name):          # ahead of the single tools: the list's order is part of what gets picked
                out.append({"type": "function", "function": {
                    "name": tool_name(s.name, WEB_DO), "description": f"[{s.name}] {DO_SCHEMA['description']}",
                    "parameters": {"type": "object", "properties": {"why": why, **DO_SCHEMA["properties"]},
                                   "required": ["why", "steps"]}}})
            for t in s.tools:
                params = copy.deepcopy(t.input_schema or {"type": "object", "properties": {}})
                params.pop("$schema", None)
                params["properties"] = {"why": why, **(params.get("properties") or {})}
                params["required"] = ["why", *(params.get("required") or [])]
                desc = re.sub(r"\s+", " ", t.description or t.name).strip()[:600]
                out.append({"type": "function", "function": {
                    "name": tool_name(s.name, t.name), "description": f"[{s.name}] {desc}", "parameters": params}})
        return out

    def unavailable(self, name: str) -> str:
        """Why this call can't run right now ("" when it can): checked before anyone is asked to approve it."""
        server, tool = split_name(name)
        s = self.servers.get(server)
        if s is None or s.session is None:
            why = f" ({s.error})" if s is not None and s.error else ""
            return f"Error: the {server} server isn't running{why}."
        if not any(t.name == tool for t in s.tools):
            return (f"Error: {server} has no tool named {tool} (or it's not enabled in the config). It has: "
                    + ", ".join([WEB_DO] * self.web(server) + [t.name for t in s.tools]) + ".")
        return ""

    async def focus(self, server: str, tool: str) -> dict | None:
        """Where the keyboard goes right now on that desktop, asked just before a type or key call is judged; None when
        the call doesn't need it or the server can't say (danger then can't name the field, and asks)."""
        s = self.servers.get(server)
        if s is None or s.session is None or not s.can_focus or tool not in ("type", "key"):
            return None
        try:
            res = await asyncio.wait_for(s.session.call_tool("focus", {}), 10)
            got = json.loads("".join(getattr(c, "text", "") or "" for c in res.content or []))
        except Exception:
            return None
        return got if isinstance(got, dict) else None

    async def boxes(self, server: str, ids: list[int] | None = None, pixels: bool = False) -> dict[int, list[int]]:
        """Where elements of the newest snapshot are on the screen, to mark them; pixels: on a screenshot, which on a scaled
        screen is something else. {} when that can't be told quickly."""
        s = self.servers.get(server)
        if s is None or s.session is None or not getattr(s, "can_focus", False):
            return {}
        try:
            res = await asyncio.wait_for(s.session.call_tool("boxes", {"ids": ids or [], **({"pixels": True} if pixels else {})}), 0.4 if ids and not pixels else 3)
            got = json.loads("".join(getattr(c, "text", "") or "" for c in res.content or []))
            return {int(k): v for k, v in got.items()}
        except Exception:
            return {}

    async def at_the_spot(self, server: str, args: dict) -> dict:
        """A click on a spot, as a click on the element that is there, when the newest snapshot has one: nobody has to be
        asked what it presses. Unchanged when nothing is."""
        x, y = (args.get("x"), args.get("y"))
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (x, y)):
            return args
        at = to_screen({"x": x, "y": y}, self.servers[server].scale)
        there = [(w * h, n) for n, (bx, by, w, h) in (await self.boxes(server, pixels=True)).items()
                 if bx <= at["x"] < bx + w and by <= at["y"] < by + h and w * h <= SPOT]
        if not there:
            return args
        return {**{k: v for k, v in args.items() if k not in ("x", "y")}, "id": min(there)[1]}

    async def picture(self, server: str, n: int) -> bytes:
        """A PNG of one element of the newest snapshot as it is on the screen, enlarged. b"" when it can't be had."""
        s = self.servers.get(server)
        box = (await self.boxes(server, [n], pixels=True)).get(n) if s is not None else None
        if not box or box[2] > 400 or box[3] > 200:
            return b""
        try:
            import base64
            import io

            from PIL import Image
            res = await asyncio.wait_for(s.session.call_tool("screenshot", {}), 5)
            shot = Image.open(io.BytesIO(base64.b64decode(next(c.data for c in res.content if getattr(c, "type", "") == "image")))).convert("RGB")
            x, y, w, h = box
            pad = 6
            cut = shot.crop((max(0, x - pad), max(0, y - pad), min(shot.width, x + w + pad), min(shot.height, y + h + pad)))
            k = max(1, round(224 / max(cut.size)))
            out = io.BytesIO()
            cut.resize((cut.width * k, cut.height * k), Image.LANCZOS).save(out, "PNG")
            return out.getvalue()
        except Exception:
            return b""

    async def eyes(self, server: str, around: tuple[int, int] | None = None) -> tuple[bytes, int, int]:
        """The screen as a PNG a card can take in, with its real width and height. around: only what is right around that spot, enlarged."""
        s = self.servers.get(server)
        try:
            import base64
            import io

            from PIL import Image
            res = await asyncio.wait_for(s.session.call_tool("screenshot", {}), 5)
            shot = Image.open(io.BytesIO(base64.b64decode(next(c.data for c in res.content if getattr(c, "type", "") == "image")))).convert("RGB")
            w, h = shot.size
            if around is not None:
                x, y = around
                shot = shot.crop((max(0, x - 110), max(0, y - 45), min(w, x + 110), min(h, y + 45))).resize((660, 270), Image.LANCZOS)
            elif w > 1400:
                shot = shot.resize((1400, round(h * 1400 / w)), Image.LANCZOS)
            out = io.BytesIO()
            shot.save(out, "PNG")
            return out.getvalue(), w, h
        except Exception:
            return b"", 0, 0

    async def screen(self, server: str, widest: int = 1400) -> bytes:
        """A PNG of the whole screen, for a question about a picture. Only for a card of their own. b"" when it can't be had."""
        s = self.servers.get(server)
        try:
            import base64
            res = await asyncio.wait_for(s.session.call_tool("screenshot", {"max_width": widest}), 5)
            return base64.b64decode(next(c.data for c in res.content if getattr(c, "type", "") == "image"))
        except Exception:
            return b""

    def many(self, server: str) -> bool:
        """This desktop server ends its actions with the new screen, and its click takes a list (desktop_linux.py)."""
        s = self.servers.get(server)
        return s is not None and danger.is_desktop(server) and any(presses_labels(t) for t in s.tools)

    def beside_bash(self, schemas: list[dict]) -> list[dict]:
        """bash says what it is not for while a desktop is connected. Said in the prompt only, Qwen4 still made a folder
        they asked for "in files" with mkdir first."""
        if not any(self.many(n) for n, s in self.servers.items() if s.session is not None):
            return schemas
        return [{**s, "function": {**s["function"], "description": NOT_ON_SCREEN + s["function"]["description"]}}
                if s["function"]["name"] == "bash" else s for s in schemas]

    def web(self, server: str) -> bool:
        """A Chrome DevTools server with page snapshots and clicks: it gets do, a short page, and checked uids."""
        s = self.servers.get(server)
        if s is None or not ("chrome" in server.lower() or "browser" in server.lower()):
            return False
        return {"take_snapshot", "click"} <= {t.name for t in s.tools}

    def page(self, server: str) -> str:
        """The newest whole snapshot of that server's page ("" = none)."""
        s = self.servers.get(server)
        return s.page if s is not None else ""

    def in_front(self, server: str, app: str) -> bool:
        """The newest desktop snapshot lists that app's window: by the name GNOME shows for it, else its program's name or
        its whole title. Never by a part of the title: a web page called "Account Settings" is not Settings."""
        s = self.servers.get(server)
        prog, title, _ = danger._screen(s.page) if s is not None else ("", "", {})
        shown = re.search(r"^Its app: (.+)$", s.page, re.M) if s is not None else None
        names = (shown[1], prog) if shown else (prog, title)
        return bool(app.strip()) and _same_label(app) in {_same_label(n) for n in names}

    def find(self, server: str, label: str) -> tuple[int, str]:
        """(id, "") of the one thing on the newest desktop snapshot with exactly this label, else (0, why not). The
        window's own come before GNOME's."""
        s = self.servers.get(server)
        ids = danger._screen(s.page)[2] if s is not None else {}
        want = _same_label(label)
        hits = [(n, inside) for n, (_, text, inside) in ids.items() if text and _same_label(text) == want]
        hits = [h for h in hits if h[1]] or hits
        if not hits:                                 # Files calls its Downloads "/home/user/Downloads"
            hits = [(n, inside) for n, (_, text, inside) in ids.items() if re.fullmatch(r"/(?:[^/]+/)+[^/]+", text)
                    and _same_label(text.rsplit("/", 1)[1]) == want]
        if not hits:                                 # "resume" for "Résumé", "wifi" for "Wi-Fi"
            hits = [(n, ids[n][2]) for n in danger.same_names(label, {n: v[1] for n, v in ids.items()})]
            hits = [h for h in hits if h[1]] or hits
        if len(hits) == 1:
            return hits[0][0], ""
        if not hits:
            return 0, (f"nothing on screen is called {label!r}. It is likely inside one of the pages or menus below: press "
                       "the closest one first")
        return 0, f"{len(hits)} things on screen are called {label!r}: use ids " + ", ".join(str(n) for n, _ in hits[:8])

    def own_window(self, server: str, tool: str, args: dict, focus: dict | None = None) -> bool:
        s = self.servers.get(server)
        return s is not None and danger.is_desktop(server) and danger.own_window(tool, args, s.page, focus)

    def needs_ok(self, server: str, tool: str, args: dict | None = None, focus: dict | None = None,
                 strict: bool = False) -> str:
        """Why this call asks first ("" = run it). The browser and mail follow danger.py's rules; a server those rules
        don't know asks unless it marks the tool read-only or the config trusts it."""
        s = self.servers.get(server)
        if s is None:
            return f"acts outside AUTOGOD: {server}"
        # strict: a step of do. The config's trust was given to single tools, and never covers what a list of steps presses
        if tool in (s.cfg.get("trust") or []) and not strict:
            # trusting a browser tool never silences what the rules see on the page: a Buy, Send or Delete button, a
            # password box, Enter in a message (comet's config trusts click, fill and press_key, so nothing was ever
            # asked about buying). A script's code can't be judged, so trust still runs it, as they set it.
            if any(x in server.lower() for x in ("chrome", "browser", "playwright")):
                if tool.lower().removeprefix("browser_") not in danger._BROWSER_CODE:
                    return danger.mcp(server, tool, args or {}, s.page, focus) or ""
            if danger.is_desktop(server):                # the same for the desktop: trusted for the ordinary, not for these
                why = danger.mcp(server, tool, args or {}, s.page, focus) or ""
                return "" if why in danger.HERE_YES else why
            return ""
        if (why := danger.mcp(server, tool, args or {}, s.page, focus)) is not None:
            return why
        t = next((x for x in s.tools if x.name == tool), None)
        ro = bool(t is not None and t.annotations is not None and t.annotations.read_only_hint)
        return "" if ro else f"acts outside AUTOGOD: {server} (a server the rules don't know yet)"

    async def call(self, name: str, args: dict, see: bool = False) -> tuple[str, bool, list[dict]]:
        """(text for the model, ok, picture references). see = the seat takes images. Never raises."""
        if why := self.unavailable(name):
            return why, False, []
        server, tool = split_name(name)
        s = self.servers[server]
        send = to_screen({k: v for k, v in args.items() if k != "why"}, s.scale)
        for attempt in (1, 2):
            try:
                res = await asyncio.wait_for(s.session.call_tool(tool, send), CALL_TIMEOUT)
                err = "" if not res.is_error else "\n".join(getattr(c, "text", "") or "" for c in res.content or [])
                if attempt == 1 and NAV_RETRY_MARK in err:      # a navigation broke the call: let the page settle, try once more
                    await asyncio.sleep(NAV_RETRY_WAIT)
                    continue
            except asyncio.TimeoutError:
                return f"Error: {server} didn't answer {tool} within {CALL_TIMEOUT} s.", False, []
            except Exception as e:
                if attempt == 1 and NAV_RETRY_MARK in str(e):   # same, when the server raises instead of answering with an error
                    await asyncio.sleep(NAV_RETRY_WAIT)
                    continue
                return f"Error: {server} {tool} failed: {type(e).__name__}: {e}"[:600], False, []
            break
        parts, pics = [], []
        for c in res.content or []:
            text = getattr(c, "text", None)
            if text is not None:
                parts.append(text)
            elif getattr(c, "type", "") == "image":
                if not see:
                    parts.append("[an image came back, but this brain can't see images: use a text tool like take_snapshot]")
                    continue
                try:
                    import base64

                    from . import vision
                    ref = vision.mem_ref(base64.b64decode(c.data), getattr(c, "mime_type", "") or "image/png", tool)
                    pics.append(ref)
                    s.scale = (ref["ow"] / ref["w"], ref["oh"] / ref["h"])
                    if s.scale == (1.0, 1.0):
                        parts.append(f"[{ref['w']}x{ref['h']} picture attached]")
                    else:   # overrides the server's own "use full-resolution coordinates": AUTOGOD converts them
                        parts.append(f"[{ref['w']}x{ref['h']} picture attached. Give every x/y in THIS picture's pixels, "
                                     f"whatever the text above says about full resolution: AUTOGOD converts them to the "
                                     f"{ref['ow']}x{ref['oh']} screen.]")
                except Exception as e:
                    parts.append(f"[an image came back but couldn't be prepared: {type(e).__name__}]")
            else:
                parts.append(f"[{getattr(c, 'type', 'content')} content]")
        whole = "\n".join(parts)
        if danger.is_desktop(server):
            if tool.lower() == "snapshot":
                if not args.get("read"):             # the words of a window, for a question: no ids, not the screen
                    s.page = "" if res.is_error else whole
            elif not res.is_error and args.get("look", True):             # desktop_linux ends an action with the new screen
                if parts and parts[-1].startswith(LOOK_MARK):
                    s.page = parts[-1]
                elif self.many(server) and tool != "screenshot":          # a picture changes nothing it listed
                    s.page = ""                                           # it couldn't: the old ids mean nothing now
        elif self.web(server):
            # only a real snapshot replaces the page: a script's or console's output must not stand in for it
            if _WEB_SNAPSHOT.search(whole):
                s.page = whole
        elif "uid=" in whole or "[ref=" in whole:                         # a page snapshot (Chrome DevTools / Playwright)
            s.page = whole
        seen, full = whole, ""
        if self.web(server) and (m := _WEB_SNAPSHOT.search(whole)) and not args.get("verbose"):
            seen, full = whole[:m.start()] + webpage.short(whole[m.start():]), whole      # the model's copy only
        text = squeeze(seen) or "(no output)"
        if full and len(text) <= OUT_CHARS:
            pass
        elif len(text) > OUT_CHARS:
            where = save_full(full or text, f"{server}-{tool}")
            text = text[:OUT_CHARS] + (f"\n[... {len(text) - OUT_CHARS:,} more characters cut. The whole result is "
                                       f"saved at {where}: read it with offset to see the rest, or grep it.]"
                                       if where else f"\n[... {len(text) - OUT_CHARS:,} more characters cut]")
        return text, not bool(res.is_error), pics

    def status(self) -> str:
        """One line per server for /mcp."""
        if not self.servers:
            return "No MCP servers are set up (mcp_servers in ~/.autogod/config.yaml)."
        return "\n".join(f"{s.name}: {s.state}" + (f", {len(s.tools)} tools" if s.session is not None else "")
                         + (f" ({s.error})" if s.error else "") for s in self.servers.values())
