"""What /voice says that isn't a full turn: a quick answer to small talk, and a word on how a long job is going. Until a small model on a small GPU (Granite 3B) said both, blind to their screen: "log in for me" got "I can't log
in for you", "press the red button" got "I can't press buttons". Now the chat's own model answers, and how it's going is the job's own latest step, word for word."""
from __future__ import annotations

import re
from typing import Callable

LINE_CHARS = 100


def _recent(history: list | None, turns: int = 4) -> list:
    """The last few plain user/assistant messages of the chat, trimmed, for the quick answer's context."""
    out = [{"role": m["role"], "content": str(m.get("content") or "").strip()[:400]} for m in (history or [])
           if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str) and m["content"].strip()
           and not m.get("tool_calls")]
    return out[-turns:]


COMMENT_EVERY = 15.0   # seconds of quiet in a long /voice turn before a word on how it's going


def comment(whys: list) -> str:
    """A word on how a long turn is going: its own latest step note as one spoken sentence, or ''."""
    last = next((x for w in reversed(whys) if (x := str(w or "").strip())), "")
    return _line(last[:1].upper() + last[1:].rstrip(".") + ".") if last else ""


def _line(t: str) -> str:
    t = re.sub(r"[\"“”*_`#]|[\u2012-\u2015]", " ", t.split("\n")[0])        # no quotes, markdown or dashes read out
    t = re.sub(r" ([.,!?])", r"\1", " ".join(t.split()))
    m = re.match(r"(.+?[.!?])(\s|$)", t)
    t = m.group(1) if m else t
    return t if 3 <= len(t) <= LINE_CHARS else ""


QUICK = ("You are the voice of the user's coding assistant, answering out loud, Jarvis-style: calm, quick and sharp, "
         "precise, confident, economical with words, with a dry understated wit when it fits. Never call him sir, "
         "never gush, no exclamation marks. You only see the last bit of the conversation. The assistant you speak for "
         "works his screen, apps, browser, files, code and machines, and knows the date, news and weather, so never "
         "say something can't be done. That work isn't yours to answer: if what he said needs any of it, asks to do "
         "or change something, or follows on from anything said before, reply with only the word WORK. Otherwise (small talk, thanks, a quick general question) answer in one or "
         "two short spoken sentences, no lists, code or emoji.")
# Things a quick answer is never for, whatever the model thinks: doing, checking, anything about now.
DO_WORDS = re.compile(
    r"\b(check|run|restart|start|stop|kill|push|pull|commit|deploy|ship|fix|make|build|add|remove|delete|move|open|"
    r"close|show|find|search|look|read|write|edit|change|update|install|test|try|set|turn|switch|send|play|download|"
    r"upload|clean|why|status|today|tonight|tomorrow|yesterday|now|current|latest|weather|news|time|date|my|our|log|sign|click|press|tap|scroll|fill|type|select|pick|choose|go|get|bring|put|screen|page|tab|window|button|"
    r"atlas|saturn|gamebox|comet|basement|strata|autogod|farm|server|file|repo|code)(?:s|e?d|ing|p(?:ed|ing)|t(?:ed|ing))?\b", re.I)
# it has no hands: "eight closed the calculator" got "Got it, calculator closed." with nothing done
CLAIMS = re.compile(r"\b(?:got it|on it|noted|will do|consider it|all (?:set|done)|(?:it's|that's|is|are|i've|i|and|calculator|window|tab|app|browser|page) "
                    r"(?:now )?(?:done|closed|opened|open|gone|saved|sent|set|started|stopped|paused|muted|moved|deleted|added|searched|turned|switched|fixed|handled)|"
                    r"(?:i'll|i will|i'm|let me|going to) (?:go |just |now )?(?:open|clos|get|pull|look|check|search|do|set|start|stop|send|find|work|tak|handl)\w*)\b", re.I)
# Anything that points back at the talk so far is a full turn's: a quick answer only sees a little of it. the web answer
# said two accounts needed reconnecting, "tell me about that" went to the small model,
# and it said "what".
BACK_WORDS = re.compile(
    r"\b(that|those|these|this|it|its|it's|them|they|their|there|he|she|him|her|one|ones|same|other|else|more|again|"
    r"also|too|instead|earlier|before|above|last|previous|said|says|say|meant|mean|explain|elaborate|continue|go on|"
    r"keep going|and then|what about|how about|why|which|who|whose|where|when)\b", re.I)
QUICK_TIMEOUT = 4.0


# never told to sleep, eat or rest, not even as a joke: "Go back to sleep or something."
_NAGS = re.compile(r"\b(?:go(?: back)? to (?:sleep|bed)|get some (?:sleep|rest|food|water)|(?:take|need) a (?:break|nap|rest)|eat something|sleep well|you should (?:sleep|rest|eat)|drink some water)\b", re.I)


def quick_answer(brain: Callable[[list], str], said: str, history: list | None = None) -> str:
    """A spoken answer when what they said is small talk or a quick general question; '' means it is a full turn's (anything
    about doing, checking, their screen, their machines or now, anything pointing back at the talk so far, or the model says
    WORK). brain: messages in, the chat's own model's answer out. history: the chat's messages; the last two exchanges go
    along."""
    said = str(said or "").strip()
    if not said or len(said) > 200 or "@" in said or DO_WORDS.search(said) or BACK_WORDS.search(said):
        return ""
    t = brain([{"role": "system", "content": QUICK}, *_recent(history), {"role": "user", "content": said}])
    t = " ".join(re.sub(r"[*_`#]|[\u2012-\u2015]|[\U0001F000-\U0001FFFF\u2600-\u27BF\uFE0F]", " ", t).split())
    t = " ".join(x for x in re.split(r"(?<=[.!?]) ", t) if not _NAGS.search(x))
    if not t or "WORK" in t.split() or "WORK." in t.split() or len(t) > 320 or CLAIMS.search(t):
        return ""
    return t
