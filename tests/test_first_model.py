"""A stranger's first launch with no model: say what to do, keep looking, connect, and set one up through Ollama."""
import asyncio
import json

import httpx
import pytest

from autogod_code import agreement, firstmodel
from autogod_code.config import LLAMA_URL, OLLAMA_URL, Config, Seat


def _cfg(tmp_path, *seats):
    return Config(seats={s.id: s for s in seats}, default_seat=seats[0].id, memory_dir=tmp_path)


def _http(answer):
    return httpx.AsyncClient(transport=httpx.MockTransport(answer))


def test_only_an_untouched_config_counts(tmp_path):
    stock = Seat("local", "Local", LLAMA_URL)
    assert firstmodel.stock_seat(_cfg(tmp_path, stock)) is stock
    mine = [Seat("local", "Local", "http://gpu-box:8080/v1"), Seat("local", "Local", LLAMA_URL, start_command=("x",)),
            Seat("local", "Local", OLLAMA_URL, model="qwen3:8b")]
    assert all(firstmodel.stock_seat(_cfg(tmp_path, s)) is None for s in mine)
    assert firstmodel.stock_seat(_cfg(tmp_path, stock, Seat("b", "B", OLLAMA_URL))) is None


@pytest.mark.parametrize("up,want", [
    ({}, None),
    ({11434: []}, firstmodel.Found("Ollama", OLLAMA_URL)),
    ({11434: [], 1234: ["m"]}, firstmodel.Found("LM Studio", firstmodel.LM_STUDIO_URL, ("m",))),
    ({11434: ["q"], 8080: ["l"]}, firstmodel.Found("Local", LLAMA_URL, ("l",))),
])
def test_look(up, want):
    def answer(req):
        if req.url.port not in up:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json={"data": [{"id": i} for i in up[req.url.port]] or None})
    assert asyncio.run(firstmodel.look(_http(answer))) == want


def test_look_ignores_something_that_is_not_a_model_server():
    assert asyncio.run(firstmodel.look(_http(lambda r: httpx.Response(200, text="<html>hi</html>")))) is None
    assert asyncio.run(firstmodel.look(_http(lambda r: httpx.Response(200, json=["x"])))) is None


def test_pick_by_memory():
    assert [firstmodel.pick(g)[0] for g in (0, 6, 7.6, 12, 24)] == ["qwen3.5:4b", "qwen3.5:4b", "qwen3.5:9b", "qwen3.5:9b", "qwen3.8:27b"]


def test_pull_reports_progress_then_makes_the_32k_copy():
    sent, said = [], []

    def answer(req):
        sent.append((req.url.path, json.loads(req.content)))
        lines = [{"status": "pulling manifest"}, {"status": "x", "digest": "a", "total": 100, "completed": 50}, {"status": "success"}]
        return httpx.Response(200, text="\n".join(map(json.dumps, lines)))

    async def go():
        http = _http(answer)
        await firstmodel.pull(http, "http://127.0.0.1:11434", "qwen3.5:9b", said.append)
        return await firstmodel.widen(http, "http://127.0.0.1:11434", "qwen3.5:9b")
    assert asyncio.run(go()) == "qwen3.5-32k:9b"
    assert any("50%" in s for s in said)
    assert sent[1] == ("/api/create", {"model": "qwen3.5-32k:9b", "from": "qwen3.5:9b", "parameters": {"num_ctx": 32768}})


def test_a_failed_download_says_why():
    with pytest.raises(RuntimeError, match="no space"):
        asyncio.run(firstmodel.pull(_http(lambda r: httpx.Response(200, text='{"error": "no space left"}')), "http://127.0.0.1:11434", "x", print))


def test_agreed_once_is_not_asked_again(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    monkeypatch.delenv(agreement.AGREED_ENV, raising=False)
    for f in (agreement.sys.stdin, agreement.sys.stdout):
        monkeypatch.setattr(f, "isatty", lambda: True, raising=False)
    asked = []
    monkeypatch.setattr("builtins.input", lambda *a: "Sam Stranger")
    monkeypatch.setattr(agreement, "_choose", lambda col: asked.append(1) or len(asked) > 1)
    monkeypatch.setattr(agreement, "_vt_on", lambda: None)
    assert agreement.gate("1") is False and agreement._signed() is None      # NO keeps nothing
    assert agreement.gate("1") is True and agreement._signed()["name"] == "Sam Stranger"
    monkeypatch.delenv(agreement.AGREED_ENV)
    assert agreement.gate("1") is True and len(asked) == 2                   # the third launch goes straight in
    monkeypatch.setattr(agreement, "RULES_HASH", "new")
    assert agreement._signed() is None                                       # new rules: asked again


def test_the_app_waits_connects_and_sends_what_was_typed(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOGOD_HOME", str(tmp_path))
    cfg_file = tmp_path / "config.yaml"
    from autogod_code import config
    cfg_file.write_text(config.DEFAULT_YAML, encoding="utf-8")
    monkeypatch.setenv("AUTOGOD_CONFIG", str(cfg_file))
    monkeypatch.setattr(config, "CONFIG", cfg_file)
    from autogod_code.llm import SeatState
    from autogod_code.ui import firstmodel as ui
    from autogod_code.ui.app import CodeApp
    from autogod_code.ui.widgets import Notice
    monkeypatch.setattr(ui, "EVERY", 0.05)
    server: list = [None]

    async def look(http):
        return server[0]
    monkeypatch.setattr(firstmodel, "look", look)
    app, sent = CodeApp(), []

    async def probe(seat, key=None):
        st = SeatState("UP", model="qwen3:8b", n_ctx=32768) if "11434" in seat.url else SeatState("DOWN", note="unreachable")
        app.client.state[seat.id] = st
        return st
    monkeypatch.setattr(app.client, "probe", probe)
    monkeypatch.setattr(app, "start_turn", lambda text, files=None: sent.append(text))

    def notes():
        return " ".join(str(n.render()) for n in app.query(Notice))

    async def go():
        async with app.run_test(size=(120, 40)) as p:
            await p.pause(0.6)
            assert "ollama.com" in notes() and "DOWN" not in notes()
            assert app.first_model("hello", [])
            server[0] = firstmodel.Found("Ollama", OLLAMA_URL)
            await p.pause(0.6)
            assert "GET IT" in notes() and "ollama.com" not in notes()       # one card, not a pile
            server[0] = firstmodel.Found("Ollama", OLLAMA_URL, ("qwen3:8b",))
            await p.pause(0.8)
            assert "Connected to Ollama" in notes() and sent == ["hello"]
    asyncio.run(go())
    assert OLLAMA_URL in cfg_file.read_text(encoding="utf-8")
