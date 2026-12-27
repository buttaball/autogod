"""Picking a model inside the app when a seat points at Ollama (or any OpenAI-compatible server that lists several
models), and the too-small-window warning said BEFORE the first request instead of one request late (first-run test leftovers). Offline: every server here is an httpx.MockTransport with Ollama's own answers."""
import asyncio
import importlib
import json
from unittest.mock import Mock

import httpx
import pytest

from autogod_code import config
from autogod_code.agent import Agent
from autogod_code.config import Config, Seat
from autogod_code.llm import Client, ServerModel, is_embedding

GB = 1_000_000_000
MODELS = {"object": "list", "data": [{"id": "nomic-embed-text:latest"}, {"id": "qwen3:4b"}, {"id": "qwen3:1.7b"}]}
TAGS = {"models": [{"name": "nomic-embed-text:latest", "size": 274 * 1_000_000, "details": {"parameter_size": "137M"}},
                   {"name": "qwen3:4b", "size": int(2.5 * GB), "details": {"parameter_size": "4.0B"}},
                   {"name": "qwen3:1.7b", "size": int(1.4 * GB), "details": {"parameter_size": "2.0B"}}]}
SHOW = {"nomic-embed-text:latest": {"capabilities": ["embedding"], "model_info": {"nomic-bert.context_length": 2048}},
        "qwen3:4b": {"capabilities": ["completion", "tools", "thinking"], "model_info": {"qwen3.context_length": 40960},
                     "parameters": "stop \"<|im_end|>\"\ntemperature 0.6"},
        "qwen3:1.7b": {"capabilities": ["completion", "tools"], "model_info": {"qwen3.context_length": 40960},
                       "parameters": "num_ctx 32768\nstop \"<|im_end|>\""}}


class FakeOllama:
    """Ollama as it answers: /v1/models, no /props, /api/tags, /api/show, /api/ps, and an empty /api/generate loads
    the model with the server's window (4,096 on a stock install, unless the Modelfile sets num_ctx)."""

    def __init__(self, window: int = 4096, loaded: dict | None = None):
        self.window, self.loaded = window, dict(loaded or {})
        self.calls: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        body = json.loads(request.content or b"{}") if request.method == "POST" else {}
        if path == "/v1/models":
            return httpx.Response(200, json=MODELS)
        if path == "/api/tags":
            return httpx.Response(200, json=TAGS)
        if path == "/api/show":
            return httpx.Response(200, json=SHOW[body["model"]]) if body.get("model") in SHOW else httpx.Response(404)
        if path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": m, "model": m, "context_length": n}
                                                        for m, n in self.loaded.items()]})
        if path == "/api/generate" and not body.get("prompt"):
            self.loaded[body["model"]] = self.window
            return httpx.Response(200, json={"model": body["model"], "done": True, "done_reason": "load"})
        return httpx.Response(404, text="404 page not found")

    @property
    def loads(self) -> int:
        return sum(1 for c in self.calls if c == ("POST", "/api/generate"))


def _client(server) -> Client:
    c = Client()
    c._http = httpx.AsyncClient(transport=httpx.MockTransport(server))
    return c


SEAT = Seat("local", "Ollama", "http://127.0.0.1:11434/v1")


def run(coro_fn, server):
    async def go():
        c = _client(server)
        try:
            return await coro_fn(c)
        finally:
            await c.close()
    return asyncio.run(go())


# -- the model list ------------------------------------------------------------------------------------------------
def test_server_models_on_ollama_have_size_window_and_embedding_flag():
    ms = {m.id: m for m in run(lambda c: c.server_models(SEAT), FakeOllama(loaded={"qwen3:4b": 4096}))}
    assert list(ms) == ["nomic-embed-text:latest", "qwen3:4b", "qwen3:1.7b"]
    assert ms["nomic-embed-text:latest"].embedding and not ms["qwen3:4b"].embedding
    assert ms["qwen3:4b"].size == int(2.5 * GB) and ms["qwen3:4b"].params == "4.0B" and ms["qwen3:4b"].ctx_max == 40960
    assert ms["qwen3:4b"].window == 4096          # loaded: the window it really runs in
    assert ms["qwen3:1.7b"].window == 32768      # not loaded, but its Modelfile sets num_ctx


