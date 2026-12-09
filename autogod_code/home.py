"""The home tool: the user's smart-home devices (lights, plugs, TVs, scenes) through the Alexa web app's own API, so
AUTOGOD can do what "Alexa, turn off the lights" does without an Echo in the loop. No Alexa hardware or voice: only the
account's device list and the same control calls the Alexa app makes.

Login: a refresh token from an alexa-cookie2 proxy login (one line in a file, config `home.token_file`). It is traded
for session cookies at api.amazon.com, then /api/language hands out the csrf cookie every call needs. The cookies are
kept in ~/.autogod/home-cookies.json (0600) for COOKIE_LIFE and minted again when they run out or Amazon says 401.

This is not an official API. When Amazon changes its login the fix is a fresh refresh token, not new code.

Safety: alarms, cameras and Echo devices are never touched (SKIP_KINDS). A bare "all the lights" means the user's own
room (config `home.room`), never the whole account: a family account holds other people's rooms and other houses.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

AMAZON = "amazon.com"
ALEXA = f"https://alexa.{AMAZON}"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
COOKIE_LIFE = 12 * 3600       # mint fresh cookies after this many seconds
LIST_LIFE = 600               # the device and room lists are read again after this many seconds
TIMEOUT = 20.0

# Never controlled, never listed: an alarm, a camera or an Echo is not a light switch.
SKIP_KINDS = {"SECURITY_PANEL", "CAMERA", "ALEXA_VOICE_ENABLED", "GROUP"}

# action -> (the Alexa operation a device must support, the controlRequests parameters)
OPS = {
    "on": "turnOn",
    "off": "turnOff",
    "brightness": "setBrightness",
    "color": "setColor",
    "warmth": "setColorTemperature",
    "scene": "sceneActivate",
}
ACTIONS = ("list", "state", *OPS)
WHOLE_HOUSE = {"everywhere", "whole house", "the whole house", "every room", "all rooms", "entire house"}
MY_ROOM = {"", "all", "all lights", "all the lights", "the lights", "lights", "my room", "here", "room", "everything"}


class HomeError(Exception):
    """Something the model should read and tell the user (login gone, name not found)."""


@dataclass
class Device:
    id: str
    name: str
    kind: str                       # the Alexa icon type: LIGHT, SMARTPLUG, TV, SCENE_TRIGGER, THERMOSTAT...
    ops: frozenset[str]
    online: bool = True

    @property
    def short(self) -> str:
        return self.id[:8]


@dataclass
class Layout:
    devices: dict[str, Device] = field(default_factory=dict)      # id -> device (skipped kinds left out)
    rooms: dict[str, list[str]] = field(default_factory=dict)     # room name -> device ids
    read_at: float = 0.0


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def parse_layout(entities: list, groups: dict) -> Layout:
    """The account's devices and rooms from /api/behaviors/entities and /api/phoenix/group."""
    lay = Layout(read_at=time.time())
    for e in entities or []:
        kind = str((e.get("icon") or {}).get("value") or "OTHER")
        ops = frozenset(str(o) for o in e.get("supportedOperations") or [])
        if kind in SKIP_KINDS or not ops:
            continue
        lay.devices[e["id"]] = Device(e["id"], str(e.get("displayName") or "?").strip(), kind, ops,
                                      e.get("availability", "AVAILABLE") == "AVAILABLE")
    for g in (groups or {}).get("applianceGroups") or []:
        ids = [ep.get("entityId") for ep in g.get("chrEndpoints") or []]
        ids = [i for i in ids if i in lay.devices]
        if ids:
            lay.rooms[str(g.get("name") or "?").strip()] = ids
    return lay


