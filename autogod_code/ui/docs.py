"""DOCS: the built-in AUTOGOD manual (guides/autogod/*.md) in a reader laid out like Google Docs: an outline down the
left, the page in the middle on its own sheet, scrolled (Jack, 2026-11-18: "a button in one of these widgets on the
home screen. It pops up the docs tab where you can scroll through it in a Google Docs layout and pick docs based on
what issue you're having"). Opened from HOME's ¶ DOCS. Read-only.

The outline names each page by the problem it answers, not by its file name. up/down or a click picks one, the page
scrolls with the wheel or page up/down, esc closes.
"""
from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Markdown, OptionList, Static
from textual.widgets.option_list import Option

from .widgets import ACCENT, BG, BOX_EDGE, DIM, INK, MUTED, WHITE

MANUAL = Path(__file__).resolve().parent.parent / "guides" / "autogod"
SHEET = 88               # the page's width, like a sheet of paper on a wide screen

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


class DocsScreen(ModalScreen):
    DEFAULT_CSS = f"""
    DocsScreen {{ align: center middle; background: #000000 60%; }}
    #docs-box {{ width: 96%; height: 94%; border: heavy {ACCENT}; background: {BG}; }}
    #docs-head {{ height: 1; padding: 0 2; color: {WHITE}; text-style: bold italic; background: {BG}; }}
    #docs-main {{ height: 1fr; }}
    #docs-outline {{ width: 40; height: 1fr; border: none; border-right: solid {BOX_EDGE}; background: {BG};
                     padding: 1 1; }}
    #docs-outline > .option-list--option-highlighted {{ background: {ACCENT} 30%; color: {WHITE}; text-style: bold; }}
    #docs-desk {{ width: 1fr; height: 1fr; align-horizontal: center; background: #0a0d10; padding: 1 2; }}
    #docs-sheet {{ width: {SHEET}; max-width: 100%; height: auto; padding: 1 4; background: {BG};
                   border: round {BOX_EDGE}; }}
    #docs-sheet Markdown {{ background: {BG}; color: {INK}; margin: 0; padding: 0; }}
    #docs-sheet MarkdownH1 {{ color: {WHITE}; background: {BG}; text-style: bold italic; content-align: left middle;
                             border-bottom: solid {BOX_EDGE}; margin: 0 0 1 0; padding: 0; }}
    #docs-sheet MarkdownH2, #docs-sheet MarkdownH3 {{ color: {WHITE}; background: {BG}; text-style: bold;
                                                       margin: 1 0 0 0; }}
    #docs-sheet .code_inline {{ color: {WHITE}; background: #1b2229; text-style: bold; }}   /* never amber */
    #docs-foot {{ height: 1; padding: 0 2; color: {DIM}; }}
    DocsScreen.-narrow #docs-outline {{ width: 26; }}
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "close", "close"), Binding("pageup", "scroll(-1)", show=False),
        Binding("pagedown", "scroll(1)", show=False)]

    def __init__(self, page: str = "") -> None:
        super().__init__()
        self.start = next((i for i, (k, _, _) in enumerate(PAGES) if k == page), 0)

    def compose(self):
        with Vertical(id="docs-box"):
            yield Static(Text("¶ DOCS · the AUTOGOD manual"), id="docs-head")
            with Horizontal(id="docs-main"):
                yield OptionList(*(Option(self._label(i), id=p) for i, (p, _, _) in enumerate(PAGES)),
                                 id="docs-outline")
                with VerticalScroll(id="docs-desk"):
                    with Vertical(id="docs-sheet"):
                        yield Markdown("", id="docs-md")
            yield Static(Text("↑ ↓ pick a page · wheel or page up/down scrolls · esc closes"), id="docs-foot")

    @staticmethod
    def _label(i: int) -> Text:
        _, problem, what = PAGES[i]
        return Text.assemble((problem, f"bold {INK}"), ("\n" + what, MUTED))

    def on_mount(self) -> None:
        outline = self.query_one("#docs-outline", OptionList)
        outline.highlighted = self.start
        outline.focus()
        self.show(PAGES[self.start][0])

    def on_resize(self, e) -> None:
        self.set_class(e.size.width < 110, "-narrow")

    def show(self, page: str) -> None:
        title = next((p for k, p, _ in PAGES if k == page), page)
        try:
            raw = body(page)
            if raw.startswith("# "):                       # its own heading gives way to the problem it answers
                raw = raw.split("\n", 1)[1] if "\n" in raw else ""
            text = f"# {title}\n\n{raw}"
        except OSError as e:
            text = f"# {title}\n\nThis page can't be read: {e}"
        self.query_one("#docs-md", Markdown).update(text)
        self.query_one("#docs-desk", VerticalScroll).scroll_home(animate=False)

    def on_option_list_option_highlighted(self, e: OptionList.OptionHighlighted) -> None:
        if e.option.id:
            self.show(e.option.id)

    def action_scroll(self, d: int) -> None:
        desk = self.query_one("#docs-desk", VerticalScroll)
        (desk.scroll_page_down if d > 0 else desk.scroll_page_up)(animate=False)

    def action_close(self) -> None:
        self.dismiss(None)
