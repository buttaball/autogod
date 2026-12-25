"""Slash commands, memory editors, agents and sessions (mixed into CodeApp)."""
from __future__ import annotations

import asyncio
import os
import platform
import re
import time
from pathlib import Path

from rich.text import Text

from .. import __version__, config, dreams, gripes, guides, learn, qwenstyle, sessions, theme, timeline
from ..messages import _is_real_user_turn
from ..policy import code_root
from ..prompt import memory_path
from ..prompts import fix_prompt
from .agentchat import AgentChat
from .commands import _help
from .prompt import PromptInput
from .screens import MemoryScreen, Picker
from .welcome_family import FamilyWelcome
from .widgets import FileChips, Notice, card_title, why_of


POOL_WORDS = ("on", "off", "now", "status")
POOL_ASKING = {"on": "Lending this box's GPU to the pool...", "off": "Taking the GPU back (agents on it finish first)...",
               "now": "Stopping the pool card now...", "status": "Asking the pool card..."}
POOL_STATES = {"on": " (in the pool: pick its seat with /model)", "starting": " (loading the model; /pool again shows when it's on)",
               "draining": " (agents on it finish, then it stops; /pool now stops it this second)", "off": ""}


class CommandsMixin:
    """Methods CodeApp inherits (a pure move out of app.py). They share the app's state through self."""
    def command_memory(self) -> None:
        """/memory: pick a memory file, open its editor."""
        self.push_screen(Picker("MEMORY", [(k, f"{k:<10} {f}") for k, f, _ in config.MEMORY_FILES]),
                         lambda k: k and self.open_memory(k))

    async def _show_server(self) -> None:
        import asyncio
        from .. import cluster
        self.chat_note("Asking the cluster...")
        text = await asyncio.to_thread(cluster.report, self.cfg.cluster_hosts)
        self.chat_note(text)

    def jobs_command(self, arg: str) -> str:
        j = self.agent.jobs
        words = arg.split()
        if words[:1] == ["stop"]:
            job = j.get(int(words[1])) if len(words) > 1 and words[1].isdigit() else None
            if job is None:
                return "Usage: /jobs stop N (N is a job number from /jobs)."
            if job.status != "running":
                return f"job {job.id} is not running ({job.status})."
            self.run_worker(self._stop_job(job), exit_on_error=False)
            return f"Stopping job {job.id} · {job.title}."
        return "\n".join(j.line(x) for x in j.all()) or "No background jobs."

    async def _stop_job(self, job) -> None:
        await self.agent.jobs.stop(job)
        self.chat_note(f"■ job {job.id} · {job.title} · stopped")

    async def _pool(self, word: str) -> None:
        """/pool: runs pool_card_command + the word (the same command the cut Control Center switch ran) and says
        what its last line reports: on, starting, draining or off."""
        from .. import updater
        argv = updater.split_command(self.cfg.pool_card_command) + [word]
        worked, out = await asyncio.to_thread(updater.run, argv, None, 90)
        last = out.strip().splitlines()[-1].strip() if worked and out.strip() else ""
        if last in POOL_STATES:
            self.chat_note(f"pool card: {last}" + POOL_STATES[last])
        else:
            self.chat_note(f"pool card: no clear answer. {out.strip()[:300] or 'it printed nothing'}", "warn")

    # -- commands ------------------------------------------------------------------------------
    async def command(self, line: str):
        self.cancel_predict()
        name = line[1:].split()[0].lower() if len(line) > 1 else ""
        if getattr(getattr(self, "cfg", None), "walkup", False):    # a walk-up screen has no slash commands
            from ..walkup import OFF_NOTE
            self.chat_note(OFF_NOTE, "warn")
            return
        if name in ("quit", "exit"):
            self.exit()
        elif name == "update":
            self.update.start_update()
        elif name in ("pool", "gamebox"):     # /gamebox on: the user's name for it (starts Qwen4 on GAMEBOX)
            word = line.split()[1].lower() if len(line.split()) > 1 else "status"
            if word not in POOL_WORDS:
                self.chat_note(f"Usage: /{name} on, /{name} off (agents finish first), /{name} now (stops it this "
                               f"second), or /{name} alone for its state.", "warn")
                return
            if not self.cfg.pool_card_command:
                self.chat_note("No pool card on this box: pool_card_command in ~/.autogod/config.yaml is empty.", "warn")
                return
            self.chat_note(POOL_ASKING[word])
            self.run_worker(self._pool(word), exit_on_error=False)
        elif name == "status":
            self.chat_note(self.where_text())
            recs = [r for r in (timeline.newest("launch"), timeline.newest("turn")) if r]
            self.chat_note("\n\n".join(timeline.table(r) for r in recs) or "Nothing timed yet: send a message first.")
            if self.cfg.cluster_hosts:
                self.run_worker(self._show_server(), exit_on_error=False)
        elif name == "help":
            arg = line.split(None, 1)[1].strip() if len(line.split(None, 1)) > 1 else ""
            if arg:
                ok, text = guides.topic(self.cfg.memory_dir, arg, self.agent.tools.policy.blocked_file)
                self.chat_note(text, "info" if ok else "warn")
            else:
                self.chat_note(_help(self.cfg))
        elif name == "model":
            self.pick_seat()
        elif name == "effort":
            self.command_effort(line.split(None, 1)[1].strip().lower() if len(line.split(None, 1)) > 1 else "")
        elif name == "voice":
            word = line.split()[1].lower() if len(line.split()) > 1 else ""
            on = {"on": True, "off": False}.get(word, not self.eye.hands_free)
            if why := self.eye.set_hands_free(on):
                self.chat_note(f"/voice can't start: {why}.", "warn")
            elif on:
                self.chat_note("Voice on. Just talk; a short pause sends it, I answer out loud, then listen again. "
                               "Hold space or type any time. Esc or /voice stops.")
            else:
                self.chat_note("Voice off.")
        elif name == "new":
            if self.busy:
                self.chat_note("Busy. esc stops the turn first.", "warn")
                return
            await self.new_conversation()
        elif name == "incognito":
            if self.busy:
                self.chat_note("Busy. esc stops the turn first.", "warn")
                return
            await self.new_conversation(True)
            self.chat_note("INCOGNITO: new chat, nothing saved; gone when it closes")
        elif name == "resume":
            if self.busy:
                self.chat_note("Busy. esc stops the turn first.", "warn")
                return
            q = line.split(None, 1)[1].strip() if len(line.split(None, 1)) > 1 else ""
            if q:
                found = sessions.search(q)
                if not found:
                    self.chat_note(f"No conversation mentions {q}.", "warn")
                    return
                self.pick_session(f"SESSIONS MATCHING {q.upper()}", found)
            else:
                self.pick_session("RESUME A CONVERSATION")
        elif name == "rename":
            new = line.split(None, 1)[1].strip() if len(line.split(None, 1)) > 1 else ""
            if not new:
                self.chat_note("Give it a name: /rename botw emulation", "warn")
                return
            self.agent.session.set_title(new[:80])
            self.chat_note(f"Renamed this conversation: {new[:80]}")
        elif name == "export":
            self.export_chat()
        elif name == "compact":
            if self.busy:
                self.chat_note("Busy. esc stops the turn first.", "warn")
                return
            self.busy = True
            self.turn_worker = self.run_worker(self._compact(), group="turn", exit_on_error=False)
        elif name == "mcp":
            self.chat_note(self.mcp.status() if self.mcp is not None else
                           "No MCP servers are set up (mcp_servers in ~/.autogod/config.yaml).")
        elif name == "gripes":
            self.chat_note(gripes.show())
        elif name == "dreams":
            self.chat_note(await asyncio.to_thread(dreams.show))
        elif name == "guides":
            arg = line.split(None, 1)[1].strip() if len(line.split(None, 1)) > 1 else ""
            if arg.lower().startswith("undo"):
                ok, what = guides.undo_learned(arg[5:].strip())
                self.chat_note(what)
            else:
                self.chat_note(learn.show(guides.kinds(self.cfg.memory_dir, self.agent.tools.policy.blocked_file)))
        elif name == "jobs":
            self.chat_note(self.jobs_command(line.split(None, 1)[1] if len(line.split(None, 1)) > 1 else ""))
        elif name == "agents":
            if line.split()[1:2] == ["clean"]:
                self.run_worker(self._clean_agents(), exit_on_error=False)
            else:
                self.chat_note(self.agent.agents.describe())
        elif name == "agent":
            await self.agent_command(line.split(None, 1)[1].strip() if len(line.split(None, 1)) > 1 else "")
        elif name == "memory":
            self.command_memory()
        elif name == "guide":
            if self.cfg.family:
                self.push_screen(FamilyWelcome(self.cfg, sign=False), lambda _: self.query_one("#prompt", PromptInput).focus())
            else:
                self.chat_note("/guide is for family copies of AUTOGOD.", "warn")
        elif name == "theme":
            arg = theme.resolve(line.split()[1]) if len(line.split()) > 1 else ""
            if arg in theme.THEMES:
                self.set_theme(arg)
            else:
                self.push_screen(Picker("THEME", [(t.name, f"{t.name:<8} {t.words}") for t in theme.THEMES.values()],
                                        theme.NAME), lambda t: self.set_theme(t) if t else None)
        elif name == "rewind":
            self.open_rewind()
        elif name == "undo":
            if self.busy:
                self.chat_note("Busy. esc stops the turn first.", "warn")
                return
            done = self.agent.snaps.undo()
            self.chat_note("Undid the last turn's file changes:\n" + "\n".join(done) if done
                           else "Nothing to undo.")
            if done and self.steps:                  # that turn's checklist describes work that is now reverted
                self.steps = []
                self.agent.tools.todos = []
                self.draw_brief()
        elif name == "diff":
            self.show_diff(self.agent.snaps.diff())
        else:
            self.chat_note(f"No command /{name}. /help lists them.", "warn")

    def focus_prompt(self) -> None:
        self.query_one("#prompt").focus()

    # -- the update button (updater.py): only ever runs the local commands from config.yaml --------------------------
    def set_theme(self, name: str) -> None:
        """Save the theme and reopen into it: every colour is set once at start (theme.py)."""
        if name == theme.NAME:
            self.chat_note(f"Theme is already {name}.")
            return
        try:
            config.save_theme(name)
        except config.SaveFailed as e:
            self.chat_note(f"Couldn't save the theme: {e}", "warn")
            return
        os.environ.pop("AUTOGOD_THEME", None)     # a one-run override would beat the saved choice after the restart
        if self.busy:
            self.chat_note(f"Theme set to {name}. It shows the next time AUTOGOD opens (busy now, so no restart).")
            return
        self.update.restart_now(keep_chat=True)

    def pick_session(self, title: str = "RESUME A CONVERSATION", found: list | None = None):
        rows = [(str(r.path), f"{sessions.when(r.when):<17} {r.turns:>3} turns  {r.title}  ·  {Path(r.cwd).name}")
                for r in (found if found is not None else sessions.recent())]

        def chosen(p):
            if p:
                self.call_later(self.load_session, Path(p))

        self.push_screen(Picker(title, rows, str(self.agent.session.path)), chosen)

    def export_chat(self) -> None:
        """/export: the conversation as markdown (their messages, AUTOGOD's replies, one line per tool call with its
        why; the harness's own bookkeeping left out) in ~/.autogod/exports, with a chip to open it."""
        s = self.agent.session
        title = s.title or "conversation"
        out = [f"# {title}", "", f"{time.strftime('%Y-%m-%d %I:%M %p')} · {self.cwd}", ""]
        for m in s.messages:
            role, body = m.get("role"), str(m.get("content") or "")
            if role == "user" and _is_real_user_turn(m):
                text = sessions.strip_blocks(body)
                if text.startswith("[") and "]\n" in text[:60]:
                    text = text[text.index("]\n") + 2:]
                out += [f"## {self.cfg.user.capitalize() if not self.cfg.name else self.cfg.name}", "", text.strip(), ""]
            elif role == "assistant":
                if body.strip():
                    out += ["## AUTOGOD", "", body.strip(), ""]
                for tc in m.get("tool_calls") or []:
                    name, args = qwenstyle.call(tc.get("function") or {})
                    if name != "todo":
                        out.append(f"- {name or 'tool'}: {why_of(args) or card_title(name, args)}")
                if m.get("tool_calls"):
                    out.append("")
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "conversation"
        d = config.HOME / "exports"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{time.strftime('%Y%m%d-%H%M')}-{slug}.md"
        p.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")
        note = self._mount(Notice(Text(f"Saved this conversation as {p}")))
        self.chat.mount(FileChips([(str(p), 0)]), after=note)

    async def load_session(self, path: Path):
        if self.busy:
            self.chat_note("Busy. esc stops the turn first.", "warn")
            return
        self.cancel_predict()
        row = sessions.summary(path)          # read before resuming: its title and when it was last used
        self.agent.resume(path)
        self._sent = False
        self.drop_continue()
        await self.chat.remove_children()
        self.steps = []
        self.render_history(self.agent.session.messages)
        self.call_after_refresh(self.recount_crowded)   # a short chat brings the logo back, a long one keeps it away
        cwd = self.agent.session.meta.get("cwd", "")
        # its title and age, not the file name ('Resumed 20261218-183318-272e.jsonl' meant nothing)
        note = f"Resumed: {row.title}, last used {sessions.when(row.when)}" if row and row.when and row.title \
            else f"Resumed {path.name}"
        if cwd and Path(cwd) != self.cwd:
            note += " (it was started in another folder; tools work here. /status shows it)"
        self.chat_note(note)
        if sessions.unfinished(self.agent.session.messages):
            self.offer_continue("This chat stopped in the middle of a turn.")
        self.draw_brief()
        self.input_label()
        self.sync_newchat()
        self.recap.show_stored()                    # where they left off, as a RECAP box at the end

    async def new_conversation(self, incognito: bool = False, doctor: bool = False):
        self.cancel_predict()
        self.agent.new_session(incognito, doctor)
        self._sent = False
        await self.chat.remove_children()
        self.steps = []
        self.input_label()
        self.sync_newchat()

    async def _fix_seat(self) -> str | None:
        """A fix chat needs a brain that is up, and the error is often that this one is down. Same seat when it is up
        (""); else the first local one that is (a paid engine is never a stand-in, as in _offer_other_seat), and the
        note saying so comes back to show in the new chat; else None after saying nothing can run it."""
        cur = self.agent.seat
        st = await self.client.probe(cur)
        if st.up:
            return ""
        others = [s for s in self.cfg.seats.values() if s.id not in (cur.id, config.FREE) and s.provider == "local"]
        await asyncio.gather(*(self.client.probe(s) for s in others), return_exceptions=True)
        up = next((s for s in others if (o := self.client.state.get(s.id)) and o.up), None)
        if up is None:
            self.chat_note(f"No brain is up to run a fix chat: {cur.label} is {st.status}, and none of the others is up "
                           f"either ({', '.join(s.label for s in others) or 'none'}).", "warn", fixable=False)
            return None
        self.agent.set_seat(up.id)
        return f"{cur.label} is {st.status}, so this fix chat runs on {up.label}."

    def fix_error(self, text: str) -> None:
        """The FIX line on a warning: a new fix chat whose first message is fix_prompt(), sent through the box so the cloud
        gate (turn.cloud_ok) asks like for any message. The fix chat may change this machine's setup, never AUTOGOD's
        code: tools.py refuses that for write and edit (bash is not covered), and an engine seat has only the prompt's
        words, which the notice below says."""
        if self.busy:
            self.chat_note("Busy. esc stops the turn first, then press FIX again.", fixable=False)
            return
        if self.agent.incognito:      # a new chat would drop this incognito one for good, and the gripe tool writes nothing here
            self.chat_note("FIX opens a new chat, and this incognito chat would be dropped for good. Start a normal chat "
                           "with /new first.", fixable=False)
            return
        self.run_worker(self._fix_chat(text), group="fix", exit_on_error=False)

    async def _fix_chat(self, text: str) -> None:
        moved = await self._fix_seat()
        if moved is None:
            return
        await self.new_conversation(doctor=True)
        if moved:
            self.chat_note(moved, fixable=False)
        seat = self.agent.seat
        if seat.provider != "local":
            self.chat_note(f"Fix chat on {seat.label}: the block on AUTOGOD's own code only works on local seats. Here the "
                           "rule is in the prompt only.", "warn", fixable=False)
        pkg = code_root()
        self._fix_sent = fix_prompt(text, __version__, config.machine_name(), platform.platform(), seat.label,
                                    seat.provider, str(config.HOME), str(config.CONFIG), str(pkg))
        box = self.query_one("#prompt", PromptInput)
        box.value = self._fix_sent
        box.submit()

    def open_memory(self, key: str):
        cap = next(c for k, _, c in config.MEMORY_FILES if k == key)
        self._open_editor(key, memory_path(self.cfg.memory_dir, key), cap)

    def _open_editor(self, title: str, path: Path, cap: int):
        try:
            screen = MemoryScreen(title, path, cap)
        except OSError as e:                # unreadable: no editor, so nothing blank can be saved over it
            self.chat_note(str(e), "warn")
            return
        self.push_screen(screen, lambda _: self.focus_prompt())

    async def agent_command(self, arg: str) -> None:
        """/agent: list, open agent N, or start a named one in the parent folder (--copy: in its own git copy)."""
        if not arg:
            self.chat_note(self.agent.agents.describe() + "\n" + self.AGENT_USAGE)
        elif arg.isdigit():
            self.open_agent(int(arg))
        else:
            copy = arg.split(None, 1)[0] == "--copy"
            if copy:
                arg = arg.split(None, 1)[1] if len(arg.split(None, 1)) > 1 else ""
            name, bar, task = (x.strip() for x in arg.partition("|"))
            if not bar or not name or not task:
                self.chat_note(self.AGENT_USAGE, "warn")
                return
            r = await self.agent.agents.launch(name, task, copy)
            self.chat_note(r.text, "info" if r.ok else "warn")

    def open_agent(self, n: int) -> None:
        if n not in self.agent.agents.subs:
            self.chat_note(f"There is no agent {n}.", "warn")
        else:
            self.push_screen(AgentChat(n))

    async def _clean_agents(self) -> None:
        self.chat_note(await self.agent.agents.clean())
