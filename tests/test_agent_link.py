"""The fleet link (agent_link.py): a Claude seat's MCP server for AUTOGOD's agent tool, driven over real HTTP."""
import asyncio
import logging
from types import SimpleNamespace

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from autogod_code import config
from autogod_code.agent_link import AgentLink
from autogod_code.tools import Result


def _seat(sid, provider="local", model=""):
    return config.Seat(id=sid, label=sid.upper(), url="", provider=provider, model=model)


class FakeAgents:
    def __init__(self):
        self.subs, self.cfg = {}, SimpleNamespace(max=8)

    async def _card_is_up(self, sid):
        return {"gpu1": True, "gpu2": False}.get(sid)

    def live(self):
        return 1

    def describe(self):
        return "agent 1 · done"


def _agent():
    a = SimpleNamespace(events=[], agents=FakeAgents(), started=[])
    a.cfg = SimpleNamespace(seats={s.id: s for s in (_seat("gpu1"), _seat("gpu2"), _seat(config.FREE),
                                                     _seat("opus", "claude", "claude-opus-5-5"),
                                                     _seat("gpt-sol", "codex", "gpt-6.2-sol"),
                                                     _seat("gemini-flash", "gemini", "gemini-3.8-flash"))})

    async def t_agent(task, title, git_copy, priority, seat):
        a.started.append((task, title, git_copy, priority, seat))
        return Result(f"agent 1 started (job 3) on {seat or 'pool'}.")
    async def t_message(action, to, text):
        a.sent.append((action, to, text))
        return Result(f"Sent to {to}.")
    a.sent = []
    a.tools = SimpleNamespace(t_agent=t_agent, t_message=t_message)
    return a


async def _call(url, name, args=None):
    async with streamable_http_client(url) as streams, ClientSession(streams[0], streams[1]) as s:
        await s.initialize()
        if name == "_list":
            return sorted(t.name for t in (await s.list_tools()).tools)
        r = await s.call_tool(name, args or {})
        return r.content[0].text


def test_link_serves_the_fleet_tools():
    async def go():
        a = _agent()
        link = AgentLink(a)
        root = logging.getLogger()
        before = (root.handlers[:], root.level)
        url = await link.start()
        assert (root.handlers, root.level) == before            # the SDK's basicConfig is undone: nothing prints over the app
        try:
            assert url.startswith("http://127.0.0.1:") and link.token in url
            assert await link.start() == url                     # started once per chat
            assert await _call(url, "_list") == ["agent", "agent_wait", "agents", "message", "seats"]

            seats = await _call(url, "seats")
            assert "gpu1: GPU1" in seats and "· up" in seats and "gpu2: GPU2" in seats and "OFF" in seats
            assert "opus: OPUS · claude-opus-5-5 · Claude subscription usage" in seats
            assert "gpt-sol" in seats and "gemini" not in seats    # no runner for gemini: not offered
            assert "1 of 8 agents" in seats

            out = await _call(url, "agent", {"task": "count the files", "title": "count files", "seat": "opus"})
            assert out.startswith("agent 1 started") and a.started == [("count the files", "count files", False, "normal", "opus")]

            # agent_wait hands back the [jobs] note and takes it out of the wake queue
            done = asyncio.get_running_loop().create_future()
            job = SimpleNamespace(id=3, status="running", _task=done, result=None)
            a.agents.subs[1] = SimpleNamespace(job=job, state="running")
            assert "still running" in await _call(url, "agent_wait", {"n": 1, "timeout_s": 1})
            job.status = "done"
            done.set_result(None)
            a.events[:] = ["job 3 (AGENT 1 count files) finished after 4 s (done):\nagent 1 (count files) verified.",
                           "job 9 (other) finished"]
            assert "verified" in await _call(url, "agent_wait", {"n": 1})
            assert a.events == ["job 9 (other) finished"]
            assert "no agent 7" in await _call(url, "agent_wait", {"n": 7})

            # message: the same tool the local seats call (relay.py)
            assert await _call(url, "message", {"action": "send", "to": "tests", "text": "hi"}) == "Sent to tests."
            assert a.sent == [("send", "tests", "hi")]
        finally:
            link.close()
    asyncio.run(go())