def test_listing_models_never_loads_one():
    server = FakeOllama()
    run(lambda c: c.server_models(SEAT), server)
    assert server.loads == 0 and all(m == "GET" or p == "/api/show" for m, p in server.calls)


def test_server_models_on_another_openai_server_use_its_list_only():
    def vllm(request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "Qwen/Qwen3-8B", "max_model_len": 32768},
                                                      {"id": "BAAI/bge-m3-embedding"}]})
        return httpx.Response(404)
    ms = run(lambda c: c.server_models(Seat("v", "vLLM", "http://127.0.0.1:8000/v1")), vllm)
    assert [(m.id, m.ctx_max, m.embedding) for m in ms] == [("Qwen/Qwen3-8B", 32768, False),
                                                           ("BAAI/bge-m3-embedding", 0, True)]


def test_is_embedding_trusts_ollama_capabilities_over_the_name():
    assert is_embedding("nomic-embed-text") and not is_embedding("qwen3:4b")
    assert is_embedding("odd-name", ["embedding"]) and not is_embedding("embed-but-chats", ["completion"])


def test_probe_lists_models_for_ollama_but_never_for_llama_cpp():
    st = run(lambda c: c.probe(SEAT), FakeOllama())
    assert st.listed == ("nomic-embed-text:latest", "qwen3:4b", "qwen3:1.7b") and st.model == "qwen3:4b"

    def llama(request):                # llama.cpp / Strata: /props answers, one model, no picker rows
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "a"}, {"id": "b"}]})
        if request.url.path == "/props":
            return httpx.Response(200, json={"default_generation_settings": {"n_ctx": 65536}})
        return httpx.Response(404)
    st = run(lambda c: c.probe(Seat("gpu", "gpu", "http://127.0.0.1:8080/v1")), llama)
    assert st.listed == () and st.n_ctx == 65536


def test_model_detail_words():
    from autogod_code.ui.seats import model_detail
    assert model_detail(ServerModel("e", embedding=True)) == "can't chat: makes embeddings only"
    assert model_detail(ServerModel("q", size=int(2.5 * GB), params="4.0B", ctx_max=40960, window=4096)) \
        == "2.5 GB  4.0B  40k max  runs 4k, too small"
    assert model_detail(ServerModel("q", window=32768)) == "runs 32k"
    assert model_detail(ServerModel("q", ctx_max=131000)) == "131k max"


# -- the window, before the first request -----------------------------------------------------------------------------
def test_window_ahead_reads_a_loaded_model_without_loading_anything():
    server = FakeOllama(loaded={"qwen3:4b": 8192})
    assert run(lambda c: c.window_ahead(SEAT, "qwen3:4b"), server) == 8192 and server.loads == 0


def test_window_ahead_takes_num_ctx_from_the_modelfile_without_loading():
    server = FakeOllama()
    assert run(lambda c: c.window_ahead(SEAT, "qwen3:1.7b"), server) == 32768 and server.loads == 0


def test_window_ahead_loads_the_model_once_when_nothing_else_says():
    server = FakeOllama(window=4096)
    assert run(lambda c: c.window_ahead(SEAT, "qwen3:4b"), server) == 4096 and server.loads == 1
    assert not any(p.startswith("/v1/chat") for _, p in server.calls)


def test_window_ahead_never_touches_a_server_that_is_not_ollama():
    calls = []

    def llama(request):
        calls.append((request.method, request.url.path))
        return httpx.Response(404)
    assert run(lambda c: c.window_ahead(Seat("s", "S", "http://127.0.0.1:8080/v1"), "m"), llama) == 0
    assert calls == [("GET", "/api/ps")]


