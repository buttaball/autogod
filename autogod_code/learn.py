"""Learning: after a turn that took real work, or one the user had to correct, the agent looks back at it once, in the
same chat on the same seat, and may write down how it was done as a guide it can open in later chats
(~/.autogod/guides/learned/).

The trigger is read off the messages, no model needed: the turn that just ended used TRIGGER_CALLS or more tool
calls, or a tool that failed and then the same kind of call working (a dead end, then the path that worked), or their
newest message corrected the agent (CORRECTION below), or its own reply owned up to a mistake (while it also did
some work). Incognito chats, phone turns and turns that already wrote a guide themselves are never reviewed, and a
conversation is reviewed at most once per MIN_GAP_S. Subagents are reviewed in their own chat and seat.

The review is the model itself, mid-chat. It is one more request
built the way the tl;dr and recap requests are: the real conversation plus one harness message, the normal system
prompt and tool list (no tool_choice: that breaks Strata's cache here), so the seat's cache is hot and it reads
almost nothing. Neither the harness message nor the answer is ever added to the chat: nothing shows but the one
"learned:" line a save or patch already prints. It goes through side_ready like every side request, so it is
skipped when anyone else is on the seat, and the UI cancels it the moment they send anything.

The model answers with one guide tool call (save or patch), or "none". Anything else, or any trouble, writes
nothing. Guides are procedures, never facts about the user: that rule is in the prompt, and the guide tool refuses
a learned guide that would overwrite one of their own.
"""
from __future__ import annotations

import json
import re
import time

from .messages import STAMP_LINE, _is_real_user_turn
from . import guides, ondemand, qwenstyle, site, toolrepair
from .subagents import what as _what

TRIGGER_CALLS = 5      # a turn with this many tool calls is worth a look
MIN_GAP_S = 900.0      # one review per conversation at most this often
MAX_TURNS = 3          # the last N turns the trigger reads
CORRECT_MAX = 400      # a longer message is a new job, not a correction
MAX_TOKENS = 2500      # its thinking counts too

_last: dict[str, float] = {}   # session -> when it was last reviewed (like welcome.py's cache)

PROMPT = ("[harness] Before you finish: did this turn teach a reusable procedure (how to do X here, pitfalls, how "
          "to check it worked)? If yes, save or patch ONE guide with the guide tool. If an existing guide already "
          "covers it, patch it or reply none. Guides are procedures, never facts about the user. Otherwise reply "
          "exactly: none.")

FAIL_MARKS = ("Error:", "Refused:", "Traceback (most recent call last)", "FAILED:")

# Their message starts like a correction, or says one outright. Cheap on purpose: a miss costs nothing, a false
# alarm costs one hot request that answers none.
CORRECTION = re.compile(
    r"^\W*(no\b|nope\b|nah\b|wrong\b|incorrect\b|that'?s not\b|that is not\b|thats not\b|i said\b|i told you\b|"
    r"i just said\b|don'?t\b|do not\b|stop\b|why did you\b|you (didn'?t|did not|forgot|missed|broke|ignored|were wrong)\b)"
    r"|\b(not what i (asked|said|meant|wanted)|that'?s wrong|that is wrong|thats wrong|you got it wrong|"
    r"wrong (file|way|one|folder|place)|i never asked|i didn'?t ask|undo that|revert that|not like that)\b", re.I)
# Its own reply owns up to one.
ACKNOWLEDGES = re.compile(
    r"\b(you'?re (absolutely )?(right|correct)|you are (absolutely )?(right|correct)|my (mistake|bad|apologies)|"
    r"i apologi[sz]e|apologies for|sorry (about|for)|i was wrong|i misunderstood|i should have|good catch|"
    r"i missed that|that was my error)\b", re.I)


# -- the trigger -------------------------------------------------------------------------------


def _turn(msgs: list[dict], turns: int = MAX_TURNS) -> list[dict]:
    """The messages of the turns that just ran: from the oldest of the last `turns` real user messages on."""
    starts = [i for i, m in enumerate(msgs) if _is_real_user_turn(m)]
    return msgs[starts[-min(turns, len(starts))]:] if starts else msgs


def _newest_user(msgs: list[dict]) -> str:
    """What they typed last, without the time stamp and harness tags ('' when there is none)."""
    for m in reversed(msgs):
        if _is_real_user_turn(m):
            c = STAMP_LINE.sub("", str(m.get("content") or "").strip(), count=1).strip()
            while c.startswith(("[mode:", guides.HINT_TAG, ondemand.TAG, "[sent while you were working]")) and "\n\n" in c:
                c = c.split("\n\n", 1)[1].lstrip()
            return c
    return ""


