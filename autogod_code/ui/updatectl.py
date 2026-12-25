"""The update button and /update: the version check at start, running update_command, restarting (updater.py)."""
from __future__ import annotations

import asyncio
import os
import sys
from typing import TYPE_CHECKING

from .. import __version__, site, updater
from .prompt import PromptInput

if TYPE_CHECKING:
    from .app import CodeApp


class UpdateCtl:
    """Owns the update state so the app holds one `update`. Built in CodeApp.__init__; start() on mount runs the version check."""
    def __init__(self, app: CodeApp):
        self.app = app
        self.state = updater.UpdateState()        # the update button; the version id is read in a worker
        self.running = ""                         # the version id this copy started on, so /update knows if anything is new

    def start(self) -> None:
        self.app.run_worker(self._version_job(), group="version", exit_on_error=False)

    async def _version_job(self) -> None:
        """At start, in a worker: the local version id, then (when an update_command is set) one check for a newer one.
        Nothing here can block or raise into the UI."""
        st = self.state
        try:
            st.local = await asyncio.to_thread(updater.local_version)
            self.running = self.running or st.local
            self.changed()
            if updater.split_command(self.app.cfg.update_command) and updater.split_command(self.app.cfg.update_check_command):
                newest = await asyncio.to_thread(updater.check_newest, self.app.cfg.update_check_command)
                if newest and not updater.same_version(newest, st.local) and st.status == "idle":
                    st.newest, st.status = newest, "ready"
        except Exception as e:
            self.app.notify_once("update-check", f"update check failed: {type(e).__name__}: {e}")
        self.changed()

    def changed(self) -> None:
        """Nothing to repaint: the UPDATES panel went with the Control Center, and the app owns that
        screen now. The update state itself still drives /update and the chat notes, so the callers stay."""

    def command(self) -> object:
        """config.yaml's update_command, else this build's default (site.py: the installer, on a copy it made). A
        family copy has neither and follows its branch: /update used to tell them there was nothing to update from."""
        cfg = self.app.cfg
        if cfg.family and not updater.split_command(cfg.update_command):     # what its own start does (family.update)
            return [sys.executable, str(updater.ROOT / "tools" / "update.py"), "--branch", cfg.update_branch]
        return cfg.update_command or site.default_update_command()

    def start_update(self) -> None:
        if not updater.split_command(self.command()):
            self.app.chat_note(site.UPDATE_BY_HAND)
            return
        if self.state.status == "updating":
            return
        if self.state.status == "waiting":        # a second /update: don't wait for the jobs or the draft
            self.restart_now(keep_chat=True)
            return
        self.state.status = "updating"
        self.changed()
        self.app.run_worker(self._update_job(), group="update", exclusive=True, exit_on_error=False)

    async def _update_job(self) -> None:
        st = self.state
        ok, text = await asyncio.to_thread(updater.run_update, self.command())
        if not ok:
            st.status, st.message = "failed", text
            self.changed()
            self.app.chat_note("Update failed: " + text[:400], "warn")
            return
        st.local = await asyncio.to_thread(updater.local_version) or st.local
        st.message, st.newest = "", ""
        if self.running and updater.same_version(self.running, st.local):
            st.status = "idle"
            self.changed()
            self.app.chat_note(f"Already up to date (v{__version__}).")
            return
        # No question here: typing /update was the yes. It only waits for what a restart would lose.
        st.status = "waiting"
        self.changed()
        why = self.waiting_for()
        if why:
            self.app.chat_note(f"Updated. Restarting {why}.")
        while self.waiting_for():
            await asyncio.sleep(0.5)
        self.restart_now(keep_chat=True)

    def waiting_for(self) -> str:
        """What a restart would lose right now, as the end of "Restarting ...", or "" when nothing."""
        if self.app.busy or self.app.queue:
            return "when this reply is done"
        if self.app.agent.jobs.running():
            return "when the background jobs finish (/update again stops them and restarts now)"
        if self.app.query_one("#prompt", PromptInput).value.strip():
            return "once you send or clear what you're typing"
        return ""

    def restart_now(self, keep_chat: bool = False) -> None:
        """Close the screen cleanly; cli.finish() then re-runs the same Python with the same arguments.
        keep_chat: the new process opens this conversation again (AUTOGOD_RESUME, read in on_mount)."""
        if self.app.busy:
            self.app.notify("Busy. esc stops the turn first.")
            return
        self.app.agent.jobs.stop_all()
        path = self.app.agent.session.path
        if keep_chat and path.exists():
            os.environ["AUTOGOD_RESUME"] = str(path)
        self.app.restart_requested = True
        self.app.exit()
