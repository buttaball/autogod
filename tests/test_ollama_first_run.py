"""What a stranger with Ollama hit on the first run (2026-12-09): an embedding model picked as the brain, a context
window nobody could see (Ollama silently cut AUTOGOD's prompt from 5,759 to 2,050 tokens), and thinking that never
showed because Ollama streams it as `reasoning`, not llama.cpp's `reasoning_content`."""
import asyncio
from unittest.mock import Mock

import httpx

from autogod_code import prefixlog
from autogod_code.agent import Agent
from autogod_code.config import Config, Seat
from autogod_code.llm import Client, first_chat_model, small_window_note

MODELS = {"object": "list", "data": [{"id": "nomic-embed-text:latest"}, {"id": "qwen3:4b"}, {"id": "qwen3:1.7b"}]}


def _ollama(ps: dict):
    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/models":
            return httpx.Response(200, json=MODELS)
        if path == "/props":
            return httpx.Response(404, text="404 page not found")
        if path == "/api/ps":
            return httpx.Response(200, json=ps)
        return httpx.Response(404)
    return httpx.MockTransport(answer)


def _probe(ps: dict, **seat_kw):
    async def go():
        c = Client()
        c._http = httpx.AsyncClient(transport=_ollama(ps))
        try:
            return await c.probe(Seat("local", "Ollama", "http://127.0.0.1:11434/v1", **seat_kw))
        finally:
            await c.close()
    return asyncio.run(go())


def test_first_chat_model_skips_embedding_models():
    assert first_chat_model(MODELS["data"])["id"] == "qwen3:4b"
    assert first_chat_model([{"id": "only-embed"}])["id"] == "only-embed"     # nothing else: it is what there is
    assert first_chat_model([]) == {}


def test_probe_reads_the_loaded_window_from_api_ps():
    st = _probe({"models": [{"name": "qwen3:4b", "model": "qwen3:4b", "context_length": 4096}]})
    assert st.status == "UP" and st.model == "qwen3:4b" and st.n_ctx == 4096


def test_probe_falls_back_to_the_seat_context_when_not_loaded():
    assert _probe({"models": []}).n_ctx == 0
    assert _probe({"models": []}, context=32768).n_ctx == 32768


def test_small_window_note():
    assert small_window_note("Ollama", "qwen3:4b", 0) == ""
    assert small_window_note("Ollama", "qwen3:4b", 32768) == ""
    note = small_window_note("Ollama", "qwen3:4b", 4096)
    assert "4,096" in note and "OLLAMA_CONTEXT_LENGTH" in note


def test_ollama_reasoning_field_is_thinking(tmp_path, monkeypatch):
    monkeypatch.setattr(prefixlog, "HOME", tmp_path / "home")
    seat = Seat("s", "S", "http://fixture.invalid")
    a = Agent(Config(seats={"s": seat}, default_seat="s", memory_dir=tmp_path), Mock(), Mock(), tmp_path, "s")

    async def chunks(body):
        yield {"choices": [{"delta": {"content": "", "reasoning": "Let me think."}}]}
        yield {"choices": [{"delta": {"content": "hi"}, "finish_reason": "stop"}], "timings": {"predicted_n": 2}}

    async def no_busy(seat):
        return False

    a._chunks, a.client.busy = chunks, no_busy
    a.hooks = Mock(spec=["step_start", "step_end", "text", "reasoning", "stats", "notice"])

    async def go():
        a.session.add({"role": "user", "content": "one"})
        await a._step()

    asyncio.run(go())
    a.hooks.reasoning.assert_called_with("Let me think.")
    last = a.session.messages[-1]
    assert last["reasoning_content"] == "Let me think." and last["content"] == "hi"


def test_small_window_warns_once_per_seat_and_window(tmp_path):
    from autogod_code.llm import SeatState
    seat = Seat("s", "Ollama", "http://127.0.0.1:11434/v1")
    a = Agent(Config(seats={"s": seat}, default_seat="s", memory_dir=tmp_path), Mock(), Mock(), tmp_path, "s")
    states = [SeatState("UP", "qwen3:4b", 4096), SeatState("UP", "qwen3:4b", 4096), SeatState("UP", "qwen3:4b", 32768)]

    async def probe(seat, key=None):
        return states.pop(0)

    a.client.state, a.client.probe = {}, probe
    a.client.usable = lambda seat, st, wake: True
    a.hooks = Mock(spec=["stats", "notice"])

    async def go():
        for _ in range(3):
            await a.ready()

    asyncio.run(go())
    warns = [c for c in a.hooks.notice.call_args_list if "context window" in c.args[0]]
    assert len(warns) == 1 and warns[0].args[1] == "warn"