def corrected(msgs: list[dict]) -> bool:
    """Did their newest message correct the agent? A short message that starts like "no", "wrong", "that's not",
    "I said", "don't", "stop", or says "not what I asked" outright."""
    c = " ".join(_newest_user(msgs).split())
    return bool(c) and len(c) <= CORRECT_MAX and bool(CORRECTION.search(c))


def owned_up(msgs: list[dict]) -> bool:
    """Does the final reply acknowledge a correction ("you're right", "my mistake")?"""
    last = msgs[-1] if msgs else {}
    return last.get("role") == "assistant" and bool(ACKNOWLEDGES.search(str(last.get("content") or "")[:600]))


def _calls(turn: list[dict]) -> list[tuple[str, str, bool]]:
    """[(tool name, what it was, did it work)] in order, read off the messages. A result that reads like a
    failure counts as one: it only decides whether to ask, the model decides what is worth keeping."""
    sent: dict[str, int] = {}          # the call's id -> its place in out
    out: list[tuple[str, str, bool]] = []
    for m in turn:
        if m.get("role") == "assistant":
            for c in m.get("tool_calls") or []:
                name, args = qwenstyle.call(c.get("function") or {})
                if not name:
                    continue
                out.append((name, _what(name, args), True))
                sent[str(c.get("id") or "")] = len(out) - 1
        elif m.get("role") == "tool":
            t = str(m.get("content") or "")
            if any(k in t[:200] or k in t[-200:] for k in FAIL_MARKS):
                at = sent.get(str(m.get("tool_call_id") or ""))
                if at is not None:
                    name, w, _ = out[at]
                    out[at] = (name, w, False)
    return out


def _wrote_a_guide(turn: list[dict]) -> bool:
    """Did this turn save or patch a guide itself? Then there is nothing to add."""
    for m in turn:
        for c in (m.get("tool_calls") or []) if m.get("role") == "assistant" else []:
            name, raw = qwenstyle.call(c.get("function") or {})
            if name != "guide":
                continue
            try:
                a = json.loads(raw or "{}")
            except ValueError:
                continue
            if isinstance(a, dict) and str(a.get("action") or "").strip().lower() in ("save", "patch"):
                return True
    return False


def trigger(agent) -> str:
    """Why this turn is worth a look back ("" when it is not)."""
    if not agent.cfg.learn or agent.incognito or agent.gate_class not in ("turn", "agent"):
        return ""
    msgs = agent.session.messages
    if not msgs or msgs[-1].get("role") != "assistant" or not str(msgs[-1].get("content") or "").strip():
        return ""       # no final answer: the turn was stopped, cut off, or is still running
    if time.time() - _last.get(agent.session.path.stem, 0.0) < MIN_GAP_S:
        return ""
    turn = _turn(msgs)
    if _wrote_a_guide(turn):
        return ""       # it wrote a guide itself this turn
    if agent.gate_class == "turn" and corrected(msgs):
        return "he corrected it"
    calls = _calls(turn)
    if not calls:
        return ""       # nothing was called: nothing was worked out
    failed = [w for n, w, ok in calls if not ok]
    if len(calls) >= TRIGGER_CALLS:
        return f"{len(calls)} tool calls"
    if failed and any(ok for _, _, ok in calls):
        return f"{len(failed)} dead ends, then it worked"
    if owned_up(msgs):
        return "it owned up to a mistake"
    return ""


# -- the review --------------------------------------------------------------------------------


async def _ask(agent, st) -> tuple[str, list[dict]]:
    """The one request: the chat as it is plus the harness line, the normal prompt and tools. (answer text, calls)."""
    did = _newest_user(agent.session.messages) + "\n" + str(agent.session.messages[-1].get("content") or "")
    near = guides.match(agent.cfg.memory_dir, did, agent.policy.blocked_file, 6, loose=True)     # one request: it can't look first
    ask = PROMPT + ("\nClosest guides there are:\n" + "\n".join(f"{n}: {d}" for n, d in near) if near else "")
    body = agent.payload([*agent.session.messages, {"role": "user", "content": ask}], st.model)
    body["max_tokens"] = MAX_TOKENS
    body = agent.behind(body)             # this chat's own request, at the back of its card's line
    text: list[str] = []
    calls: dict[int, dict] = {}
    async for ch in agent.client.stream(agent.seat, body):
        for c in ch.get("choices") or []:
            d = c.get("delta") or {}
            if d.get("content"):
                text.append(d["content"])
            for tc in d.get("tool_calls") or []:
                slot = calls.setdefault(tc.get("index", 0), {"name": "", "args": []})
                f = tc.get("function") or {}
                if f.get("name"):
                    slot["name"] += f["name"]
                if f.get("arguments"):
                    slot["args"].append(f["arguments"])
    said = "".join(text)
    out = [{"name": s["name"], "args": toolrepair.clean_args("".join(s["args"]))} for _, s in sorted(calls.items())]
    if not out and "<" in said:           # a call printed as text counts, like in a real step
        said, printed = toolrepair.text_calls(said, body["tools"])
        out = [{"name": c["name"], "args": json.dumps(c["args"], ensure_ascii=False)} for c in printed]
    return said, out


