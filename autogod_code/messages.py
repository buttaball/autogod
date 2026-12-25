"""The tags and canned texts that mark system turns in a chat, and the test for a real user turn (a leaf: no imports from agent)."""
from __future__ import annotations

import re


REVIEW_TAG = "[self-review]"
GOD_TAG = "[god:"
PING_TAG = "[ping]"     # something texted to their phone, filed into the Telegram chat (phone.py): not their words
EVENT_TAG = "[jobs]"
STAMP_LINE = re.compile(r"^\[[^\]\n]*\d{4}, \d{1,2}:\d{2} [AP]M\]\n")   # prompt.stamp(): "[Sat Nov 14, 2026, 4:32 PM]"
WAKE_TEXT = (f"{EVENT_TAG} Something you started has ended (above). If it was a step in what the user asked, carry "
             "on with the task; otherwise tell the user the result in a line or two.")
GO_TAG = "[go]"
GO_TEXT = (f"{GO_TAG} Go: put the plan in the todo tool, then carry it out. Your plan is already made, so start "
           "the first step now. Update the todo list when a step finishes.")
ONLY_SAID = re.compile(r"(?:(?:ok|okay|sure|alright|got it|yep)[,.!]? )*(?:now )?(?:typing|clicking|pressing|opening|searching|scrolling|filling|entering|"
                       r"selecting|applying|closing|switching|playing|pausing|adding|turning|putting|submitting)\b", re.I)
SAID_NUDGE = "[system] Nothing was done yet: you only said it. Do it now with your tools, or say plainly that you can't and why."
EMPTY_NUDGE = ("[system] Your last reply came back empty or cut off. Keep going: make your next tool call, "
               "or give your answer.")
WRAP_UP = "[round limit] You are out of tool rounds. In 3 lines: what is done, what is not, what to do next."  # old chats only


def _is_real_user_turn(m: dict) -> bool:
    if not isinstance(m, dict) or m.get("role") != "user":
        return False
    c = STAMP_LINE.sub("", str(m.get("content") or "").strip(), count=1)   # their messages, mid-turn ones and job notes
    if not c:                                                             # all start with the time: the tag is after it
        return False
    while c.startswith(("[mode:", "[effort:", "[sent while you were working]")) and "\n\n" in c:   # [effort: is legacy
        c = c.split("\n\n", 1)[1].lstrip()
    if c.startswith((GO_TAG, REVIEW_TAG, EVENT_TAG, GOD_TAG, PING_TAG, "[system]", "[round limit]", "[Summary of the earlier conversation]")):
        return False
    if c in (GO_TEXT, WAKE_TEXT, EMPTY_NUDGE, SAID_NUDGE, WRAP_UP):
        return False
    return True


# Characters that render as nothing but still reach the model: zero-width spaces, direction overrides, Unicode tag
# letters. Pasted web text carries them, and tag letters can hide a whole instruction (Claude Code strips them on
# Enter too). The zero-width joiner stays: emoji sequences need it.
INVISIBLE = re.compile("[\u200b\u200c\u200e\u200f\u2060-\u2064\ufeff\u202a-\u202e\u2066-\u2069\U000e0000-\U000e007f]")


def scrub_invisible(text: str) -> tuple[str, int]:
    """text without invisible characters, and how many went."""
    out, n = INVISIBLE.subn("", text)
    return out, n
