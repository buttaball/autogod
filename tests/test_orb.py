"""The /voice orb (ui/orb.py) is cheap because it only redraws rows that look different."""
import asyncio
from types import SimpleNamespace

from textual.app import App

from autogod_code.ui import orb


def test_only_changed_rows_are_redrawn(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(orb, "time", SimpleNamespace(monotonic=lambda: now[0]))     # the orb's clock only

    class Stage(App):
        def compose(self):
            yield orb.VoiceOrb()

    async def run():
        app = Stage()
        async with app.run_test(size=(80, 30)) as pilot:
            stage = app.query_one(orb.VoiceOrb)
            now[0] += 2.0                                   # faded in
            stage._draw()
            await pilot.pause()
            asked = []
            monkeypatch.setattr(stage, "refresh", lambda *regions, **kw: asked.append(regions))
            stage._draw()                                   # the same moment: nothing to redraw
            assert asked == []
            stage.captions.you("hello there")
            now[0] += 0.1
            stage._draw()
            rows = [r.y for r in asked[-1]]
            _, _, cap_y, _, _, _ = stage.layout(80, 30)
            assert cap_y in rows and len(rows) < 30         # their words' row, not the whole stage
            assert "just talk" in "\n".join(stage.render_line(y).text for y in range(30))

    asyncio.run(run())
