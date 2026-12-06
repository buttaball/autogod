"""Engine models (Claude, Codex, Gemini), /model's data, shift+tab favourites, /effort and per-seat tool style.
Nothing here touches the real ~/.codex, ~/.gemini, config.yaml or any CLI: files are temp, which and subprocess are mocked."""
import asyncio
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from autogod_code import catalog, config
from autogod_code.agent import Agent
from autogod_code.config import Seat
from autogod_code.llm import Client, SeatState


def write_cache(path, rows):
    path.write_text(json.dumps({"models": [{"slug": s, "display_name": s, "supported_reasoning_levels": lv,
                                            "visibility": "list"} for s, lv in rows]}), encoding="utf-8")
    return path


FULL = ["low", "medium", "high", "xhigh", "max", "ultra"]


def by_id(models):
    return {m.id: m for m in models}


@pytest.fixture(autouse=True)
def fresh_cache():
    catalog.forget()
    yield
    catalog.forget()


# -- the catalog and codex's own list -----------------------------------------------------------------------------
def test_catalog_has_the_seven_models(tmp_path):
    m = by_id(catalog.engine_models(codex_path=tmp_path / "none.json"))     # no codex list: nothing to check against
    assert [(x.id, x.label, x.model) for x in m.values()] == [
        ("opus", "OPUS 5.5", "claude-opus-5-5"), ("sonnet", "SONNET 5.5", "claude-sonnet-5-5"),
        ("fable", "FABLE 5.1", "claude-fable-5-1"), ("gpt-sol", "GPT-6.2 SOL", "gpt-6.2-sol"),
        ("gpt-astra", "GPT-6.2 ASTRA", "gpt-6.2-astra"), ("gpt-luna", "GPT-6 LUNA", "gpt-6-luna"),
        ("gemini-flash", "GEMINI 3.8 FLASH", catalog.GEMINI_FLASH_MODEL)]
    assert m["opus"].efforts == ("low", "medium", "high", "xhigh", "max")
    assert m["gpt-sol"].efforts[-1] == "ultra" and "ultra" not in m["gpt-luna"].efforts
    assert m["gemini-flash"].efforts == () and all(not x.error for x in m.values())


def test_codex_cache_gives_efforts_and_flags_a_missing_slug(tmp_path):
    cache = write_cache(tmp_path / "models_cache.json", [("gpt-6.2-sol", ["low", "high"]), ("gpt-6-luna", FULL[:5])])
    m = by_id(catalog.engine_models(codex_path=cache))
    assert m["gpt-sol"].efforts == ("low", "high")          # codex's own list wins over the built-in one
    assert not m["gpt-sol"].error
    assert "gpt-6.2-astra" in m["gpt-astra"].error and "Update codex" in m["gpt-astra"].error   # shown, not hidden
    assert load_levels(cache)["gpt-6-luna"] == tuple(FULL[:5])


def load_levels(cache):
    return catalog.load_codex_models(cache)


def test_codex_cache_levels_can_be_objects_and_junk_levels_are_dropped(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"models": [{"slug": "x", "supported_reasoning_levels": [{"effort": "low"}, "high", "weird"]}]}),
                 encoding="utf-8")
    assert catalog.load_codex_models(p) == {"x": ("low", "high")}


def test_unreadable_codex_cache_is_said_out_loud(tmp_path):
    p = tmp_path / "c.json"
    p.write_text("not json", encoding="utf-8")
    with pytest.raises(ValueError, match="isn't the model list codex writes"):
        catalog.load_codex_models(p)
    m = by_id(catalog.engine_models(codex_path=p))
    assert "Run codex once" in m["gpt-sol"].error and not m["opus"].error


def test_engines_list_overrides_and_extends(tmp_path):
    cache = write_cache(tmp_path / "c.json", [("gpt-6.2-sol", ["low", "high"])])
    extra = [{"id": "opus", "label": "OPUS 6"},
             {"id": "gpt-sol", "efforts": ["medium"]},                     # the user's efforts beat codex's list
             {"id": "mine", "provider": "claude", "model": "claude-mine", "efforts": ["low", "high"]}]
    m = by_id(catalog.engine_models(extra, cache))
    assert m["opus"].label == "OPUS 6" and m["opus"].model == "claude-opus-5-5"
    assert m["gpt-sol"].efforts == ("medium",)
    assert (m["mine"].label, m["mine"].provider, m["mine"].efforts) == ("mine", "claude", ("low", "high"))


