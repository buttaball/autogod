"""Connected servers' tools (the browser, the desktop...) on demand. Their schemas used to sit in every request: 28,000
characters on comet, over half of the tool list, whatever the chat was about. Now the request carries ONE tool, `use`, that never changes. A message that needs a server carries that
server's tools and rules in front of it (hint()), and use with only a server's name answers with them. Nothing already
read changes, so the card reads only the new text.

`use` never reaches the rest of the app: qwenstyle.to_internal turns it back into mcp__<server>__<tool> with that
tool's own arguments, so approvals, the screen and the ledger see the real call. A model that calls the real name by
itself is understood too; its arguments then arrive as text, and typed() puts them right."""
from __future__ import annotations

import json
import re

from . import danger, instant

TAG = "[tools:"        # starts the block on a message (sessions.BLOCKS keeps it off the screen)

DESKTOP_RULE = ("Whatever the user asks to open, press or change on their screen is done there, where they watch it, not with "
                "a command. When they name an app to do it in, do the whole job inside that app. It is finished when the "
                "screen shows it: no commit and no check by command afterwards. If it says it can't start, say so and stop: "
                "never hunt for another way in.")
WEB_RULE = ("Going to a website, or looking something up on a site they name, happens here, where they see it. If it says "
            "it can't start, say so and stop: never hunt for another way in.")

_WEB = re.compile(r"https?://|\bwww\.|\b[a-z0-9-]+\.(?:com|org|net|edu|gov|io|tv|co)\b|\b(?:browser|chrome|chromium|web ?(?:site|page)s?|"
                  r"tabs?|url|log ?in(?:to)?|sign ?in(?:to)?|check ?out|(?:my|the|shopping) cart|youtube|google|gmail|amazon|reddit|"
                  r"facebook|instagram|tiktok|twitter|ebay|netflix|wikipedia|canvas|online|order (?:me|us|a|some)|buy (?:me|us)|book (?:me|us|a))\b", re.I)
_SCREEN = re.compile(r"\b(?:(?:my|the|this|your) (?:screen|desktop|monitor|taskbar|dock)|on ?screen|screen ?shots?|mouse|workspace|"
                     r"wallpaper|dark mode|light mode|night light|do not disturb|volume|(?:un)?mute|brightness|bluetooth|"
                     r"displays?|too (?:bright|dark|loud|quiet)|music|songs?|playlist|desktop \d|"
                     r"minimi[sz]e|maximi[sz]e|system settings|settings app)\b"
                     r"|^\W*(?:(?:please|hey|ok(?:ay)?|now|then|and|can you|could you|go|autogod)\W+)*"
                     r"(?:open|launch|pull up|bring up|close|quit|play|pause|skip|click|double.click|right.click|scroll|drag)\b", re.I)
# "open agent.py", "close the issue": work on code, not on the screen
_CODE = re.compile(r"\b[\w-]+\.(?:py|js|ts|tsx|json|ya?ml|md|sh|html|css|c|cpp|h|rs|go|toml|txt|log)\b|\b(?:pr|prs|pull request|issues?|branch|repo|"
                   r"tickets?|commits?|handler|function|class|method|module|codebase|worktree|loose ends?|connection|port|socket)\b", re.I)
_MAC = re.compile(r"\bmac(?:book|os|s)?\b(?! (?:address|and cheese))", re.I)


def about(server: str) -> str:
    s = server.lower()
    if danger.is_desktop(s):
        return "the screen, mouse and keyboard of " + ("the user's Mac" if "mac" in s else "this computer")
    return "the browser" if "chrome" in s or "browser" in s else ""


def connected(mcp) -> str:
    """The line for the system prompt: which servers the config names. Never whether they are up: that would change it."""
    names = list(getattr(mcp, "servers", None) or {})
    if not names:
        return ""
    return ("Connected, worked with the use tool: "
            + ", ".join(n + (f" ({a})" if (a := about(n)) else "") for n in names) + ".")


def _kind(p: dict) -> str:
    """One parameter's shape in a few characters: text, number, a|b, [..], {..}."""
    if not isinstance(p, dict):
        return "any"
    if p.get("enum"):
        return "|".join(str(v) for v in p["enum"])
    t = p.get("type")
    t = next((x for x in t if x != "null"), None) if isinstance(t, list) else t
    if t == "array":
        return f"[{_kind(p.get('items') or {})}, ...]"
    if t == "object" and p.get("properties"):
        return "{" + _params(p) + "}"
    return {"string": "text", "integer": "number", "boolean": "true|false"}.get(str(t), str(t or "any"))