def resolve(lay: Layout, target: str, my_room: str) -> tuple[list[Device], str]:
    """Device(s) for one target: a room, a device name, a short id, or a few of them split by commas.
    Returns (devices, the words that name what was picked). Raises HomeError on no match or an unclear one."""
    out: list[Device] = []
    said: list[str] = []
    parts = [p.strip() for p in str(target or "").split(",")] or [""]
    for part in parts:
        n = _norm(part)
        if n in {_norm(w) for w in WHOLE_HOUSE}:
            out += list(lay.devices.values())
            said.append("every room on the account")
            continue
        if n in {_norm(w) for w in MY_ROOM}:
            if not my_room:
                raise HomeError("No home room is set (config home.room), so 'all the lights' has no meaning yet. "
                                "Name a room or a device. Rooms: " + ", ".join(sorted(lay.rooms)))
            mine, words = resolve(lay, my_room, "")     # the setting may name a few rooms: "office, bedroom"
            out += mine
            said.append(words)
            continue
        rooms =[r for r in lay.rooms if _norm(r) == n]
        if rooms:
            out += [lay.devices[i] for i in lay.rooms[rooms[0]]]
            said.append(f"room {rooms[0]}")
            continue
        found = [d for d in lay.devices.values() if d.short == part.strip().lower()] \
            or [d for d in lay.devices.values() if _norm(d.name) == n]
        if not found and n:              # nothing by its full name: a unique room or device whose name holds the words
            loose_rooms = [r for r in lay.rooms if n in _norm(r)]
            found = [d for d in lay.devices.values() if n in _norm(d.name)]
            if not found and len(loose_rooms) == 1:
                out += [lay.devices[i] for i in lay.rooms[loose_rooms[0]]]
                said.append(f"room {loose_rooms[0]}")
                continue
        if not found:
            raise HomeError(f"Nothing named '{part}'. Call home with action list to see the rooms and devices.")
        if len(found) > 1:               # fourteen devices called "TV": never guess which
            raise HomeError(f"'{part}' matches {len(found)} devices: "
                            + "; ".join(f"{d.name} ({d.kind.lower()}, {room_of(lay, d.id) or 'no room'}, "
                                        f"id {d.short})" for d in found[:12])
                            + ". Ask the user which one, or pass the id as the target.")
        out += found
        said += [d.name for d in found]
    seen, uniq = set(), []
    for d in out:
        if d.id not in seen:
            seen.add(d.id)
            uniq.append(d)
    return uniq, ", ".join(said)


def room_of(lay: Layout, dev_id: str) -> str:
    return next((r for r, ids in lay.rooms.items() if dev_id in ids), "")


def listing(lay: Layout, my_room: str) -> str:
    """The rooms and devices as the model reads them: one line per device, the user's room first."""
    lines = []
    order = sorted(lay.rooms, key=lambda r: (_norm(r) not in _mine(my_room), r.lower()))
    for r in order:
        mine = "  (the user's own room: what 'the lights' means)" if _norm(r) in _mine(my_room) else ""
        lines.append(f"{r}{mine}:")
        lines += [f"  {_dev_line(lay.devices[i])}" for i in lay.rooms[r]]
    roomed = {i for ids in lay.rooms.values() for i in ids}
    loose = [d for d in lay.devices.values() if d.id not in roomed and d.kind != "SCENE_TRIGGER"]
    if loose:
        lines.append("No room:")
        lines += [f"  {_dev_line(d)}" for d in sorted(loose, key=lambda d: d.name.lower())]
    scenes = sorted((d for d in lay.devices.values() if d.kind == "SCENE_TRIGGER"), key=lambda d: d.name.lower())
    if scenes:
        lines.append("Scenes (action scene): " + ", ".join(d.name for d in scenes))
    lines.append("Names used by more than one device need the id as the target.")
    return "\n".join(lines)


def _mine(my_room: str) -> set[str]:
    return {_norm(r) for r in my_room.split(",") if r.strip()}


def _dev_line(d: Device) -> str:
    can = [a for a, op in OPS.items() if op in d.ops and a not in ("on", "off", "scene")]
    return (f"{d.name} [{d.kind.lower()}, id {d.short}]" + (f" can: on/off, {', '.join(can)}" if can else "")
            + ("" if d.online else " (offline)"))


def control_params(action: str, value: str) -> dict:
    """The parameters of one controlRequest. Raises HomeError on a bad value."""
    op = OPS[action]
    v = str(value or "").strip()
    if action in ("on", "off", "scene"):
        return {"action": op}
    if action == "brightness":
        if not re.fullmatch(r"\d{1,3}", v) or not 0 <= int(v) <= 100:
            raise HomeError("brightness needs a value from 0 to 100.")
        return {"action": op, "brightness": v}
    if action == "color":
        if not v:
            raise HomeError("color needs a color name (red, blue, purple, warm white...).")
        return {"action": op, "colorName": _norm(v).replace(" ", "_")}
    if action == "warmth":
        if re.fullmatch(r"\d{4,5}", v):
            return {"action": op, "colorTemperatureInKelvin": v}
        if not v:
            raise HomeError("warmth needs warm_white, soft_white, white, daylight_white or cool_white, or kelvin.")
        return {"action": op, "colorTemperatureName": _norm(v).replace(" ", "_")}
    raise HomeError(f"unknown action {action}")


