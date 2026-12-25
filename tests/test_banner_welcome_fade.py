"""v1.118.0: the banner is welcome-screen only. v1.192.0: it stays past the first message and fades out once the chat
(which fills from the bottom) grows up to it (letters first, then the rows close), stays gone for that chat, comes
back the same way on a new chat, and snaps when effects are off or a chat with messages is opened."""
import asyncio



def _app(tmp_path, monkeypatch, effects="full"):
    (tmp_path / "config.yaml").write_text(
        'default_seat: a\nseats:\n  a:\n    label: "V100 Strata"\n    url: "http://127.0.0.1:9/v1"\n'
        f'effects: {effects}\n')
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.setenv("AUTOGOD_CONFIG", str(tmp_path / "config.yaml"))
    from autogod_code.ui.app import CodeApp
    return CodeApp(shot=True)


def _banner():
    from autogod_code import banner
    return banner


async def _fill(app, pilot, lines=80):
    from textual.widgets import Static
    await app.chat.mount(Static("\n".join(f"line {i}" for i in range(lines))))
    await pilot.pause(0.2)


def test_banner_stays_until_the_chat_reaches_it(tmp_path, monkeypatch):
    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.3)
            bm = _banner()
            b = app.query_one(bm.Banner)
            app._sent = True                      # first message out, chat still short
            app.sync_newchat()
            await _fill(app, pilot, 3)
            for _ in range(int(bm.FADE_S * bm.FPS * 3)):
                b._tick()
            assert b.display and b._show == 1.0 and not app._crowded
            await _fill(app, pilot)               # now it overflows: the logo leaves
            assert app._crowded and b._show_to == 0.0
            for _ in range(int(bm.FADE_S * bm.FPS * 3)):
                b._tick()
            await pilot.pause(0.2)
            assert not b.display and app._crowded  # the chat grew into the room, the logo does not come back
    asyncio.run(run())


def test_banner_fades_out_once_crowded_and_back_on_new_chat(tmp_path, monkeypatch):
    async def run():
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.3)
            bm = _banner()
            b = app.query_one(bm.Banner)
            app.cfg.banner = True                 # the big logo, whatever config the run picked up
            b.fit()
            assert b.display and b._show == 1.0
            full = b.height_now()
            assert full > 1, (b.size, b.screen.size, app.cfg.banner, b._show, b._show_to, b._rows)

            app._sent = True                      # what turn.py does when the first message goes out
            app._crowded = True                   # what transcript.check_crowded does once the chat reaches the logo
            app.sync_newchat()
            assert b.display                      # no zap: still there the moment they hit enter
            seen_mid = False
            for _ in range(int(bm.FADE_S * bm.FPS * 3)):
                b._tick()
                if 0 < b._alpha() < 1:
                    seen_mid = True
                    assert b._rows == full        # the letters fade before the rows move
                if not b.display:
                    break
            assert seen_mid
            assert not b.display and b.height_now() == 0

            app._sent = False                     # a new chat: back again
            app.sync_newchat()
            assert b.display
            for _ in range(int(bm.FADE_S * bm.FPS * 3)):
                b._tick()
            assert b.display and b._show == 1.0 and b.height_now() == full
    asyncio.run(run())


def test_banner_snaps_with_effects_off(tmp_path, monkeypatch):
    async def run():
        app = _app(tmp_path, monkeypatch, effects="off")
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.3)
            bm = _banner()
            b = app.query_one(bm.Banner)
            app._sent = True
            app._crowded = True
            app.sync_newchat()
            if getattr(app.motion, "tier", "full") == "off":
                assert not b.display and b.height_now() == 0
    asyncio.run(run())


def test_banner_starts_hidden_on_a_chat_that_has_begun():
    b = _banner().Banner()
    b.set_fresh(False)                            # unmounted / first sync: no fade, straight there
    assert b._show == 0 and b.height_now() == 0