@pytest.mark.parametrize("entry,words", [({"label": "x"}, "needs an id"),
                                         ({"id": "n", "provider": "bing", "model": "m"}, "provider must be one of"),
                                         ({"id": "n", "provider": "claude"}, "needs `model:`"),
                                         ({"id": "opus", "efforts": ["warp"]}, "efforts must be a list")])
def test_bad_engines_entry_is_refused_plainly(tmp_path, entry, words):
    with pytest.raises(ValueError, match=words):
        catalog.engine_models([entry], tmp_path / "none.json")


# -- config.load: engine seats, favourites, effort, per-seat tool_style ---------------------------------------------
def load_cfg(tmp_path, monkeypatch, text):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG", path)
    monkeypatch.setattr(config, "ensure_home", lambda: None)
    monkeypatch.setattr(catalog, "CODEX_CACHE", tmp_path / "no-codex.json")
    return config.load()


LOCAL = "seats:\n  main:\n    url: http://127.0.0.1:8100\n    tool_style: classic\n  second:\n    url: http://127.0.0.1:8101\n"


def test_load_adds_engine_seats_after_the_local_ones(tmp_path, monkeypatch):
    cfg = load_cfg(tmp_path, monkeypatch, LOCAL)
    assert list(cfg.seats)[:2] == ["main", "second"] and len(cfg.seats) == 9
    opus = cfg.seats["opus"]
    assert (opus.provider, opus.model, opus.label, opus.url) == ("claude", "claude-opus-5-5", "OPUS 5.5", "")
    assert cfg.seats["main"].provider == "local" and cfg.seats["main"].model == ""
    assert cfg.default_seat == "main" and cfg.effort == "high" and cfg.favorites is None


def test_default_seat_is_never_an_engine_when_unset(tmp_path, monkeypatch):
    cfg = load_cfg(tmp_path, monkeypatch, LOCAL + "default_seat: nope\n")
    assert cfg.default_seat == "main"


def test_effort_and_favorites_and_tool_style_are_validated(tmp_path, monkeypatch):
    cfg = load_cfg(tmp_path, monkeypatch, LOCAL + "effort: XHigh\nfavorites: [main, sonnet]\n")
    assert cfg.effort == "xhigh" and cfg.favorites == ["main", "sonnet"]
    with pytest.raises(config.ConfigError, match="effort must be one of"):
        load_cfg(tmp_path, monkeypatch, LOCAL + "effort: warp\n")
    with pytest.raises(config.ConfigError, match="favorites must be a list"):
        load_cfg(tmp_path, monkeypatch, LOCAL + "favorites: opus\n")
    with pytest.raises(config.ConfigError, match="seats.main.tool_style must be qwen or classic"):
        load_cfg(tmp_path, monkeypatch, LOCAL.replace("classic", "weird"))


def test_a_seat_written_in_the_file_beats_a_catalog_entry_of_the_same_id(tmp_path, monkeypatch):
    cfg = load_cfg(tmp_path, monkeypatch, LOCAL + "  opus:\n    url: http://127.0.0.1:8102\n")
    assert cfg.seats["opus"].provider == "local"


def test_saving_seats_never_writes_engine_seats(tmp_path, monkeypatch):
    cfg = load_cfg(tmp_path, monkeypatch, LOCAL)
    monkeypatch.setattr(config, "_backed_up", True)
    config.save_seats(cfg.seats, cfg.default_seat)
    text = (tmp_path / "config.yaml").read_text(encoding="utf-8")
    assert "opus" not in text and "gpt-sol" not in text and "tool_style: classic" in text


# -- detection ----------------------------------------------------------------------------------------------------
def done(rc=0, out="", err=""):
    return subprocess.CompletedProcess([], rc, out, err)


def test_missing_cli_is_not_installed_with_one_install_line():
    with patch.object(catalog.shutil, "which", return_value=None):
        for p in catalog.PROVIDERS:
            d = catalog.detect(p)
            assert d.state == "missing" and d.word == "not installed" and d.fix.startswith("Install: npm i -g")
        assert catalog.detect("codex").note == "not installed. " + catalog.INSTALL["codex"]


