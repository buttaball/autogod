import importlib
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from autogod_code import site


class Pool:
    def __init__(self):
        self.me = (200, {"who": "x", "name": "Sam", "role": "family", "on": True, "god_mode": True, "auto": True,
                         "min_version": "", "message": ""})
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
                pool.seen.append(("GET", self.path, self.headers.get("Authorization"), None))
                self._send(*pool.me)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                pool.seen.append(("POST", self.path, self.headers.get("Authorization"), json.loads(self.rfile.read(n))))
                self._send(202, {"role": "pending"})

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


@pytest.fixture
def env(tmp_path, monkeypatch):
    pool = Pool()
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.delenv("AUTOGOD_CONFIG", raising=False)
    monkeypatch.delenv("AUTOGOD_FAMILY_REEXEC", raising=False)
    from autogod_code import config, family
    config = importlib.reload(config)
    family = importlib.reload(family)

    def write_cfg(family_on=True, url=None):
        config.ensure_home()
        config.CONFIG.write_text(
            f"default_seat: pool\nseats:\n  pool:\n    label: Pool\n    url: {url or pool.url + '/v1'}\n"
            f"family: {'true' if family_on else 'false'}\n", encoding="utf-8", newline="")
        return config.load()

    monkeypatch.setattr(family, "update", lambda *a, **k: False)
    yield pool, config, family, write_cfg
    pool.srv.shutdown()
    monkeypatch.undo()
    importlib.reload(config)
    importlib.reload(family)


def key(config):
    config.write_key("pool", "k-test")


def test_join_writes_key_and_posts(env, capsys):
    pool, config, family, write_cfg = env
    write_cfg()
    assert not config.key_path("pool").exists()
    assert family.join("Sam") == 0
    k = config.key_path("pool").read_text(encoding="utf-8")
    assert len(k) >= 40
    out = capsys.readouterr().out
    assert f"Asked to join. {site.POOL_OWNER} approves it on their side." in out and k not in out
    method, path, auth, body = pool.seen[0]
    assert (method, path, auth) == ("POST", "/pool/join", "Bearer " + k)
    assert body["name"] == "Sam" and body["device"]


def test_join_keeps_existing_key(env):
    pool, config, family, write_cfg = env
    write_cfg()
    key(config)
    family.join("Sam")
    assert config.key_path("pool").read_text(encoding="utf-8") == "k-test"
    assert pool.seen[0][2] == "Bearer k-test"


def test_pending_exits(env, capsys):
    pool, config, family, write_cfg = env
    cfg = write_cfg()
    key(config)
    pool.me = (200, {"role": "pending"})
    assert family.startup(cfg) == 0
    assert f"Waiting for {site.POOL_OWNER} to approve this computer." in capsys.readouterr().out


def test_turned_off_exits_with_message(env, capsys):
    pool, config, family, write_cfg = env
    cfg = write_cfg()
    key(config)
    pool.me = (403, {"error": "turned off", "message": "Back on Friday."})
    assert family.startup(cfg) == 0
    out = capsys.readouterr().out
    assert "AUTOGOD is turned off on this computer." in out and "Back on Friday." in out


def test_unknown_key_exits(env, capsys):
    pool, config, family, write_cfg = env
    cfg = write_cfg()
    key(config)
    pool.me = (403, {"error": "unknown key"})
    assert family.startup(cfg) == 0
    assert "This computer isn't joined. Run: autogod-code join --name <your name>" in capsys.readouterr().out


def test_no_key_file_says_not_joined(env, capsys):
    pool, config, family, write_cfg = env
    cfg = write_cfg()
    assert family.startup(cfg) == 0
    assert "isn't joined" in capsys.readouterr().out and pool.seen == []


def test_pool_god_mode_is_ignored_and_config_untouched(env):
    pool, config, family, write_cfg = env      # the pool may still send god_mode: GOD MODE is gone, nothing reads it
    cfg = write_cfg()
    key(config)
    before = config.CONFIG.read_text(encoding="utf-8")
    assert family.startup(cfg) is None
    assert not hasattr(cfg, "god_mode") and not hasattr(config.load(), "god_mode")
    assert pool.seen[0][:3] == ("GET", "/pool/me", "Bearer k-test")
    assert config.CONFIG.read_text(encoding="utf-8") == before


def test_min_version_too_high_stops(env, capsys):
    pool, config, family, write_cfg = env
    cfg = write_cfg()
    key(config)
    pool.me = (200, {"role": "family", "min_version": "99.0.0"})
    assert family.startup(cfg) == 0
    assert "99.0.0" in capsys.readouterr().out


def test_offline_continues(env, capsys):
    pool, config, family, write_cfg = env
    cfg = write_cfg(url="http://127.0.0.1:9/v1")
    key(config)
    assert family.startup(cfg) is None
    assert "Can't reach" in capsys.readouterr().out


def test_family_false_does_nothing(env, monkeypatch, capsys):
    pool, config, family, write_cfg = env
    cfg = write_cfg(family_on=False)
    key(config)
    called = []
    monkeypatch.setattr(family, "update", lambda *a, **k: called.append(1))
    assert family.startup(cfg) is None
    assert pool.seen == [] and not called and capsys.readouterr().out == ""


def test_update_triggers_one_reexec(env, monkeypatch):
    pool, config, family, write_cfg = env
    cfg = write_cfg()
    key(config)
    calls = []
    monkeypatch.setattr(family, "update", lambda *a, **k: True)
    monkeypatch.setattr(family.updater, "reexec", lambda: calls.append(1))
    family.startup(cfg)
    assert calls == [1] and family.os.environ.get(family.REEXEC_ENV) == "1"
    calls.clear()
    family.startup(cfg)                       # the guard is set: no second restart
    assert calls == []
    monkeypatch.delenv("AUTOGOD_FAMILY_REEXEC", raising=False)