def _params(schema: dict) -> str:
    need = schema.get("required") or []
    out = []
    for k, p in (schema.get("properties") or {}).items():
        if k == "why":
            continue
        d = " ".join(str((p or {}).get("description") or "").split()) if isinstance(p, dict) else ""
        out.append(f"{k}{'' if k in need else '?'}: {_kind(p)}" + (f" ({d})" if d else ""))
    return "; ".join(out)


def _tools(mcp, server: str) -> dict[str, dict]:
    start = f"mcp__{server}__"
    return {s["function"]["name"][len(start):]: s["function"] for s in mcp.schemas({})
            if s["function"]["name"].startswith(start)}


def line(mcp, server: str, tool: str) -> str:
    """One tool as the model reads it: name {arguments}: what it does. "" when there is no such tool."""
    f = _tools(mcp, server).get(tool)
    if f is None:
        return ""
    return f"{tool} {{{_params(f['parameters'])}}}: {f['description'].removeprefix(f'[{server}] ')}"


def _head(server: str) -> str:
    return f"{server} tools:"


def sheet(mcp, server: str) -> str:
    """A server's rules and tools, with no blank line in it; "" when it isn't up."""
    tools = _tools(mcp, server)
    if not tools:
        return ""
    rule = DESKTOP_RULE if danger.is_desktop(server) else WEB_RULE if about(server) else ""
    return "\n".join([_head(server) + (f" {rule}" if rule else ""), *(f"- {line(mcp, server, t)}" for t in tools)])


def wanted(mcp, text: str) -> list[str]:
    """The servers a message is about. Cheap on purpose: a miss costs the model one extra call (use with the server's
    name), a false one costs a page of reading, once per chat."""
    mac = bool(_MAC.search(text))
    site = bool(_WEB.search(text))
    apps = instant.apps()
    first = re.match(r"\W*in (?:the |my )?([\w ]{2,40})", text, re.I)            # "in files make a folder called taxes"
    words = first[1].lower().split() if first else []
    in_app = any(" ".join(words[:n]) in apps for n in (1, 2, 3) if len(words) >= n)
    screen = bool(in_app or _SCREEN.search(text) and not _CODE.search(text) or instant.place(text) or instant.named(text, apps))
    out = []
    for n in getattr(mcp, "servers", None) or {}:
        what = about(n)
        if danger.is_desktop(n):
            hit = mac if "Mac" in what else screen and not mac
        else:
            hit = site if what else bool(re.search(rf"\b{re.escape(n)}\b", text, re.I))
        if hit:
            out.append(n)
    return out


def hint(mcp, text: str, seen: str = "") -> str:
    """The block in front of a message that needs a server ("" when none does). seen: what the chat already holds, so
    a server's tools are sent once."""
    if mcp is None:
        return ""
    got = [s for n in wanted(mcp, text) if f"\n{_head(n)}" not in seen and (s := sheet(mcp, n))]
    if not got:
        return ""
    return f"{TAG} for this message. Call them with use: server, tool, args. ? = optional]\n" + "\n".join(got) + "\n\n"


def typed(schema: dict, args: dict) -> dict:
    """args with numbers, yes/no, lists and objects that came as text turned into what the tool's schema says."""
    props = (schema or {}).get("properties") or {}
    out = dict(args)
    for k, v in args.items():
        t = (props.get(k) or {}).get("type") if isinstance(props.get(k), dict) else None
        ts = t if isinstance(t, list) else [t]
        if k == "keys" and ts == ["string"] and isinstance(v, list) and v and all(isinstance(x, str) and not re.search(r"\s", x) for x in v):
            held = all(x.lower() in ("ctrl", "control", "shift", "alt", "super", "meta", "cmd") for x in v[:-1])
            out[k] = ("+" if held else " ").join(v)    # ["ctrl", "f"]: made one text here, before anything judges it
            continue
        if not isinstance(v, str) or "string" in ts or not set(ts) & {"integer", "number", "boolean", "array", "object"}:
            continue
        try:
            got = json.loads(v if v.strip() not in ("True", "False") else v.strip().lower())
        except ValueError:
            continue
        kinds = {"integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}
        if any(isinstance(got, kinds[x]) and (x == "boolean" or not isinstance(got, bool)) for x in ts if x in kinds):
            out[k] = got
    return out