def test_codex_logged_in_or_not():
    with patch.object(catalog.shutil, "which", return_value="/bin/codex"), patch.object(catalog, "_run") as run:
        run.return_value = done(0, "Logged in using ChatGPT")
        assert catalog.detect("codex").state == "ready"
        assert run.call_args[0][0] == ["/bin/codex", "login", "status"]
        run.return_value = done(1, "", "Not logged in")
        d = catalog.detect("codex")
        assert (d.state, d.word, d.fix) == ("login", "not logged in", "Run: codex login")


def test_claude_uses_auth_status_json_and_an_old_cli_counts_as_installed():
    with patch.object(catalog.shutil, "which", return_value="/bin/claude"), patch.object(catalog, "_run") as run:
        run.return_value = done(0, json.dumps({"loggedIn": True}))
        assert catalog.detect("claude").state == "ready"
        assert run.call_args[0][0] == ["/bin/claude", "auth", "status"]
        run.return_value = done(1, json.dumps({"loggedIn": False}))
        assert catalog.detect("claude").state == "login"
        run.return_value = done(1, "", "error: unknown command 'auth'")
        assert catalog.detect("claude").state == "ready"        # installed is enough; the first run reports a login error


def test_a_hung_login_check_is_reported_not_swallowed():
    with patch.object(catalog.shutil, "which", return_value="/bin/codex"), \
            patch.object(catalog, "_run", side_effect=subprocess.TimeoutExpired("codex", 8)):
        d = catalog.detect("codex")
    assert d.state == "login" and d.word == "login check timed out" and "login status" in d.fix


def test_gemini_needs_an_active_account(tmp_path, monkeypatch):
    for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    acc = tmp_path / "google_accounts.json"
    monkeypatch.setattr(catalog, "GEMINI_ACCOUNTS", acc)
    with patch.object(catalog.shutil, "which", return_value="/bin/gemini"):
        assert catalog.detect("gemini").state == "login"          # no file
        acc.write_text(json.dumps({"active": "", "old": []}), encoding="utf-8")
        assert catalog.detect("gemini").state == "login"
        acc.write_text(json.dumps({"active": "someone", "old": []}), encoding="utf-8")
        assert catalog.detect("gemini").state == "ready"


def test_detection_is_cached_per_provider():
    with patch.object(catalog, "detect", return_value=catalog.Detected("ready")) as d:
        for _ in range(3):
            catalog.detect_cached("claude", now=100.0)
        assert d.call_count == 1
        catalog.detect_cached("claude", now=100.0 + catalog.TTL + 1)
        assert d.call_count == 2


def test_probe_of_an_engine_seat_reads_detection_and_never_the_network():
    seat = Seat("opus", "OPUS 5.5", "", provider="claude", model="claude-opus-5-5")
    c = Client()
    with patch.object(catalog, "detect", return_value=catalog.Detected("ready")):
        st = asyncio.run(c.probe(seat))
    assert st.up and st.model == "claude-opus-5-5" and c.usable(seat, st)
    with patch.object(catalog, "detect", return_value=catalog.Detected("login", "not logged in", "Run: claude auth login")):
        catalog.forget()
        st = asyncio.run(c.probe(seat))
    assert not st.up and not c.usable(seat, st) and catalog.state_word(seat, st) == ("not logged in", "Run: claude auth login")
    bad = Seat("gpt-sol", "GPT-6.2 SOL", "", provider="codex", model="x", error="codex does not list x")
    st = asyncio.run(c.probe(bad))
    assert st.status == "REFUSED" and catalog.state_word(bad, st) == ("unavailable", "codex does not list x")


def test_state_words():
    local = Seat("main", "MAIN", "http://x/v1")
    assert catalog.state_word(local, None)[0] == "checking"
    assert catalog.state_word(local, SeatState("UP"))[0] == "ready"
    assert catalog.state_word(local, SeatState("DOWN", note="refused"))[0] == "down"
    assert catalog.state_word(local, SeatState("ASLEEP", asleep=True))[0] == "asleep"


