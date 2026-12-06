"""The pure helpers behind /compact: the tool ledger, where to cut the chat, and the summary's own constants.
No Agent state in here; agent.py re-exports every name so old imports keep working."""
from __future__ import annotations

import json

from . import qwenstyle
from .fitchat import tok, trim_msg
from .messages import _is_real_user_turn
from .gitrec import RECORD_HEAD

KEEP_ROUNDS = 2    # inside one long turn, an auto compact keeps at least this many of the newest tool rounds word for word
SUMMARY_HEAD = "[Summary of the earlier conversation]"
KEEP_FRAC = 0.25          # what an auto compact leaves word for word is at most this share of the window (Codex keeps ~20K)
COMPACT_MARGIN = 2048     # room left over when the summary request is sized to the window
COMPACT_TRIES = 4         # the summary request: once as is, then up to 3 times smaller after a "does not fit" answer
STUB_OVER = 2000          # a tool result in a FINISHED kept turn bigger than this many tokens ...
STUB_TO = 500             # ... is cut to about this many when the chat is compacted (start and end stay)
COMPACT_GROWTH = 0.08     # after a compact, the next one waits until the chat has grown by this share of the window
LEDGER_HEAD = "Tool ledger (exact, taken from the tool calls):"
LEDGER_TOKENS = 1500
LEDGER_ERRORS = ("Traceback", "Error", "FAIL", "error:")
_LEDGER_KEYS = (("changed", "Files changed:"), ("read", "Files read:"), ("cmds", "Commands run:"), ("errors", "Last errors:"))


def _prose(summary: str) -> str:
    """A summary without a ledger or git record the model copied from an earlier summary into its own notes (the
    program appends the current ones, so a copy would be listed twice)."""
    for h in (LEDGER_HEAD, RECORD_HEAD):
        i = summary.find(h)
        if i >= 0:
            summary = summary[:i]
    return summary.strip()


def _one_line(t: str, n: int) -> str:
    t = " | ".join(x.strip() for x in str(t).strip().splitlines() if x.strip())
    return t if len(t) <= n else t[:n - 1] + "…"


def _parse_ledger(summary: str) -> dict[str, list[str]]:
    """The ledger of an earlier summary, so a second compact does not forget what the first one recorded."""
    out: dict[str, list[str]] = {k: [] for k, _ in _LEDGER_KEYS}
    if LEDGER_HEAD not in summary:
        return out
    cur = None
    for line in summary.split(LEDGER_HEAD, 1)[1].splitlines():
        for k, h in _LEDGER_KEYS:
            if line.strip() == h:
                cur = k
                break
        else:
            if cur and line.startswith("  ") and line.strip():
                out[cur].append(line.strip())
    return out


def _ledger(msgs: list[dict]) -> str:
    """What the squashed messages did, read off the tool calls and results without the model: files changed and read,
    commands run, the last 3 errors. Plain text, capped at LEDGER_TOKENS. "" when there is nothing to list."""
    led: dict[str, list[str]] = {k: [] for k, _ in _LEDGER_KEYS}
    if msgs and str(msgs[0].get("content") or "").startswith("[Summary of the earlier conversation]"):
        led = _parse_ledger(str(msgs[0]["content"]))      # an earlier compact's ledger carries on
    def add(k: str, v: str) -> None:
        if v and v not in led[k]:
            led[k].append(v)
    for m in msgs:
        if m.get("role") == "assistant":
            for c in m.get("tool_calls") or []:
                name, a = qwenstyle.call(c.get("function") or {})
                try:
                    a = json.loads(a)
                except ValueError:
                    continue
                if not isinstance(a, dict):
                    continue
                if name in ("write", "edit"):
                    add("changed", str(a.get("path") or ""))
                elif name == "read":
                    add("read", str(a.get("path") or ""))
                elif name == "bash":
                    add("cmds", _one_line(a.get("command") or "", 120))
        elif m.get("role") == "tool":
            t = str(m.get("content") or "")
            if any(e in t for e in LEDGER_ERRORS):
                led["errors"].append(_one_line(t, 300))
    led["errors"] = led["errors"][-3:]
    led["read"] = [x for x in led["read"] if x not in led["changed"]]
    def render() -> str:
        rows = [LEDGER_HEAD]
        for k, h in _LEDGER_KEYS:
            if led[k]:
                rows += [h, *("  " + x for x in led[k])]
        return "\n".join(rows)
    if not any(led.values()):
        return ""
    # over the cap: the oldest reads go first, then the oldest commands, then the oldest changed files
    while tok(render()) > LEDGER_TOKENS:
        k = next((k for k in ("read", "cmds", "changed", "errors") if led[k]), None)
        if k is None:
            break
        led[k].pop(0)
    return render()


