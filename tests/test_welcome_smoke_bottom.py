from types import SimpleNamespace

import numpy as np
import pytest
from textual.geometry import Region, Size

from autogod_code import smoke, tendrils, wallpaper


@pytest.mark.parametrize("width,height", [(150, 44), (80, 24), (40, 30)])
@pytest.mark.parametrize("composer_rows", [4, 10])
def test_welcome_smoke_reaches_bottom_under_composer(monkeypatch, width, height, composer_rows):
    field = ([" " * width for _ in range(height)], [bytes(width) for _ in range(height)])
    # A visible tendril at the canvas floor must reach the window floor, even as the input grows.
    density = np.zeros((smoke.N_FRAMES, tendrils.CANVAS_H, tendrils.CANVAS_W), np.float32)
    density[:, -1, -1] = 0.5
    monkeypatch.setattr(tendrils, "_LAYER", tendrils.Layer(density))
    monkeypatch.setattr(tendrils, "STATE", {"fade": 1.0})
    monkeypatch.setattr(tendrils, "_OUT", {})
    monkeypatch.setattr(wallpaper, "STARS", {"on": False})
    monkeypatch.setattr(smoke, "field", lambda *args: field)
    banner = SimpleNamespace(id="banner", display=True, outer_size=Size(width, 8))
    composer = SimpleNamespace(id="inrow", display=True, region=Region(0, height - composer_rows, width, composer_rows))
    anchor = SimpleNamespace(region=Region(0, 0, width, height), children=[banner, composer], app=None)

    chars, _ = wallpaper.smoke_field(anchor)

    assert chars[-1][-1] != " "
    assert all(row == " " * width for row in field[0])  # shared side-smoke field stays untouched


def test_welcome_smoke_runs_under_the_chat_bar_to_the_floor(tmp_path, monkeypatch):
    """The plume runs down under the bar to the window floor: the bar sits on top, solid (no smoke in the prompt row),
    the status line carries smoke on the empty new chat, and a chat that has begun has none.

    The status line only exists when it has something to say (v1.86.1: an empty one used to hold the chat bar off
    the window's last line), so the test gives it a branch first."""
    import asyncio

    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: full\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    from autogod_code.ui.app import CodeApp

    ramp = set(smoke.RAMP)

    def smoke_in(app, *ids: str) -> int:
        n = 0
        for wid in ids:
            w = app.query_one("#" + wid)
            for frame in range(0, smoke.N_FRAMES, 4):
                smoke.set_frame(frame)
                n += sum(ch in ramp for ch in w.render_line(0).text)
        return n

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(150, 44)) as pilot:
            for _ in range(150):                       # the canvas is built (or loaded) in a thread, then fades in
                await pilot.pause(0.1)
                if tendrils.ready() and tendrils.STATE["fade"] > 0.99:
                    break
            app.git_info = "master"                    # the status line shows only when it has something to say
            app.draw_perm()
            await pilot.pause(0.2)
            in_bar, floor = smoke_in(app, "prompt", "pmark"), smoke_in(app, "perm")
            assert "┏━" in app.query_one("#bar-front").render_line(0).text   # the bar's own border is on top
            app._sent = True                           # the first message
            app.sync_newchat()
            for _ in range(60):
                await pilot.pause(0.1)
                if tendrils.STATE["fade"] <= 0.004:
                    break
            return in_bar, floor, smoke_in(app, "perm")

    in_bar, floor, after = asyncio.run(run())
    assert in_bar == 0                            # the bar is solid: the smoke goes under it, not through it
    assert floor - after > 20                     # smoke on the bottom row while fresh; only the status line's own punctuation after