# -- favourites: shift+tab -----------------------------------------------------------------------------------------
def test_default_favorites_are_local_seats_plus_opus():
    ids = ["main", "second", "opus", "sonnet", "gpt-sol"]
    prov = {"main": "local", "second": "local", "opus": "claude", "sonnet": "claude", "gpt-sol": "codex"}
    assert catalog.default_favorites(ids, prov) == ["main", "second", "opus"]


def test_cycle_goes_through_favourites_only_and_skips_down_seats():
    order = ["main", "second", "opus", "sonnet", "gemini-flash"]
    up = {"main", "opus", "sonnet"}                        # second is down, gemini is not installed
    ok = up.__contains__
    favs = {"main", "second", "opus", "gemini-flash"}      # sonnet is up but not a favourite
    assert catalog.next_in_cycle(order, favs, "main", ok) == "opus"
    assert catalog.next_in_cycle(order, favs, "opus", ok) == "main"
    assert catalog.next_in_cycle(order, favs, "sonnet", ok) == "main"      # from a non-favourite, on to the next one
    assert catalog.next_in_cycle(order, {"main"}, "main", ok) == ""       # nothing else to go to
    assert catalog.next_in_cycle(order, set(), "main", ok) == ""


# -- effort -------------------------------------------------------------------------------------------------------
LUNA = Seat("gpt-luna", "GPT-6 LUNA", "", provider="codex", model="gpt-6-luna", efforts=catalog._LUNA_EFFORTS)
OPUS = Seat("opus", "OPUS 5.5", "", provider="claude", model="claude-opus-5-5", efforts=catalog._CLAUDE_EFFORTS)
MAIN = Seat("main", "MAIN", "http://x/v1")
GEM = Seat("gemini-flash", "GEMINI 3.8 FLASH", "", provider="gemini", model="g")


def test_effort_report_lists_allowed_levels_and_marks_the_set_one():
    assert catalog.effort_report(OPUS, "high") == ("OPUS 5.5 efforts: low, medium, high (set), xhigh, max. "
                                                   "Change it with /effort <level>.")
    assert "local models have no effort setting" in catalog.effort_report(MAIN, "high")
    assert "no effort setting" in catalog.effort_report(GEM, "high")
    assert "it runs at max" in catalog.effort_report(LUNA, "ultra")


def test_effort_not_allowed_says_what_it_will_run_at():
    assert catalog.effort_note(OPUS, "high") == ""
    assert catalog.effort_note(LUNA, "ultra") == "GPT-6 LUNA has no ultra (it allows low, medium, high, xhigh, max); it will run at max."
    assert catalog.clamp_effort(("medium", "high"), "low") == "medium"      # nothing below: its weakest
    assert catalog.effort_note(MAIN, "ultra") == ""


def test_effort_saves_into_config_yaml(tmp_path, monkeypatch):
    cfg = load_cfg(tmp_path, monkeypatch, LOCAL + "# my comment\n")
    monkeypatch.setattr(config, "_backed_up", True)
    config.save_values({"effort": "max", "favorites": ["main", "opus"]})
    text = (tmp_path / "config.yaml").read_text(encoding="utf-8")
    assert "# my comment" in text
    again = load_cfg(tmp_path, monkeypatch, text)
    assert again.effort == "max" and again.favorites == ["main", "opus"] and cfg.effort == "high"


# -- tool style per seat ------------------------------------------------------------------------------------------
def test_tool_style_follows_the_seat_then_the_global_setting():
    seats = {"a": Seat("a", "A", "http://x/v1", tool_style="classic"), "b": Seat("b", "B", "http://y/v1"),
             "opus": Seat("opus", "OPUS", "", provider="claude")}
    ag = Agent.__new__(Agent)
    ag.cfg = SimpleNamespace(tool_style="qwen", seats=seats)
    ag.seat_id = "a"
    assert ag.tool_style == "classic"
    ag.seat_id = "b"
    assert ag.tool_style == "qwen"
    ag.cfg.tool_style = "classic"
    assert ag.tool_style == "classic"
    ag.seat_id = "opus"
    assert ag.tool_style == "classic"      # an engine seat has none of its own: the global value, which its runner ignores