def _agent(tmp_path, server, seat=SEAT):
    a = Agent(Config(seats={seat.id: seat}, default_seat=seat.id, memory_dir=tmp_path), _client(server), Mock(), tmp_path,
              seat.id)
    a.hooks = Mock(spec=["stats", "notice"])
    return a


def _warns(a):
    return [c.args[0] for c in a.hooks.notice.call_args_list if "context window" in c.args[0]]


def test_check_window_warns_on_connect_before_any_request_once_per_model(tmp_path):
    server = FakeOllama(window=4096)
    a = _agent(tmp_path, server)

    async def go():
        await a.client.probe(a.seat)
        assert a.client.state["local"].n_ctx == 0            # not loaded: the probe alone can't tell
        await a.check_window()
        await a.check_window()                               # a second connect check says nothing new
        await a.ready()                                      # nor does the first request's own check
        await a.client.close()

    asyncio.run(go())
    assert server.loads == 1 and not any(p.startswith("/v1/chat") for _, p in server.calls)
    warns = _warns(a)
    assert len(warns) == 1 and "4,096" in warns[0] and "qwen3:4b" in warns[0]
    assert a.stats.n_ctx == 4096 and a.client.state["local"].n_ctx == 4096


def test_check_window_warns_again_for_another_small_model_and_not_for_a_big_one(tmp_path):
    server = FakeOllama(window=4096)
    seat = Seat("local", "Ollama", "http://127.0.0.1:11434/v1")
    a = _agent(tmp_path, server, seat)

    async def pick(model):
        seat.model = model
        await a.client.probe(seat)
        await a.check_window()

    async def go():
        await pick("qwen3:4b")
        await pick("qwen3:1.7b")       # its Modelfile gives 32K: fine, no warning, no load
        server.window = 2048
        server.loaded.clear()
        await pick("nomic-embed-text:latest")   # (any other model: a new one, so it may warn again)
        await a.client.close()

    asyncio.run(go())
    warns = _warns(a)
    assert len(warns) == 2 and "qwen3:4b" in warns[0] and "2,048" in warns[1]
    assert server.loads == 2


def test_check_window_leaves_a_seat_with_a_known_window_alone(tmp_path):
    server = FakeOllama()
    a = _agent(tmp_path, server, Seat("local", "Ollama", "http://127.0.0.1:11434/v1", context=32768))

    async def go():
        await a.client.probe(a.seat)
        await a.check_window()
        await a.client.close()

    asyncio.run(go())
    assert server.loads == 0 and _warns(a) == []


