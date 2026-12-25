"""Fitting a chat into a token budget, for compaction. Plain functions, no model, no I/O.

Sizes are chars / 3, the same guess the rest of AUTOGOD makes. That is on the high side for prose and for JSON-escaped
tool output, so a chat that fits by this guess fits for real. What it misses is measured:
logs, hex and other long runs with no spaces in them come to 1.14-1.88 characters per token, so chars / 3 called a real
72K chat 30K, the pre-check let the request through and the card refused it. Those runs are counted at 2 characters per
token and nothing else changes. The estimate is never lower than chars / 3, so anything that fit by the old guess still
fits by this one; it is a guess, not a tokenizer.
"""
from __future__ import annotations

import json
import re
from typing import Any

MIN_CAP = 150     # no message is cut below about this many tokens by fit(); beyond that whole old rounds go
_RUN = re.compile(r"\S{24,}")   # a long run with no spaces in it: hex, base64, hashes, minified JSON, log payloads
_DENSE_SHARE = 5    # re-count only when such runs are a fifth or more of the text, so prose and ordinary code are left alone


def _tok(s: str) -> int:
    """chars / 3, except for long space-free runs (see the module note). Never below chars / 3."""
    plain = len(s) // 3
    if plain < 100:                      # short text: the plain guess is fine and the scan is not worth it
        return plain
    dense = sum(len(m) for m in _RUN.findall(s))
    if dense * _DENSE_SHARE < len(s):
        return plain
    return max(plain, dense // 2 + (len(s) - dense) // 3)


def tok(x: Any) -> int:
    return _tok(x if isinstance(x, str) else json.dumps(x, ensure_ascii=False))


def _chars_for(s: str, tokens: int) -> int:
    """How many characters of s come to about `tokens` under tok(). Dense text needs fewer characters per token, so the
    share comes from this text's own estimate instead of a fixed 3."""
    t = max(int(tokens), 20)
    est = _tok(s)
    if not est or est <= t:
        return len(s)
    return max(t * 2, int(len(s) * t / est))


def cut_text(s: str, tokens: int) -> str:
    """s kept to about `tokens`: its start and its end, with a mark where the middle went."""
    n = _chars_for(s, max(int(tokens), 20))
    if len(s) <= n:
        return s
    keep = max(n - 60, 40)
    head = keep * 2 // 3
    tail = keep - head
    return f"{s[:head]}\n[... {len(s) - keep:,} characters cut from the middle ...]\n{s[len(s) - tail:]}"


def _cut_args(args: str, tokens: int) -> str:
    """A tool call's arguments cut down but still a JSON object (the chat template parses them)."""
    try:
        d = json.loads(args)
    except ValueError:
        d = None
    if isinstance(d, dict) and d:
        per = max(30, tokens // len(d))
        out = json.dumps({k: cut_text(v, per) if isinstance(v, str) else v for k, v in d.items()}, ensure_ascii=False)
        if _tok(out) <= max(tokens, 60):
            return out
    return json.dumps({"_cut": cut_text(args, tokens)}, ensure_ascii=False)


def trim_msg(m: dict, tokens: int) -> dict:
    """A copy of m whose big parts (text, thinking, tool-call arguments) are cut so the whole is about `tokens`."""
    total = tok(m)
    if total <= tokens:
        return m
    scale = max(tokens, 1) / total
    out = dict(m)

    def allow(x: Any) -> int:
        return max(30, int(tok(x) * scale))
    c = m.get("content")
    if isinstance(c, str):
        out["content"] = cut_text(c, allow(c))
    elif isinstance(c, list):
        out["content"] = [{**p, "text": cut_text(p["text"], allow(p["text"]))}
                          if isinstance(p, dict) and isinstance(p.get("text"), str) else p for p in c]
    r = m.get("reasoning_content")
    if isinstance(r, str) and r:
        out["reasoning_content"] = cut_text(r, allow(r))
    if m.get("tool_calls"):
        calls = []
        for c in m["tool_calls"]:
            f = c.get("function") if isinstance(c, dict) else None
            a = f.get("arguments") if isinstance(f, dict) else None
            if isinstance(a, str) and a:
                c = {**c, "function": {**f, "arguments": _cut_args(a, allow(a))}}
            calls.append(c)
        out["tool_calls"] = calls
    return out


def _groups(msgs: list[dict], start: int) -> int:
    """How many messages the oldest droppable round has, from `start`: an assistant message with the tool results
    after it go together (a tool result alone would be an orphan)."""
    n = 1
    if msgs[start].get("role") == "assistant":
        while start + n < len(msgs) and msgs[start + n].get("role") == "tool":
            n += 1
    return n


def fit(msgs: list[dict], tokens: int, protect_first: bool = False) -> list[dict]:
    """msgs cut down to about `tokens`: the biggest messages are cut first (start and end kept, the cut marked), and
    only when even that is not enough the oldest whole rounds go. protect_first keeps msgs[0] (an earlier summary or
    the user's own message) from being dropped; it is still cut if it alone is huge. Returns a new list; messages
    that were small enough are the very same objects."""
    msgs = list(msgs)
    target = max(int(tokens), MIN_CAP)
    aim = target
    out = msgs
    for _ in range(80):
        start = 1 if protect_first and len(msgs) > 1 else 0
        sizes = [tok(m) for m in msgs]
        if sum(min(s, MIN_CAP) for s in sizes) > aim and len(msgs) - start > 1:
            n = _groups(msgs, start)
            if len(msgs) - start - n >= 1:
                del msgs[start:start + n]
                continue
        lo, hi = MIN_CAP, max(sizes)          # the largest cap at which everything fits
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if sum(min(s, mid) for s in sizes) <= aim:
                lo = mid
            else:
                hi = mid - 1
        out = [trim_msg(m, lo) for m in msgs]
        if sum(tok(m) for m in out) <= target:
            return out
        aim = int(aim * 0.85)                 # the cut marks add a little: aim lower
        if aim < 50:
            break
    return out


def is_overflow(text: str) -> bool:
    """A server's 'this request does not fit the context window' error, Strata's and llama.cpp's wording."""
    low = text.lower()
    if "context deadline exceeded" in low:     # Go's words for a timeout (Ollama, a proxy in front of a server): the
        return False                           # chat was squashed to "fit" when the server had only been slow
    return ("exceed" in low and "context" in low) or "exceed_context_size" in low


def overflow_numbers(text: str) -> tuple[int, int]:
    """(prompt tokens, context window) the error names; 0 for what it does not say."""
    p = re.search(r"(?:prompt|request) \((\d+) tokens\)", text) or re.search(r'"n_prompt_tokens":\s*(\d+)', text)
    w = re.search(r"context(?: size)? \((\d+)(?: tokens)?\)", text) or re.search(r'"n_ctx":\s*(\d+)', text)
    return (int(p.group(1)) if p else 0, int(w.group(1)) if w else 0)
