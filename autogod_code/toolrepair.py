"""Fixes for broken tool calls. The ideas (fix cut-off JSON, read calls printed as text, fill orphaned calls) come from
Qwen Code (Apache-2.0, github.com/QwenLM/qwen-code); this code is written fresh."""
from __future__ import annotations

import json
import re

from . import problems

FENCE = re.compile(r"^\s*```[\w-]*\s*|\s*```\s*$")
XML_CALL = re.compile(r"(?:<tool_call>\s*)?<function=([^>\s]+)>(.*?)</function>(?:\s*</tool_call>)?", re.S)
XML_PARAM = re.compile(r"<parameter=([^>\s]+)>(.*?)</parameter>", re.S)
JSON_CALL = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)
SURROGATE = re.compile("[\ud800-\udfff]")


def scrub(x):
    """x with every lone surrogate (half an emoji from a model, a non-UTF-8 byte read back from a file) turned into
    U+FFFD, through strings, lists and dicts. Such a character cannot be written as UTF-8: one of them in a message
    used to break the session file and every later request. The same object comes back when nothing had to change."""
    if isinstance(x, str):
        return SURROGATE.sub("\ufffd", x) if SURROGATE.search(x) else x
    if isinstance(x, list):
        new = [scrub(v) for v in x]
        return new if any(a is not b for a, b in zip(new, x)) else x
    if isinstance(x, dict):
        new = {scrub(k): scrub(v) for k, v in x.items()}
        return new if any(a is not b for a, b in zip(new.values(), x.values())) or list(new) != list(x) else x
    return x


def _close(s: str) -> str:
    """Close an unterminated string, then every open { and [ (depth tracked outside strings)."""
    stack, in_str, esc = [], False, False
    for c in s:
        if in_str:
            esc = not esc and c == "\\"
            if c == '"' and not esc:
                in_str = False
        elif c == '"':
            in_str = True
        elif c in "{[":
            stack.append("}" if c == "{" else "]")
        elif c in "}]" and stack:
            stack.pop()
    if in_str:
        if esc:
            s = s[:-1]                       # a lone backslash at the cut
        s += '"'
    s = s.rstrip().rstrip(",")
    if s.endswith(":"):
        s += " null"
    return s + "".join(reversed(stack))


def repair_json(raw: str) -> str | None:
    """A JSON object string that parses, made from a broken one; None when it cannot be saved."""
    s = FENCE.sub("", raw or "").strip()
    a = s.find("{")
    if a < 0:
        return None
    b = s.rfind("}")
    for cand in ([s[a:b + 1]] if b > a else []) + [_close(s[a:])]:
        try:
            if isinstance(json.loads(cand), dict):
                if cand != (raw or ""):          # a real repair (the model sent broken JSON): the user sees it
                    problems.warn(f"A tool call's arguments were broken JSON and were repaired: {(raw or '').strip()[:80]!r}",
                                  f"repair {(raw or '')[:200]}")
                return cand
        except ValueError:
            pass
    return None


def clean_args(raw: str) -> str:
    """The arguments as saved in the chat: fixed when broken, so the server never re-reads bad JSON next turn."""
    raw = raw or "{}"
    try:
        json.loads(raw)
        return raw
    except ValueError:
        return repair_json(raw) or raw


def _want(schemas: list[dict]) -> dict[str, dict]:
    return {s["function"]["name"]: (s["function"].get("parameters") or {}).get("properties") or {} for s in schemas}


def _val(v: str, kind) -> object:
    v = v[1:] if v.startswith("\n") else v
    v = v[:-1] if v.endswith("\n") else v
    if kind == "string" or kind is None:
        return v
    try:
        return json.loads(v)
    except ValueError:
        problems.warn(f"A printed tool call gave {v[:40]!r} for a {kind} argument; kept it as text.")
        return v


