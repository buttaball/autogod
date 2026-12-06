"""v1.118.0: the banner is welcome-screen only. It fades out with the first message (letters first, then the rows
close), comes back the same way on a new chat, and snaps when effects are off or a chat with messages is opened."""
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


def test_banner_fades_out_on_first_message_and_back_on_new_chat(tmp_path, monkeypatch):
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
            app.sync_newchat()
            assert b.display                      # no zap: still there the moment he hits enter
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
            app.sync_newchat()
            if getattr(app.motion, "tier", "full") == "off":
                assert not b.display and b.height_now() == 0
    asyncio.run(run())


def test_banner_starts_hidden_on_a_chat_that_has_begun():
    b = _banner().Banner()
    b.set_fresh(False)                            # unmounted / first sync: no fade, straight there
    assert b._show == 0 and b.height_now() == 0
