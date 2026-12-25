"""The pool pins a card on the request's FIRST message. The folder and machine sat inside it, so a new chat from any
other folder or machine read the whole 12K-token prompt again. Now they ride in a
second system message and the first one is the same everywhere."""
from unittest.mock import Mock

import pytest

from autogod_code import config, prefixlog, prompt
from autogod_code.agent import Agent
from autogod_code.config import Config, Seat


def test_fixed_part_is_the_same_in_every_folder(tmp_path):
    a, b = tmp_path / "one", tmp_path / "two"
    a.mkdir(), b.mkdir()
    (b / "AUTOGOD.md").write_text("# rules\nUse tabs.\n", encoding="utf-8")
    fa, ha = prompt.system_parts(tmp_path, a, ["bash"])
    fb, hb = prompt.system_parts(tmp_path, b, ["bash"])
    assert fa == fb
    assert str(a) in ha and str(b) in hb and "Use tabs." in hb and "Use tabs." not in fb
    assert "AUTOGOD, a terminal coding harness" in ha and "autogod-code" not in ha + fa


def test_whole_prompt_still_reads_as_one(tmp_path):
    f, h = prompt.system_parts(tmp_path, tmp_path, ["bash"])
    assert prompt.system_prompt(tmp_path, tmp_path, ["bash"]) == f + "\n\n" + h


def test_request_sends_the_fixed_part_first(tmp_path, monkeypatch):
    monkeypatch.setattr(prefixlog, "HOME", tmp_path / "home")
    seat = Seat("s", "S", "http://fixture.invalid", autogod_pool=True)
    ag = Agent(Config(seats={"s": seat}, default_seat="s", memory_dir=tmp_path), Mock(), Mock(), tmp_path, "s")
    ag.extra_prompt = "You are subagent 2."
    body = ag.payload([{"role": "user", "content": "hi"}], "m")
    m0, m1, m2 = body["messages"]
    assert (m0["role"], m1["role"], m2["role"]) == ("system", "system", "user")
    assert "Working folder" not in m0["content"] and str(tmp_path) in m1["content"]
    assert m1["content"].endswith("You are subagent 2.")


def test_this_machines_setup_stays_out_of_the_pinned_part(tmp_path, monkeypatch):
    monkeypatch.setattr(prefixlog, "HOME", tmp_path / "home")
    seat = Seat("s", "S", "http://fixture.invalid", autogod_pool=True)
    firsts = []
    for tg in (True, False):
        cfg = Config(seats={"s": seat}, default_seat="s", memory_dir=tmp_path)
        cfg.telegram = tg
        ag = Agent(cfg, Mock(), Mock(), tmp_path, "s")
        firsts.append(ag.payload([{"role": "user", "content": "hi"}], "m")["messages"][0]["content"])
    assert firsts[0] == firsts[1]


def test_a_server_that_is_not_the_pool_gets_one_system_message(tmp_path, monkeypatch):
    """Ollama, llama-server and LM Studio templates can refuse a second system message ("System message must be at
    the beginning"): anything not known to be the pool gets the same text as ONE message."""
    monkeypatch.setattr(prefixlog, "HOME", tmp_path / "home")
    for seat in (Seat("s", "S", "http://127.0.0.1:8080/v1"),                          # unknown: one
                 Seat("s", "S", "http://box:11540/v1", autogod_pool=False)):  # said no: one
        ag = Agent(Config(seats={"s": seat}, default_seat="s", memory_dir=tmp_path), Mock(), Mock(), tmp_path, "s")
        ag.extra_prompt = "You are subagent 2."
        m = ag.payload([{"role": "user", "content": "hi"}], "m")["messages"]
        assert [x["role"] for x in m] == ["system", "user"]
        fixed, here = ag._system_text(False)
        assert m[0]["content"].startswith(fixed + "\n\n" + here) and m[0]["content"].endswith("You are subagent 2.")


def test_which_seats_are_the_pool(monkeypatch):
    monkeypatch.setattr(config, "POOL_PORT", 11540)
    assert config.through_pool(Seat("p", "P", "http://box:11540/card/one/v1"))
    assert config.through_pool(Seat("p", "P", "http://box:11540/v1"))
    assert not config.through_pool(Seat("p", "P", "http://box:11541/v1"))
    assert not config.through_pool(Seat("p", "P", "http://127.0.0.1:11434/v1"))
    assert config.through_pool(Seat("p", "P", "http://127.0.0.1:8080/v1", autogod_pool=True))
    assert not config.through_pool(Seat("p", "P", "http://box:11540/v1", autogod_pool=False))
    monkeypatch.setattr(config, "POOL_PORT", 0)        # the public build: no pool port, only autogod_pool: true counts
    assert not config.through_pool(Seat("p", "P", "http://box:11540/v1"))
    assert config.through_pool(Seat("p", "P", "http://box:11540/v1", autogod_pool=True))


def test_autogod_pool_is_read_from_the_config(tmp_path, monkeypatch):
    f = tmp_path / "config.yaml"
    f.write_text('default_seat: a\nseats:\n  a:\n    label: "A"\n    url: "http://127.0.0.1:9/v1"\n    autogod_pool: true\n'
                 '  b:\n    label: "B"\n    url: "http://127.0.0.1:9/v1"\n    autogod_pool: false\n'
                 '  c:\n    label: "C"\n    url: "http://127.0.0.1:9/v1"\n', encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG", f)
    monkeypatch.setattr(config, "ensure_home", lambda: None)
    seats = config.load().seats
    assert (seats["a"].autogod_pool, seats["b"].autogod_pool, seats["c"].autogod_pool) == (True, False, None)
    f.write_text('default_seat: a\nseats:\n  a:\n    label: "A"\n    url: "http://127.0.0.1:9/v1"\n    autogod_pool: maybe\n',
                 encoding="utf-8")
    with pytest.raises(config.ConfigError):
        config.load()


def test_a_guest_pc_through_the_relay_is_the_pool():
    assert config.through_pool(Seat("p", "P", "https://example.org/api/relay/card/one/v1"))
