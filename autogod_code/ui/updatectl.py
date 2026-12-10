"""The update button and /update: the version check at start, running update_command, restarting (updater.py)."""
from __future__ import annotations

import asyncio
import os
from typing import TYPE_CHECKING

from .. import __version__, site, updater
from .screens import Confirm

if TYPE_CHECKING:
    from .app import CodeApp


class UpdateCtl:
    """Owns the update state so the app holds one `update`. Built in CodeApp.__init__; start() on mount runs the version check."""
    def __init__(self, app: CodeApp):
        self.app = app
        self.state = updater.UpdateState()        # the update button; the version id is read in a worker

    def start(self) -> None:
        self.app.run_worker(self._version_job(), group="version", exit_on_error=False)

    async def _version_job(self) -> None:
        """At start, in a worker: the local version id, then (when an update_command is set) one check for a newer one.
        Nothing here can block or raise into the UI."""
        st = self.state
        try:
            st.local = await asyncio.to_thread(updater.local_version)
            self.changed()
            if updater.split_command(self.app.cfg.update_command) and updater.split_command(self.app.cfg.update_check_command):
                newest = await asyncio.to_thread(updater.check_newest, self.app.cfg.update_check_command)
                if newest and not updater.same_version(newest, st.local) and st.status == "idle":
                    st.newest, st.status = newest, "ready"
        except Exception as e:
            self.app.notify_once("update-check", f"update check failed: {type(e).__name__}: {e}")
        self.changed()

    def changed(self) -> None:
        """Nothing to repaint: the UPDATES panel went with the Control Center (2026-11-30), and the app owns that
        screen now. The update state itself still drives /update and the chat notes, so the callers stay."""

    def command(self) -> object:
        """config.yaml's update_command, else this build's default (site.py: the installer, on a copy it made)."""
        return self.app.cfg.update_command or site.default_update_command()

    def start_update(self) -> None:
        if not updater.split_command(self.command()):
            self.app.chat_note(site.UPDATE_BY_HAND)
            return
        if self.state.status == "updating":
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
        st.status, st.message, st.newest = "done", "", ""
        self.changed()
        self.app.chat_note(f"Updated: {updater.version_line(__version__, st.local)}. Restart to run it.")
        self.app.push_screen(Confirm("Restart now?", "The new version is on disk. Restarting closes this window and opens it "
                                 "again in the same folder; /resume brings this conversation back."),
                         lambda yes: self.restart_now() if yes else None)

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
