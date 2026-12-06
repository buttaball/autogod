import asyncio
import importlib
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest


def test_markdown_has_four_sections():
    from autogod_code.ui.welcome_family import sections
    s = sections()
    assert [t for t, _ in s] == ["What this is", "How to use it", "The rules", "Sign"]
    assert "extremely powerful tool" in s[2][1] and "Use it responsibly" in s[2][1]
    assert all(b for _, b in s)


def test_stress_phrases_are_bold():
    from autogod_code.ui.welcome_family import body_text, sections
    t = body_text(sections()[2][1])
    bold = {t.plain[sp.start:sp.end] for sp in t.spans if "bold" in str(sp.style)}
    assert "extremely powerful tool" in bold and "Use it responsibly" in bold


class Pool:
    def __init__(self):
        self.agree = (200, {"ok": True})
        self.me = (200, {"rules_version": 7})
        self.seen = []
        pool = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body):
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                pool.seen.append(("GET", self.path, None))
                self._send(*pool.me)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                pool.seen.append(("POST", self.path, json.loads(self.rfile.read(n))))
                self._send(*pool.agree)

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


@pytest.fixture
def env(tmp_path, monkeypatch):
    pool = Pool()
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.delenv("AUTOGOD_CONFIG", raising=False)
    from autogod_code import config, family
    config = importlib.reload(config)
    family = importlib.reload(family)
    config.ensure_home()
    config.CONFIG.write_text(f"default_seat: pool\nseats:\n  pool:\n    label: Pool\n    url: {pool.url}/v1\nfamily: true\n",
                             encoding="utf-8", newline="")
    config.write_key("pool", "k-test")
    family.STATE.update(signed=False, rules_version=3)
    yield pool, config, family, config.load(), tmp_path
    pool.srv.shutdown()
    monkeypatch.undo()
    importlib.reload(config)
    importlib.reload(family)


def test_agree_ok_writes_agreement(env):
    pool, config, family, cfg, home = env
    assert family.needs_signing(cfg)
    assert family.agree(cfg, "  Sam   Rivera ") == (True, "")
    assert pool.seen == [("POST", "/pool/agree", {"name": "Sam Rivera", "rules_version": 3})]
    rec = json.loads((home / "agreement.json").read_text(encoding="utf-8"))
    assert rec["name"] == "Sam Rivera" and rec["rules_version"] == 3 and rec["at"]
    assert not family.needs_signing(cfg)


def test_agree_400_says_plain_words(env):
    pool, config, family, cfg, home = env
    pool.agree = (400, {"error": "type your full name"})
    ok, words = family.agree(cfg, "Sam")
    assert not ok and "full name" in words
    assert not (home / "agreement.json").exists() and family.needs_signing(cfg)


def test_agree_409_refetches_rules_version(env):
    pool, config, family, cfg, home = env
    pool.agree = (409, {"error": "rules changed", "rules_version": 5})
    pool.me = (200, {"rules_version": 6})
    ok, words = family.agree(cfg, "Sam Rivera")
    assert not ok and "rules just changed" in words
    assert ("GET", "/pool/me", None) in pool.seen
    assert family.STATE["rules_version"] == 6
    assert not (home / "agreement.json").exists()


def test_agree_empty_name_never_posts(env):
    pool, config, family, cfg, home = env
    assert family.agree(cfg, "   ")[0] is False and pool.seen == []


def test_startup_records_pool_state(env, monkeypatch):
    pool, config, family, cfg, home = env
    monkeypatch.setattr(family, "update", lambda *a, **k: False)
    pool.me = (200, {"role": "family", "signed": False, "rules_version": 4})
    assert family.startup(cfg) is None
    assert family.STATE == {"signed": False, "rules_version": 4}
    pool.me = (200, {"role": "family", "signed": True, "rules_version": 4})
    family.startup(cfg)
    assert family.STATE["signed"] is True


def test_screen_walks_and_signs(env, monkeypatch):
    pool, config, family, cfg, home = env
    from textual.app import App
    from textual.widgets import Input, Static

    from autogod_code.ui import welcome_family
    from autogod_code.ui.welcome_family import FamilyWelcome

    calls = []

    def fake(c, name):
        calls.append(name)
        return True, ""

    monkeypatch.setattr(welcome_family.family, "agree", fake)
    got = []

    class Host(App):
        def on_mount(self):
            self.push_screen(FamilyWelcome(cfg, sign=True), got.append)

    async def go():
        app = Host()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            scr = app.screen
            assert "What this is" .upper() in str(scr.query_one("#wtitle", Static).render())
            assert "extremely powerful" in str(scr.query_one("#wbody", Static).render())
            await pilot.press("escape")
            assert app.screen is scr                       # signing cannot be skipped
            for _ in range(3):
                await pilot.press("enter")
                await pilot.pause()
            assert scr.page == 3 and scr.query_one("#wname", Input).display
            await pilot.press("enter")                     # empty name
            await pilot.pause()
            assert "full name" in str(scr.query_one("#werr", Static).render()) and not calls and not got
            await pilot.press("S", "a", "m", " ", "R", "enter")
            await pilot.pause()
            await pilot.pause()
            assert calls == ["Sam R"] and got == [True]

    asyncio.run(go())


def test_readonly_guide_closes_on_escape(env):
    pool, config, family, cfg, home = env
    from textual.app import App

    from autogod_code.ui.welcome_family import FamilyWelcome

    got = []

    class Host(App):
        def on_mount(self):
            self.push_screen(FamilyWelcome(cfg, sign=False), got.append)

    async def go():
        app = Host()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert len(app.screen.pages) == 3
            await pilot.press("right", "right")
            await pilot.press("escape")
            await pilot.pause()
            assert got == [False]

    asyncio.run(go())