async def review(agent) -> str:
    """Look back at the turn that just ended, once. Returns the learned guide's name when one was saved or
    patched, "" otherwise. Never raises (a cancel still gets through) and adds nothing to the chat; a review that
    fails shows "learning review failed: why" as a warning, so it never reads as "nothing worth saving"."""
    st = await agent.side_ready()         # the same seat, and only when it is idle and this chat is the warm one
    if not st:
        return ""
    _last[agent.session.path.stem] = time.time()
    try:
        _, calls = await _ask(agent, st)      # no clock: their next message cancels it
    except Exception as e:                # CancelledError is not an Exception: their next message still cancels it
        _failed(agent, e)
        return ""
    for c in calls:
        if qwenstyle.internal_name(c["name"]) != "guide":
            continue
        try:
            a = json.loads(c["args"] or "{}")
        except ValueError:
            continue
        act = str(a.get("action") or "").strip().lower() if isinstance(a, dict) else ""
        if act not in ("save", "patch"):
            continue
        try:
            res = await agent.tools.run(c["name"], c["args"])     # the guide tool's own checks; on_learn prints the line
        except Exception as e:
            _failed(agent, e)
            return ""
        if res.ok:
            _log(agent, "saved" if act == "save" else "patched")
            return str(a.get("name") or "")
        break
    _log(agent, "none")
    return ""


def _failed(agent, e: BaseException) -> None:
    agent.hooks.notice(f"learning review failed: {str(e) or type(e).__name__}", "warn")


def _log(agent, kind: str) -> None:
    try:
        guides.review_log(kind)
    except Exception as e:
        _failed(agent, e)


async def review_after(agent) -> str:
    """trigger + review, for callers that have no screen to wait on (a subagent that just finished)."""
    try:
        if trigger(agent):
            return await review(agent)
    except Exception as e:
        _failed(agent, e)
    return ""


# -- /guides -----------------------------------------------------------------------------------


def shown(at: str) -> str:
    """A journal time as the user reads it: Nov 15 7:12 PM."""
    try:
        return time.strftime("%b %d %I:%M %p", time.strptime(at, "%Y-%m-%d %H:%M")).replace(" 0", " ")
    except ValueError:
        return at


def show(every: list[tuple[str, str, str]] | None = None) -> str:
    """What /guides prints: every guide the model can open (built-in, yours: one line each), then the learned ones,
    newest first, with how to put one back."""
    head = []
    for kind in ("built-in", "yours"):
        mine = [(n, d) for k, n, d in every or [] if k == kind]
        if mine:
            head.append(f"{'Built-in' if kind == 'built-in' else 'Yours (~/brain/guides)'} ({len(mine)}):")
            head += [f"  {n}: {d[:110]}" for n, d in mine]
    if head:
        head.append("Open any with /help <name>.\n")
    return "\n".join(head) + _learned_text()


def _learned_text() -> str:
    rows = guides.learned_list()
    if not rows:
        return ("No learned guides yet. After a turn that took real work, or one you corrected, I look back at it "
                "once and keep what is worth keeping (learn: true in config.yaml).")
    src = guides.source()
    out = [f"Learned guides ({len(rows)}, "
           + {"shared": f"shared on {site.CORE_NAME}", "offline copy": f"offline copy, {site.CORE_NAME} did not answer"}.get(src, "in ~/.autogod/guides/learned")
           + "):"]
    for g in rows:
        out.append(f"  {g['name']}: {g['description'][:110]}")
        out.append(f"    {shown(g['at'])}" + (f" on {g['who']}" if g.get("who") else "") + f" | {g['versions']} change(s)"
                   + (f" | /guides undo puts back the one before" if g["versions"] else ""))
    out.append("\n/guides undo <name> puts a guide back to what it was. Your own guides in ~/brain/guides "
               "are never written here and always win over a learned one with the same name.")
    return "\n".join(out)
