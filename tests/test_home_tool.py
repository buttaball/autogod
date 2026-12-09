"""The home tool (home.py): reading the Alexa account's devices and rooms, picking targets, the control parameters,
and the safety rules (no alarms/cameras/Echos, "the lights" = the user's room, duplicate names never guessed).
No network: Home's HTTP calls are replaced with canned answers."""
import asyncio
import json

import pytest

from autogod_code import home as h
from autogod_code.tool_schemas import HOME_SCHEMA


def ent(id_, name, kind, ops=("turnOn", "turnOff")):
    return {"id": id_, "displayName": name, "icon": {"value": kind}, "supportedOperations": list(ops),
            "availability": "AVAILABLE"}


ENTS = [
    ent("aaaaaaaa-1", "Desk lamp", "LIGHT", ("turnOn", "turnOff", "setBrightness", "setColor")),
    ent("bbbbbbbb-2", "Fan plug", "SMARTPLUG"),
    ent("cccccccc-3", "Ceiling left", "LIGHT", ("turnOn", "turnOff", "setBrightness")),
    ent("dddddddd-4", "TV", "TV"),
    ent("eeeeeeee-5", "TV", "TV"),
    ent("ffffffff-6", "Alarm panel", "SECURITY_PANEL", ("controlSecurityPanel",)),
    ent("99999999-7", "Door camera", "CAMERA", ("turnOn",)),
    ent("88888888-8", "Speaker", "ALEXA_VOICE_ENABLED", ("turnOn",)),
    ent("77777777-9", "Bright scene", "SCENE_TRIGGER", ("sceneActivate",)),
    ent("66666666-0", "Hall sensor", "OTHER", ()),
]
GROUPS = {"applianceGroups": [
    {"name": "Office", "chrEndpoints": [{"entityId": "aaaaaaaa-1"}, {"entityId": "bbbbbbbb-2"}]},
    {"name": "Living room", "chrEndpoints": [{"entityId": "cccccccc-3"}, {"entityId": "ffffffff-6"}]},
    {"name": "Empty", "chrEndpoints": []},
]}


@pytest.fixture
def lay():
    return h.parse_layout(ENTS, GROUPS)


def test_layout_skips_alarms_cameras_echos_and_dead_entries(lay):
    names = {d.name for d in lay.devices.values()}
    assert {"Alarm panel", "Door camera", "Speaker", "Hall sensor"}.isdisjoint(names)
    assert lay.rooms == {"Office": ["aaaaaaaa-1", "bbbbbbbb-2"], "Living room": ["cccccccc-3"]}


def test_the_lights_means_my_room_never_the_house(lay):
    for t in ("", "all the lights", "lights", "everything", "my room"):
        devs, _ = h.resolve(lay, t, "Office")
        assert [d.name for d in devs] == ["Desk lamp", "Fan plug"], t


def test_no_room_set_refuses_a_bare_all(lay):
    with pytest.raises(h.HomeError, match="No home room"):
        h.resolve(lay, "all the lights", "")


def test_my_room_can_be_a_few_rooms(lay):
    devs, _ = h.resolve(lay, "the lights", "Office, Living room")
    assert [d.name for d in devs] == ["Desk lamp", "Fan plug", "Ceiling left"]
    assert [ln for ln in h.listing(lay, "Office, Living room").splitlines() if "own room" in ln] == [
        "Living room  (the user's own room: what 'the lights' means):",
        "Office  (the user's own room: what 'the lights' means):"]


def test_everywhere_is_every_device(lay):
    devs, _ = h.resolve(lay, "everywhere", "Office")
    assert len(devs) == len(lay.devices)


def test_rooms_devices_ids_and_lists(lay):
    assert [d.name for d in h.resolve(lay, "living room", "")[0]] == ["Ceiling left"]
    assert [d.name for d in h.resolve(lay, "fan", "")[0]] == ["Fan plug"]          # part of a name
    assert [d.id for d in h.resolve(lay, "dddddddd", "")[0]] == ["dddddddd-4"]               # a short id
    assert [d.name for d in h.resolve(lay, "Desk lamp, Ceiling left", "")[0]] == ["Desk lamp", "Ceiling left"]
    assert [d.name for d in h.resolve(lay, "ceiling", "")[0]] == ["Ceiling left"]