# -- saving the pick ----------------------------------------------------------------------------------------------
def test_save_seat_model_writes_into_the_seat_and_keeps_the_comments(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(config.DEFAULT_YAML.replace('url: "http://127.0.0.1:8080/v1"', 'url: "http://127.0.0.1:11434/v1"'),
                    encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG", path)
    monkeypatch.setattr(config, "_backed_up", True)
    config.save_seat_model("local", "qwen3:1.7b")
    text = path.read_text(encoding="utf-8")
    assert 'model: "qwen3:1.7b"' in text and "# may_wake: false means" in text and "# start_command:" in text
    assert text.index('model: "qwen3:1.7b"') < text.index("# start_command:") < text.index("memory_dir:")
    config.save_seat_model("local", "qwen3:4b")              # a second pick replaces it, never adds a second line
    text = path.read_text(encoding="utf-8")
    assert text.count('\n    model: "') == 1 and 'model: "qwen3:4b"' in text
    with pytest.raises(config.SaveFailed):
        config.save_seat_model("nope", "x")


# -- the /model picker, in the app ---------------------------------------------------------------------------------
@pytest.fixture
def app(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.yaml").write_text(config.DEFAULT_YAML.replace(
        'url: "http://127.0.0.1:8080/v1"', 'url: "http://127.0.0.1:11434/v1"').replace('label: "Local"', 'label: "Ollama"'),
        encoding="utf-8")
    monkeypatch.setenv("AUTOGOD_HOME", str(home))
    from autogod_code import catalog
    monkeypatch.setattr(catalog, "detect_cached", lambda provider, now=None: catalog.Detected("not installed", "npm i x"))
    importlib.reload(config)
    from autogod_code.ui import app as ui_app
    importlib.reload(ui_app)
    a = ui_app.CodeApp(shot=True)
    a.server = FakeOllama(window=4096)
    a.client._http = httpx.AsyncClient(transport=httpx.MockTransport(a.server))
    a.notes = []
    a.chat_note = lambda text, level="info", fixable=None, button=None: a.notes.append((text, level))
    yield a
    monkeypatch.undo()
    importlib.reload(config)


def test_model_picker_lists_ollama_models_and_switching_saves_the_seat(app):
    from autogod_code.ui.screens import MODEL_SEP, ModelPicker, StarList

    async def go():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            app.shot = False              # past the headless start: the window check runs, on the fake Ollama
            app.pick_seat()
            for _ in range(30):
                await pilot.pause(0.1)
                if "local" in app.server_catalog:
                    break
            await pilot.pause(0.2)
            assert isinstance(app.screen, ModelPicker)
            ol = app.screen.query_one(StarList)
            ids = [ol.get_option_at_index(i).id for i in range(ol.option_count)]
            embed = ids.index("local" + MODEL_SEP + "nomic-embed-text:latest")
            small = ids.index("local" + MODEL_SEP + "qwen3:1.7b")
            assert ids.index("local") < embed < small
            assert ol.get_option_at_index(embed).disabled and not ol.get_option_at_index(small).disabled
            rows = {r.model: r for r in app.model_rows() if r.model}
            assert rows["qwen3:4b"].word == "in use" and "2.5 GB" in rows["qwen3:4b"].fix and "40k max" in rows["qwen3:4b"].fix
            assert rows["nomic-embed-text:latest"].fix == "can't chat: makes embeddings only"
            assert not rows["nomic-embed-text:latest"].pickable
            ol.highlighted = small
            await pilot.press("enter")
            for _ in range(30):
                await pilot.pause(0.1)
                if any("now runs" in t for t, _ in app.notes):
                    break
            assert not isinstance(app.screen, ModelPicker)
            assert app.cfg.seats["local"].model == "qwen3:1.7b"
            assert app.client.state["local"].model == "qwen3:1.7b" and app.agent.stats.model == "qwen3:1.7b"
            assert 'model: "qwen3:1.7b"' in config.CONFIG.read_text(encoding="utf-8")
            assert config.load().seats["local"].model == "qwen3:1.7b"
            # its Modelfile gives 32K: no warning, and nothing was loaded to find that out
            assert not any("context window" in t for t, _ in app.notes) and app.server.loads == 0

            app.pick_server_model("local", "qwen3:4b")      # back to the stock-window model: warned at once
            for _ in range(30):
                await pilot.pause(0.1)
                if any("context window" in t for t, _ in app.notes):
                    break
            warns = [(t, lv) for t, lv in app.notes if "context window" in t]
            assert len(warns) == 1 and warns[0][1] == "warn" and "4,096" in warns[0][0]
            assert app.server.loads == 1 and not any(p.startswith("/v1/chat") for _, p in app.server.calls)
    asyncio.run(go())


def test_a_model_row_has_no_star(app):
    from autogod_code.ui.screens import MODEL_SEP, ModelPicker, StarList

    async def go():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            favs = []
            app.push_screen(ModelPicker(app.model_rows, favs.append))
            await pilot.pause(0.2)
            ol = app.screen.query_one(StarList)
            i = next(i for i in range(ol.option_count) if MODEL_SEP in ol.get_option_at_index(i).id
                     and not ol.get_option_at_index(i).disabled)
            app.screen.favourite(i)
            assert favs == []
    asyncio.run(go())
