"""Headless design shots against the real default seat (`autogod-code --shot DIR`).

Runs one real turn in the current folder: shoots the approval prompt, approves it for the session,
shoots the finished conversation with the stats panel, then the / menu open.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .prompt import PromptInput


async def shots(out: str) -> None:
    from .app import CodeApp
    from .screens import ApproveScreen

    d = Path(out).resolve()
    d.mkdir(parents=True, exist_ok=True)
    app = CodeApp(shot=True)
    async with app.run_test(size=(150, 44)) as pilot:
        await app.probe_all()
        await pilot.pause()
        await pilot.click("#prompt")
        cast("PromptInput", app.query_one("#prompt")).value = ("Make notes.md with a three-line todo list for this folder, then change "
                                          "the second item to 'ship it', then run a command that counts its lines.")
        await pilot.press("enter")
        shot_approve = False
        for _ in range(1200):  # up to ~2 minutes
            await asyncio.sleep(0.1)
            if isinstance(app.screen, ApproveScreen):
                if not shot_approve:
                    await pilot.pause()
                    app.save_screenshot(str(d / "approve.svg"))
                    shot_approve = True
                await pilot.press("a")
            elif not app.busy and app.agent.stats.requests:
                break
        await pilot.pause(0.5)
        app.save_screenshot(str(d / "main.svg"))
        await pilot.click("#prompt")
        await pilot.press("/")
        await pilot.pause(0.3)
        app.save_screenshot(str(d / "menu.svg"))
    print("saved", ", ".join(str(d / n) for n in ("approve.svg", "main.svg", "menu.svg")))
