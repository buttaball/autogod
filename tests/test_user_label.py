"""Their own bubbles carry config.yaml's `name` (loose end 9f5c4beb: a family member's config said `name: Sam` and
their bubbles still said the user). No name = YOU. The desktop app's page takes the same name for its bubbles and greeting."""
import asyncio

import pytest


def _home(tmp_path, monkeypatch, name=None):
    extra = f"name: {name}\n" if name is not None else ""
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\neffects: off\n'
        + extra)
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    from autogod_code import config
    monkeypatch.setattr(config, "CONFIG", tmp_path / "config.yaml")   # worked out at import: point it here too


def test_user_label_is_the_name_in_capitals_or_you():
    from autogod_code.ui.widgets import user_label
    assert user_label("Sam") == "SAM"
    assert user_label("  Mary   Ann ") == "MARY ANN"
    assert user_label("") == "YOU"
    assert user_label(None) == "YOU"


def test_user_msg_label_says_no_name_but_the_one_given():
    from autogod_code.ui.widgets import UserMsg
    assert "SAM" in UserMsg("hi", who="Sam").bubble.border_title
    assert "the user" not in UserMsg("hi").bubble.border_title
    assert "YOU" in UserMsg("hi").bubble.border_title
    q = UserMsg("hi", queued=True, who="Sam").bubble.border_title
    assert "SAM  (queued)" in q
    assert "MORGAN" in UserMsg("hi", who="Morgan").bubble.border_title


def _labels(app):
    from autogod_code.ui.widgets import UserMsg
    return [str(m.bubble.border_title) for m in app.query(UserMsg)]


def _run_app(tmp_path, monkeypatch, name):
    _home(tmp_path, monkeypatch, name)
    from autogod_code.ui.app import CodeApp
    out = {}

    async def run():
        app = CodeApp(shot=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)

            async def forever(text, files):
                await asyncio.sleep(60)
            monkeypatch.setattr(app.agent, "turn", forever)
            box = app.query_one("#prompt")
            box.focus()
            box.value = "first"
            await pilot.press("enter")            # a turn starts: their bubble
            await pilot.pause(0.2)
            assert app.busy
            box.value = "also this"
            await pilot.press("enter")            # mid-turn: into the inbox, then "seen"
            await pilot.pause(0.1)
            out["sent"] = _labels(app)
            app.inbox_taken()
            await pilot.pause(0.05)
            out["seen"] = _labels(app)
            app.action_interrupt()
            await pilot.pause(0.2)
    asyncio.run(run())
    return out


def test_sams_bubbles_say_sam(tmp_path, monkeypatch):
    out = _run_app(tmp_path, monkeypatch, "Sam")
    assert out["sent"] and all("SAM" in t and "the user" not in t for t in out["sent"]), out
    assert any("SAM · seen" in t for t in out["seen"]), out


def test_no_name_bubbles_say_you(tmp_path, monkeypatch):
    out = _run_app(tmp_path, monkeypatch, None)
    assert out["sent"] and all("YOU" in t and "the user" not in t for t in out["sent"]), out
    assert any("YOU · seen" in t for t in out["seen"]), out


def test_desktop_app_display_is_the_pcs_name(monkeypatch):
    auth = pytest.importorskip("autogod_code.web.auth", reason="the desktop app's web side is not in this tree")
    monkeypatch.setattr(auth, "DESKTOP", "launch-token")
    monkeypatch.setattr(auth, "users", lambda: {})
    monkeypatch.setattr(auth, "DESKTOP_NAME", "Sam")
    assert auth.check("launch-token", "local")["display"] == "Sam"
    monkeypatch.setattr(auth, "DESKTOP_NAME", "")
    assert auth.check("launch-token", "local")["display"] == "you"       # was "the user" on every PC with no profile
    monkeypatch.setattr(auth, "users", lambda: {auth.OWNER_NAME: {"display": "the user"}})
    assert auth.check("launch-token", "local")["display"] == "the user"
    assert auth.check("wrong", "local") is None