class Home:
    """One account. Cheap to make; the first call logs in."""

    def __init__(self, token_file: Path, room: str = "", cookie_file: Path | None = None):
        self.token_file = Path(token_file).expanduser()
        self.room = room
        self.cookie_file = cookie_file or Path("~/.autogod/home-cookies.json").expanduser()
        self.cookies: dict[str, str] = {}
        self.made = 0.0
        self.lay: Layout | None = None

    # -- login ----------------------------------------------------------------------------------------------
    def _load_cookies(self) -> None:
        try:
            d = json.loads(self.cookie_file.read_text(encoding="utf-8"))
            if time.time() - float(d.get("made", 0)) < COOKIE_LIFE and d.get("cookies", {}).get("csrf"):
                self.cookies, self.made = dict(d["cookies"]), float(d["made"])
        except (OSError, ValueError, TypeError):
            pass

    def _save_cookies(self) -> None:
        try:
            self.cookie_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cookie_file.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"made": self.made, "cookies": self.cookies}, f)
            os.replace(tmp, self.cookie_file)
        except OSError:
            pass

    async def _login(self, c: httpx.AsyncClient) -> None:
        try:
            token = self.token_file.read_text(encoding="utf-8").strip()
        except OSError:
            raise HomeError(f"No Alexa login on this machine ({self.token_file} is missing). The smart-home tool "
                            "only works where that file is.") from None
        r = await c.post(f"https://api.{AMAZON}/ap/exchangetoken/cookies",
                         data={"app_name": "Amazon Alexa", "requested_token_type": "auth_cookies",
                               "domain": f"www.{AMAZON}", "source_token_type": "refresh_token", "source_token": token},
                         headers={"x-amzn-identity-auth-domain": f"api.{AMAZON}"})
        try:
            jar = r.json()["response"]["tokens"]["cookies"]
        except (ValueError, KeyError, TypeError):
            raise HomeError(f"Amazon refused the saved Alexa login (HTTP {r.status_code}). It needs a fresh "
                            "refresh token from the alexa-cookie2 proxy login.") from None
        cookies = {str(k["Name"]): str(k["Value"]) for dom, ks in jar.items() if AMAZON in dom for k in ks}
        r = await c.get(f"{ALEXA}/api/language", headers=self._headers(cookies, csrf=False), follow_redirects=True)
        for name, val in r.cookies.items():
            cookies[name] = val
        if "csrf" not in cookies:
            raise HomeError("Logged in to Amazon but got no csrf cookie from the Alexa app; the API may have moved.")
        self.cookies, self.made = cookies, time.time()
        self._save_cookies()

    def _headers(self, cookies: dict[str, str], csrf: bool = True) -> dict[str, str]:
        h = {"User-Agent": UA, "Accept": "application/json", "Content-Type": "application/json; charset=UTF-8",
             "Referer": f"{ALEXA}/spa/index.html", "Origin": ALEXA,
             "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())}
        if csrf:
            h["csrf"] = cookies.get("csrf", "")
        return h

    async def _call(self, c: httpx.AsyncClient, method: str, path: str, body: dict | None = None):
        if not self.cookies:
            self._load_cookies()
        if not self.cookies:
            await self._login(c)
        for attempt in (0, 1):
            r = await c.request(method, f"{ALEXA}{path}", headers=self._headers(self.cookies),
                                content=json.dumps(body) if body is not None else None)
            if r.status_code in (401, 403) and attempt == 0:
                await self._login(c)
                continue
            if r.status_code >= 400:
                raise HomeError(f"Alexa answered HTTP {r.status_code} for {path.split('?')[0]}.")
            try:
                return r.json()
            except ValueError:
                raise HomeError(f"Alexa sent an empty or odd answer for {path.split('?')[0]} "
                                f"(HTTP {r.status_code}).") from None

    async def layout(self, c: httpx.AsyncClient, fresh: bool = False) -> Layout:
        if self.lay and not fresh and time.time() - self.lay.read_at < LIST_LIFE:
            return self.lay
        ents = await self._call(c, "GET", "/api/behaviors/entities?skillId=amzn1.ask.1p.smarthome")
        groups = await self._call(c, "GET", "/api/phoenix/group")
        self.lay = parse_layout(ents, groups)
        return self.lay

    # -- the tool -------------------------------------------------------------------------------------------
    async def run(self, action: str, target: str = "", value: str = "") -> str:
        action = str(action or "").strip().lower()
        if action not in ACTIONS:
            raise HomeError(f"action must be one of: {', '.join(ACTIONS)}.")
        async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False) as c:
            lay = await self.layout(c, fresh=action == "list")
            if action == "list":
                return listing(lay, self.room)
            devs, said = resolve(lay, target, self.room)
            if action == "state":
                return await self._state(c, lay, devs)
            op = OPS[action]
            params = control_params(action, value)
            can = [d for d in devs if op in d.ops]
            cant = [d for d in devs if op not in d.ops]
            if not can:
                raise HomeError(f"None of {said} can do {action}." + (
                    f" ({', '.join(d.name for d in cant[:8])})" if cant else ""))
            body = {"controlRequests": [{"entityId": d.id, "entityType": "APPLIANCE", "parameters": params}
                                        for d in can]}
            res = await self._call(c, "PUT", "/api/phoenix/state", body)
            return _report(action, value, can, cant, res)

    async def _state(self, c: httpx.AsyncClient, lay: Layout, devs: list[Device]) -> str:
        body = {"stateRequests": [{"entityId": d.id, "entityType": "ENTITY"} for d in devs[:40]]}
        res = await self._call(c, "POST", "/api/phoenix/state", body)
        by_id = {d.id: d for d in devs}
        lines = []
        for st in res.get("deviceStates") or []:
            d = by_id.get(st.get("entity", {}).get("entityId", ""))
            vals = {}
            for cap in st.get("capabilityStates") or []:
                try:
                    cs = json.loads(cap) if isinstance(cap, str) else cap
                    vals[cs["name"]] = cs["value"]
                except (ValueError, KeyError, TypeError):
                    continue
            lines.append(f"{d.name if d else '?'}: " + _state_words(vals))
        for err in res.get("errors") or []:
            d = by_id.get(err.get("entity", {}).get("entityId", ""))
            lines.append(f"{d.name if d else '?'}: no answer ({err.get('code', 'error')})")
        return "\n".join(lines) or "Alexa sent no state for those devices."