def test_duplicate_names_are_never_guessed(lay):
    with pytest.raises(h.HomeError, match="matches 2 devices.*dddddddd.*eeeeeeee"):
        h.resolve(lay, "TV", "")


def test_unknown_name(lay):
    with pytest.raises(h.HomeError, match="Nothing named 'garage'"):
        h.resolve(lay, "garage", "")


def test_control_params():
    assert h.control_params("off", "") == {"action": "turnOff"}
    assert h.control_params("brightness", "40") == {"action": "setBrightness", "brightness": "40"}
    assert h.control_params("color", "Light Blue") == {"action": "setColor", "colorName": "light_blue"}
    assert h.control_params("warmth", "2700") == {"action": "setColorTemperature", "colorTemperatureInKelvin": "2700"}
    assert h.control_params("warmth", "warm white")["colorTemperatureName"] == "warm_white"
    for bad in ("", "101", "dim"):
        with pytest.raises(h.HomeError):
            h.control_params("brightness", bad)


def test_listing_puts_my_room_first_and_flags_it(lay):
    text = h.listing(lay, "Office")
    assert text.splitlines()[0].startswith("Office") and "the user's own room" in text.splitlines()[0]
    assert "Scenes (action scene): Bright scene" in text
    assert "Alarm panel" not in text and "Speaker" not in text


class FakeHome(h.Home):
    """Home with the HTTP layer swapped for canned answers; records every call."""

    def __init__(self, tmp_path):
        super().__init__(tmp_path / "token", "Office", tmp_path / "cookies.json")
        self.calls = []

    async def _call(self, c, method, path, body=None):
        self.calls.append((method, path, body))
        if "entities" in path:
            return ENTS
        if "group" in path:
            return GROUPS
        if method == "PUT":
            return {"controlResponses": [{"entityId": r["entityId"], "code": "SUCCESS"}
                                         for r in body["controlRequests"]], "errors": []}
        return {"deviceStates": [{"entity": {"entityId": "aaaaaaaa-1"}, "capabilityStates": [
            json.dumps({"name": "powerState", "value": "ON"}), json.dumps({"name": "brightness", "value": 20})]}]}


def test_off_sends_one_request_for_the_whole_room(tmp_path):
    fh = FakeHome(tmp_path)
    out = asyncio.run(fh.run("off", "all the lights"))
    put = [c for c in fh.calls if c[0] == "PUT"]
    assert len(put) == 1 and {r["entityId"] for r in put[0][2]["controlRequests"]} == {"aaaaaaaa-1", "bbbbbbbb-2"}
    assert all(r["parameters"] == {"action": "turnOff"} for r in put[0][2]["controlRequests"])
    assert out.startswith("off: done for Desk lamp, Fan plug.")


def test_brightness_skips_what_cannot_dim(tmp_path):
    fh = FakeHome(tmp_path)
    out = asyncio.run(fh.run("brightness", "", "30"))
    put = [c for c in fh.calls if c[0] == "PUT"][0][2]["controlRequests"]
    assert [r["entityId"] for r in put] == ["aaaaaaaa-1"]
    assert "Skipped (cannot brightness): Fan plug." in out


def test_state_words(tmp_path):
    fh = FakeHome(tmp_path)
    assert asyncio.run(fh.run("state", "Desk lamp")) == "Desk lamp: on, brightness 20%"


def test_bad_action(tmp_path):
    with pytest.raises(h.HomeError, match="action must be one of"):
        asyncio.run(FakeHome(tmp_path).run("unlock", "front door"))


def test_missing_login_file_says_so(tmp_path):
    hm = h.Home(tmp_path / "nope.txt", "Office", tmp_path / "c.json")
    with pytest.raises(h.HomeError, match="No Alexa login on this machine"):
        asyncio.run(hm.run("list"))


def test_schema_has_why_and_the_actions():
    p = HOME_SCHEMA["function"]["parameters"]
    assert p["required"][:2] == ["why", "action"]
    assert set(p["properties"]["action"]["enum"]) == set(h.ACTIONS)