def _cut_turns(msgs: list[dict], keep: int, budget: int, hard: int = 0) -> tuple[int, int] | None:
    """Between turns: where to cut (index of the oldest kept real user turn) and the kept size in tokens. Whole
    turns, newest first, while the total stays under budget; never fewer than keep, except that `keep` gives way to
    `hard` (a ceiling in tokens, 0 = none): the newest turn is always kept, an older one only if it fits under hard.
    None = every turn would be kept, so there is nothing older to squash."""
    starts = [i for i, m in enumerate(msgs) if _is_real_user_turn(m)]
    kept = size = 0
    end = len(msgs)
    for j in range(len(starts) - 1, -1, -1):
        t = tok(msgs[starts[j]:end])
        if (kept >= keep and size + t > budget) or (hard and kept >= 1 and size + t > hard):
            break
        size, kept, end = size + t, kept + 1, starts[j]
    return None if kept >= len(starts) else (starts[len(starts) - kept], size)


def _cut_rounds(msgs: list[dict], u: int, budget: int, hard: int = 0) -> tuple[int, int] | None:
    """Inside one long turn (user message at u): the same rule over tool rounds, never fewer than KEEP_ROUNDS
    (which gives way to the ceiling `hard`, as in _cut_turns; the newest round is always kept)."""
    rounds = [i for i in range(u + 1, len(msgs)) if msgs[i].get("role") == "assistant"]
    kept = size = 0
    end = len(msgs)
    for j in range(len(rounds) - 1, -1, -1):
        t = tok(msgs[rounds[j]:end])
        if (kept >= KEEP_ROUNDS and size + t > budget) or (hard and kept >= 1 and size + t > hard):
            break
        size, kept, end = size + t, kept + 1, rounds[j]
    return None if kept >= len(rounds) else (rounds[len(rounds) - kept], size)


def stub_old_results(tail: list[dict]) -> tuple[list[dict], int, int]:
    """The part a compact keeps word for word, with the big tool results of FINISHED turns cut to their start and end:
    (new list, how many were cut, tokens saved). A finished turn is one the user has answered since, so everything
    before the newest real user message in `tail`; the turn in progress (and a tail with no user message in it, a
    compact in the middle of one long turn) is left exactly as it is. The model already acted on those results, the
    summary's ledger lists the files and commands, and the cut says how much went, so it can read a file again.
    Only done at compact time: the chat is read from the top after a compact anyway, so this costs no extra re-read,
    and what stays is smaller for every turn until the next one (one chat compacted 18 times in a day, 2026-11-20)."""
    last = max((i for i, m in enumerate(tail) if _is_real_user_turn(m)), default=0)
    out, n, saved = list(tail), 0, 0
    for i in range(last):
        m = tail[i]
        if isinstance(m, dict) and m.get("role") == "tool" and isinstance(m.get("content"), str) and tok(m) > STUB_OVER:
            out[i] = trim_msg(m, STUB_TO)
            n, saved = n + 1, saved + tok(m) - tok(out[i])
    return out, n, saved