def _state_words(v: dict) -> str:
    out = []
    if "powerState" in v:
        out.append(str(v["powerState"]).lower())
    if "brightness" in v:
        out.append(f"brightness {v['brightness']}%")
    if isinstance(v.get("color"), dict):
        out.append(f"hue {round(float(v['color'].get('hue', 0)))}")
    if "colorTemperatureInKelvin" in v:
        out.append(f"{v['colorTemperatureInKelvin']} K")
    if isinstance(v.get("connectivity"), dict) and v["connectivity"].get("value") != "OK":
        out.append("unreachable")
    return ", ".join(out) or "no state"


def _report(action: str, value: str, can: list[Device], cant: list[Device], res: dict) -> str:
    ok, bad = [], []
    by_id = {d.id: d for d in can}
    for r in res.get("controlResponses") or []:
        d = by_id.get(r.get("entityId", ""))
        (ok if r.get("code") == "SUCCESS" else bad).append(f"{d.name if d else '?'}"
                                                           + ("" if r.get("code") == "SUCCESS" else f" ({r.get('code')})"))
    for e in res.get("errors") or []:
        d = by_id.get(e.get("entity", {}).get("entityId", "") or e.get("entityId", ""))
        bad.append(f"{d.name if d else '?'} ({e.get('code') or e.get('message') or 'error'})")
    what = action + (f" {value}" if value and action not in ("on", "off", "scene") else "")
    lines = [f"{what}: done for {', '.join(ok)}." if ok else f"{what}: nothing confirmed it."]
    if bad:
        lines.append("Failed: " + ", ".join(bad) + ".")
    if cant:
        lines.append(f"Skipped (cannot {action}): " + ", ".join(d.name for d in cant[:10]) + ".")
    return "\n".join(lines)