def text_calls(text: str, schemas: list[dict]) -> tuple[str, list[dict]]:
    """Tool calls the model printed as text -> (the text without them, [{"name", "args"}]). Only names in `schemas`
    count, so a model explaining the format changes nothing."""
    want, found = _want(schemas), []

    def xml(m: re.Match) -> str:
        props = want.get(m.group(1))
        if props is None:
            return m.group(0)
        args = {k: _val(v, (props.get(k) or {}).get("type")) for k, v in XML_PARAM.findall(m.group(2))}
        found.append((m.start(), {"name": m.group(1), "args": args}))
        problems.warn(f"A tool call to {m.group(1)} was written as text; ran it as a call.")
        return ""

    def js(m: re.Match) -> str:
        fixed = repair_json(m.group(1))
        o = json.loads(fixed) if fixed else {}
        name, args = o.get("name"), o.get("arguments", o.get("parameters", {}))
        if isinstance(args, str):
            fixed_args = repair_json(args)
            if fixed_args is None:
                problems.warn(f"A printed tool call's arguments could not be read: {args[:80]!r}")
            args = json.loads(fixed_args or "{}")
        if name not in want or not isinstance(args, dict):
            return m.group(0)
        found.append((m.start(), {"name": name, "args": args}))
        problems.warn(f"A tool call to {name} was written as text; ran it as a call.")
        return ""

    out = JSON_CALL.sub(js, text or "")
    out = XML_CALL.sub(xml, out)
    return out.strip() if found else text, [c for _, c in found]


def fill_thoughts(messages: list[dict]) -> list[dict]:
    """The history as a local model reads it: a step it took without thinking carries its own stated reason there. The
    chat template writes such a step as an empty <think></think>, and Qwen4 copies that: on atlas 18 of 55 next steps had
    no thinking after four empty ones in a row, 0 of 51 with the reason in (xhigh effort did not stop it). Rare
    in real jobs, 1 step in 29 without this and 1 in 39 with it: this only stops one skip from becoming a run of them.
    The same words every time, so the card's cache holds; the saved chat is not changed."""
    out = []
    for m in messages:
        calls = m.get("tool_calls") if m.get("role") == "assistant" else None
        if calls and not str(m.get("reasoning_content") or m.get("reasoning") or "").strip():
            why = []
            for c in calls:
                f = c.get("function") or {}
                try:
                    a = json.loads(f.get("arguments") or "{}")
                except ValueError:
                    a = None
                a = a if isinstance(a, dict) else {}
                w = " ".join(str(a.get("why") or a.get("description") or "").split())
                if w and w not in why:
                    why.append(w)
            said = str(m.get("content") or "").strip().split("\n")[0] if isinstance(m.get("content"), str) else ""
            m = {**m, "reasoning_content": " ".join(why) or said or f"Next: {(calls[0].get('function') or {}).get('name', 'a tool')}."}
        out.append(m)
    return out


def fill_orphans(messages: list[dict]) -> list[dict]:
    """A copy of the history where every assistant tool_call id has a tool result (a placeholder when the call was
    interrupted) and a repeated result for one id in the same round is dropped (the first stays). Servers answer 400
    otherwise."""
    seen: set[str] = set()
    out: list[dict] = []
    for m in messages:
        if m.get("role") == "tool":
            tid = m.get("tool_call_id")
            if tid in seen:
                continue
            seen.add(tid)
        else:                  # ids only have to be unique inside one round: a later round that reuses an id (older
            seen = set()       # chats named repaired calls call_0, call_1 every round) keeps its own real results
        out.append(m)
    res: list[dict] = []
    for i, m in enumerate(out):
        res.append(m)
        if m.get("role") != "assistant" or not m.get("tool_calls"):
            continue
        j = i + 1
        while j < len(out) and out[j].get("role") == "tool":
            j += 1
        have = {x.get("tool_call_id") for x in out[i + 1:j]}
        miss = [c["id"] for c in m["tool_calls"] if c.get("id") not in have]
        if miss:       # the tool messages that exist follow below; the placeholders go after them
            res.extend(out[i + 1:j])
            res.extend({"role": "tool", "tool_call_id": t, "content": "Error: no result: the call was interrupted."}
                       for t in miss)
            out[i + 1:j] = [{"role": "_done"}] * (j - i - 1)
    return [m for m in res if m.get("role") != "_done"]
