"""The chat bar, the plan strip and agents tray, the status word, git and layout (mixed into CodeApp)."""
from __future__ import annotations

import asyncio
import re

from rich.text import Text
from textual.widgets import Static

from .. import __version__, smoke, subagents, tendrils
from ..agent import Stats
from ..banner import Banner
from ..site import POOL_PORT
from ..wallpaper import set_dark
from . import chatbar
from .chatbar import BarLine
from .prompt import PromptInput
from .screens import BRAND, CLOUD
from .welcome import Welcome
from .widgets import ACCENT, BOX_EDGE, DIM, INK, MUTED, SEAT_INK, _clip
BRIEF_STEPS = 6      # plan lines the strip over the chat bar shows (the rest becomes "+N more")



class BarMixin:
    """Methods CodeApp inherits (a pure move out of app.py, 2026-11-18). They share the app's state through self."""
    def set_phase(self, p: str):
        """The live state machine behind NOW: idle / waiting for 1st token / thinking / writing /
        running <tool> / approval needed (plus self-review, compacting). Redraws only on a change."""
        if p != self.phase:
            self.phase = p
            self.input_label()

    def jobs_changed(self) -> None:
        try:
            self.draw_bar()
        except Exception:
            pass

    def _place_version(self) -> None:
        """The version tucks under the D of AUTOGOD, on the clear row right below the logo, in a colour barely off
        the background (Jack, 2026-11-15: "extremely hard to notice"). A folded or hidden banner, or a window with
        no spare row under it, puts it back in the screen's bottom-right corner."""
        v = len(f"v{__version__}")
        x, y = max(0, self.size.width - v), self.size.height - 1
        found = self.query("#banner")
        if found:
            b = found.first(Banner)
            end = b.word_right() if b.display else None
            if end is not None and b.region.bottom < self.size.height - 1:
                x, y = max(0, min(end, self.size.width) - v), b.region.bottom
        if (x, y) == self._ver_at:        # only on a real move: setting the offset again repaints, and the smoke
            return                        # must stay still while it is held (tests/test_chat_scroll_smoke.py)
        self._ver_at = (x, y)
        self.query_one("#ver").styles.offset = (x, y)

    # -- layout: a pure function of the window width ------------------------------------------------
    def apply_layout(self) -> None:
        """One column at every width. Re-run on a resize: the strip, the input and the welcome follow the new size."""
        self._layout_at = (self.size.width, self.size.height)
        for c in self.query("#clone"):
            c.place(self.size.width)
        self._place_version()
        self.call_after_refresh(self._place_version)   # again once the banner has a region: its height picks the row
        self.draw_placeholder()
        self.draw_brief()
        self.sync_newchat()

    def sync_newchat(self) -> None:
        """The welcome (greeting + loose ends), the tendril smoke and the banner show while the conversation has no
        messages. tendrils.py builds its canvas in a thread and fades it in or out; the banner fades out on its own
        (banner.py set_fresh, v1.118.0)."""
        fresh = not self.agent.session.messages and not self._sent
        tendrils.sync(self, fresh)
        self.query_one(Welcome).set_shown(fresh)     # gone with the first message
        for b in self.query("#banner"):
            b.set_fresh(fresh)

    def _watch_layout(self, frame):
        if (self.size.width, self.size.height) != self._layout_at:
            self.apply_layout()
        return True

    def draw_brief(self) -> None:
        """The tray under the chat bar (chatbar.tray): the plan and the subagents in one U that hangs from the bar's
        bottom line, only while there is a plan or an agent. Folded it is one row, `▸ plan 2/5 · [>] step │ agents ·
        2 running`; a click drops it down to the checkboxes and one line per agent (a click on an agent's line opens
        its chat). The symbols carry the state (readable without colour); colour only backs them up."""
        col = self.query_one("#left").size.width or self.size.width
        W = self.query_one("#bar-front", BarLine).size.width or max(10, col - 2 * (smoke.bar_cols(col) + 1))
        room = max(1, W - 2 * chatbar.TRAY_INSET - 4)
        steps = self.steps
        subs = self.agent.agents.shown()
        agents = [(x.state, subagents.line(x, self.agent.agents.strip_wait(x))) for x in subs]
        rows: list[Text] = []
        ns: list[int] = []                                   # the agent number on each row (0 = not an agent's row)
        if (steps or agents) and chatbar.fits(W):
            open_ = self.tray_open
            said = ""
            if agents:
                counts: dict[str, int] = {}
                for state, _ in agents:
                    counts[state] = counts.get(state, 0) + 1
                order = ["running", "waiting", "done", "unfinished", "failed", "stopped"]
                said = "agents · " + ", ".join(
                    f"{counts[s]} {s}" for s in sorted(counts, key=lambda s: order.index(s) if s in order else 9))
                said_style = f"bold {INK}" if counts.get("running") else MUTED
            head = Text(no_wrap=True)
            head.append("▾ " if open_ else "▸ ", style=INK)
            if steps:
                n, done = len(steps), sum(1 for x in steps if x["status"] == "done")
                cur = next((x for x in steps if x["status"] == "in_progress"),
                           next((x for x in steps if x["status"] != "done"), None))
                plan = f"plan {done}/{n}"
                if not open_:
                    plan += f" · [>] {' '.join(str(cur['text']).split())}" if cur else " · all done"
                left = room - 2 - (len(said) + 3 if said else 0)
                head.append(_clip(plan, max(1, left)), style=f"bold {INK}" if cur and not open_ else MUTED)
                if said:
                    head.append(" │ ", style=DIM)
            if said:
                head.append(said, style=said_style)
            rows.append(head)
            ns.append(0)
        if rows and self.tray_open:
            if steps:
                # plan lines allowed: the tray never crowds the chat out of a short window
                # (window - banner - input bar and its margin (5) - 3 rows of chat - the tray's head and bottom)
                cap = min(BRIEF_STEPS, self.size.height - self.query_one(Banner).height_now() - 5 - 3 - 2)
                n = len(steps)
                fit = n if n <= cap else max(1, cap - 1)       # when they do not all fit, the last line is "+N more"
                first = 0
                if n > fit:
                    cur_i = next((i for i, x in enumerate(steps) if x["status"] == "in_progress"),
                                 next((i for i, x in enumerate(steps) if x["status"] != "done"), n - 1))
                    first = max(0, min(cur_i - 1, n - fit))   # keep the current step in view
                for x in steps[first:first + fit]:
                    mark = {"done": "[x]", "in_progress": "[>]"}.get(x["status"], "[ ]")
                    style = {"done": DIM, "in_progress": f"bold {INK}"}.get(x["status"], MUTED)
                    rows.append(Text(f"  {mark} {' '.join(str(x['text']).split())}", style=style))
                    ns.append(0)
                if n > fit:
                    rows.append(Text(f"  +{n - fit} more", style=DIM))
                    ns.append(0)
            if steps and agents:
                rows.append(Text(""))
                ns.append(0)
            for (state, row), sub in zip(agents, subs):
                mark, rest = row.split(" ", 1)
                col_ = {"running": ACCENT, "done": INK, "unfinished": INK, "failed": "#f87171"}.get(state, MUTED)
                t = Text("  ")
                t.append(mark + " ", style=f"bold {col_}")
                t.append(rest, style=INK if state == "running" else MUTED)
                rows.append(t)
                ns.append(sub.n)
        self._tray_rows, self._tray_ns = rows, ns
        self.draw_bar()

    def where_text(self) -> str:
        """Working folder plus what this AUTOGOD is: version, seat and model, pool or direct, context room, memory folder."""
        s: Stats = self.agent.stats
        seat = self.agent.seat
        st = self.client.state.get(seat.id)
        n_ctx = s.n_ctx or (st.n_ctx if st else 0)
        used = s.ctx_used or (self.agent.ctx_guess() if self.agent.session.messages else 0)
        lines = [f"Working folder: {self.cwd}",
                 f"AUTOGOD: v{__version__}",
                 f"Seat: {seat.id} ({seat.label}), model {(s.model or (st.model if st else '')) or 'unknown'}",
                 "Route: " + (f"the {seat.provider} CLI, effort {self.cfg.effort}" if seat.provider != "local"
                              else f"through the pool queue (:{POOL_PORT})" if POOL_PORT and f":{POOL_PORT}" in seat.url else f"direct to {seat.url}")]
        if n_ctx:
            lines.append(f"Context: {used:,} used of {n_ctx:,}, {max(0, n_ctx - used):,} tokens left"
                         + ("" if s.ctx_used or not used else " (a guess)"))
        else:
            lines.append("Context: window unknown")
        if s.cost_text:
            lines.append(f"Cost: {s.cost_text} this chat (list price; a plan is not charged it)")
        if s.plan:
            lines.append(s.plan.capitalize())
        lines.append(f"Memory folder: {self.cfg.memory_dir}")
        return "\n".join(lines)

    # -- the chat bar frame (ui/chatbar.py draws it; this feeds it and runs its effects) ------------------------------
    def _bar_info(self) -> chatbar.Info:
        s: Stats = self.agent.stats
        seat = self.agent.seat
        st = self.client.state.get(seat.id)
        n_ctx = s.n_ctx or (st.n_ctx if st else 0)
        hot = False
        if not n_ctx:
            word, fill = "-", 0
        elif not s.ctx_used and self.agent.session.messages:
            pct = min(1.0, self.agent.ctx_guess() / n_ctx)       # no reply has counted it yet (turn start, after a compact
            word, fill = f"~{pct * 100:.0f}%", min(chatbar.CELLS, round(pct * chatbar.CELLS))   # or resume): a guess, marked ~
        else:
            pct = s.ctx_used / n_ctx
            word, fill = f"{pct * 100:.0f}%", min(chatbar.CELLS, round(pct * chatbar.CELLS))
            hot = pct >= (self.cfg.context_warn or 0.75)
        alert = st.status if st and st.status in chatbar.ALERT_WORDS else ""
        # the bar's word is the seat, in that brain's own colour (Jack, 2026-11-15: shift+tab picks the brain,
        # no efforts any more; 2026-11-16: a colour each, so the switch reads without having to read the word)
        # a cloud model: its provider's colour and the cloud mark, as in /model (Jack, 2026-11-18: "i dont see any colors")
        label, ink = seat.label.upper(), SEAT_INK.get(seat.id, INK)
        if seat.provider != "local":
            label, ink = f"{label} {CLOUD}", BRAND.get(seat.provider, ink)
        return chatbar.Info(label, ink, alert, word, fill, hot,
                            sum(1 for j in self.agent.jobs.running() if j.notify), self.agent.incognito,
                            self.agent.session.title)

    def _bar_anim(self, Wt: int, label_len: int) -> chatbar.Anim:
        f = self.motion.frame
        fx = self.barfx
        foc = self.focused
        base = ACCENT if isinstance(foc, PromptInput) else BOX_EDGE
        if self.motion.tier == "off":
            return chatbar.Anim(base)
        return chatbar.Anim(base, fx.flashing(), fx.typed(label_len))

    def _bar_live(self) -> bool:
        """Does anything on the bar still move? (Idle and calm: nothing animates, the tick job drops itself.)"""
        if self.motion.tier == "off":
            return False
        return bool(self.barfx.flashing() or self.barfx.typing())

    def bar_flash(self) -> None:
        """One flash of the frame (a send, a seat switch)."""
        self.barfx.flash()
        self.draw_bar()

    def sync_dark(self) -> None:
        """The smoke follows the chat: darker while it is incognito (wallpaper.set_dark), repainted once on a change."""
        if set_dark(self.agent.incognito):
            self.screen.refresh(repaint=True)

    def draw_bar(self) -> None:
        """The chat bar's box. Redrawn only when something it shows changed; wakes the tick job while
        anything moves (flash, typing)."""
        found = self.query("#bar-front")
        if not found:
            return
        front = found.first(BarLine)
        Wt = front.size.width or max(10, self.size.width - 2 * (smoke.bar_cols(self.query_one("#left").size.width) + 1))
        info = self._bar_info()
        self.sync_dark()                  # every chat change redraws the bar, so the smoke follows here
        a = self._bar_anim(Wt, len(info.label))
        rows = max(1, self.query_one("#prompt", PromptInput).size.height)
        trows = self._tray_rows
        key = (Wt, rows, info, a, tuple(t.markup for t in trows))
        if key != self._bar_key:
            self._bar_key = key
            bar = chatbar.draw(Wt, info, a, rows, hang=bool(trows))
            for i, t in (("#bar-front", bar.front), ("#bar-l", bar.left), ("#bar-r", bar.right),
                         ("#bar-bot", bar.bot)):
                self.query_one(i, BarLine).put(t)
            for i in ("#bar-l", "#bar-r"):
                self.query_one(i, BarLine).styles.height = rows
            tray = self.query_one("#tray", Static)
            tray.update(chatbar.tray(Wt, trows, a) if trows else "")
            tray.display = bool(trows)
        if "bar" not in self.motion.jobs and self._bar_live():
            self.motion.add("bar", self._bar_job)

    def _bar_job(self, frame):
        if self.motion.tier == "lite" and frame % 2:      # streaming or slow frames: half rate
            return True
        live = self._bar_live()
        self.draw_bar()               # the last call after it stops draws the calm frame
        return live

    def input_label(self) -> None:
        """Redraw what the state feeds: the chat bar (seat, context meter) and the plan strip over it."""
        self.draw_brief()             # ends in draw_bar: one bar draw a keystroke, not two

    # -- live plan checklist (the strip over the chat bar) -----------
    def todo(self, steps: list[dict]) -> None:
        self.steps = [dict(s) for s in steps]
        self.todo_live = True
        self.draw_brief()
        self.tg_plan_started([s["text"] for s in steps])

    def seed_plan(self, plan: str) -> None:
        """No todo call yet: start the checklist from the numbered lines of his <plan>."""
        import re
        lines = [re.sub(r"^\s*(\d+[.)]|[-*])\s*", "", ln).strip() for ln in plan.split("\n") if ln.strip()]
        lines = [ln for ln in lines if ln]
        if lines and not self.steps:
            self.steps = [{"text": ln, "status": "pending"} for ln in lines[:12]]
            self.draw_brief()
        self.tg_plan_started(lines)

    def agents_changed(self) -> None:
        """Hook: a subagent started, moved on, or ended."""
        try:
            self.draw_agents()
        except Exception:
            pass

    def _agents_tick(self) -> None:
        if self.agent.agents.subs:       # the clock, and an ended agent's line leaving after its 30 s
            self.draw_agents()

    def draw_agents(self) -> None:
        """The subagents live in the tray under the chat bar, with the plan (draw_brief)."""
        self.draw_brief()

    def draw_perm(self) -> None:
        """The line under the chat bar: git's branch and changes. No permission mode: there is one permission
        (danger.py) and it never shows."""
        found = self.query("#perm")
        if not found:
            return
        t = Text(no_wrap=True)
        if self.git_info:
            t.append(f"git: {self.git_info}", style=MUTED)
        w = found.first(Static)
        w.update(t)
        # Nothing to say: drop the row instead of keeping an empty one, so the chat bar sits on the window's last
        # line (#inrow is bottom-aligned, so this row was all that held it up). The row comes back on its own when
        # there is a branch, and the subagent rows push the bar up the same way (Jack, 2026-11-15).
        w.display = bool(self.git_info)

    async def refresh_git(self) -> None:
        """The branch and how many files are changed, for the line under the bar; nothing outside a git repo."""
        import subprocess

        def run(*args: str) -> str:
            r = subprocess.run(["git", "-C", str(self.cwd), *args], capture_output=True, text=True, timeout=4,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return r.stdout if r.returncode == 0 else ""
        try:
            branch = (await asyncio.to_thread(run, "rev-parse", "--abbrev-ref", "HEAD")).strip()
            changed = len((await asyncio.to_thread(run, "status", "--porcelain")).splitlines()) if branch else 0
        except (OSError, subprocess.SubprocessError):
            branch, changed = "", 0
        info = f"{branch} · {changed} changed" if branch and changed else branch
        if info != self.git_info:
            self.git_info = info
            self.draw_perm()
