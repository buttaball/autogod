"""A turn: the live hooks the agent calls while it streams, the turn driver, the queue, and ! shell runs (mixed into CodeApp)."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

from textual.widgets import Static

from .. import atpick, hands, qwenstyle, chatmail, telegram, timeline
from ..llm import SeatDown
from ..tools import Result, open_artifact
from .prompt import PromptInput
from . import okay
from .widgets import Answer, FileChips, Fold, StageCard, Thinking, ToolCard, UserMsg, code_blocks, is_update, paths_in, step_note, tag, user_label, why_of
from .working import Working

if TYPE_CHECKING:
    from ..sessions import Session
SILENT_AFTER = 180   # seconds without an update before the next call's why becomes a fresh update line
QUIET_DONE = 10   # seconds: a turn quicker than this leaves no "Done" line (Stopped and Failed always stay)
SHELL_KEEP = 4000    # how much of a "!" command output the model is told about (the tail)



class TurnMixin:
    """Methods CodeApp inherits (a pure move out of app.py). They share the app's state through self."""
    def inbox_taken(self) -> None:
        """Hook: the messages they sent mid-turn reached the model between tool rounds: say so on their bubbles."""
        for m in self.unseen:
            if m.is_attached:
                m.bubble.border_title = tag(f"{user_label(self.cfg.name)} · seen", right=True)
        self.unseen = []

    def give_back(self) -> None:
        """A stop landed before the model read what they sent mid-turn. Those messages go back into the box, unsent, and
        their bubbles leave the chat: a bubble that stays looks sent, and the tip says "Nothing you typed is lost".
        Attachments that were waiting go back on the message too."""
        rows, self.unseen = self.unseen, []
        if self.queue:
            rows += self.held[-len(self.queue):]     # the queue is first in, first out: its rows are the newest held
        self.held = []
        self.queue.clear()
        self.agent.inbox.clear()
        texts, files = [], []
        for m in rows:
            texts.append(getattr(m, "raw", ""))
            files += [f for f in getattr(m, "raw_files", []) if f not in files]
            if m.is_attached:
                m.remove()
        texts = [t for t in texts if t]
        if not (texts or files):
            return
        try:
            box = self.query_one("#prompt", PromptInput)
            if box.value.strip():
                texts.append(box.value)
            box.value = "\n\n".join(texts)
            self.attach = files + [f for f in self.attach if f not in files]
        except Exception:
            pass                                     # the app is closing: there is no box to put them in

    # -- Hooks (called by the agent) -----------------------------------------------------------
    def step_start(self):
        self.turn_steps += 1
        self.cur_think = self.cur_answer = None
        self.plan_mode, self.plan_buf, self.cur_plan = None, "", None
        self.set_phase("waiting for 1st token")
        if (dup := self._duplex()) is not None:
            dup.step_start()

    def _fold(self) -> Fold:
        """The folded line for the stretch of work going on now. Anything mounted since the last one (an update, a note,
        an answer) starts a new one; right under an update it is that update's details (tucked under it)."""
        f = self.cur_fold
        last = next((w for w in reversed(self.chat.children) if not isinstance(w, Working)), None)
        if f is None or not f.is_attached or (last is not f and last not in f.items):
            shown = self._last_shown()
            f = self.cur_fold = self._mount(Fold())
            if isinstance(shown, Answer) and shown.has_class("update"):
                f.add_class("under")
        return f

    def _fold_in(self, w, rnd: int | None = None):
        """Mount a tool card or thinking strip under the current folded line (rnd: its model round; live = this one)."""
        f = self._fold()
        self._mount(w)
        f.adopt(w, self.turn_steps if rnd is None else rnd)
        self.motion.add(f"fold-{id(f)}", f.tick)
        return w

    def reasoning(self, d):
        self.set_phase("thinking")
        if self.cur_think is None:
            f = self._fold()
            last = f.items[-1] if f.items else None
            if isinstance(last, Thinking) and not last.live and not last.restored:
                last.resume()          # back-to-back thinking (only hidden todo calls between): one strip
                self.cur_think = last
                self.motion.add(f"fold-{id(f)}", f.tick)
            else:
                self.cur_think = self._fold_in(Thinking())
            self.motion.add(f"think-{id(self.cur_think)}", self.cur_think.tick)
        self.cur_think.add(d)
        if (dup := self._duplex()) is not None:
            dup.doing("thinking it through")
        self._follow()

    def text(self, d):
        if self.cur_think is not None and not self.cur_think.t1:
            self.cur_think.done()
        self.motion.busy()          # streaming wins: decoration thins out while text pours in
        self.set_phase("writing")
        d = self._plan(d)
        if not d:
            return
        if self.cur_answer is None:
            self.cur_answer = self._mount(Answer())
            self.cur_answer.add_class("live")   # no frame while it streams: an update settling as one line must not drop two rows
        self.cur_answer.add(d)
        if (dup := self._duplex()) is not None:
            dup.written(d)                      # said out loud while it is still being written
        self._follow()

    def _duplex(self):
        """The open-mic /voice (duplex.py) while it is on, else None."""
        return getattr(getattr(self, "eye", None), "duplex", None)

    def _plan(self, d: str) -> str:
        """A reply that opens with <plan>...</plan> shows the plan as a PLAN card; the rest is the answer."""
        if self.plan_mode == "done":
            return d
        self.plan_buf += d
        b = self.plan_buf.lstrip()
        if self.plan_mode is None:
            if len(b) < 6 and "<plan>".startswith(b):
                return ""
            if not b.startswith("<plan>"):
                self.plan_mode = "done"
                return self.plan_buf
            self.plan_mode = "in"
            self.cur_plan = self._mount(StageCard("PLAN"))
        body = b[6:]
        if "</plan>" in body:
            plan, rest = body.split("</plan>", 1)
            cast(StageCard, self.cur_plan).set(plan)
            self.seed_plan(plan)
            self.plan_mode = "done"
            return rest.lstrip("\n")
        cast(StageCard, self.cur_plan).set(body)
        self._follow()
        return ""

    def step_end(self, msg):
        self.round_note = step_note(msg.get("content") or "")    # why the tool calls that follow
        if self.cur_think is not None:
            self.cur_think.done()
        said = "".join(self.cur_answer.buf) if self.cur_answer is not None else ""
        if (dup := self._duplex()) is not None:
            dup.used(msg.get("tool_calls"))
            dup.step_end(bool(msg.get("tool_calls")))
        if self.cur_answer is not None:
            if msg.get("tool_calls") and is_update(said):
                self.cur_answer.as_update()                   # on the way to a tool call: an update, not the answer
                self.said, self.said_at = True, time.monotonic()
            else:
                self.cur_answer.done()
                self.cur_answer.bubble.styles.border = None   # the live gradient stops when they stop writing
                self._file_chips(self.cur_answer)
        if msg.get("tool_calls") and not said.strip() and (not self.said or time.monotonic() - self.said_at >= SILENT_AFTER):
            self._why_update(msg["tool_calls"])     # the first silent step, or minutes of silence since the last update
        self._follow()

    def _file_chips(self, answer) -> None:
        """A row of chips right under a finished reply: the files it named that exist here, and its code blocks."""
        pol = self.agent.policy
        found = paths_in(answer.raw, self.cwd, lambda p: not pol.blocked_file(p) and not pol.is_secret(p))
        code = code_blocks(answer.raw)
        if (found or code) and answer.is_attached:
            self.chat.mount(FileChips(found, code), after=answer)

    def _why_update(self, calls: list[dict]) -> bool:
        """The model went to work without a word: the first call's why becomes the update line, so a turn never runs
        silent. True when one was shown."""
        named = [qwenstyle.call(c.get("function") or {}) for c in calls]
        why = next((why_of(a) for n, a in named if n != "todo" and why_of(a)), "")
        if not why:
            return False
        a = self._mount(Answer())
        a.buf = [why[0].upper() + why[1:]]
        a.as_update()
        self.said, self.said_at = True, time.monotonic()
        return True

    def calling(self):
        if self.cur_think is not None and not self.cur_think.t1:
            self.cur_think.done()
        self.set_phase("writing")       # they are writing a tool call

    def tool_start(self, name, args):
        if self.cur_think is not None:
            self.cur_think.done()
        self.set_phase(f"running {name or 'tool'}")
        if name == "todo":
            return None                 # progress shows only in the PLAN card (the call stays in the session)
        card = self._fold_in(ToolCard(name, args, getattr(self, "round_note", "")))
        try:
            a = json.loads(args or "{}")
        except ValueError:
            a = {}
        if isinstance(a, dict) and self.tg_loop.seen(name, a):
            self.tg(f"AUTOGOD may be looping: the same {name} call {telegram.LOOP_AFTER} times in a row"
                    + (f" ({why_of(args)})" if why_of(args) else "") + ". It keeps going; check in if that looks wrong.")
        if why_of(args):
            self.whys[id(card)] = why_of(args)
            self.say_step(why_of(args))
        if name == "job" and isinstance(a, dict) and a.get("action") == "wait" and str(a.get("id", "")).isdigit():
            self.job_waits[id(card)] = int(a["id"])
        if name == "bash":
            self.motion.add(f"tail-{id(card)}", lambda f, c=card, t0=time.monotonic(): self._tail(c, t0, f))
        return card

    def _tail(self, card, t0: float, frame: int) -> bool:
        """A running command's newest output lines, into its card while the card is open (about twice a second).
        The job is the one the bash tool started for this card (started after the card was made)."""
        if card.status != "running" or not card.is_attached:
            if card.live_tail:
                card.live_tail = ""
                card.redraw()
            return False
        if frame % 10 or not (card.open and card.display):
            return True
        job = getattr(self.agent.tools, "cur_job", None)
        if job is not None and job.started >= t0 - 0.5:
            tail = self.agent.jobs.output(job, 15)
            if tail != card.live_tail:
                card.live_tail = tail
                card.redraw()
                self._follow()
        return True

    def tool_end(self, card, result: Result):
        self.whys.pop(id(card), None)
        self.job_waits.pop(id(card), None)
        if card is None:
            self.input_label()
            return
        card.finish(result)
        if why := open_artifact(result):
            self.chat_note(why, "warn", fixable=False)
        fold = getattr(card, "fold", None)
        if fold is not None:
            fold.redraw()
        if result.status == "BACKGROUND":
            self.draw_bar()                    # a command just moved to the background: the bar counts it
        self.input_label()
        self._follow()

    def stats(self, s):
        self.input_label()

    def notice(self, text, level="info"):
        button = self.small_window() if level == "warn" and "-token context window" in text else None
        if button:
            self.chat_note(text, level, button=button)
        else:
            self.chat_note(text, level)

    # -- input ---------------------------------------------------------------------------------
    async def on_prompt_input_submitted(self, e: PromptInput.Submitted):
        self.cancel_predict()
        box = self.query_one("#prompt", PromptInput)
        held = (list(box.pastes), list(box.images))      # expand_paste uses them up (see cloud_ok below)
        text, said = box.expand_paste(e.value)
        box.value = ""
        box.close_menu()
        if not text:
            return
        self.jump_down()                # sending always shows the bottom, and the chat follows from there
        if not self.agent.incognito and text != getattr(self, "_fix_sent", None):    # incognito: the prompt is not kept in the up-arrow history file either; nor is a FIX chat's long first message
            box.record_history(text)
        self.bar_flash()               # one flash of the frame: sent
        if text.startswith("!") and getattr(self.cfg, "walkup", False):
            from ..walkup import OFF_NOTE
            self.chat_note(OFF_NOTE, "warn")
            return
        if text.startswith("!"):
            self.shell_run(text[1:].strip())      # shell mode: runs here, never goes to the model as a prompt
            return
        if text.startswith("/"):
            await self.command(text)
            return
        if not self.cloud_ok(e.value):
            # the message is back in the box as they typed it, [paste N] and [image N] marks included: they have to
            # still stand for something. With the lists already emptied, a yes sent the bare mark to the model
            # and the pasted text or the screenshot was gone.
            box.pastes[:], box.images[:] = held
            return
        self.agent.tools.he_typed(e.value)        # the box as typed, pastes still [paste N] marks: a pasted page isn't them asking
        self._sent = True
        self.sync_newchat()
        files, self.attach = self.attach, []
        model_text = text
        if "@" in text and text != getattr(self, "_fix_sent", None):   # @path mentions: files ride the read tool, folders become a short listing (not in a FIX chat's first message: an @ there is part of the error)
            pol = self.agent.tools.policy
            mf, md = atpick.mentions(text, self.cwd, pol.blocked_file, pol.blocked_dir)
            files += [str(f) for f in mf if str(f) not in files]
            if md:
                model_text += "\n\n" + "\n\n".join(atpick.listing(d, pol.blocked_file, pol.blocked_dir) for d in md)
        shown = said + ("\n+ " + ", ".join(Path(f).name for f in files) if files else "")
        if self.busy and not files:
            self.agent.inbox.append(model_text)      # they read it between tool rounds and answers without stopping
            row = self._mount(UserMsg(shown, who=self.cfg.name))
            row.raw, row.raw_files = text, []        # what give_back() puts in the box again if they stop first
            self.unseen.append(row)
            return
        if self.busy:
            self.queue.append((model_text, files))   # attachments wait for the next turn: they go through the read tool
            row = self._mount(UserMsg(shown, queued=True, who=self.cfg.name))
            row.raw, row.raw_files = text, list(files)
            keep = len(self.queue) - 1               # rows of messages still waiting; the rest already went
            self.held = (self.held[-keep:] if keep else []) + [row]
            return
        self._turn_rule(time.time())
        self._mount(UserMsg(shown, who=self.cfg.name))
        self.start_turn(model_text, files)

    def cloud_ok(self, raw: str) -> bool:
        """The privacy gate, at send and not at switch. On a cloud model, a
        chat with messages this provider has not been sent yet asks first; no keeps the message in the box, unsent, so
        they can switch away. Incognito never sends to the cloud. A yes covers what was unseen at that moment."""
        seat = self.agent.seat
        if seat.provider == "local":
            return True
        from ..engines.turn import COMPANY
        who = COMPANY.get(seat.provider, seat.provider)
        box = self.query_one("#prompt", PromptInput)
        sess = self.agent.session
        if self.agent.incognito:
            box.value = raw
            self.chat_note(f"Not sent: this chat is incognito and {seat.label} is a cloud model ({who}). "
                           "Switch to a local model with shift+tab or /model.", "warn")
            return False
        # asks whenever messages this provider has not been sent yet would go: a chat it never had, or what was said
        # on another model since its last turn (a provider that had the chat once used to skip the prompt, and then
        # took the newer local messages unasked: )
        from ..engines.turn import unseen
        key = (str(sess.path), seat.provider, len(sess.messages))
        ok = self.__dict__.setdefault("_cloud_yes", set())
        # a fresh chat asks too: the first send to a cloud model in any chat is a yes/no
        had = seat.provider in sess.engines
        if (had and not unseen(sess, seat.provider)) or key in ok:
            return True
        box.value = raw
        what = ("The conversation so far goes" if sess.messages else "What you send in this chat goes")

        def answer(yes: bool | None) -> None:
            if yes:
                ok.add(key)
                box.focus()
                box.submit()
            else:
                self.chat_note(f"Not sent. Your message is still in the box; shift+tab to a local model to keep "
                               "this chat on your machines.", "info")
        okay.yes_no(self, f"Send this chat to {who}?", f"{seat.label} is a cloud model. {what} to {who}'s servers, "
                    "where it may be kept. Your memory files and AUTOGOD's own prompt do not go.", answer)
        return False

    # -- "!" shell mode ------------------------------------------------------------------------------
    def shell_cue(self, on: bool) -> None:
        """The prompt mark reads ! while the box starts with !, so shell mode is visible without colour."""
        mark = self.query_one("#pmark", Static)
        if on != mark.has_class("-shell"):
            mark.set_class(on, "-shell")
            mark.update(" ! " if on else " \u25b6 ")

    def shell_run(self, cmd: str) -> None:
        if not cmd:
            self.chat_note("Type a command after ! and it runs here, not in the model.")
            return
        if self.shell_worker is not None and not self.shell_worker.is_finished:
            self.chat_note("A shell command is still running. Esc stops it.", "warn")
            return
        self._sent = True
        self.sync_newchat()
        self.shell_worker = self.run_worker(self._shell(cmd), group="shell", exit_on_error=False)

    async def _shell(self, cmd: str) -> None:
        """Run cmd the way the bash tool does (same shell, same folder), show it as a RUN card with the output
        open, and tell the model what happened on its next turn. No reply is requested."""
        session = self.agent.session
        tools = self.agent.tools
        card = self._mount(ToolCard("bash", json.dumps({"command": cmd}), "run by you"))
        card.open = True
        code: int | None = -1
        out = ""
        if tools.policy.command_blocked(cmd):
            card.finish(Result("Refused: that command touches a private, blocked folder.", False, "BLOCKED", ""))
            return
        try:
            code, out = await tools._exec(cmd, 600, tools.root)
        except asyncio.CancelledError:
            card.finish(Result("(stopped)", False, "STOPPED", "", {"summary": "stopped"}))
            self._shell_note(f"{self._you()} ran `{cmd}` and stopped it before it finished.", session)
            raise
        except Exception as e:
            code, out = -1, f"Error: {e}"
        out = out.rstrip()
        n = len(out.splitlines()) if out else 0
        tail = out if len(out) <= SHELL_KEEP else "[... earlier output cut]\n" + out[-SHELL_KEEP:]
        if code is None:
            status, ok, how = "FAILED (timeout)", False, "timed out"
        else:
            status, ok, how = ("OK" if code == 0 else f"FAILED (exit {code})"), code == 0, f"exit {code}"
        card.finish(Result(tail or "(no output)", ok, status, "", {"summary": f"{how}, {n} line{'s' if n != 1 else ''}"}))
        self._shell_note(f"{self._you()} ran `{cmd}` ({how}):\n{tail or '(no output)'}", session)
        self._follow()

    def _shell_note(self, note: str, session: Session | None = None) -> None:
        if self.busy:
            self.shell_pending.append(note)       # between a tool call and its result would break the chat order
        else:
            (session or self.agent.session).add({"role": "user", "content": note})

    def _give_notes(self) -> None:
        """What was noted while it was busy ("!" commands, a job they called off): the model hears of it now."""
        for note in self.shell_pending:
            self.agent.session.add({"role": "user", "content": note})
        self.shell_pending = []

    def speak_url(self) -> str:
        """Where talk back goes: config speak_url, else while /voice is on the Kokoro beside the speech server."""
        from .. import speak
        url = getattr(self.cfg, "speak_url", "")
        if url or not getattr(getattr(self, "eye", None), "hands_free", False):
            return url
        return speak.beside(getattr(self.cfg, "voice_server", ""))

    def say_answer(self) -> None:
        """Read the last answer aloud (config speak_url, or /voice; speak.py). Never blocks, never raises."""
        if (dup := self._duplex()) is not None:
            dup.turn_done()                         # it was said as it was written
            return
        url = self.speak_url()
        if not url or self.is_headless:
            return
        last = next((m for m in reversed(self.agent.session.messages) if m.get("role") == "assistant"
                     and str(m.get("content") or "").strip()), None)
        if last is None:
            return
        text = str(last.get("content") or "")
        if getattr(getattr(self, "eye", None), "hands_free", False):
            from .. import speak
            text = speak.gist(text)                 # /voice: two sentences at most, the rest stays on screen
        try:
            self._speaker().say(text)
        except Exception as e:
            self.notify_once("speak", f"talk back failed: {type(e).__name__}: {e}")

    def say_step(self, why: str) -> None:
        """Talk back during a turn: each step's few words ("checking the brain's health") as it starts. A step
        waits for the one being said; only the newest waits. The answer cuts in when it comes."""
        if (dup := self._duplex()) is not None:
            dup.working_on(why)
            return
        if not why or not self.speak_url() or self.is_headless:
            return
        if getattr(getattr(self, "eye", None), "hands_free", False):
            # /voice doesn't read the steps; the first one says what it's on (the voice brain's line, asked for when
            # the turn started), else a word of filler, so the quiet isn't dead air
            if self._voice_filled:
                self._voice_comment(why)
                return
            import random
            from .. import speak
            self._voice_filled = True
            self._voice_said_at = time.monotonic()
            why = random.choice(speak.FILLERS)
        try:
            self._speaker().step(why)
        except Exception as e:
            self.notify_once("speak", f"talk back failed: {type(e).__name__}: {e}")

    def _voice_comment(self, why: str) -> None:
        """/voice, a long turn: a step after COMMENT_EVERY quiet seconds gets the voice brain to say how it's going,
        from the latest step notes ("Found the config, editing it now"). Never two at once; a late line is dropped."""
        from .. import voicebrain
        self._voice_whys.append(why)
        if (self._voice_commenting
                or time.monotonic() - self._voice_said_at < voicebrain.COMMENT_EVERY):
            return
        import threading
        self._voice_commenting = True
        turn, whys = self._voice_turn, list(self._voice_whys)

        def fetch():
            line = voicebrain.comment(whys)
            try:
                self.call_from_thread(self._say_comment, line, turn)
            except Exception:
                self._voice_commenting = False

        threading.Thread(target=fetch, daemon=True, name="voice-comment").start()

    def _say_comment(self, line: str, turn: int) -> None:
        self._voice_commenting = False
        if not line or turn != self._voice_turn or not self.busy:
            return                                   # the answer beat it, or a new turn started
        self._voice_said_at = time.monotonic()
        try:
            self._speaker().step(line)
        except Exception as e:
            self.notify_once("speak", f"talk back failed: {type(e).__name__}: {e}")

    def _speaker(self):
        """The one Speaker, built on first use; its words light up in #caption as they are said."""
        from .. import speak
        url = self.speak_url()
        voice_name = getattr(self.cfg, "speak_voice", "") or ("" if self.cfg.speak_url else speak.VOICE_MODE_VOICE)
        if self.speaker is None or self.speaker.url != url:
            def word(sentence: str, k: int) -> None:
                try:
                    self.call_from_thread(self.caption_word, sentence, k)
                except Exception:
                    pass

            def done() -> None:
                try:
                    self.call_from_thread(self.caption_word, "", -1)
                except Exception:
                    pass
            self.speaker = speak.Speaker(url, voice_name,
                                         device=getattr(self.cfg, "speaker_device", ""), on_word=word, on_done=done)
        return self.speaker

    def caption_word(self, sentence: str, k: int) -> None:
        """The caption over the input: words already said in white, the one being said lit, the rest dim.
        An empty sentence hides it."""
        from rich.text import Text
        from .widgets import ACCENT, BG, INK, MUTED
        eye = getattr(self, "eye", None)
        if eye is not None and eye.hands_free:
            eye.bar.said(sentence, k)                 # the bar over the desktop: they may be in another window
        if eye is not None and eye.hands_free and (orb := eye.orb()) is not None:
            orb.captions.said(sentence, k)            # /voice: live captions under the orb, word by word
            return
        found = self.query("#caption")
        if not found:
            return
        cap = found.first()
        if not sentence:
            cap.display = False
            return
        t = Text(justify="center")
        for i, w in enumerate(sentence.split()):
            if i:
                t.append(" ")
            t.append(w, style=f"bold {BG} on {ACCENT}" if i == k else (f"bold {INK}" if i < k else MUTED))
        cap.update(t)
        cap.display = True

    def hush(self) -> None:
        """Stop reading aloud now (a new turn, the mic opening, esc)."""
        if getattr(self, "speaker", None) is not None:
            self.speaker.stop()
        for cap in self.query("#caption"):
            cap.display = False

    _voice_filled = False      # /voice: this turn has said its "working on it"
    _voice_turn = 0
    _voice_said_at = 0.0       # /voice: when the voice brain last spoke in this turn
    _voice_commenting = False
    _voice_whys: list = []

    def start_turn(self, text: str, files: list | None = None):
        self._voice_filled = False
        if (eye := getattr(self, "eye", None)) is not None and eye.hands_free:
            eye.caption_you(text, True)               # typed or heard, their message heads the captions
        self._voice_whys = []
        self._voice_turn += 1
        if (dup := self._duplex()) is not None:
            dup.turn_start(text)
        self.agent.relay_hops = 0                 # they spoke: what this chat sends next starts a fresh chain
        self.hush()
        self.cancel_predict()
        quick = getattr(getattr(self, "eye", None), "hands_free", False) and not files
        lane = dup is not None and text in dup.lane.armed and not files
        self.agent.tools.heard(hands.heard(dup.meant(text)) if lane else "")        # never the sentence before, and never typed or pasted words
        work = self._voice_quick_or_turn(text) if quick or lane else self._turn(text, files or [])
        self.turn_worker = self.run_worker(work, group="turn", exit_on_error=False)

    async def _voice_quick_or_turn(self, text: str):
        """/voice: small talk and quick general questions are answered by the chat's own model with
        a short prompt (voicebrain.quick_answer); anything about doing, checking, their machines or now goes to the
        big brain as a normal turn. Both land in the chat, so the big brain sees the whole talk."""
        from .. import voicebrain
        self.busy = True                          # the mic waits while the voice brain thinks
        if (dup := self._duplex()) is not None and text in dup.lane.armed:
            try:                                  # opening and pressing by name needs no model at all (ui/lane.py)
                done = await dup.lane.run(text)
            except asyncio.CancelledError:
                self.busy = False
                self._give_notes()
                self.give_back()
                raise
            if done is not None:
                self.busy = False
                if done:
                    self._after_quick()
                else:
                    await self._turn(text, [])    # half done: that needs thought, not small talk
                return
        try:
            said = await asyncio.to_thread(voicebrain.quick_answer, self._quick_brain(), text,
                                           list(self.agent.session.messages))
        except asyncio.CancelledError:             # esc or "never mind" while it thinks: never left busy for good
            self.busy = False
            self._give_notes()
            self.give_back()
            raise
        except Exception:
            said = ""
        if not said:
            self.busy = False
            await self._turn(text, [])            # no await between: the mic never sees a gap
            return
        self.agent.session.add({"role": "user", "content": text})
        self.agent.session.add({"role": "assistant", "content": said})
        a = self._mount(Answer())
        a.buf = [said]
        a.done()
        self.busy = False
        if (dup := self._duplex()) is not None:
            dup.say(said)
        else:
            self.say_answer()
        self._after_quick()

    def _quick_brain(self):
        """The chat's own seat, asked without the long prompt and without thinking. '' when it is down, busy or slow: the
        full turn has it then."""
        a, loop = self.agent, asyncio.get_running_loop()
        st = a.client.state.get(a.seat_id)

        def ask(messages: list) -> str:
            from .. import voicebrain
            if st is None or not st.up or a.seat.provider != "local":
                return ""
            body = {"model": st.model or a.seat.model, "messages": messages, "stream": True, "max_tokens": 90, "temperature": 0.3,
                    "cache_prompt": True, "chat_template_kwargs": {"enable_thinking": False},
                    "_gate": {"session": f"{a.gate_session or a.session.path.stem}-quick", "class": "turn", "incognito": a.incognito}}
            got = asyncio.run_coroutine_threadsafe(a.client.complete(a.seat, body), loop)
            try:
                return got.result(voicebrain.QUICK_TIMEOUT)[0]
            except BaseException:
                got.cancel()
                raise
        return ask

    def _after_quick(self) -> None:
        """What came in while the voice brain or the instant lane had the turn."""
        if self.agent.inbox:                      # said while it was thinking: a turn of its own, not stranded
            self._late_turn()
        elif self.queue:
            self.start_turn(*self.queue.pop(0))

    def start_wake(self):
        """A background job ended and no turn is running: let the brain report it or carry on (no user bubble)."""
        if self.busy:
            return
        self.busy = True
        self.agent.tools.heard("")                # nobody said this one: their last sentence is no yes for it
        self.cancel_predict()
        self.turn_worker = self.run_worker(self._turn(None, [], wake=True), group="turn", exit_on_error=False)

    def mail_in(self, m: dict, wakes: bool) -> None:
        """Hook: another session's message arrived. One line in the chat; it wakes an idle chat unless the hop cap
        stopped it."""
        first = " ".join(str(m.get("text") or "").split())[:100]
        self.chat_note(f"» message from {m.get('from_title') or 'a session'} on {m.get('from_machine') or '?'}: {first}", "info")
        if not wakes:
            self.chat_note(f"Sessions answered each other {chatmail.HOP_CAP} times in a row, so this one didn't wake the "
                           "chat. Type to carry on.", "warn")
        elif not self.busy:
            self.start_wake()

    def job_done(self, job) -> None:
        """Hook: a background job ended. One line in the chat; the brain hears of it between tool rounds, or now."""
        j = self.agent.jobs
        if job.status == "stopped":
            end = "stopped"
        elif job.status == "done":
            end = f"done in {job.secs()} s"
        elif job.kind == "bash":
            end = f"exit {job.code} after {job.secs()} s"
        else:
            end = f"failed after {job.secs()} s"
        mark = {"done": "✅", "failed": "❌"}.get(job.status, "■")
        self.chat_note(f"{mark} job {job.id} · {getattr(job, 'why', '') or job.title} · {end}",
                       "warn" if job.status == "failed" else "info")
        if not self.busy and self.agent.events:
            self.start_wake()

    async def _turn(self, text: str | None, files: list, wake: bool = False):
        self.busy = True
        self._turn_t0 = time.monotonic()
        self.drop_continue()                 # any new turn (typed, queued, a wake) takes the CONTINUE line away
        timeline.start("turn", "enter", owner=self.agent)     # only this chat's own Agent marks it (/timing)
        self.set_phase("waiting for 1st token")
        self.agent.live_tokens = 0
        self.todo_live, self.said, self.whys, self.tg_plan = False, False, {}, False
        self.turn_steps, self.job_waits = 0, {}
        st0 = self.agent.stats
        tokens0 = st0.prompt_n + st0.pred_n
        self.tg_loop.reset()
        self.working = self._mount(Working())
        self.motion.add("working", self.working.tick)
        ok, how = False, "Failed"
        ran = True
        err = ""
        down = False                 # the seat is down: _offer_other_seat handles it, so no CONTINUE
        sent_at = len(self.agent.session.messages)   # a seat that's down before this grows never got the message
        try:
            if wake:
                ran = await self.agent.wake_turn()
            elif text is not None:
                await self.agent.turn(text, files)
            ok, how = True, "Done"
        except asyncio.CancelledError:
            self._close_streams()
            self.give_back()
            how = "Stopped"            # the working line says it; no separate note
            raise
        except SeatDown as e:
            err, down = str(e), True
            resend = text if len(self.agent.session.messages) == sent_at else None
            if not wake and self.first_model(resend, files):
                how = "Waiting for a model"      # a new install: the card under it says what to do
            elif not wake:
                self.chat_note(err, "warn")
                self.run_worker(self._offer_other_seat(resend, files), group="probe", exit_on_error=False)
        except Exception as e:  # network or server trouble: say it, keep the app alive
            err = f"Error: {e}"
            self.chat_note(err, "warn")
        finally:
            self._close_streams()
            self.motion.drop("working")
            st1 = self.agent.stats
            tokens = st1.prompt_n + st1.pred_n - tokens0
            counts = [f"{self.turn_steps} steps"] if self.turn_steps > 1 else []
            if tokens > 0:
                counts.append(f"{tokens / 1000:.1f}k tokens" if tokens < 10_000 else f"{tokens // 1000}k tokens")
            if st1.cost_text:
                counts.append(st1.cost_text)
            if st1.plan:
                counts.append(st1.plan)
            self.working.finish(how, " · ".join(counts))
            if how == "Done" and time.monotonic() - self._turn_t0 < QUIET_DONE:
                self.working.remove()                # a quick reply needs no "Done 3s" under it
            elif how == "Stopped" or (how == "Failed" and not down):
                self.offer_continue()
            self.busy = False
            self.set_phase("")
            self.input_label()
            self.run_worker(self.refresh_git(), group="git", exit_on_error=False)
            self._give_notes()
            quiet = wake and self.agent.agents.wake_quiet()      # woken by agent results: the fleet's one ping covers it
            if how == "Failed" and not wake and (dup := self._duplex()) is not None:       # the chat isn't on their screen in /voice
                dup.say("The model isn't answering, so that didn't get done." if down else "The model cut out on me, so that didn't get done. Say it again.")
            if how != "Stopped" and ran:
                if not quiet or how == "Failed":
                    self.done_ping()
                if how == "Done" and not wake:
                    self.say_answer()
                spent = time.monotonic() - self._turn_t0
                if how == "Failed":
                    self.tg(f"❌ AUTOGOD failed after {telegram.took(spent)}: {telegram.first_line(err or 'no reason given')}",
                            loud=True)
                elif quiet:
                    pass
                elif spent >= self.cfg.telegram_after_s or self.tg_plan:
                    last = next((m for m in reversed(self.agent.session.messages) if m.get("role") == "assistant"
                                 and str(m.get("content") or "").strip()), {})
                    self.tg(f"✅ AUTOGOD done in {telegram.took(spent)}: {telegram.first_line(str(last.get('content') or ''))}",
                            loud=True)
        if self.busy:
            return                                   # a queued command (compact) started its own work
        if self.agent.inbox:                         # sent too late for the turn that just ended (or it failed)
            self._late_turn()
        elif self.queue:
            self.start_turn(*self.queue.pop(0))      # a queued message goes first: no guess, nothing to wait behind
        elif ok and self.agent.events:
            self.start_wake()                        # a job ended during the last step: report it now
        elif ok:
            self.start_predict()
            self.start_learn()

    def _late_turn(self) -> None:
        """What they sent mid-turn and the model never picked up becomes a turn of its own. Its bubbles are that turn's
        message now, sent like any other: left in `unseen`, a stop took them out of the chat and put their words
        back in the box as unsent, with the message already in the conversation (so they sent it twice)."""
        said, self.agent.inbox = "\n\n".join(self.agent.inbox), []
        self.unseen = []
        self.start_turn(said)

    def _close_streams(self):
        for w in (self.cur_think, self.cur_answer):
            if w is not None:
                w.done()

    def action_interrupt(self):
        self.hush()
        self.cancel_predict()
        eye = getattr(self, "eye", None)
        if eye is not None and eye.hands_free:      # esc leaves /voice too, and still stops a turn
            eye.set_hands_free(False)
            self.chat_note("Voice off.")
        if self._ask is not None:
            self._ask.cancel()
        if self._okay is not None:
            self._okay.dismiss("no")
        if self.shell_worker is not None and not self.shell_worker.is_finished:
            self.shell_worker.cancel()           # esc / ctrl+c stops a "!" command first
            return
        if self.busy and self.turn_worker is not None:
            self.turn_worker.cancel()

    async def _compact(self):
        self.busy = True
        self.set_phase("compacting")
        self.working = self._mount(Working())       # the live "compacting 12s" line: the phase shows nowhere else
        self.motion.add("working", self.working.tick)
        self.call_after_refresh(self.working.redraw)    # its first frame says compacting, not thinking
        how = "Failed"
        try:
            self.chat_note(await self.agent.compact())
            how = "Done"
        except asyncio.CancelledError:
            how = "Stopped"
            self.give_back()
            self.chat_note("Compact stopped; nothing changed.", "warn")
            raise
        except Exception as e:
            self.chat_note(f"Compact failed: {e}", "warn")
        finally:
            self.motion.drop("working")
            self.working.finish(how)
            self.busy = False
            self.set_phase("")
            if self.agent.inbox:
                self._late_turn()
            elif self.queue:
                self.start_turn(*self.queue.pop(0))
