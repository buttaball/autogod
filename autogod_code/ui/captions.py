"""/voice captions: their words as they say them, then the answer word by word as
Michael says it, like subtitles: one spoken sentence at a time. A new sentence fades the last one out and takes its
place, under their words, which stay put ("it keeps adding rows and rows until it fills up the screen"). They live in
a fixed box under the orb and never move: a sentence too long for the box pages, the next part starting at the
top. Every word fades in; a new exchange fades the old one out. Pure state + drawing maths: VoiceOrb draws it."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

FADE_IN = 0.35     # seconds a new word takes to reach full brightness
FADE_OUT = 0.25    # seconds a finished page takes to fade away (the next sentence waits for it)
YOU, AI = "you", "ai"


@dataclass
class Entry:
    kind: str                                            # YOU (their words) or AI (what was said back)
    words: list = field(default_factory=list)            # [(word, born)]
    final: bool = False
    sentence: str = ""                                    # AI: the sentence these words come from (Speaker.on_word)
    start: int = 0                                        # AI: index in that sentence of words[0] (a page split)


@dataclass
class Page:
    entries: list = field(default_factory=list)
    gone_at: float | None = None                         # fading out since


class Captions:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.page = Page()
        self.old: Page | None = None                     # the page fading out
        self.width, self.rows = 60, 6

    # -- input --------------------------------------------------------------------------------------------------
    def you(self, text: str, final: bool = False) -> None:
        """Their words, live: the same utterance updates in place; a new one starts a new exchange."""
        words = str(text or "").split()
        if not words:
            return
        cur = self.page.entries[-1] if self.page.entries else None
        if cur is None or cur.kind != YOU or cur.final:
            if cur is not None and cur.kind == YOU and cur.final and [w for w, _ in cur.words] == words:
                return                                    # the same message again (the box sending what it heard)
            self._new_page()
            cur = Entry(YOU)
            self.page.entries.append(cur)
        now, keep = self.clock(), []
        for i, w in enumerate(words):                     # unchanged words keep their age: no re-fade on each partial
            keep.append(cur.words[i] if i < len(cur.words) and cur.words[i][0] == w else (w, now))
        cur.words, cur.final = keep, final
        self._fit()

    def said(self, sentence: str, k: int) -> None:
        """Speaker.on_word: word k of sentence is starting to play. Words show as they are said."""
        if not sentence or k < 0:
            return
        words = sentence.split()
        cur = self.page.entries[-1] if self.page.entries else None
        if cur is None or cur.kind != AI or cur.sentence != sentence:
            if cur is not None and cur.kind == YOU:
                cur.final = True
            if any(e.kind == AI for e in self.page.entries):  # one sentence at a time: the last one fades out
                keep = [e for e in self.page.entries if e.kind == YOU]
                self._new_page()
                self.page.entries = keep                     # their words carry over, the same objects: they hold still
            cur = Entry(AI, sentence=sentence)
            self.page.entries.append(cur)
        now = self.clock()
        while cur.start + len(cur.words) <= min(k, len(words) - 1):
            cur.words.append((words[cur.start + len(cur.words)], now))
        self._fit()

    def clear(self) -> None:
        self._new_page()

    # -- layout -------------------------------------------------------------------------------------------------
    def _new_page(self) -> None:
        if self.page.entries:
            self.page.gone_at = self.clock()
            self.old = self.page
        self.page = Page()

    def _fit(self) -> None:
        """Overflow starts a new page with the words that didn't fit; the old page fades out where it stands."""
        lines = self.lines(self.page)
        if len(lines) <= self.rows:
            return
        cur = self.page.entries[-1]
        room = self.rows - len(self.lines(Page(self.page.entries[:-1])))
        fit = 0
        if room > 0:                                     # how many of the last entry's words fit in what's left
            for n in range(len(cur.words), -1, -1):
                if len(self._wrap(Entry(cur.kind, cur.words[:n]))) <= room:
                    fit = n
                    break
        rest = Entry(cur.kind, cur.words[fit:], cur.final, cur.sentence, cur.start + fit)
        cur.words = cur.words[:fit]
        if not cur.words:
            self.page.entries.pop()
        self._new_page()
        self.page.entries.append(rest)
        self._fit()

    def _wrap(self, e: Entry) -> list:
        """An entry's words as lines of [(word, born)], wrapped to the box width."""
        out, line, n = [], [], 0
        for w, born in e.words:
            if line and n + 1 + len(w) > self.width:
                out.append(line)
                line, n = [], 0
            line.append((w[: self.width], born))
            n += (1 if n else 0) + len(w[: self.width])
        if line:
            out.append(line)
        return out

    def lines(self, page: Page) -> list:
        """The page as lines: (kind, [(word, born)]), a blank line between their words and the answer."""
        return [(kind, ln) for kind, ln, _ in self._lines(page)]

    def _lines(self, page: Page) -> list:
        out = []
        for e in page.entries:
            if out and e.kind != out[-1][0]:
                out.append(("", [], None))
            out += [(e.kind, ln, e) for ln in self._wrap(e)]
        return out

    # -- drawing ------------------------------------------------------------------------------------------------
    def frame(self) -> list:
        """What to draw now: up to `rows` lines of [(word, brightness 0..1, kind)]. The fading page shows alone
        until it is gone, then the new one fades in."""
        now = self.clock()
        if self.old is not None:
            f = 1.0 - (now - self.old.gone_at) / FADE_OUT
            stay = [id(e) for e in self.page.entries]       # carried over (their words): full strength, no fade
            if f > 0:
                return [[(w, (1.0 if id(e) in stay else f) * _age(now, b), kind) for w, b in ln]
                        for kind, ln, e in self._lines(self.old)][: self.rows]
            kept = [id(e) for e in self.old.entries]
            self.old = None
            for e in self.page.entries:                   # it waited behind the fade: start its fade-in now
                if id(e) not in kept:
                    e.words = [(w, max(b, now)) for w, b in e.words]
        return [[(w, _age(now, b), kind) for w, b in ln] for kind, ln in self.lines(self.page)][: self.rows]

    def busy(self) -> bool:
        """Something is still fading: worth redrawing."""
        now = self.clock()
        if self.old is not None:
            return True
        return any(now - b < FADE_IN for e in self.page.entries for _, b in e.words)


def _age(now: float, born: float) -> float:
    return max(0.0, min(1.0, (now - born) / FADE_IN))
