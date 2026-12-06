"""Model servers that are not llama.cpp (Ollama, vLLM, LM Studio): no /props, no load status, no context size.
They must show UP, the seat can name which of their models to use, and `context:` fills in the window."""
from unittest.mock import AsyncMock, Mock

from autogod_code.config import Seat
from autogod_code.llm import Client

OLLAMA_MODELS = {"object": "list", "data": [
    {"id": "big-model:latest", "object": "model", "owned_by": "library"},
    {"id": "qwen3:8b", "object": "model", "owned_by": "library"},
    {"id": "small:latest", "object": "model", "owned_by": "library"},
]}


def _client(models_json, props_status=404):
    models = Mock()
    models.json.return_value = models_json
    models.raise_for_status = Mock()
    props = Mock(status_code=props_status)
    client = Client()
    client._http = Mock(get=AsyncMock(side_effect=[models, props]))
    return client


def test_a_server_with_no_props_is_up(run_immediate):
    seat = Seat("ollama", "Ollama", "http://127.0.0.1:11434/v1")
    st = run_immediate(_client(OLLAMA_MODELS).probe(seat))
    assert st.status == "UP"
    assert st.model == "big-model:latest"          # no model named: the server's first


def test_the_seat_picks_its_model_with_or_without_latest(run_immediate):
    for name, want in (("qwen3:8b", "qwen3:8b"), ("small", "small:latest")):
        seat = Seat("ollama", "Ollama", "http://127.0.0.1:11434/v1", model=name)
        st = run_immediate(_client(OLLAMA_MODELS).probe(seat))
        assert (st.status, st.model) == ("UP", want)


def test_a_model_the_server_does_not_have_says_so(run_immediate):
    seat = Seat("ollama", "Ollama", "http://127.0.0.1:11434/v1", model="nope")
    st = run_immediate(_client(OLLAMA_MODELS).probe(seat))
    assert st.status == "DOWN"
    assert "no model named nope" in st.note


def test_context_fills_in_a_window_the_server_does_not_report(run_immediate):
    seat = Seat("ollama", "Ollama", "http://127.0.0.1:11434/v1", context=32768)
    assert run_immediate(_client(OLLAMA_MODELS).probe(seat)).n_ctx == 32768


def test_a_props_that_fails_otherwise_still_cannot_wake(run_immediate):
    seat = Seat("gpu", "GPU", "http://127.0.0.1:8080/v1", may_wake=False)
    st = run_immediate(_client(OLLAMA_MODELS, props_status=500).probe(seat))
    assert st.status == "DOWN"
