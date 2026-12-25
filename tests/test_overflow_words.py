"""Which server errors mean "this request does not fit the context window" (fitchat.is_overflow).

Go's timeout error is "context deadline exceeded" (Ollama, any Go proxy in front of a server). It has both words the
overflow test looked for, so a slow server got the chat squashed, a lossy rewrite, instead of a plain retry
."""
import pytest

from autogod_code.fitchat import is_overflow


@pytest.mark.parametrize("text", [
    "HTTP 400: the request exceeds the available context size, try increasing it",
    'HTTP 400: {"error":{"code":400,"message":"request (140000 tokens) exceeds the available context size (131072 tokens)","type":"exceed_context_size_error"}}',
    "This model's maximum context length is 8192 tokens. However, your messages exceeded it.",
])
def test_a_request_too_big_for_the_window_is_an_overflow(text):
    assert is_overflow(text)


@pytest.mark.parametrize("text", [
    "HTTP 500: Post \"http://127.0.0.1:11434/api/chat\": context deadline exceeded",
    "HTTP 504: context deadline exceeded (Client.Timeout exceeded while awaiting headers)",
    "HTTP 502: Bad Gateway",
    "HTTP 500: context canceled",
])
def test_a_timeout_is_not_an_overflow(text):
    assert not is_overflow(text)
