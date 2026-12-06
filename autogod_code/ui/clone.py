"""The [+] in the window's top right corner: another AUTOGOD in a new terminal window, same folder, fresh chat
(spawn.py). Barely there until the mouse is on it, like the version line (Jack, 2026-11-20: "really
inconspicuously")."""

from __future__ import annotations

from typing import TYPE_CHECKING

from rich.text import Text
from textual.widgets import Static

from ..theme import recolour as T
from .widgets import ACCENT, CARD, HOVER, WHITE

if TYPE_CHECKING:
    from .app import CodeApp


class CloneButton(Static):
    if TYPE_CHECKING:
        app: CodeApp
    ALLOW_SELECT = False
    DEFAULT_CSS = f"""
    CloneButton {{ layer: top; position: absolute; width: 3; height: 1; background: transparent; color: {T('#3a454f')};
                   text-style: bold; }}
    CloneButton:hover {{ color: {WHITE}; background: {HOVER}; }}
    CloneButton.-press {{ color: {CARD}; background: {ACCENT}; }}
    """

    def __init__(self, **kw) -> None:
        super().__init__(Text(" + "), **kw)
        self.tooltip = "New AUTOGOD window"

    def place(self, width: int) -> None:
        """Top right corner of the screen."""
        at = (max(0, width - 3), 0)
        if tuple(self.styles.offset) != at:
            self.styles.offset = at

    def on_click(self, event) -> None:
        event.stop()
        self.add_class("-press")
        self.set_timer(0.14, lambda: self.remove_class("-press"))
        from .. import spawn
        try:
            spawn.new_window(self.app.cwd)
        except (OSError, RuntimeError) as e:
            self.app.notify(f"Couldn't open a new window: {e}", severity="error", timeout=6)
