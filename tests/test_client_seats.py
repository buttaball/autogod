"""Client side of the pinned-seat pool: the agent tool's `seat`, the default (second), a down card at birth, and the
plain-words card_down error."""
import asyncio
import json
from unittest.mock import Mock, patch

import httpx
import pytest

from autogod_code import config, llm
from autogod_code.config import Seat
from autogod_code.jobs import Jobs
from autogod_code.llm import CardDown, Client, SeatDown
from autogod_code.subagents import Agents

DOWN = {"error": {"type": "card_down", "card": "fast",
                  "message": "card fast is off (optional card, the pool never wakes it)"}}
POOL = "http://pool.invalid:9000"


def seats(*names):
    return {n: Seat(n, n, f"{POOL}/card/{n}/v1") for n in names}


def with_free(m):
    return {**m, "pool": Seat("pool", "pool", f"{POOL}/v1")}


def make_agents(tmp_path, seat_map, cfg_seat="", up=None):
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    parent = Mock()
    parent.cwd = repo
    parent.cfg = config.Config(seats=seat_map, subagents=config.Subagents(seat=cfg_seat))
    parent.seat_id = "main" if "main" in seat_map else next(iter(seat_map))
    parent.session = Mock(path=tmp_path / "sess.jsonl")
    parent.hooks = Mock()
    parent.jobs = Jobs(tmp_path / "jobs", lambda j: None)
    up = up or {}

    async def card_up(seat, card):
        return up.get(card)
    parent.client.card_up = card_up
    agents = Agents(parent)
    started = []

    async def fake_run(sub):
        started.append(sub.seat)
        sub.state = "done"
    agents._run = fake_run

    async def fake_git(cwd, *a, **k):
        return 1, ""
    return agents, started, patch("autogod_code.subagents.git", side_effect=fake_git)


@pytest.mark.anyio
async def test_seat_arg_is_honoured(tmp_path):
    agents, started, g = make_agents(tmp_path, seats("main", "second", "fast"))
    with g:
        r = await agents.start("t", "t", seat="fast")
        await asyncio.sleep(0.05)
    assert r.ok and agents.subs[1].seat == "fast" and "on fast" in r.text
    assert started == ["fast"]


@pytest.mark.anyio
async def test_default_is_any_free_card_and_config_seat_wins(tmp_path):
    agents, _, g = make_agents(tmp_path, with_free(seats("main", "second", "fast")))
    with g:
        r = await agents.start("t", "t")
    assert r.ok and agents.subs[1].seat == "pool"
    agents, _, g = make_agents(tmp_path / "b", with_free(seats("main", "second")), cfg_seat="main")
    with g:
        await agents.start("t", "t")
    assert agents.subs[1].seat == "main"
    # no free-card route in the config: the parent's own seat
    agents, _, g = make_agents(tmp_path / "c", seats("main", "fast"))
    with g:
        await agents.start("t", "t")
    assert agents.subs[1].seat == "main"


@pytest.mark.anyio
async def test_unknown_seat_is_refused(tmp_path):
    agents, _, g = make_agents(tmp_path, seats("main", "second"))
    with g:
        r = await agents.start("t", "t", seat="nope")
    assert not r.ok and "no seat named nope" in r.text


@pytest.mark.anyio
async def test_down_seat_falls_back_at_birth_with_a_note(tmp_path):
    agents, _, g = make_agents(tmp_path, with_free(seats("main", "second", "fast")), up={"fast": False})
    with g:
        r = await agents.start("t", "t", seat="fast")
    assert r.ok and agents.subs[1].seat == "pool"
    assert "fast is off, so this agent takes any free card" in r.text
    # no free-card route: refused, never another pinned card
    agents, _, g = make_agents(tmp_path / "c", seats("main", "second", "fast"), up={"fast": False})
    with g:
        r = await agents.start("t", "t", seat="fast")
    assert not r.ok and not agents.subs
    # status unknown (None): go ahead on the seat asked for
    agents, _, g = make_agents(tmp_path / "d", seats("main", "second", "fast"))
    with g:
        await agents.start("t", "t", seat="fast")
    assert agents.subs[1].seat == "fast"


def client_for(handler):
    c = Client()
    c._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return c


def test_card_down_503_on_a_request_is_plain_words(monkeypatch):
    monkeypatch.setattr(llm, "CARDS", ("main", "second", "fast"))     # site.POOL_CARDS differs per setup
    seat = Seat("fast", "fast", f"{POOL}/card/fast/v1")
    c = client_for(lambda req: httpx.Response(503, json=DOWN))

    async def go():
        try:
            with pytest.raises(CardDown) as ei:
                await c.complete(seat, {})
            return str(ei.value)
        finally:
            await c.close()
    msg = asyncio.run(go())
    assert msg.startswith("FAST is off")
    assert "SETTINGS > POOL" in msg and "main/second" in msg
    assert "HTTP" not in msg and isinstance(CardDown(msg), SeatDown)
    monkeypatch.setattr(llm, "CARDS", ())                             # no cards named: just "another seat"
    assert llm.card_down_text(DOWN).endswith("or pick another seat.")


def test_card_down_503_on_test_and_probe():
    seat = Seat("fast", "fast", f"{POOL}/card/fast/v1")
    c = client_for(lambda req: httpx.Response(503, json=DOWN))

    async def go():
        try:
            return await c.test(seat), await c.probe(seat)
        finally:
            await c.close()
    (kind, text), st = asyncio.run(go())
    assert kind == "bad" and text.startswith("FAST is off") and "OpenAI" not in text
    assert st.card_down.startswith("FAST is off") and not st.up


def test_other_503_keeps_its_old_text():
    seat = Seat("x", "x", "http://x.invalid/v1")
    c = client_for(lambda req: httpx.Response(503, content=b"busy"))

    async def go():
        try:
            return await c.test(seat)
        finally:
            await c.close()
    assert "OpenAI-compatible" in asyncio.run(go())[1]


def test_card_up_reads_pool_status():
    seat = Seat("second", "second", f"{POOL}/card/second/v1")
    seen = []

    def h(req):
        seen.append(str(req.url))
        return httpx.Response(200, json={"cards": [{"name": "main", "up": True}, {"name": "fast", "up": False}]})
    c = client_for(h)

    async def go():
        try:
            return [await c.card_up(seat, n) for n in ("main", "fast", "ghost")]
        finally:
            await c.close()
    assert asyncio.run(go()) == [True, False, None]
    assert seen[0] == f"{POOL}/pool/status"


def test_card_up_falls_back_to_the_card_groups_box():
    # the saturn seat URL is /card/saturn/ but the pool names the cards saturn-a, saturn-b: a group's name is its box
    seat = Seat("saturn", "saturn", f"{POOL}/card/saturn/v1")

    def h(req):
        return httpx.Response(200, json={"cards": [
            {"name": "saturn-a", "box": "saturn", "up": False}, {"name": "saturn-b", "box": "saturn", "up": True},
            {"name": "atlas", "box": "atlas", "up": True}]})
    c = client_for(h)

    async def go():
        try:
            return [await c.card_up(seat, n) for n in ("saturn", "atlas", "saturn-a", "ghost")]
        finally:
            await c.close()
    assert asyncio.run(go()) == [True, True, False, None]   # the group answers for any-up; a real card name still wins; unknown is None
