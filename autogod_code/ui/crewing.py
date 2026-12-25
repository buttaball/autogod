"""Their other agents, run by voice (crew.py has what and how): the part that talks. A sentence of theirs that is about one of them is
settled here, before the hands look at the screen; and a session they sent something to is watched until it stops, so they hear what
came of it."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path

from .. import crew, voiceok
from ..convo import plain

log = logging.getLogger("autogod.crew")
KEEP = 600.0                  # "tell it to hurry up" still means the last one, for this long
_READS = re.compile(r"(?:(?:yes|yeah|yep|ok|okay|sure|please|and|just) )*(?:read|say|tell me) (?:it|that|all of it|the (?:whole|entire|full)? ?(?:thing|question))(?: (?:to me|out|out loud|all|please|then))*")
GOES_ON = re.compile(r"\W*(?:and|also|but|plus|or|so|like|because|with|without|then|oh and|make sure|don't|except|just)\b", re.I)
LOOK_S, WATCH_S = 4.0, 6 * 3600.0
HEARD_S = 300.0               # a question they heard longer ago is asked again
ANSWER_S = 60.0               # and a bare yes is to it for this long
STILL = 2                     # looks in a row that say it stopped, before they hear so


class Boss:
    def __init__(self, lane):
        self.lane, self.app = lane, lane.app
        self.last, self.last_at = "", float("-inf")       # the session they spoke to last
        self.open: tuple[str, float] = ("", float("-inf"))      # a sentence that waits for its end: "tell it what?"
        self.watched: dict[str, asyncio.Task] = {}
        self.rows: list[crew.Session] = []
        self.before = ""
        self.asked: dict[str, tuple[crew.Question, float]] = {}      # the question of each session that they heard to its end, as it stood then
        self.newest: tuple[str, str, float] = ("", "", 0.0)      # whose question they heard last, all they heard of it, and when
        self.long: tuple[str, str, float] = ("", "", 0.0)       # who has one that is only read when they say so, how that was said, and when
        self.hearing: set[asyncio.Task] = set()

    # -- asking the card --------------------------------------------------------------------------------------------
    async def _asks(self, messages: list[dict], shape: dict | None = None, tokens: int = 700, secs: float = 25.0) -> str:
        """Their local model, never another: these are their sessions."""
        a, got = self.app.agent, self.lane._hands_seat()
        if got is None:
            return ""
        body = {"model": got[1], "stream": True, "max_tokens": tokens, "temperature": 0, "cache_prompt": True, "messages": messages,
                "chat_template_kwargs": {"enable_thinking": False}, **({"response_format": shape} if shape else {}),
                "_gate": {"session": f"{a.gate_session or a.session.path.stem}-crew", "class": "turn", "incognito": a.incognito}}
        try:
            return str((await asyncio.wait_for(a.client.complete(got[0], body), secs))[0] or "")
        except Exception as e:
            log.warning("crew: %s: %s", type(e).__name__, e)
            return ""

    # -- a sentence of their ------------------------------------------------------------------------------------------
    async def take(self, text: str) -> bool:
        """True: that was about their sessions, and it is settled."""
        if self.lane._hands_seat() is None:
            return False
        now, said = time.monotonic(), text
        name, long = self._just(self.newest), self._just(self.long)
        self.newest, self.long = ("", "", 0.0), ("", "", 0.0)      # it was right after it, or never
        reads = not name and bool(long) and (voiceok.yes(text) or bool(_READS.fullmatch(plain(text))))
        if reads or name in self.asked and self._answers(text, name):
            self.rows = await crew.sessions()
            if len(one := [s for s in self.rows if s.called == (long if reads else name)]) == 1:
                return await self._answer(text, text, one[0], reads)
        if now - self.open[1] < 30:                    # "What should I tell it?", and this is what
            said, self.open = f"{self.open[0]} {text}", ("", float("-inf"))
        last = self.last if now - self.last_at < KEEP else ""
        if said is text and not crew._TELLS.search(text):      # costs nothing: most of what they say
            return False
        self.rows = await crew.sessions()
        if said is text and not crew.maybe(text, self.rows, last):
            return False
        ask = crew.pick_body(said, self.rows, last, self.before if last else "")
        want = crew.read_json(await self._asks(ask, crew.PICK, 400, 7.0) or await self._asks(ask, crew.PICK, 400, 7.0))
        if not want:                                   # no answer from the card is no "that wasn't about them"
            return self._end(text, "I couldn't think that through just now. Say it again.") if crew._ANY.search(said) else False
        do = want.get("do") or "none"
        to = [self.rows[i - 1] for i in dict.fromkeys(want.get("to") or []) if isinstance(i, int) and 0 < i <= len(self.rows)]
        log.info("crew: %s, %d meant", do, len(to))
        if do == "none":
            return False
        if do == "list":
            return self._end(text, self._all())
        if do == "start":
            return await self._start(text, said, want)
        if not to:
            names = ", ".join(s.called for s in self.rows[:4])
            return self._end(text, f"I don't see that one. Open now: {names}." if names else "None of your agent sessions are open.")
        one = to[0]
        if not crew.sure(said, to, self.rows, last):
            return self._end(text, f"Which one? {spoken_list([short(s.called) for s in self.rows[:4]])}?")
        if do == "read":
            if one.state in ("waiting", "") and (q := await crew.asked(one)):
                return self._end(text, " ".join(line := crew.ask_line(short(one.called), q, one.folder)), one, q=q, line=line)
            return self._end(text, await self._read(one, said), one)
        if do == "stop":
            whys = [await crew.stop(s) for s in to]
            return self._end(text, f"I couldn't stop {one.called}: {whys[0]}." if whys[0] else f"Stopped {self._named(to)}.", one)
        if do == "answer":
            return await self._answer(text, said, one)
        return await self._send(text, said, to)

    def _named(self, to: list[crew.Session]) -> str:
        return " and ".join(short(s.called) for s in to[:3]) + (f" and {len(to) - 3} more" if len(to) > 3 else "")

    def _all(self) -> str:
        if not self.rows:
            return "None of your agent sessions are open."
        by = {k: [short(s.called) for s in self.rows if s.state == k] for k in ("waiting", "working", "idle")}
        parts = [f"{' and '.join(by['waiting'][:4])} {'needs' if len(by['waiting']) == 1 else 'need'} you" if by["waiting"] else "",
                 f"{' and '.join(by['working'][:4])} {'is' if len(by['working']) == 1 else 'are'} working" if by["working"] else "",
                 (f"{' and '.join(by['idle'])} {'is' if len(by['idle']) == 1 else 'are'} done" if len(by["idle"]) < 3 else f"{len(by['idle'])} are done") if by["idle"] else ""]
        return (". ".join(x[:1].upper() + x[1:] for x in parts if x) or f"{len(self.rows)} open") + "."

    async def _shows(self, s: crew.Session) -> str:
        shows = await crew.screen(s)
        said = await asyncio.to_thread(crew.last_said, s) if s.kind == "claude" else ""
        if shows and (s.kind != "claude" or not s.state):
            s.state = crew.state_of(shows)
        if said and s.state in ("idle", "working"):    # what stands in its box, greyed out, is a guess of its own, not their words
            return said
        if s.kind == "claude" and shows and s.state != "working" and crew.state_of(shows) == "waiting":
            s.state = "waiting"
        return f"{said}\n\nIts screen now:\n{shows[-1800:]}" if said and shows else said or shows

    async def _read(self, s: crew.Session, said: str = "") -> str:
        shows = await self._shows(s)
        if not shows:
            return f"{short(s.called)} is {s.state or 'open'}. I can't see inside that one."
        return crew.result(await self._asks(crew.tell_body(s, shows, said), tokens=140))[:400] or f"{short(s.called)} is {s.state or 'open'}."

    async def _send(self, text: str, said: str, to: list[crew.Session]) -> bool:
        one = to[0]
        out = crew.read_json(await self._asks(crew.write_body(said, one if len(to) == 1 else None, await self._shows(one) if len(to) == 1 else ""), crew.WROTE, 1200))
        if (ask := str(out.get("missing") or "").strip()) and not str(out.get("message") or "").strip():
            self.open = (said, time.monotonic())
            return self._end(text, ask[:120], one)
        if (whole := await self._and_more(said)) != said:
            said = whole
            out = crew.read_json(await self._asks(crew.write_body(said, one if len(to) == 1 else None, await self._shows(one) if len(to) == 1 else ""), crew.WROTE, 1200))
        message = crew.message(str(out.get("message") or ""), said)
        failed = []
        for s in to:
            if why := await crew.send(s, message):
                failed.append((s, why))
            else:
                self._watch(s)
        if failed:
            s, why = failed[0]
            did = [x for x in to if x not in [f for f, _ in failed]]
            return self._end(text, f"{short(s.called)} didn't get it: {why}." + (f" {self._named(did)} did." if did else ""), one)
        return self._end(text, f"Sent to {self._named(to)}.", one, message)

    async def _and_more(self, said: str) -> str:
        """They went on talking while it was being written, and what they said goes on from it: that belongs to it. Anything else keeps its turn."""
        dup, talked = self.app._duplex(), False
        for _ in range(200):
            if dup is None or not dup.hears:
                break
            talked = True
            await asyncio.sleep(0.1)
        if not talked:
            return said
        await asyncio.sleep(0.3)
        for i, (t, files) in enumerate(list(getattr(self.app, "queue", []))):
            if not files and t in dup.lane.armed and GOES_ON.match(t) and not hands_job(t):
                self.app.queue.pop(i)
                dup.lane.armed.remove(t)
                return f"{said} {t}"
        return said

    async def _answer(self, text: str, said: str, s: crew.Session, reads: bool = False) -> bool:
        q = await crew.asked(s)
        if q is None:                                  # no list: it asked in words, and they answer in their
            return await self._send(text, said, [s])
        line = crew.ask_line(short(s.called), q, s.folder, reads)
        heard, at = self.asked.get(s.called, (None, 0.0))
        if heard is None or not heard.same(q) or time.monotonic() - at > HEARD_S:      # they can't have said yes to something they never heard
            return self._end(text, " ".join(line), s, q=q, line=line)
        his = [i for i, r in enumerate(q.rows, 1) if crew.picks(said, r, s.called)]
        n = his[0] if len(his) == 1 else crew.read_json(await self._asks(crew.row_body(said, q), crew.ANSWER, 40)).get("row")
        if not isinstance(n, int) or not 0 < n <= len(q.rows) or not crew.picks(said, q.rows[n - 1], s.called):
            return self._end(text, " ".join(line), s, q=q, line=line)
        why = await crew.choose(s, q, n - 1)
        self.asked.pop(s.called, None)
        if not why:
            self._watch(s)
        return self._end(text, f"{short(s.called)} didn't take it: {why}." if why else f"Told {short(s.called)}: {' '.join(q.rows[n - 1].split()[:8])}.", s)

    def _just(self, slot: tuple[str, str, float]) -> str:
        """The session of that line, when the line was the last thing they heard, all of it and a moment ago."""
        dup, (name, line, at) = self.app._duplex(), slot
        if dup is None or dup.asking() or not name or time.monotonic() - at > ANSWER_S:
            return ""
        return name if " ".join(dup.talk.recent().split()).endswith(line) else ""

    def awaits(self) -> str:
        """A session waits for a word of theirs: a bare "yeah" is no nod then."""
        return self._just(self.newest) or self._just(self.long)

    def _answers(self, text: str, name: str) -> bool:
        """All they said is the answer: "stop the video" has a no in it and is none."""
        rows = self.asked[name][0].rows
        if len([r for r in rows if crew.picks(text, r, name)]) != 1:
            return False
        if any(re.match(r"yes\b", r, re.I) for r in rows) and any(re.match(r"no\b", r, re.I) for r in rows):
            return voiceok.yes(text) or voiceok.no(text) or bool(crew._FOREVER.search(text) and voiceok.yes(crew._FOREVER.sub("", text)))
        row = next(r for r in rows if crew.picks(text, r, name))      # and here nothing but the row's own words: "I hate postgres" is no pick
        left = set(re.findall(r"[a-z0-9]+", text.lower())) - crew._YES - crew._WITH - {"use", "option", "number", "with", "lets", "let", "like", "ll", "d", "take"}
        return left <= set(re.findall(r"[a-z0-9]+", row.lower())) | {"second", "third", "fourth", "last", "two", "three", "four"} and not hands_job(text)

    def _hear(self, s: crew.Session, q: crew.Question, line: list[str]) -> None:
        """It counts as asked once all of it has come out of the speaker, first word to last."""
        async def go():
            whole = " ".join(" ".join(line).split())
            for _ in range(1200):
                dup = self.app._duplex()
                if dup is None:
                    return
                if whole in " ".join(dup.talk.heard().split()):
                    if whole.endswith(crew.READ_IT):   # they haven't heard what it asks yet
                        self.long = (s.called, whole, time.monotonic())
                        return
                    self.asked[s.called] = (q, time.monotonic())
                    self.newest = (s.called, whole, time.monotonic())
                    return
                await asyncio.sleep(0.05)
        self.asked.pop(s.called, None)
        t = asyncio.create_task(go())
        self.hearing.add(t)
        t.add_done_callback(self.hearing.discard)

    async def _start(self, text: str, said: str, want: dict) -> bool:
        kind = want.get("kind") or "claude"
        folder = crew.folder_for(str(want.get("folder") or ""))
        if not folder:
            return self._end(text, "Which project should it start in?")
        name = " ".join(str(want.get("name") or "").split())[:40] or f"{Path(folder).name} {crew.CALLED[kind]}"
        prompt = ""
        if len(re.findall(r"\w+", said)) > 7:          # more than "open a new Claude in the farm folder"
            out = crew.read_json(await self._asks(crew.write_body(said, None, ""), crew.WROTE, 1200))
            prompt = crew.message(str(out["message"]), await self._and_more(said)) if str(out.get("message") or "").strip() else ""
        if why := await asyncio.to_thread(crew.start, kind, name, folder, prompt, str(want.get("model") or "")):
            return self._end(text, f"That didn't start: {why}.")
        seen = True
        for go in range(30):
            if go == 18:                               # no window came up
                seen = not await asyncio.to_thread(crew.start_unseen, kind, name, folder, prompt, str(want.get("model") or ""))
            await asyncio.sleep(0.5)
            self.rows = await crew.sessions()
            if s := next((s for s in self.rows if s.pane and plain(s.name) == plain(name)), None):
                q = None
                for _ in range(24):                    # until it is ready, or asks something first
                    shows = await crew.screen(s)
                    q = crew.question(shows)
                    if q and "Skip" in q.rows and "update" in q.asks.lower():      # Codex and its new version: not now
                        await crew.choose(s, q, q.rows.index("Skip"))
                        q = None
                    elif q or crew.may_type(kind, shows) or crew.state_of(shows) == "working":
                        break
                    await asyncio.sleep(0.5)
                if q and re.search(r"trust", q.asks + " ".join(q.rows), re.I):
                    return self._end(text, f"It's open, and it asks if you trust the {Path(folder).name} folder. Yes or no?", s, q=q)
                if q:
                    return self._end(text, " ".join(line := crew.ask_line(short(name), q, folder)), s, q=q, line=line)
                if prompt and kind != "autogod":
                    self._watch(s)
                elif prompt:
                    if why := await crew.send(s, prompt):
                        return self._end(text, f"It's open, but it didn't get your message: {why}.", s)
                    self._watch(s)
                return self._end(text, f"{short(name)} is up" + (" and on it" if prompt else "") + ("." if seen else ", but its window didn't open."), s, prompt)
        return self._end(text, "I opened the window, but the session never showed up.")

    def _end(self, text: str, said: str, s: crew.Session | None = None, sent: str = "", q: crew.Question | None = None, line: list[str] | None = None) -> bool:
        if s is not None:
            self.last, self.last_at = s.called, time.monotonic()
        self.before = f"they said \"{text[:200]}\", and heard \"{said[:160]}\""
        self.lane.forget()
        if s is not None and s.kind == "autogod" and not sent:      # what is in one of their own chats stays out of this one's record: a cloud model may read it later
            said_, said = said, f"Told you about {short(s.called)}."
        else:
            said_ = said
        self.lane._finish(text, said + ("\n\n" + "\n".join(f"> {x}".rstrip() for x in sent.splitlines()) if sent else ""), aloud=True, mute=True)
        if (dup := self.app._duplex()) is not None:    # they see what was sent, and hears only that it was
            self._aloud(dup, said_, line)
            if q is not None and s is not None:
                self._hear(s, q, line or [said_])
        return True

    @staticmethod
    def _aloud(dup, said: str, line: list[str] | None) -> None:
        """A question goes out whole; anything else as every other quick answer."""
        if not line:
            dup.say(said)
            return
        dup.spoke = dup.ended = True
        for x in line:
            dup._speak(x)

    # -- what comes of it -------------------------------------------------------------------------------------------
    def _watch(self, s: crew.Session) -> None:
        if (old := self.watched.pop(s.called, None)) is not None:
            old.cancel()
        self.watched[s.called] = asyncio.create_task(self._until_it_stops(s))

    async def _until_it_stops(self, s: crew.Session) -> None:
        """They are told once: what came of it, or what it asks."""
        t0, still, worked, gone = time.monotonic(), 0, False, 0
        try:
            while time.monotonic() - t0 < WATCH_S:
                await asyncio.sleep(LOOK_S)
                if self.app._duplex() is None:         # voice mode is off
                    return
                now = next((x for x in await crew.sessions() if (x.log and x.log == s.log) or x.pane and x.pane == s.pane or x.id and x.id == s.id), None)
                if now is None:
                    gone += 1
                    if gone < 3:                       # one look that failed says nothing
                        continue
                    if s.pane or s.pid:
                        await self._tell(s, f"{short(s.called)} is closed.")
                    return
                if now.kind != "claude" and now.pane:
                    now.state = crew.state_of(await crew.screen(now))
                gone = 0
                worked = worked or now.state == "working"
                still = still + 1 if now.state in ("idle", "waiting") else 0
                if still >= STILL and (worked or time.monotonic() - t0 > 20 or now.kind == "claude" and crew.answered(await asyncio.to_thread(crew.last_said, now))):
                    if now.state == "waiting" and (q := await crew.asked(now)):
                        await self._tell(now, " ".join(line := crew.ask_line(short(now.called), q, now.folder)), q, line)
                        return
                    got = await self._read(now)
                    await self._tell(now, got if plain(short(now.called)) in plain(got) else f"{short(now.called)}: {got}")
                    return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("crew: watching: %s: %s", type(e).__name__, e)
        finally:
            if self.watched.get(s.called) is asyncio.current_task():
                self.watched.pop(s.called, None)

    async def _tell(self, s: crew.Session, said: str, q: crew.Question | None = None, line: list[str] | None = None) -> None:
        """Between two things, never over them or in the middle of a job."""
        for _ in range(1200):
            dup = self.app._duplex()
            if dup is None:
                return
            if not (dup.hears or dup.talk.speaking or self.app.busy or dup.asking()):
                self.last, self.last_at = s.called, time.monotonic()
                self.app.chat_note(said if s.kind != "autogod" else f"{short(s.called)} stopped.")
                self._aloud(dup, said, line)
                if q is not None:
                    self._hear(s, q, line or [said])
                return
            await asyncio.sleep(0.5)

    def close(self) -> None:
        for t in (*self.watched.values(), *self.hearing):
            t.cancel()
        self.watched.clear()


def hands_job(said: str) -> bool:
    from .. import hands
    return hands.for_the_screen(said)


def short(name: str) -> str:
    """A session's name as it is said: "OpenAI Skydive", not a whole headline."""
    w = name.split()
    return " ".join(w[:5]) if len(w) > 6 else name


def spoken_list(xs: list[str]) -> str:
    xs = [x[:50] for x in xs]
    return ", ".join(xs[:-1]) + (" or " if len(xs) > 1 else "") + xs[-1] if xs else ""
