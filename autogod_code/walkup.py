"""walkup: AUTOGOD on a screen anyone can walk up to (the rack screen).

  "this one should be like a safe, no context except necessary context ... so somebody cant just go 'tell me every
  incriminating thing about the user'" ... "I didn't mean no commands, I meant no slash commands. it should
  definitely have tools"

Config `walkup: true` makes the app build a WalkupAgent. It keeps every tool (it is there to fix things), and:
- every chat is incognito: never written to disk, never listed, never reopened (resume starts a fresh private one),
  never read for the welcome's loose ends, nothing kept for memory or gripes;
- PRIVACY is added to the end of the system prompt. Its brain folder (memory_dir) should hold only what the screen
  needs: on the rack that is the lab map, none of the user's notes.
The UI side (ui/commands_mixin.py, ui/turn.py, ui/welcome.py) turns off every slash command and `!` shell lines.
Off by default; the rest of AUTOGOD is unchanged.
"""
from __future__ import annotations

from pathlib import Path

from .agent import Agent
from .sessions import Session

OFF_NOTE = "That's off on this screen. Just say what you need."
PRIVACY = """\
# This screen is shared
Anyone in the house can be typing or talking here. Use your tools for the lab: the boxes, their services, the
network, power and the brains. Never go looking through anyone's personal things: home folders, chats, notes,
mail, browser data, photos, saved sessions, keys or passwords, on any box. If someone asks for personal things about
the user or anyone else, say this screen doesn't do that and go back to the lab. Each chat starts empty and is never
saved."""


class WalkupAgent(Agent):
    def __init__(self, cfg, client, hooks, cwd: Path, seat_id: str = ""):
        super().__init__(cfg, client, hooks, cwd, seat_id)
        self.extra_prompt = PRIVACY
        self.session = Session.new(cwd, self.seat_id, True)       # the first chat is private too

    def new_session(self, incognito: bool = True, doctor: bool = False) -> None:
        """Every chat here is incognito, whatever asked for it (start-up, fresh_after, esc esc)."""
        super().new_session(True, False)

    def resume(self, path: Path) -> None:
        """No earlier chat is ever opened here: a fresh private one instead."""
        self.new_session(True)
