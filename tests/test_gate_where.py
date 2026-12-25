"""A busy card that doesn't say where it is in the line is not an error (it was a NameError in 1.210.0)."""
import asyncio

import httpx

from autogod_code import llm


def test_a_slow_gate_says_nothing(monkeypatch):
    class Slow:
        async def get(self, *a, **k):
            raise httpx.ReadTimeout("slow")

    class Seat:
        url = root = "http://x"

    c = llm.Client.__new__(llm.Client)
    c.no_gate = set()
    c.http, c._headers = (lambda: Slow()), (lambda seat: {})
    assert asyncio.run(c.gate_where(Seat(), "s")) is None
