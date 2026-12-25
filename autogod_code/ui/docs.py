"""The built-in AUTOGOD manual (guides/autogod/*.md): the page list and each page's text. The app's DOCS panel
(web/panels/home.py) reads them."""
from __future__ import annotations

from pathlib import Path


MANUAL = Path(__file__).resolve().parent.parent / "guides" / "autogod"

# (page, the problem it answers, what is in it): the outline, in the order someone new would want them
PAGES = (
    ("index", "What is AUTOGOD?", "start here"),
    ("screen", "What's this on my screen?", "chat bar, tray, the app"),
    ("keys", "A key or click isn't doing what I expect", "keyboard and mouse"),
    ("commands", "What can I type?", "every slash command"),
    ("how-it-shows-its-work", "I can't tell what it's doing", "update lines, the live line, Done"),
    ("brains-and-settings", "Switch the model or change a setting", "brains, config.yaml, approvals"),
    ("subagents", "What are the helpers doing?", "subagents and their limits"),
    ("tips", "How do I get better results?", "working well with it"),
    ("obsidian-and-calendar", "Set up Obsidian and my calendar", "install, the vault, calendars"),
)


def body(page: str) -> str:
    """The page's markdown without its front matter. Raises OSError when it is missing."""
    text = (MANUAL / f"{page}.md").read_text(encoding="utf-8")
    if text.startswith("---"):
        parts = text.split("---", 2)
        text = parts[2] if len(parts) == 3 else text
    return text.strip() + "\n"
