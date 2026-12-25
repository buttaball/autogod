#!/usr/bin/env python3
"""AUTOGOD's desktop server for Fedora/GNOME on Wayland (comet).

Started from ESP32-S3/claude-computer-use-mcp-linux (MIT, commit 95b68e6, read line by line): its
screenshots, uinput mouse and keyboard and JSON-RPC loop are kept below. AUTOGOD added what made Qwen4 fail by pixels
alone (Settings test: it couldn't tell GNOME's quick-settings icons apart):

  * snapshot -> every button, row and field on screen BY NAME, from the accessibility tree (AT-SPI), each with an id
  * click id -> presses that element. Inside an app it is AT-SPI's own action, no mouse: on Wayland an app can't know
                where its window is, so its elements have no screen position to aim at. GNOME's own top bar, dock and
                menus do know theirs, so those get a real mouse click at the element's centre.
  * app      -> opens an app by name, so nothing has to dig through menus

Runs with the system python (/usr/bin/python3: PyGObject with Atspi, python3-evdev, Pillow). Stdio, no network.
---- original header ----
Claude Computer-Use MCP server for GNOME/Wayland (Ubuntu).

A zero-SDK, stdio JSON-RPC MCP server that gives Claude Code desktop control
on a Wayland session where the official Computer Use feature isn't available:

  * screenshots  -> xdg-desktop-portal Screenshot (no prompt on GNOME 50)
  * mouse        -> a virtual ABSOLUTE pointer via /dev/uinput (evdev)
  * keyboard     -> a virtual keyboard via /dev/uinput (evdev)

The uinput devices enter below the compositor exactly like real USB hardware,
so they work identically under Wayland and X11. We never ``grab`` anything, so
the user's real mouse/keyboard stay live and can always take over.

Dependencies (all already present on the target machine): python3, evdev,
PyGObject (gi), Pillow. No `mcp` package required.
"""
from __future__ import annotations

import base64
import functools
import json
import os
import re
import subprocess
import select
import struct
import sys
import threading
import time
import traceback
import unicodedata

try:
    from . import web_link as _web
except ImportError:                                    # run by itself, as a program
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))
    import web_link as _web

# ---------------------------------------------------------------------------
# stderr logging only -- stdout is the JSON-RPC channel and must stay clean.
# ---------------------------------------------------------------------------
def log(*a):
    print("[computer-use]", *a, file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# Screenshot via xdg-desktop-portal (works non-interactively on GNOME 50).
# ---------------------------------------------------------------------------
import gi  # noqa: E402
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

_bus = None
_shot_seq = 0
# Path of the most recent portal screenshot, kept only so we can retry its
# deletion next time if an earlier delete failed (self-healing — we never touch
# any file but the exact one we just created).
_last_shot_path = None


def _get_bus():
    """Connect to the session bus lazily (so import works with no bus, e.g. CI)."""
    global _bus
    if _bus is None:
        _bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    return _bus


def _portal_screenshot() -> str:
    """Trigger a portal screenshot; return the local PNG path."""
    global _shot_seq
    _shot_seq += 1
    bus = _get_bus()
    token = "cu%d_%d" % (os.getpid(), _shot_seq)
    loop = GLib.MainLoop()
    out = {}
    sender = bus.get_unique_name()
    handle = "/org/freedesktop/portal/desktop/request/%s/%s" % (
        sender[1:].replace(".", "_"), token)

    def on_resp(conn, s, obj, iface, sig, params):
        code, res = params.unpack()
        out["code"] = code
        out["uri"] = res.get("uri", "")
        loop.quit()

    sub = bus.signal_subscribe(
        "org.freedesktop.portal.Desktop",
        "org.freedesktop.portal.Request", "Response", handle, None,
        Gio.DBusSignalFlags.NONE, on_resp)
    opts = {
        "interactive": GLib.Variant("b", False),
        "handle_token": GLib.Variant("s", token),
    }
    bus.call_sync(
        "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
        "org.freedesktop.portal.Screenshot", "Screenshot",
        GLib.Variant("(sa{sv})", ("", opts)), None,
        Gio.DBusCallFlags.NONE, 20000, None)
    GLib.timeout_add_seconds(15, lambda: (out.update(code=99), loop.quit()))
    loop.run()
    bus.signal_unsubscribe(sub)
    if out.get("code") != 0 or not out.get("uri"):
        raise RuntimeError("portal screenshot failed (code %s)" % out.get("code"))
    return out["uri"].replace("file://", "")


def _png_size(path: str):
    with open(path, "rb") as f:
        head = f.read(24)
    return struct.unpack(">II", head[16:24])


# ---------------------------------------------------------------------------
# Virtual input devices via /dev/uinput.
# ---------------------------------------------------------------------------
from evdev import UInput, AbsInfo, ecodes as E  # noqa: E402

# Screen size is detected lazily (on first pointer use) from a real screenshot
# so the pointer's coordinate space is identical to screenshot pixels (click
# where you see). Keeping it lazy means import touches no display/hardware, so
# the server can be imported and self-tested in CI. Falls back to 1920x1080 if
# detection fails (e.g. launched while the screen is locked).
SCREEN_W = None
SCREEN_H = None


def _monitor_size():
    """The one monitor's size in real pixels, asked from Mutter: 10 ms, against ~2 s for a screenshot.
    None when it can't say, or with several monitors: the pointer then needs the whole desktop, which a screenshot has."""
    try:
        got = _get_bus().call_sync("org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
                                   "org.gnome.Mutter.DisplayConfig", "GetCurrentState", None, None,
                                   Gio.DBusCallFlags.NONE, 2000, None).unpack()
        monitors, logical = got[1], got[2]
        if len(logical) != 1 or logical[0][3] != 0:          # several, or a turned screen
            return None
        name = logical[0][5][0][0]
        for spec, modes, _ in monitors:
            if spec[0] == name:
                return next(((m[1], m[2]) for m in modes if m[6].get("is-current")), None)
    except Exception as exc:
        log("monitor size not read: %s" % exc)
    return None


def _ensure_screen():
    global SCREEN_W, SCREEN_H
    if SCREEN_W is not None:
        return
    if size := _monitor_size():
        SCREEN_H, SCREEN_W = size[1], size[0]
        return
    try:
        shot = _portal_screenshot()
        SCREEN_W, SCREEN_H = _png_size(shot)
        try:
            os.remove(shot)
        except OSError:
            pass
        log("screen detected: %dx%d" % (SCREEN_W, SCREEN_H))
    except Exception as exc:
        SCREEN_W, SCREEN_H = 1920, 1080
        log("screen detect failed (%s); defaulting to %dx%d" % (exc, SCREEN_W, SCREEN_H))

# ---- US-layout character map: char -> (KEY_code, needs_shift) --------------
def _mk_char_map():
    m = {}
    for c in "abcdefghijklmnopqrstuvwxyz":
        m[c] = (getattr(E, "KEY_" + c.upper()), False)
        m[c.upper()] = (getattr(E, "KEY_" + c.upper()), True)
    for d in "0123456789":
        m[d] = (getattr(E, "KEY_" + d), False)
    shifted_digits = {"!": "1", "@": "2", "#": "3", "$": "4", "%": "5",
                      "^": "6", "&": "7", "*": "8", "(": "9", ")": "0"}
    for sym, d in shifted_digits.items():
        m[sym] = (getattr(E, "KEY_" + d), True)
    punct = {
        "-": ("MINUS", False), "_": ("MINUS", True),
        "=": ("EQUAL", False), "+": ("EQUAL", True),
        "[": ("LEFTBRACE", False), "{": ("LEFTBRACE", True),
        "]": ("RIGHTBRACE", False), "}": ("RIGHTBRACE", True),
        "\\": ("BACKSLASH", False), "|": ("BACKSLASH", True),
        ";": ("SEMICOLON", False), ":": ("SEMICOLON", True),
        "'": ("APOSTROPHE", False), '"': ("APOSTROPHE", True),
        "`": ("GRAVE", False), "~": ("GRAVE", True),
        ",": ("COMMA", False), "<": ("COMMA", True),
        ".": ("DOT", False), ">": ("DOT", True),
        "/": ("SLASH", False), "?": ("SLASH", True),
        " ": ("SPACE", False), "\t": ("TAB", False), "\n": ("ENTER", False),
    }
    for ch, (name, sh) in punct.items():
        m[ch] = (getattr(E, "KEY_" + name), sh)
    return m


CHAR_MAP = _mk_char_map()

# ---- named keys for key() chords ------------------------------------------
NAMED_KEYS = {
    "enter": E.KEY_ENTER, "return": E.KEY_ENTER, "tab": E.KEY_TAB,
    "space": E.KEY_SPACE, "backspace": E.KEY_BACKSPACE, "bksp": E.KEY_BACKSPACE,
    "delete": E.KEY_DELETE, "del": E.KEY_DELETE, "escape": E.KEY_ESC,
    "esc": E.KEY_ESC, "up": E.KEY_UP, "down": E.KEY_DOWN, "left": E.KEY_LEFT,
    "right": E.KEY_RIGHT, "home": E.KEY_HOME, "end": E.KEY_END,
    "pageup": E.KEY_PAGEUP, "pgup": E.KEY_PAGEUP, "pagedown": E.KEY_PAGEDOWN,
    "pgdn": E.KEY_PAGEDOWN, "insert": E.KEY_INSERT, "menu": E.KEY_COMPOSE,
    "capslock": E.KEY_CAPSLOCK, "printscreen": E.KEY_SYSRQ, "print": E.KEY_SYSRQ,
}
for _i in range(1, 13):
    NAMED_KEYS["f%d" % _i] = getattr(E, "KEY_F%d" % _i)
for _d in "abcdefghijklmnopqrstuvwxyz0123456789":
    NAMED_KEYS[_d] = CHAR_MAP[_d][0]

MOD_KEYS = {
    "ctrl": E.KEY_LEFTCTRL, "control": E.KEY_LEFTCTRL,
    "alt": E.KEY_LEFTALT, "option": E.KEY_LEFTALT,
    "shift": E.KEY_LEFTSHIFT,
    "super": E.KEY_LEFTMETA, "meta": E.KEY_LEFTMETA, "win": E.KEY_LEFTMETA,
    "cmd": E.KEY_LEFTMETA, "command": E.KEY_LEFTMETA,
}

# ---- virtual devices: created lazily on first use (keeps import hardware-free)
_all_key_codes = sorted(set(
    [v[0] for v in CHAR_MAP.values()]
    + list(NAMED_KEYS.values()) + list(MOD_KEYS.values()) + [E.KEY_BRIGHTNESSUP, E.KEY_BRIGHTNESSDOWN]))
_kbd = None
_ptr = None
_cursor = None  # last known pointer position, or None until the pointer exists

BUTTONS = {"left": E.BTN_LEFT, "right": E.BTN_RIGHT, "middle": E.BTN_MIDDLE}


_hands_lock = threading.RLock()


def warm():
    """Make the mouse and keyboard as the server starts, in the background. A key or click that comes sooner waits only
    for its own one to be noticed."""
    try:
        with _hands_lock:
            _make_kbd()
            _make_pointer()
    except Exception as exc:                  # no uinput: the first click says so itself
        log("mouse and keyboard not made yet: %s" % exc)


class _Hand(UInput):
    """evdev tries for 2 s to open each new device for reading, which this user may not and nothing here needs: 4 of the
    5.5 s the first key took."""
    def _find_device(self, fd):
        return None

    def syn(self):
        global _ours
        super().syn()
        _ours = time.monotonic()


_ours = 0.0              # when a key or the mouse was last moved from here
BY_HAND = 80             # ms: GNOME's own clock of the last input is this close to _ours when it was ours


_front = (None, ())      # the app that was last in front, and all windows there were then


_main = None             # the window that was last in front, bubbles aside
_ASKS_FOR = re.compile(r"\bwants to\b|\bwould like to\b", re.I)


def _site_asks(wins):
    """(the browser's question for a site, the window it is over): "www.google.com wants to: Know your location". It has
    the keyboard and says so nowhere, so nothing was in front and every sentence failed."""
    if any(w[3] for w in wins):
        return None, None
    ask = next((w for w in wins if BROWSERS.search(w[0]) and w[2].get_role_name() == "dialog" and _ASKS_FOR.search(w[1] or "")
                and "showing" in _states(w[2])), None)
    if ask is None:
        return None, None
    under = [w for w in wins if w[0] == ask[0] and w[2].get_role_name() == "frame" and "showing" in _states(w[2])]
    return ask, next((w for w in under if w[2] == _main), None) or (_main_one(under) if under else None)


def _wave_off():
    """Close a site's question without an answer to it: escape gives it nothing. Keys go to the page after that."""
    for _ in range(3):
        if _site_asks(_windows())[0] is None:
            return
        kbd_chord("Escape")
        _wait(lambda: _site_asks(_windows())[0] is None, 0.6)


_PLAYER = re.compile(r"^picture[ -]in[ -]picture$", re.I)


def _player(wins):
    """(a browser's floating mini player that has the keyboard, the browser's window behind it), else (None, None).
    Opera puts one up by itself when a tab with a video is left, and then every key went to the video."""
    mini = next((w for w in wins if w[3] and _PLAYER.match(w[1]) and BROWSERS.search(w[0])), None)
    if mini is None:
        return None, None
    under = [w for w in wins if w[0] == mini[0] and w[2].get_role_name() == "frame" and not _PLAYER.match(w[1]) and w[1]]
    return (mini, next((w for w in under if w[2] == _main), None) or _main_one(under)) if under else (None, None)


def _off_player(frame=None):
    """Give the keyboard back to the browser's window behind its mini player: a click on the tab that is already
    showing, which changes nothing. The video goes on playing. True when the window has it."""
    mini, under = _player(_windows())
    if mini is None or frame is not None and under[2] != frame:
        return False
    At = _at()
    try:
        every = At.CollectionMatchType.ALL
        picked = At.StateSet.new([])
        picked.add(At.StateType.SELECTED)
        tabs = under[2].get_matches(At.MatchRule.new(picked, every, {}, every, [At.Role.PAGE_TAB], At.CollectionMatchType.ANY,
                                                     [], every, False), At.CollectionSortOrder.CANONICAL, 0, True)
        at, e = _origin(under[2]), tabs[0].get_extents(At.CoordType.WINDOW)
        x, y = at[0] + e.x + e.width / 3, at[1] + e.y + e.height / 2
        floating = [w for w in _shell_windows() if w[2] < e.width * 40 and abs(w[2] - mini[2].get_extents(At.CoordType.WINDOW).width) < 4]
        if e.width <= 0 or _covered((x, y), floating):
            return False
    except Exception as exc:
        log("leaving the mini player: %s" % exc)
        return False
    k = _shell_scale()
    ptr_move(x * k - 24, y * k)
    time.sleep(0.12)
    ptr_move(x * k, y * k)
    time.sleep(0.12)
    ptr_click(int(x * k), int(y * k))
    return _wait(lambda: "active" in _states(under[2]), 1.0)


def _unreadable(wins):
    """The window GNOME has on top is one that shows nothing of itself (a game, an app with no accessibility): no window
    that can be read is in front, and none is of its size. Said at once, without waiting for it to say something."""
    if any(w[3] for w in wins):
        return False
    try:
        top = _shell_windows()[-1]
        sizes = [w[2].get_extents(_at().CoordType.WINDOW) for w in wins]
    except Exception:
        return False
    return not any(0 <= top[2] - f.width <= 160 and abs((top[2] - f.width) - (top[3] - f.height)) <= 4 for f in sizes)


NO_NAMES = ("Focused: a window that shows no names (it can't be read). Only type, key and a screenshot work in it, "
            "not click by name or id")


_overview_at = float("-inf")     # when super was last pressed on purpose


def _overview(shut=False):
    """GNOME's overview (Activities, the zoomed-out view) is up. shut: put it away. It covers every window, and nothing can be
    typed, scrolled or pressed in one until it is gone: a mouse in the hot corner opened it, and six sentences in a row
    went nowhere."""
    call = ["gdbus", "call", "--session", "--timeout", "1", "-d", "org.gnome.Shell", "-o", "/org/gnome/Shell", "-m"]
    try:
        if shut:
            subprocess.run([*call, "org.freedesktop.DBus.Properties.Set", "org.gnome.Shell", "OverviewActive", "<false>"],
                           capture_output=True, timeout=2, stdin=subprocess.DEVNULL)
            return not _wait(lambda: not _overview(), 1.5)
        return "true" in subprocess.run([*call, "org.freedesktop.DBus.Properties.Get", "org.gnome.Shell", "OverviewActive"],
                                        capture_output=True, text=True, timeout=2, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return False


def _in_sight():
    """The window that has the keyboard is one that can be read. The hands go by the names on the screen: a "close this
    tab" of theirs went into an Opera they could not see."""
    global _front, _main
    began = time.monotonic()
    until = began + 0.6                          # a window that is just coming up
    while True:
        wins = _windows()
        if front := next((w[2] for w in wins if w[3]), None):
            _front = front.get_parent(), [w[2] for w in wins]
            _main = _main if _player(wins)[0] else front
            return True
        if _site_asks(wins)[0] is not None:
            return True
        # Opera's little bubbles have the keyboard and don't say so: a window its app has just put up
        if any(w[2] not in _front[1] and w[2].get_parent() == _front[0] and "showing" in _states(w[2]) for w in wins):
            return True
        if time.monotonic() > until or time.monotonic() - began > 0.15 and _unreadable(wins):
            return False
        time.sleep(0.05)


_media_at = []           # when a video or a sound last kept the screen awake, or stopped doing so


def _watch_media():
    """GNOME starts its idle clock over each time a program begins or stops keeping the screen awake, as if somebody had
    touched the mouse: a new tab over a playing video was "you took over". Written down as it
    happens, on a thread and a connection of its own."""
    import threading

    def changed(_c, _s, _p, _i, _n, what):
        if "InhibitedActions" in what.unpack()[1]:
            _media_at.append(time.monotonic())
            del _media_at[:-20]

    def run():
        try:
            ctx = GLib.MainContext.new()
            ctx.push_thread_default()
            bus = Gio.DBusConnection.new_for_address_sync(
                Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None),
                Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
            bus.signal_subscribe(None, "org.freedesktop.DBus.Properties", "PropertiesChanged", "/org/gnome/SessionManager",
                                 "org.gnome.SessionManager", Gio.DBusSignalFlags.NONE, changed)
            GLib.MainLoop.new(ctx, False).run()
        except Exception as exc:
            log("not watching for videos: %s" % exc)
    threading.Thread(target=run, daemon=True, name="media-watch").start()


def _took_over(job_ms):
    """They used the mouse or the keyboard themselves since a job of the hands began (job_ms ago). A video that starts or stops
    looks the same to GNOME, for one moment: word of it may come a little after."""
    began = time.monotonic() - job_ms / 1000
    for wait in (0.0, 0.03, 0.05):
        time.sleep(wait)
        if not (at := _his_input(began)):
            return False
        if any(abs(at - m) < 0.06 for m in _media_at):
            return False
    return True


def _his_input(began):
    """When GNOME last saw input that is newer than the job and than the last one made here, 0 for none or can't tell."""
    try:
        idle = _get_bus().call_sync("org.gnome.Mutter.IdleMonitor", "/org/gnome/Mutter/IdleMonitor/Core",
                                    "org.gnome.Mutter.IdleMonitor", "GetIdletime", None, None,
                                    Gio.DBusCallFlags.NONE, 300, None).unpack()[0]
    except Exception as exc:
        log("idle time unknown: %s" % exc)
        return 0
    at = time.monotonic() - idle / 1000
    return at if at - BY_HAND / 1000 > max(began, _ours) else 0


_ready = {}              # "kbd" | "ptr" -> when GNOME has had time to notice it


def _ensure_kbd():
    with _hands_lock:
        dev = _make_kbd()
    time.sleep(max(0.0, _ready["kbd"] - time.monotonic()))
    return dev


def _ensure_pointer():
    with _hands_lock:
        dev = _make_pointer()
    time.sleep(max(0.0, _ready["ptr"] - time.monotonic()))
    return dev


def _make_kbd():
    global _kbd
    if _kbd is None:
        _kbd = _Hand({E.EV_KEY: _all_key_codes}, name="Claude Virtual Keyboard")
        _ready["kbd"] = time.monotonic() + 0.6  # let the compositor enumerate the new device
    return _kbd


def _make_pointer():
    global _ptr, _cursor
    if _ptr is None:
        _ensure_screen()
        _ptr = _Hand(
            {
                E.EV_KEY: [E.BTN_LEFT, E.BTN_RIGHT, E.BTN_MIDDLE],
                E.EV_ABS: [
                    (E.ABS_X, AbsInfo(0, 0, SCREEN_W - 1, 0, 0, 0)),
                    (E.ABS_Y, AbsInfo(0, 0, SCREEN_H - 1, 0, 0, 0)),
                ],
                E.EV_REL: [E.REL_WHEEL, E.REL_HWHEEL],
            },
            name="Claude Virtual Pointer",
        )
        _cursor = [SCREEN_W // 2, SCREEN_H // 2]
        _ready["ptr"] = time.monotonic() + 0.9  # let the compositor enumerate the new device
    return _ptr


def _clamp(x, lo, hi):
    return max(lo, min(hi, int(round(x))))


def ptr_move(x, y):
    _ensure_pointer()
    x = _clamp(x, 0, SCREEN_W - 1)
    y = _clamp(y, 0, SCREEN_H - 1)
    _ptr.write(E.EV_ABS, E.ABS_X, x)
    _ptr.write(E.EV_ABS, E.ABS_Y, y)
    _ptr.syn()
    _cursor[0], _cursor[1] = x, y
    time.sleep(0.03)


def ptr_button(btn_code, down):
    _ptr.write(E.EV_KEY, btn_code, 1 if down else 0)
    _ptr.syn()


def ptr_click(x, y, button="left", count=1):
    if x is not None and y is not None:
        ptr_move(x, y)
    b = BUTTONS[button]
    for i in range(count):
        ptr_button(b, True)
        time.sleep(0.04)
        ptr_button(b, False)
        if i + 1 < count:
            time.sleep(0.08)
    time.sleep(0.05)


def ptr_scroll(x, y, dy, dx=0):
    _ensure_pointer()
    if x is not None and y is not None:
        ptr_move(x, y)
    # one wheel detent at a time for smoothness
    steps = abs(int(dy))
    sign = 1 if dy > 0 else -1
    for _ in range(steps):
        _ptr.write(E.EV_REL, E.REL_WHEEL, sign)
        _ptr.syn()
        time.sleep(0.02)
    steps = abs(int(dx))
    sign = 1 if dx > 0 else -1
    for _ in range(steps):
        _ptr.write(E.EV_REL, E.REL_HWHEEL, sign)
        _ptr.syn()
        time.sleep(0.02)


def ptr_drag(x1, y1, x2, y2, button="left"):
    b = BUTTONS[button]
    ptr_move(x1, y1)
    time.sleep(0.05)
    ptr_button(b, True)
    try:
        time.sleep(0.08)
        # move in a few increments so the compositor registers a drag
        steps = 12
        for i in range(1, steps + 1):
            ptr_move(x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps)
            time.sleep(0.02)
        time.sleep(0.05)
    finally:                                  # a bad number half way must not leave the button held
        ptr_button(b, False)
    time.sleep(0.05)


KEY = 0.003            # seconds a typed key is down, and up again. 12 ms made an address take 1.3 s; Opera got every letter
                       # of 77 right at 1 ms too


def _tap(code, shift=False):
    if shift:
        _kbd.write(E.EV_KEY, E.KEY_LEFTSHIFT, 1)
        _kbd.syn()
        time.sleep(KEY / 2)
    _kbd.write(E.EV_KEY, code, 1)
    _kbd.syn()
    time.sleep(KEY)
    _kbd.write(E.EV_KEY, code, 0)
    _kbd.syn()
    if shift:
        time.sleep(KEY / 2)
        _kbd.write(E.EV_KEY, E.KEY_LEFTSHIFT, 0)
        _kbd.syn()
    time.sleep(KEY)


def _emit_unicode(ch):
    """IBus Ctrl+Shift+U hex method for characters outside the US map."""
    cp = ord(ch)
    _kbd.write(E.EV_KEY, E.KEY_LEFTCTRL, 1)
    _kbd.write(E.EV_KEY, E.KEY_LEFTSHIFT, 1)
    _kbd.syn()
    _tap(E.KEY_U)
    _kbd.write(E.EV_KEY, E.KEY_LEFTSHIFT, 0)
    _kbd.write(E.EV_KEY, E.KEY_LEFTCTRL, 0)
    _kbd.syn()
    time.sleep(0.02)
    for hc in "%x" % cp:
        code, sh = CHAR_MAP[hc]
        _tap(code, sh)
        time.sleep(0.01)
    _tap(E.KEY_SPACE)             # ends it like enter does, and where this way of typing is off a space sends nothing
    time.sleep(0.03)              # the letter comes in after that: the next key on its heels typed it again and again


_PLAIN = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-", "\u2026": "...",
                        "\u00a0": " "})


def kbd_type(text):
    text = text.translate(_PLAIN)
    _ensure_kbd()
    unsupported = []
    for ch in text:
        spec = CHAR_MAP.get(ch)
        if spec is not None:
            _tap(spec[0], spec[1])
        else:
            try:
                _emit_unicode(ch)
            except Exception:
                unsupported.append(ch)
    return unsupported


def _danger():
    """AUTOGOD's rules, which also say what a key or an element is called (the system python doesn't have them on its path)."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if here not in sys.path:
        sys.path.append(here)
    from autogod_code import danger
    return danger


def kbd_chord(combo):
    """combo like 'ctrl+shift+t', 'Return', 'alt+F4', 'ctrl+plus' or 'ctrl-minus'."""
    _ensure_kbd()
    got = _danger().chords(combo)
    mods, mains = [], []
    for p in got[0] if len(got) == 1 else [str(combo)]:
        if p.lower() in MOD_KEYS:
            mods.append(MOD_KEYS[p.lower()])
        elif p.lower() in NAMED_KEYS:
            mains.append(NAMED_KEYS[p.lower()])
        elif len(p) == 1 and p in CHAR_MAP:
            code, shifted = CHAR_MAP[p]
            mains.append(code)
            if shifted and E.KEY_LEFTSHIFT not in mods:      # "+" is shift and the = key: without it ctrl+plus typed =
                mods.append(E.KEY_LEFTSHIFT)
        else:
            raise ValueError("unknown key %r in %r" % (p, combo))
    for mc in mods:
        _kbd.write(E.EV_KEY, mc, 1)
    _kbd.syn()
    time.sleep(0.006)
    for code in mains:
        _kbd.write(E.EV_KEY, code, 1)
        _kbd.syn()
        time.sleep(0.012)
        _kbd.write(E.EV_KEY, code, 0)
        _kbd.syn()
        if len(mains) > 1:
            time.sleep(0.02)                  # the second of two tabs got lost
    for mc in reversed(mods):
        _kbd.write(E.EV_KEY, mc, 0)
    _kbd.syn()
    time.sleep(0.02)


# ---------------------------------------------------------------------------
# Screenshot -> base64 PNG, with an optional drawn cursor marker.
# ---------------------------------------------------------------------------
from PIL import Image, ImageDraw  # noqa: E402


def take_screenshot(mark_cursor=True, max_width=0):
    """Capture the screen, return (base64_png, note).

    The portal writes each capture to ~/Pictures; we read the pixels into memory
    and delete the file immediately — before the image is even encoded/returned —
    so nothing accumulates on disk. If a prior delete ever failed, we reap that
    exact file on the next call (never anything matched by pattern, so the user's
    own screenshots are safe).
    """
    global _last_shot_path
    # Self-heal: retry a previous capture's deletion if it didn't stick.
    if _last_shot_path and os.path.exists(_last_shot_path):
        try:
            os.remove(_last_shot_path)
        except OSError:
            pass
    path = _portal_screenshot()
    _last_shot_path = path
    try:
        img = Image.open(path)
        img.load()  # force a full read so the file is no longer needed
        img = img.convert("RGB")
    finally:
        try:
            os.remove(path)
        except OSError:
            pass  # keep _last_shot_path so the next call retries
        else:
            _last_shot_path = None  # cleanly gone
    real_w, real_h = img.size
    if mark_cursor and _cursor is not None:
        d = ImageDraw.Draw(img)
        cx, cy = _cursor
        r = 11
        d.line([(cx - r, cy), (cx + r, cy)], fill=(255, 40, 40), width=2)
        d.line([(cx, cy - r), (cx, cy + r)], fill=(255, 40, 40), width=2)
        d.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], outline=(255, 40, 40), width=2)
    scale = 1.0
    if max_width and real_w > max_width:
        scale = max_width / real_w
        img = img.resize((max_width, int(real_h * scale)), Image.LANCZOS)
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    note = "Screen %dx%d. Coordinates for click/move are in full-resolution " \
           "screen pixels (top-left origin)." % (real_w, real_h)
    if scale != 1.0:
        note += " (image shown downscaled; use full-res coords.)"
    return b64, note


# ---------------------------------------------------------------------------
# What's on screen by name: the accessibility tree (AT-SPI). AUTOGOD.
# ---------------------------------------------------------------------------
# Roles worth a click or a type. Anything else with a name and an action is listed too.
PRESSABLE = {"push button", "toggle button", "check box", "radio button", "menu item", "check menu item",
             "radio menu item", "link", "list item", "page tab", "combo box", "spin button", "slider", "switch",
             "tree item", "table cell", "icon", "menu", "button"}
TYPABLE = {"text", "entry", "password text", "terminal", "editbar", "search box"}
ROWS = ("list item", "table cell", "tree item")
# what is itself the thing to press. Anything else that says it can be clicked may only be a box around one of these
LEAVES = (PRESSABLE - {"list item", "tree item", "table cell", "icon", "menu"}) | TYPABLE
TEXTS = ("label", "static", "heading", "paragraph")
WALK_NODES = 4000      # nodes one snapshot may visit (each is a D-Bus round trip)
WALK_SECS = 4.0        # and seconds
WRAPS = 4              # how far under a web page a box that is off the screen is still looked into
LIST_MAX = 300         # elements one snapshot lists (a screen of Hacker News is 240, its link to page two the last)
LATE = 14              # lines right above a yes-button that are read all the same: a yearly plan stood four above it
TEXT_MAX = 120         # and lines of plain text, counted apart: a web page is mostly text
_elems = {}            # id -> (accessible, "app" | "shell", its text) from the newest snapshot
_target = ""           # the app `app` just opened: GNOME keeps a window opened from here in the background (focus
                       # stealing guard), so snapshot shows it when nothing else has focus
_atspi = None


def _at():
    global _atspi
    if _atspi is None:
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
        _atspi = Atspi
    return _atspi


def _shell_scale():
    """GNOME's logical pixels -> screen pixels (comet: 1.25). The shell reports its elements in logical pixels."""
    try:
        r = _get_bus().call_sync("org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
                                 "org.gnome.Mutter.DisplayConfig", "GetCurrentState", None, None,
                                 Gio.DBusCallFlags.NONE, 3000, None).unpack()
        if r[3].get("layout-mode", 1) == 1:            # logical layout: positions are divided by the scale
            return max(float(lm[2]) for lm in r[2]) if r[2] else 1.0
    except Exception as exc:
        log("display scale unknown (%s); using 1" % exc)
    return 1.0


def _states(a):
    At = _at()
    st = a.get_state_set()
    return {n for n, s in (("showing", At.StateType.SHOWING), ("active", At.StateType.ACTIVE),
                           ("focused", At.StateType.FOCUSED), ("checked", At.StateType.CHECKED),
                           ("selected", At.StateType.SELECTED), ("pressed", At.StateType.PRESSED),
                           ("expanded", At.StateType.EXPANDED), ("sensitive", At.StateType.SENSITIVE),
                           ("editable", At.StateType.EDITABLE)) if st.contains(s)}


def _label(a, depth=0):
    """The element's name, or the first text inside it (GTK4 rows often carry their words on a child label)."""
    try:
        name = (a.get_name() or "").replace("\ufffc", "").strip()
        if name or depth >= 3 or a.get_role_name() in ("password text", "entry"):     # inside a box is what's in it
            return name
        for i in range(min(a.get_child_count(), 6)):
            c = a.get_child_at_index(i)
            if c is not None and (t := _label(c, depth + 1)):
                return t
    except Exception:
        pass
    return ""


def _all_text(a):
    """Every word of a paragraph, in order: "<b>kit</b>: still typing" was listed as "kit"."""
    words, stack, n = [], [a], 0
    while stack and n < 40:
        x = stack.pop()
        n += 1
        try:
            kids = [c for c in (x.get_child_at_index(i) for i in range(min(x.get_child_count(), 12))) if c is not None]
            if x.get_role_name() in ("password text", "entry"):
                continue
            if x is not a and (x.get_name() or "").strip():
                words.append(x.get_name().replace("\ufffc", ""))
            else:
                stack.extend(reversed(kids))
        except Exception:
            continue
    return "".join(words)[:400].strip()


_SECRET = re.compile(r"\bpass(?:word|code|phrase)\b|\bPIN\b|\bCVC\b|\bCVV\b", re.I)


def _field_text(a):
    try:
        if a.get_text_iface() is None:
            return ""
        # what is in a password box is never read, nor how long it is; one a "show" button opened is still one
        if a.get_role_name() == "password text" or _SECRET.search(a.get_name() or ""):
            return "= '••••'" if _at().Text.get_character_count(a) else "= ''"
        t = _at().Text.get_text(a, 0, min(_at().Text.get_character_count(a), 200))
        if "\ufffc" in t:
            # Chromium's mark for "a part goes here": a rich box keeps each line of a draft in a part of its own, and
            # one
            # with "I quit" in it read as empty
            parts = [k for k in (a.get_child_at_index(i) for i in range(min(a.get_child_count(), 20))) if k is not None]
            t = "\n".join(x for x in [t.replace("\ufffc", "").strip(), *map(_all_text, parts)] if x)[:200]
            if not t and any(k.get_role_name() in ("image", "graphic", "embedded") for k in parts):
                return ""                                  # something is in it that has no words
        return "= %r" % t
    except Exception:
        return ""


def _number(a):
    """What is in a number box, "" when it won't say. Told beside its name, not in it: the rules read the name itself."""
    try:
        name = a.get_name() or ""
        if _SECRET.search(name):
            return ""
        t = _field_text(a)
        if t == "= ''":
            return "empty"
        if t:                                          # no quotes or brackets: a page could write its own line
            t = re.sub(r"[^\w .,:+%/-]", "", t[2:]).strip()[:20]
        elif (v := a.get_value_iface()) is not None:   # GTK4's has no text of its own
            t = "%g" % _at().Value.get_current_value(v)
        return "value %s" % t if t else ""
    except Exception:
        return ""


def _row_text(a):
    """A row's words: its name and every label inside it, once each ('Operating System · Fedora Linux 44')."""
    seen, stack, n = [], [a], 0
    while stack and n < 40 and len(seen) < 6:
        x = stack.pop()
        n += 1
        try:
            t = (x.get_name() or "").strip()
            if x.get_role_name() in TYPABLE:          # a field: what's in it, not just its name
                t = (t + " " + _field_text(x)).strip()
            if t and t not in seen and not any(t in s for s in seen):
                seen = [s for s in seen if s not in t] + [t]
            if x.get_role_name() not in TYPABLE:
                stack.extend(reversed([c for c in (x.get_child_at_index(i) for i in range(min(x.get_child_count(), 12)))
                                       if c is not None]))
        except Exception:
            continue
    return " · ".join(seen)


def _row_on(a):
    """"on" or "off" when a row's last words say so, "" for any other."""
    try:
        said = _row_text(a).split(" · ")
        return said[-1].lower() if len(said) > 1 and said[-1] in ("On", "Off") else ""
    except Exception:
        return ""


def _holds_leaf(a):
    """Something to press or type in is inside a: then that is what gets listed, not the box around it."""
    stack, n = [a], 0
    while stack and n < 60:
        x = stack.pop()
        n += 1
        try:
            if x is not a and "showing" not in _states(x):
                continue
            if x is not a and x.get_role_name() in LEAVES:
                return True
            stack.extend(k for k in (x.get_child_at_index(i) for i in range(min(x.get_child_count(), 40))) if k is not None)
        except Exception:
            continue
    return bool(stack)         # that much inside it: the page itself, not a button (Wikipedia read as one)


def _own_words(box):
    """The words of a box that does something itself and only has small things in it: a mail's row round its star and its bin.
    Only those were listed, so "open the email from my professor" pressed the star. "" for a card round a link
    (that goes where the box does), for much inside it, and for a box with no words of its own."""
    stack, words, n = [box], [], 0
    while stack:
        x = stack.pop()
        n += 1
        if n > 40:
            return ""
        role = x.get_role_name()
        if x is not box and ("showing" not in _states(x) or role in LEAVES or role not in TEXTS and _real_actions(x)):
            if role == "link" or role in TYPABLE:
                return ""
            continue
        if x is not box and role in TEXTS and (t := " ".join((x.get_name() or _label(x) or "").split())):
            words.append(t)
            continue
        stack.extend(reversed([k for k in (x.get_child_at_index(i) for i in range(min(x.get_child_count(), 20))) if k is not None]))
    return " · ".join(dict.fromkeys(words))[:120]


def _buttons_in(row):
    """How many buttons of its own a row holds: a running timer has three, and pressing the row does none of them."""
    stack, n, many = [row], 0, 0
    while stack and n < 40:
        x = stack.pop()
        n += 1
        if x is not row and "showing" not in _states(x):
            continue
        many += x is not row and x.get_role_name() in ("push button", "button", "toggle button")
        stack.extend(k for k in (x.get_child_at_index(i) for i in range(min(x.get_child_count(), 12))) if k is not None)
    return many


_CLOCK = re.compile(r"\d+(?:\s*[:∶]\s*\d+)+(?:\.\d+)?")          # a time that runs changes a name, not what it is


def _chosen(combo):
    """(the list a GTK dropdown shows its choice in, that choice), (None, "") when it can't be told. It listed as two more
    things to press, and the dropdown itself never said what it was set to."""
    stack, n = [combo], 0
    while stack and n < 24:
        a = stack.pop()
        n += 1
        role = a.get_role_name()
        if role == "list":
            return a, _row_text(a)
        if role != "scroll pane":             # its choices, when it is open
            stack.extend(k for k in (a.get_child_at_index(i) for i in range(min(a.get_child_count(), 6))) if k is not None)
    return None, ""


def _level(a):
    """Where a slider stands, 0-100 of its own range; None when it doesn't say."""
    try:
        v = a.get_value_iface()
        At = _at()
        low, high = At.Value.get_minimum_value(a), At.Value.get_maximum_value(a)
        return None if v is None or not high > low else round(100 * (At.Value.get_current_value(a) - low) / (high - low))
    except Exception:
        return None


def _said(a, role):
    """What an element is called in the list. A GTK4 menu item has no name, only a relation to a label whose name is
    empty too and whose words are its text: every open menu came up empty."""
    if role in ROWS:
        words = _row_text(a)
        if role == "list item" and words.startswith("Enable Alarm"):
            return _alarm_row(a) or words
        return words or (_wordless(a) if role == "list item" else "")
    if role == "section" and not a.get_name() and _real_actions(a):
        return _row_text(a).replace(" \u00b7 ", " ")[:120]      # a box of a calendar is "15 Midterm 10 AM", not just "15"
    # GNOME's own dialogs say Cancel, Add and Done the same way: they were in no list, and an alarm couldn't be saved
    if (text := _label(a)) or not (role.endswith("menu item") or role in ("button", "push button", "toggle button", "check box", "radio button", "switch")):
        return text
    At = _at()
    try:
        by = [r.get_target(0) for r in a.get_relation_set() or [] if r.get_relation_type() == At.RelationType.LABELLED_BY]
        if by:
            return " ".join(At.Text.get_text(by[0], 0, At.Text.get_character_count(by[0])).split())
        return "AM/PM" if role == "button" and _by_the_minutes(a) else ""
    except Exception:
        return ""


_SAYS_YES = re.compile(r"^\W*(?:ok(?:ay)?|yes|continue|confirm|proceed|apply|accept|agree|allow|go ahead|do it|next|finish|done|place|complete|pay|buy|submit|subscribe|start|join|order|purchase)\b", re.I)


_STARS = re.compile(r"\b\d(?:[.,]\d)? ?(?:stars?|out of 5|/ ?5)\b", re.I)


OVER_IT = "(a dialog is open: only this is in reach until it is closed)"


def _walk(root, kind, out, budget):
    """Showing, usable elements under root, in screen order of the tree."""
    stack, texts, late, first, over = [(root, False, 0)], 0, [], len(out), False
    while stack and budget["n"] < WALK_NODES and time.monotonic() < budget["until"] and len(out) - texts < LIST_MAX:
        a, web, deep = stack.pop()
        budget["n"] += 1
        if a in budget.get("told", ()):
            continue
        try:
            st = _states(a)
            if "showing" not in st and a is not root:
                # a page whose outer box is one screen high: scrolled past it that box is off the screen and all it
                # holds is
                # not. On Wikipedia nothing of the page was listed after a jump to a section
                if web and deep <= WRAPS and a.get_role_name() in ("section", "landmark", "panel"):
                    stack.extend((k, True, deep + 1) for i in reversed(range(min(a.get_child_count(), 60)))
                                 if (k := a.get_child_at_index(i)) is not None)
                continue
            role = a.get_role_name()
            if role == "dialog" and not (web or over) and kind == "app" and a is not root and _gtk(a):
                # it lies over the whole window: the minutes of a timer were typed into the search for a city in front
                # of it
                up = a.get_parent()
                a = ([k for k in (up.get_child_at_index(i) for i in range(min(up.get_child_count(), 12))) if k is not None
                      and k.get_role_name() == "dialog" and "showing" in _states(k)] or [a])[-1]
                del out[first:]
                stack, texts, late, over, st = [], 1, [], True, _states(a)
                out.append((a, kind + "-text", "static", OVER_IT, st))
            if role == "document web" and not budget.get("site") and _is_site(a):
                budget["site"] = True
                out.append((a, kind + "-text", "static", PAGE_FROM, st))      # above it: the browser's own buttons and bookmarks
                texts += 1
                if budget.get("page"):        # the page told what is on it itself
                    out.extend(budget["page"])
                    texts += sum(x[1] == "app-text" for x in budget["page"])
                    budget["doc"] = a
                    continue
            web = web or role == "document web"
            # one that also does something when clicked keeps its own role: a page could call its Buy button a text box
            if web and "editable" in st and (role == "combo box" or role in ("section", "paragraph")
                                             and "click" not in [n for _, n in _real_actions(a)]):
                role = "entry"                # a search box with suggestions, a message box: typed in, not pressed
            has_action = bool(_real_actions(a))
            around = (web and role not in LEAVES and (has_action or role in PRESSABLE or role in TEXTS)
                      and _holds_leaf(a))                               # a headline round a link, a row round its buttons
            if web and role == "image" and texts < TEXT_MAX and _STARS.search(name := " ".join((a.get_name() or "").split())[:60]):
                out.append((a, kind + "-text", "static", name, st))      # Maps draws its ratings: "which has the best rating" had none
                texts += 1
                continue
            if role in TEXTS and not around:
                t = " ".join((a.get_name() or (_all_text(a) if web else "")).split())
                if t in budget.get("row", ()):
                    continue                  # the row it is in said it
                if t and texts < TEXT_MAX and (not out or out[-1][3] != t):
                    out.append((a, kind + "-text", role, t, st))
                    texts += 1
                elif t:
                    late = [*late[-(LATE - 1):], (a, kind + "-text", role, t, st)]
                    budget["dropped"] = kind == "app" or budget.get("dropped", False)
                continue
            if not web and kind == "app" and role == "list item" and not has_action and (" · " in (row := _row_text(a)) or row == "Delete") and not row.startswith("Enable Alarm") and _buttons_in(a):
                around = True                 # a row that does nothing, with a button that does: a running timer
            if around and has_action and (words := _own_words(a)):
                out.append((a, kind, "row", words, st))
                budget["row"] = words.split(" · ")
            elif around or role == "document web":
                pass
            elif role in PRESSABLE or role in TYPABLE or (has_action and role not in ("frame", "window", "panel",
                                                                                     "filler", "application")):
                text = _said(a, role)
                if role in TYPABLE:
                    text = (text + " " + _field_text(a)).strip()
                if role == "list item" and (box := _box_in(a)) is not None:
                    a, role, st = box, box.get_role_name(), _states(box)      # Files' "Folder Name": the row can't be typed in
                    text = ((_label(a) or text) + " " + _field_text(a)).strip()
                if text == NO_DESCRIPTION:
                    text = ""                                          # a picture link nobody described
                if web and (not text or all(unicodedata.category(c) in ("Co", "Zs") for c in text)) and role not in TYPABLE:
                    text = _unworded(a, role, has_action)              # nothing, or a letter of an icon font
                if text or (role in TYPABLE and "editable" in st):
                    if has_action and out and out[-1][1] == kind and out[-1][3] == text and _shell_of(out[-1][0], a):
                        out.pop()             # one switch, listed once: two of a name can't be pressed by name
                    if late and _SAYS_YES.match(text) and "button" in role:       # past the most a page may list: what it
                        out.extend(late)                                          # is a yes to is still read
                        texts, late = texts + len(late), []
                    out.append((a, kind, role, text, st))
                    if not web and kind == "app" and role == "combo box":
                        shows, choice = _chosen(a)
                        if choice:
                            budget.setdefault("told", []).append(shows)
                            out.append((shows, kind + "-text", "static", "set to %s" % choice, st))
                    if web and role == "combo box" and "expanded" in st:
                        out.extend((x, kind, "menu item", t, _states(x) | {"showing"}) for x, t in _choices(a))
                    if (web or role in ("list item", "push button", "button", "menu item", "link", "page tab")) and not text.startswith(ALARM_ROW):
                        continue          # its insides are its own label and icon: listed once, as it
            kids = [a.get_child_at_index(i) for i in range(min(a.get_child_count(), 400))]
            stack.extend((k, web, deep + 1 if web and role != "document web" else 1) for k in reversed(kids) if k is not None)
        except Exception:
            continue


# what a picture-only button calls itself in its page's code, when it has no words at all
ICON_WORDS = frozenset("close dismiss menu hamburger search filter sort settings gear more options next prev previous back "
                       "forward play pause mute expand collapse toggle dropdown help info share like heart star fav favorite "
                       "bookmark cart bag basket user account profile login logout notifications bell download upload edit copy "
                       "send submit trash delete remove add plus minus zoom refresh reload home chat comment reply buy pay "
                       "checkout order".split())


def _unworded(a, role, has_action):
    """What to list a web page's picture-only button or link as, "" = leave it out. A person sees it; the list had
    nothing there at all. It never says it is a name: the rules ask about pressing a button like this."""
    link = role == "link"
    if role not in ("push button", "button", "toggle button", "link", "slider") and not (has_action and a.get_child_count() == 0):
        return ""
    try:
        e = a.get_extents(_at().CoordType.WINDOW)
        if e.width < 8 or e.height < 8:
            return ""
        told = dict(a.get_attributes() or {})
        code = re.sub(r"([a-z])([A-Z])", r"\1 \2", "%s %s" % (told.get("id", ""), told.get("class", ""))).lower()
        hint = " ".join(dict.fromkeys(w for w in re.split(r"[^a-z]+", code) if w in ICON_WORDS))[:60]
        if link and a.get_hyperlink() is not None:
            to = re.sub(r"^\w+://[^/]*|[?#].*$", "", a.get_hyperlink().get_uri(0) or "")
            return "(no name, goes to %s)" % (to[-60:] or "/")
    except Exception:
        return ""
    if role not in ("push button", "button", "toggle button", "link", "slider") and not hint:
        return _beside(a)                     # every empty box on a page can be clicked: only one that says what it is
    return "(no name: %s)" % hint if hint else "(no name)"


def _beside(a):
    """A small empty box that can be clicked, on one line with words: a hand-made switch. "Dark mode" was on the page and
    its switch wasn't in the list, so nothing could turn it on. "" for any other empty box."""
    At = _at()
    try:
        e = a.get_extents(At.CoordType.WINDOW)
        if not (12 <= e.width <= 90 and 12 <= e.height <= 60):
            return ""
        x = a
        for _ in range(2):
            up = x.get_parent()
            if up is None:
                return ""
            at, best = x.get_index_in_parent(), (0, "")
            for i in [*range(at - 1, max(-1, at - 5), -1), at + 1]:
                k = up.get_child_at_index(i) if 0 <= i < up.get_child_count() else None
                t = " ".join((k.get_name() or _label(k) or "").split()) if k is not None and k.get_role_name() in TEXTS else ""
                if not re.search(r"\w{2}", t):
                    continue
                b = k.get_extents(At.CoordType.WINDOW)
                best = max(best, (min(e.y + e.height, b.y + b.height) - max(e.y, b.y), t), key=lambda x: x[0])
            if best[0] > 0:
                return "(no name, beside %s)" % best[1][:60]
            x = up
    except Exception as exc:
        log("beside: %s" % exc)
    return ""


NOT_ALL = "(this page has more text than is listed)"
PAGE_FROM = "(the web page starts here)"
# Chromium's own stand-in for a picture with no words, on every page that has one: not the site's, nothing to press
NO_DESCRIPTION = "To get missing image descriptions, open the context menu."


def _is_site(doc):
    """A page from the web, not one the browser draws its own buttons with."""
    try:
        return str(dict(doc.get_document_attributes() or {}).get("URI") or "").startswith(("http://", "https://"))
    except Exception:
        return False


def _choices(combo):
    """What an open dropdown on a page offers: Chromium draws it in a window of its own and says none of it shows."""
    out, stack = [], [combo]
    while stack and len(out) < 80:
        a = stack.pop()
        if a.get_role_name() in ("menu item", "list item") and (t := " ".join((a.get_name() or "").split())):
            out.append((a, t))
            continue
        stack.extend(k for k in reversed([a.get_child_at_index(i) for i in range(min(a.get_child_count(), 80))]) if k is not None)
    return out


def _dropdown(a):
    """The open dropdown on a page that a is a choice of, or None."""
    up = a if a.get_role_name() in ("menu item", "list item") else None
    for _ in range(4):
        up = up.get_parent() if up is not None else None
        if up is not None and up.get_role_name() == "combo box":
            return up if "expanded" in _states(up) and _on_page(up) else None
    return None


def _popup(a):
    """a is a row of an open popup list that can't be clicked: the saved logins or past entries a browser offers under a
    box, the choices of a GTK dropdown. It has no action and no place to aim at; the arrow keys pick from it."""
    if a.get_role_name() not in ("list item", "menu item") or _real_actions(a):
        return False
    up, listed, scrolls = a, False, False
    for _ in range(12):
        up = up.get_parent()
        if up is None:
            return False
        role = up.get_role_name()
        listed, scrolls = listed or role in ("list box", "list"), scrolls or role == "scroll pane"
        if role == "combo box":
            return scrolls and not _on_page(up.get_parent())       # a GTK dropdown; a page's own has its own way
        if role in ("frame", "window", "dialog"):
            break
    app = up.get_parent()
    return bool(listed and app is not None and BROWSERS.search(app.get_name() or "") and not _on_page(a.get_parent()))


def _lit(a, depth=0):
    """a, or what it is wrapped around, has the popup's highlight."""
    if {"focused", "selected"} & set(_states(a)):
        return True
    return depth < 2 and any(_lit(k, depth + 1) for k in (a.get_child_at_index(i) for i in range(min(a.get_child_count(), 4))) if k)


def _pick(a, text):
    """Take row a of a popup by the arrow keys, like a person. Enter only once that row is the lit one."""
    kbd_chord("home")                         # a GTK list doesn't come round again: start at its top
    for n in range(40):
        if n or not _wait(lambda: _lit(a), 0.2):
            kbd_chord("down")
        if _wait(lambda: _lit(a), 0.3):
            kbd_chord("enter")
            _wait(lambda: "showing" not in _states(a), 0.6)
            return "picked %r" % text[:60]
        if "showing" not in _states(a):
            break
    raise RuntimeError("couldn't pick %r from that popup: take a new snapshot" % text[:60])


def _box_in(row):
    """The box to type in that a row is wrapped around, None for an ordinary row."""
    stack, n = [row], 0
    while stack and n < 14:
        a = stack.pop()
        n += 1
        if a is not row and a.get_role_name() in TYPABLE and {"editable", "showing"} <= set(_states(a)):
            return a
        stack.extend(k for k in (a.get_child_at_index(i) for i in range(min(a.get_child_count(), 6))) if k is not None)
    return None


def _shell_of(outer, inner):
    """outer is only the row or box GTK wraps around inner (every switch in Settings, every menu button) and presses
    nothing itself."""
    if _real_actions(outer):
        return False
    up = inner.get_parent()
    for _ in range(6):
        if up is None or up == outer:
            break
        up = up.get_parent()
    return up is not None and up == outer


_fronted = None        # the window bring_forward last raised


@functools.lru_cache(maxsize=64)
def _built_on(pid):
    """The app a process belongs to, by the name GNOME started it under. "" when it can't be told."""
    try:
        with open("/proc/%d/cgroup" % pid) as f:
            unit = f.read().strip().rsplit("/", 1)[-1]
        m = re.match(r"app-(?:flatpak|gnome)-(.+?)(?:-\d+)?\.scope$", unit)
        info = Gio.DesktopAppInfo.new(re.sub(r"\\x([0-9a-f]{2})", lambda x: chr(int(x[1], 16)), m[1]) + ".desktop") if m else None
        return info.get_display_name() if info else ""
    except Exception:
        return ""


def _called(app):
    """An app's name. Spotify tells the tree it is "Chromium", which it is built on."""
    name = app.get_name() or ""
    if name in ("Chromium", "Electron", "electron", ""):
        try:
            return _built_on(app.get_process_id()) or name or "?"
        except Exception:
            pass
    return name or "?"


_pages = {}             # a window of Steam -> the frames that are pages and menus inside it


def _x_front():
    """(class, title) of the X11 window in front, ("", "") when it is a Wayland one."""
    env = {**os.environ, **_session_vars()}
    env.setdefault("DISPLAY", ":0")
    try:
        got = subprocess.run(["xprop", "-root", "_NET_ACTIVE_WINDOW"], capture_output=True, text=True, timeout=0.5, env=env).stdout
        wid = re.search(r"0x[0-9a-f]+", got)
        if not wid or int(wid[0], 16) == 0:
            return "", ""
        got = subprocess.run(["xprop", "-id", wid[0], "WM_CLASS", "_NET_WM_NAME"], capture_output=True, text=True, timeout=0.5,
                             env=env).stdout
    except (OSError, subprocess.SubprocessError):
        return "", ""
    kind, name = re.search(r'WM_CLASS.*"([^"]*)"$', got, re.M), re.search(r'_NET_WM_NAME[^=]*= "(.*)"$', got, re.M)
    return kind[1] if kind else "", name[1] if name else ""


def _steam(wins):
    """Steam says every window, page and menu it has is a nameless window, and never which is in front (15 of them for its
    main window). Its own windows come from its own address; what else has something in it is inside one."""
    At, mine, inside, out = _at(), [], [], []
    for w in wins:
        if w[0] != "Steam":
            out.append(w)
            continue
        doc, level = None, [w[2]]
        for _ in range(4):
            doc = next((a for a in level if a.get_role_name().startswith("document")), None)
            if doc is not None:
                break
            level = [k for a in level for k in (a.get_child_at_index(i) for i in range(min(a.get_child_count(), 4))) if k is not None]
        if doc is None or not doc.get_child_count():
            continue
        e, name = w[2].get_extents(At.CoordType.WINDOW), " ".join((doc.get_name() or "").split())
        own = name and "steamloopback" in str(dict(doc.get_document_attributes() or {}).get("URI") or "")
        (mine if own else inside).append((w[2], w[1] or name, e.width, e.height))
    kind, title = _x_front() if mine else ("", "")
    _pages.clear()
    _pages.update({m[0]: [] for m in mine})
    for a, _, w, h in inside:
        fits = [m for m in mine if m[2] >= w and m[3] >= h]
        if fits:
            _pages.setdefault(min(fits, key=lambda m: m[2] * m[3])[0], []).append(a)
    front = next((m[0] for m in mine if kind.lower().startswith("steam") and m[1] == title), None)
    if front is not None:                     # X only has one in front when no Wayland window is
        out = [(*w[:3], False) for w in out]
    return out + [("Steam", t, a, a == front) for a, t, _, _ in mine]


def _steam_scale():
    """What to multiply the places Steam gives by to get screen pixels, 0 = Steam isn't in front. It counts in a scale of its
    own, the same one for its windows and the pages in them: how much wider its page says it is than the window is."""
    if not _pages or not _x_front()[0].lower().startswith("steam"):
        return 0.0
    At = _at()
    win = next((w[2] for w in _windows() if w[0] == "Steam" and w[3]), None)
    level, doc = [win] if win is not None else [], None
    for _ in range(4):
        doc = next((x for x in level if x.get_role_name().startswith("document")), None)
        if doc is not None:
            break
        level = [k for x in level for k in (x.get_child_at_index(i) for i in range(min(x.get_child_count(), 4))) if k is not None]
    if doc is None or doc.get_extents(At.CoordType.WINDOW).width <= 0:
        return 0.0
    return win.get_extents(At.CoordType.WINDOW).width * _shell_scale() / doc.get_extents(At.CoordType.WINDOW).width


def _windows():
    """[(app name, title, accessible, focused)] of every app window, in the tree's order."""
    At = _at()
    out = []
    desk = At.get_desktop(0)
    for i in range(desk.get_child_count()):
        app = desk.get_child_at_index(i)
        if app is None or (app.get_name() or "") == "gnome-shell":
            continue
        for j in range(app.get_child_count()):
            w = app.get_child_at_index(j)
            if w is not None and w.get_role_name() in ("frame", "window", "dialog", "alert"):
                title = " ".join((w.get_name() or "").split())      # one line: a page's title can't add lines of its own
                out.append((_called(app), title, w, "active" in _states(w)))
    if any(w[0] == "Steam" for w in out):
        out = _steam(out)
    if sum(w[3] for w in out) > 1 and any(w[3] and w[2] == _fronted for w in out):
        out = [(*w[:3], w[3] and w[2] == _fronted) for w in out]     # the one last brought forward; the rest are stale
    return out


JUNK_ACTIONS = ("listitem.scroll", "clipboard.", "selection.", "link.", "menu.popup", "window.", "navigation.pop",
                "clickancestor", "showcontextmenu", "scroll", "dodefault")     # Chromium: every box on a page has these


def _real_actions(a):
    """[(index, name)] of the actions that press something (GTK4 labels carry clipboard actions; not those)."""
    try:
        if a.get_action_iface() is None:
            return []
        out = []
        for i in range(a.get_n_actions()):
            n = (a.get_action_name(i) or "").lower()
            # one with a dot is a command of the app, not a press: a click into a note ran "buffer.delete-line" and took
            # a
            # line out of it, and the calculator's display has "text.clear"
            if n and not n.startswith(JUNK_ACTIONS) and ("." not in n or n == "listitem.select"):
                out.append((i, n))
        return out
    except Exception:
        return []


def _shell_windows():
    """Every window GNOME Shell is showing, bottom to top: [(x, y, w, h)] in logical screen pixels."""
    At = _at()
    desk = At.get_desktop(0)
    shell = next((a for a in (desk.get_child_at_index(i) for i in range(desk.get_child_count()))
                  if a is not None and a.get_name() == "gnome-shell"), None)
    out, stack, n = [], [shell] if shell else [], 0
    while stack and n < 600:
        a = stack.pop()
        n += 1
        if a.get_name() == "Wayland window":
            if "showing" in _states(a):              # not the ones on another workspace or wholly behind others
                e = a.get_extents(At.CoordType.SCREEN)
                out.append((e.x, e.y, e.width, e.height))
            continue
        stack.extend(reversed([c for c in (a.get_child_at_index(i) for i in range(min(a.get_child_count(), 200)))
                               if c is not None]))
    return out


def _frame_of(a):
    """The window a is in: the outermost. A "dialog" that a web page or a GNOME app draws inside its own window is not
    one: every click by mouse in such a box said its window was not in front (the date of a new event and
    the hours of a second timer)."""
    found = None
    while a is not None:
        if a.get_role_name() in ("frame", "window", "dialog", "alert"):
            found = a
        a = a.get_parent()
    return found


def _fill_screen(fr):
    """Maximize the window in front, if it isn't: the box it has then."""
    At = _at()
    _ensure_screen()
    k = _shell_scale()
    w, h = SCREEN_W / k, SCREEN_H / k

    def size():
        e = fr.get_extents(At.CoordType.WINDOW)
        return e.width, e.height

    def full():
        return abs(size()[0] - w) <= 2 and size()[1] >= h * 0.9
    if not full():
        kbd_chord("super+up")
        if not _wait(full, 1.5):
            raise RuntimeError("can't tell where its window is on screen: take a screenshot and click by x, y")
        time.sleep(0.25)                      # its insides move after the window has
    return 0, round(h - size()[1]), round(w), round(size()[1])


_corner = {}            # (window, its size) -> (where its corner is, when that was read): for drawing only, never for a click


def _origin(fr):
    """Where a window's top left corner is on the screen, in logical pixels. None when it can't be told."""
    f = fr.get_extents(_at().CoordType.WINDOW)
    key = (hash(fr), f.width, f.height)
    at, when = _corner.get(key, (None, 0.0))
    if time.monotonic() - when < 3.0:
        return at
    _ensure_screen()
    k, wins, at = _shell_scale(), _shell_windows(), None
    hit = [w for w in wins if 0 <= w[2] - f.width <= 160 and abs((w[2] - f.width) - (w[3] - f.height)) <= 4]
    if hit:
        at = hit[-1][0] + (hit[-1][2] - f.width) / 2, hit[-1][1] + (hit[-1][3] - f.height) / 2
    elif abs(f.width - SCREEN_W / k) <= 2 and f.height >= SCREEN_H / k * 0.9:        # it fills the screen, under the top bar
        at = 0, SCREEN_H / k - f.height
    _corner.clear()
    _corner[key] = at, time.monotonic()
    return at


def _finer(a, fr, known):
    """Chromium gives the places on a page in real pixels and those of its own buttons in GNOME's: how many times finer
    this one's are. A page like that is wider than its window. known: what was found on the way up before."""
    At, up, way = _at(), a.get_parent(), []
    while up is not None and up not in known and len(way) < 60 and up.get_role_name() not in ("document web", "frame"):
        way.append(up)
        up = up.get_parent()
    z = known.get(up) if up is not None else 1.0
    if z is None:
        z = 1.0
        if up.get_role_name() == "document web":
            d, f = up.get_extents(At.CoordType.WINDOW), fr.get_extents(At.CoordType.WINDOW)
            z = _shell_scale() if d.x + d.width > f.width + 4 else 1.0
    known.update({x: z for x in (*way, up) if x is not None})
    return z


def boxes(ids=()):
    """JSON: {id: [x, y, width, height]} of elements of the newest snapshot, in logical pixels: what is marked on screen."""
    At, out, corner, top, finer = _at(), {}, {}, {}, {}
    steam = _steam_scale() / (_shell_scale() or 1.0) if _pages else 0.0
    for n in ids or list(_elems):
        a, kind, _ = _elems.get(int(n), (None, "", ""))
        try:
            if isinstance(a, _web.Thing):              # its place on the page, and where the page is
                win, doc = _web_doc
                if a.box and doc is not None and "active" in _states(win):
                    if win not in corner:
                        corner[win] = _origin(win)
                    e, z = doc.get_extents(At.CoordType.WINDOW), _finer(doc, win, finer)
                    k = e.width / z / a.wide if a.wide else 1.0
                    out[str(n)] = [round(corner[win][0] + e.x / z + a.box[0] * k), round(corner[win][1] + e.y / z + a.box[1] * k),
                                   round(a.box[2] * k), round(a.box[3] * k)]
                continue
            if a is None or "showing" not in _states(a):
                continue
            x = y = 0
            if steam and kind.startswith("app"):
                e = a.get_extents(At.CoordType.SCREEN)
                if e.width > 0 and e.height > 0:
                    out[str(n)] = [round(v * steam) for v in (e.x, e.y, e.width, e.height)]
                continue
            if kind.startswith("app"):
                near = a.get_parent()                  # its neighbours are in the same window: asked once
                if near not in top:
                    top[near] = _frame_of(a)
                fr = top[near]
                if fr is None:
                    continue
                if fr not in corner:
                    corner[fr] = _origin(fr) if "active" in _states(fr) else None
                if corner[fr] is None:
                    continue
                x, y = corner[fr]
            e = a.get_extents(At.CoordType.WINDOW if kind.startswith("app") else At.CoordType.SCREEN)
            z = _finer(a, fr, finer) if kind.startswith("app") else 1.0
            if e.width > 0 and e.height > 0:
                out[str(n)] = [round(x + e.x / z), round(y + e.y / z), round(e.width / z), round(e.height / z)]
        except Exception:
            continue
    return json.dumps(out)


def _app_point(a):
    """Where element a is on the screen, in logical pixels, plus the windows above it: an app on Wayland only knows
    its place inside its own window, GNOME Shell knows where each window is, so match the window by size (a window's
    shell box is the app's frame plus an even shadow margin, 0 when maximized). Tiled windows are all one size, so the
    element's window has to be the active one: that is the top one of them (comet: 8 of one size)."""
    At = _at()
    fr = _frame_of(a)
    if fr is None:
        raise RuntimeError("can't find that element's window")
    wins = _shell_windows()
    if not wins and "active" in _states(fr):       # GNOME itself can't be read (comet, until the next login): a
        wins = [_fill_screen(fr)]                  # window that fills the screen is the one whose place is known
    f = fr.get_extents(At.CoordType.WINDOW)
    hits = [(i, w) for i, w in enumerate(wins)
            if 0 <= w[2] - f.width <= 160 and abs((w[2] - f.width) - (w[3] - f.height)) <= 4]
    if not hits or "active" not in _states(fr):
        raise RuntimeError("can't tell where its window is on screen: take a screenshot and click by x, y")
    i, (wx, wy, ww, wh) = hits[-1]
    ox, oy = wx + (ww - f.width) / 2, wy + (wh - f.height) / 2
    e = a.get_extents(At.CoordType.WINDOW)
    if e.width <= 0 or e.height <= 0:
        raise RuntimeError("that element has no size on screen right now: take a new snapshot")
    z = _finer(a, fr, {})
    return (ox + (e.x + e.width / 2) / z, oy + (e.y + e.height / 2) / z), (ox, oy, f.width, f.height), wins[i + 1:]


def _covered(pt, above):
    return any(x <= pt[0] < x + w and y <= pt[1] < y + h for x, y, w, h in above)


@functools.lru_cache(maxsize=64)
def _app_name(app):
    """The name GNOME shows for an app the accessibility tree calls by its program ('gnome-control-center' ->
    'Settings'). Not should_show(): this server isn't told which desktop it runs on, and Settings is GNOME's only, so it
    said no and a covered Settings window could never be raised."""
    runs = []
    for info in Gio.AppInfo.get_all():
        did = (info.get_id() or "")[:-len(".desktop")]
        if not app or info.get_nodisplay():
            continue
        if app.lower() in (did.lower(), did.rsplit(".", 1)[-1].lower()):     # its own entry
            return info.get_display_name()
        if app == os.path.basename((info.get_executable() or "").split(" ")[0]):
            runs.append((len(info.get_commandline() or ""), info.get_display_name()))
    return min(runs)[1] if runs else app         # a shortcut that starts something in a terminal runs the terminal too: the
                                                 # app itself has the shortest command (comet: "Example Login")


def _dock_button(name):
    """The dock's button for a running app, by its name. None when there is none."""
    At = _at()
    desk = At.get_desktop(0)
    shell = next((a for a in (desk.get_child_at_index(i) for i in range(desk.get_child_count()))
                  if a is not None and a.get_name() == "gnome-shell"), None)
    found = []
    if shell is not None:
        _walk(shell, "shell", found, {"n": 0, "until": time.monotonic() + WALK_SECS})
    return next((a for a, _, role, text, _ in found if role in ("button", "push button")
                 and (text == name or text.startswith(name + ", "))), None)       # "Terminal, 1 unread notification"


def _wait(test, secs):
    until = time.monotonic() + secs
    while time.monotonic() < until:
        if test():
            return True
        time.sleep(0.04)
    return False


def _still(place, secs):
    """Wait until place() reads the same three times running: whatever it follows has stopped moving."""
    seen = []

    def same():
        seen.append(place())
        return len(seen) >= 3 and seen[-1] == seen[-2] == seen[-3]
    return _wait(same, secs)


def _by_tabs(up):
    """Bring a window forward with alt+tab, one app further each time: the last used come first, so nobody is passed twice.
    For when GNOME's own dock can't be read."""
    for n in range(1, 5):
        kbd_chord("alt" + "+tab" * n)
        if _wait(up, 0.5):
            time.sleep(0.1)
            return True
    return False


def _switcher():
    """The words on GNOME's own top layer in order: while Alt is held after Alt+Tab, the names in its window switcher."""
    At = _at()
    desk = At.get_desktop(0)
    shell = next((a for a in (desk.get_child_at_index(i) for i in range(desk.get_child_count()))
                  if a is not None and a.get_name() == "gnome-shell"), None)
    out, until = [], time.monotonic() + 0.8

    def walk(a, depth=0):
        if a is None or depth > 14 or time.monotonic() > until:
            return
        if a.get_role() == At.Role.LABEL and a.get_name() and "showing" in _states(a):
            out.append(a.get_name())
        for i in range(a.get_child_count()):
            walk(a.get_child_at_index(i), depth + 1)
    try:
        walk(shell)
    except Exception:                         # something closed while it was read
        pass
    return out


def _by_switcher(frame, app, up):
    """Bring a window forward as a person does with Alt+Tab: hold Alt, read the list, step to the one, let go. Counting
    without looking went back to the window before, and never reached the fifth: a third of the time "go back to the
    browser" ended in "can't be brought to the front"."""
    open_now = {n for w in _windows() for n in (_app_name(w[0]), w[1]) if n}
    want = [n for n in (frame.get_name(), _app_name(app)) if n]
    _ensure_kbd()

    def press(code, on):
        _kbd.write(E.EV_KEY, code, on)
        _kbd.syn()

    def tab():
        press(E.KEY_TAB, 1)
        time.sleep(0.012)
        press(E.KEY_TAB, 0)
        time.sleep(0.03)
    press(E.KEY_LEFTALT, 1)
    try:
        time.sleep(0.01)
        tab()
        listed = []

        def there():
            listed[:] = [x for x in _switcher() if x in open_now]
            return any(n in listed for n in want)
        found = _wait(there, 0.5)
        at = next((listed.index(n) for n in want if n in listed), 0) if found else 0
        for _ in range((at - 1) % len(listed) if found and len(listed) > 1 else 0):
            tab()
        if not found:
            press(E.KEY_ESC, 1)
            press(E.KEY_ESC, 0)
    finally:
        press(E.KEY_LEFTALT, 0)
    if not found:
        return False
    if _wait(up, 0.6):
        return True
    for _ in range(3 if sum(_app_name(w[0]) == _app_name(app) and bool(w[1]) for w in _windows()) > 1 else 0):
        kbd_chord("alt+`")                    # another window of that app was the last one used
        if _wait(up, 0.4):
            return True
    return False


def bring_forward(frame, app):
    """Make an app's window the active one. True when it is. GNOME refuses to let a program raise a window, so this does
    what a person does: open the overview and click the app in the dock."""
    global _fronted

    steam = next((w[0] for w in _windows() if w[2] == frame), "") == "Steam"

    if _off_player(frame):
        _fronted = frame
        return True

    def up():
        wins = _windows() if steam or _pages else None          # with Steam open only the X server knows
        return any(w[3] and (w[2] == frame or steam and w[0] == "Steam") for w in wins) if wins else "active" in _states(frame)
    # Files whose folder was deleted went on saying it was active behind another window: when two say so,
    # neither is believed and the dock settles it
    if up() and sum("active" in _states(w[2]) for w in _windows()) < 2:
        return True
    if _by_switcher(frame, app, up) or _by_tabs(up):       # 0.3 s, the dock takes a whole one
        _fronted = frame
        return True
    btn = _dock_button(_app_name(app))
    if btn is None:
        return False
    At = _at()
    _ensure_screen()
    height = SCREEN_H / _shell_scale()
    kbd_chord("super")

    def shown():                              # the dock is drawn below the screen's edge while it is hidden
        e = btn.get_extents(At.CoordType.SCREEN)
        return 0 < e.height and e.y + e.height <= height
    if not _wait(shown, 2.0):
        kbd_chord("Escape")
        return False
    _still(lambda: _centre(btn), 0.5)         # let it finish sliding in
    ptr_click(*_centre(btn))
    ok = _wait(up, 2.0)
    if ok:
        _fronted = frame
    time.sleep(0.1)
    _still(_shell_windows, 0.6)               # and the overview finish closing
    return ok


def _inside(pt, box):
    return box[0] <= pt[0] < box[0] + box[2] and box[1] <= pt[1] < box[1] + box[3]


def _wheel_to(a, pt, box):
    """Turn the wheel over a's column of its window until a is in it, like a person. Raises when it never comes."""
    _ensure_pointer()
    k = _shell_scale()
    for _ in range(12):
        if not box[0] <= pt[0] < box[0] + box[2]:
            break
        down = pt[1] >= box[1] + box[3] / 2
        ptr_move(pt[0] * k, (box[1] + box[3] / 2) * k)
        ptr_scroll(None, None, -3 if down else 3)
        _still(lambda: a.get_extents(_at().CoordType.WINDOW).y, 0.8)
        was, (pt, box, above) = pt, _app_point(a)
        if _inside(pt, (box[0], box[1] + 48, box[2], box[3] - 60)):     # clear of the bar over the top of a list
            return pt, box, above
        if pt == was:
            break
    if _inside(pt, box):
        return _app_point(a)
    raise RuntimeError("it is scrolled out of sight in its window and would not come: scroll to it, or search for it")


def _click_app(a, count=1, button="left"):
    """Mouse-click an app element, after making its window the active one."""
    fr = _frame_of(a)
    parent = fr.get_parent() if fr is not None else None
    raised = ""
    if fr is not None and "active" not in _states(fr):
        if not bring_forward(fr, (parent.get_name() if parent is not None else "") or ""):
            raise RuntimeError("its window is not in front and could not be brought there")
        raised = " (brought its window forward first)"
    pt, box, above = _app_point(a)
    if not _inside(pt, box):                  # a row further down a list: GTK4 says it shows, and has no way to scroll it
        pt, box, above = _wheel_to(a, pt, box)    # to itself. A click out there landed in the window underneath
    if _covered(pt, above):
        raise RuntimeError("another window covers it: move that one or use the keyboard")
    k = _shell_scale()
    x, y = int(pt[0] * k), int(pt[1] * k)
    ptr_move(x - 24, y)           # GTK4 ignored a press that arrived with the pointer's first motion:
    time.sleep(0.12)              # hover first, let it settle, then click
    ptr_move(x, y)
    time.sleep(0.12)
    ptr_click(x, y, button, count)
    return raised


_next_id = 0           # ids are never used twice: Qwen4 pressed "1" from the screen before, now another thing
_shown = None          # the window the newest snapshot listed
_active_then = None    # and the active one at that moment
_page = ""             # its text


FURTHER = 14            # links and buttons of a page that aren't on the screen, listed for one sentence
HEADINGS = 30


def _further(win, words, seen):
    """[(element, role, name)] of the page in this browser window that is not on the screen: its headings, and what is
    called something with one of these words in it. Chromium answers for a whole page in one question: 1,165 links in
    0.1 s, where a walk is a question for each."""
    At = _at()
    every, any_ = At.CollectionMatchType.ALL, At.CollectionMatchType.ANY
    want = {re.sub(r"(?:es|s)$", "", w.lower()) for w in words if len(w) > 2}
    heads, hits = [], []
    try:
        if win.get_collection_iface() is None:
            return []
        for role in (At.Role.HEADING,) if not want else (At.Role.HEADING, At.Role.LINK, At.Role.PUSH_BUTTON, At.Role.PAGE_TAB, At.Role.COMBO_BOX):
            for a in win.get_matches(At.MatchRule.new(At.StateSet.new([]), every, {}, every, [role], any_, [], every, False),
                                     At.CollectionSortOrder.CANONICAL, 0, True):
                name = " ".join((a.get_name() or "").replace("\ufffc", "").split())
                if not name:
                    continue
                if role == At.Role.HEADING:
                    if len(heads) < HEADINGS * 2 and name not in [h[2] for h in heads] and "showing" not in _states(a):
                        heads.append((a, "heading", name))
                    continue
                has = {re.sub(r"(?:es|s)$", "", w) for w in re.findall(r"[a-z0-9.]+", name.lower())}
                n = len(want & has)
                if n and name not in seen and "showing" not in _states(a):
                    hits.append((n / (1 + 0.05 * len(has)), a, a.get_role_name(), _said(a, a.get_role_name())))
    except Exception as exc:
        log("the rest of the page: %s" % exc)
    best = []
    for _, a, role, name in sorted(hits, key=lambda h: -h[0]):
        if (role, name) not in [b[1:] for b in best] and _on_page(a):
            best.append((a, role, name))
        if len(best) >= FURTHER:
            break
    return [h for h in heads if _on_page(h[0])][:HEADINGS] + best


def _bring(a, top=False):
    """Scroll a page until this is on the screen; a heading to the upper part of it. False: it didn't come."""
    At = _at()
    try:
        comp = a.get_component_iface()
        if not comp.scroll_to(At.ScrollType.TOP_EDGE if top else At.ScrollType.ANYWHERE):
            return False
    except Exception:
        return False
    return _wait(lambda: "showing" in _states(a), 1.0)


SAVED_LOGIN = ("(the browser has a saved login for this page. The boxes can read as empty until one is clicked: click the empty "
               "box, or Sign in, and it fills; a saved name in the list that opens can be clicked too)")


def _saved_login(found):
    """The browser shows its own key button and the page has an empty password box: Opera fills it on screen but says
    nothing is in it until someone touches the page."""
    key = empty = False
    above = any(text == PAGE_FROM for _, _, _, text, _ in found)
    for _, kind, role, text, _ in found:
        if text == PAGE_FROM:
            above = False
        key = key or above and kind == "app" and role.endswith("button") and text in ("Password", "Passwords", "Manage passwords")
        empty = empty or kind == "app" and role == "password text" and text.endswith("= ''")
    return key and empty


# -- the words of what is in front, for a question about it -----------------------------------------------------------
READ_CHARS = 7000      # of them go to the card: about 1,800 tokens
READ_SECS = 3.0        # and this long to fetch them
READ_KEPT = 15.0       # seconds they are good for: read while they start to ask, and needed again when they have
READ_MAX = 1500        # blocks of one page
READ_BLOCK = 1500      # characters of one block
_AROUND = ("navigation", "banner", "contentinfo", "complementary", "search")     # a page's menus, header, footer and ads
_HOLES = "\ufffc"      # Chromium and GTK mark where a child's words go


_MARKS = re.compile(r"\[(?:\d+|[a-z]|note \d+|citation needed|edit)\]")       # an encyclopedia's footnote numbers


def _plain_line(text):
    return " ".join(_MARKS.sub("", text.replace(_HOLES, " ")).split())


def _raw(a):
    """An element's own text, "" for one with none."""
    At = _at()
    if a.get_text_iface() is None:
        return ""
    return At.Text.get_text(a, 0, -1)[:READ_BLOCK * 2]           # -1: all of it, with no asking how long


def _filled(a, text, blocks, used, depth=0):
    """a's text with each child's words put where its mark is. blocks = the elements that get a line of their own: one is
    left for that unless a has words around it (a sentence isn't cut at a bit of it that is set apart)."""
    At = _at()
    if _HOLES not in text:
        return text
    mine = bool(re.search(r"\w", text))
    hyper = a.get_hypertext_iface()
    out, k, parts = [], 0, text.split(_HOLES)
    for part in parts[:-1]:
        out.append(part)
        try:
            child = (At.Hypertext.get_link(a, k).get_object(0) if hyper is not None else a.get_child_at_index(k))
            k += 1
            if child is None or (child in blocks and not mine) or depth > 4:
                continue
            role = child.get_role_name()
            if role in TYPABLE or role in ("image", "password text", "list"):        # a box is not the page's words
                continue
            used.add(child)
            if role in ("link", "static") and (name := child.get_name() or ""):
                out.append(name)                 # one question in place of three, and a long article has 1,500 links
                continue
            inner = _raw(child)
            out.append(_filled(child, inner, blocks, used, depth + 1) if inner.strip() else (child.get_name() or ""))
        except Exception:
            continue
    out.append(parts[-1])
    return "".join(out)


def _web_blocks(doc, until):
    """[(kind, words)] of a web page in its own order: h a heading, p a paragraph, x anything else. Chromium answers for
    the whole page in one question; only the words are one question each."""
    At = _at()
    every, any_ = At.CollectionMatchType.ALL, At.CollectionMatchType.ANY

    def match(root, roles):
        return root.get_matches(At.MatchRule.new(At.StateSet.new([]), every, {}, every, roles, any_, [], every, False),
                                At.CollectionSortOrder.CANONICAL, 0, True)
    roles = [At.Role.PARAGRAPH, At.Role.HEADING, At.Role.LIST_ITEM, At.Role.TABLE_ROW, At.Role.SECTION, At.Role.BLOCK_QUOTE,
             At.Role.CAPTION, At.Role.DESCRIPTION_TERM, At.Role.DESCRIPTION_VALUE]
    found = match(doc, roles)
    used = set()                       # said already, as part of something else
    for mark in match(doc, [At.Role.LANDMARK]):
        if str((mark.get_attributes() or {}).get("xml-roles") or "") in _AROUND:
            used.update(match(mark, roles))
    blocks, out = set(found), []
    for a in found:
        if len(out) >= READ_MAX or time.monotonic() > until:
            break
        if a in used:
            continue
        try:
            role = a.get_role_name()
            if role == "table row":          # one line to a row: "Basic plan | $5 | 2 GB"
                cells = [a.get_child_at_index(i) for i in range(min(a.get_child_count(), 12))]
                got = []
                for c in cells:
                    used.add(c)
                    got.append(_plain_line(_filled(c, _raw(c), set(), used)))
                text = " | ".join(x for x in got if x)
            else:
                text = _plain_line(_filled(a, _raw(a), blocks, used))
            if re.search(r"\w", text):
                out.append(("h" if role == "heading" else "p" if role == "paragraph" else "x", text[:READ_BLOCK]))
        except Exception:
            continue
    return out


def _window_blocks(win, until):
    """The same for a window that isn't a web page, what is scrolled out of it too: labels, what is written in its text
    boxes, and each switch with on or off. Never a password box, never a terminal."""
    At = _at()
    stack, out, n = [win], [], 0
    while stack and n < WALK_NODES and time.monotonic() < until and len(out) < READ_MAX:
        a = stack.pop()
        n += 1
        try:
            role = a.get_role_name()
            if role in ("password text", "terminal") or (role in TYPABLE and _SECRET.search(a.get_name() or "")):
                continue
            if a is not win and "visible" not in _visible(a):
                continue                                       # another page of the window, not up
            if role in TYPABLE:                      # an open file: every line of it
                if a.get_text_iface() is not None:
                    held = At.Text.get_text(a, 0, min(At.Text.get_character_count(a), 60_000))
                    out += [("p", x) for x in map(_plain_line, held.split("\n")) if x]
                continue
            if role in ("check box", "switch", "radio button"):
                name = _plain_line(a.get_name() or "")
                out.append(("x", "%s: %s" % (name or "switch", "on" if "checked" in _states(a) else "off")))
                continue
            if role in ("list item", "push button", "button") and " · " in (row := _row_text(a)) and not _holds_leaf(a):
                out.append(("x", row.replace(" · ", ": ", 1)))              # "Clocks: On"
                continue
            if role in TEXTS:
                if t := _plain_line(a.get_name() or _raw(a)):
                    out.append(("h" if role == "heading" else "x", t[:READ_BLOCK]))
                continue
            kids = [a.get_child_at_index(i) for i in range(min(a.get_child_count(), 200))]
            stack.extend(k for k in reversed(kids) if k is not None)
        except Exception:
            continue
    return [b for i, b in enumerate(out) if not i or b != out[i - 1]]


def _visible(a):
    At = _at()
    return {"visible"} if a.get_state_set().contains(At.StateType.VISIBLE) else set()


_read = [None, 0.0, []]     # (window, its title), when, the blocks: of the last reading


def pick(blocks, words, cap=READ_CHARS):
    """The page as lines, at most cap characters: all of it when it fits, else its headings, its start, and what is
    around their words; [...] where something is left out. Paragraphs are numbered, for "read me the second one"."""
    lines, n = [], 0
    for kind, text in blocks:
        if kind == "p" and len(text) >= 80:
            n += 1
            lines.append("(%d) %s" % (n, text))
        else:
            lines.append("## " + text if kind == "h" else text)
    if sum(len(x) + 1 for x in lines) <= cap:
        return "\n".join(lines)
    stem = lambda w: re.sub(r"(?:ing|ed|es|s)$", "", w) if len(w) > 4 else w
    want = {stem(w.lower()) for w in words if len(w) > 2}
    has = [want & {stem(w) for w in re.findall(r"[a-z0-9]+", text.lower())} for _, text in blocks]
    rare = {w: 1 / (1 + sum(w in h for h in has)) for w in want}          # their name on a page about them says little
    keep, size = set(), 0

    def take(i, most):
        nonlocal size
        if 0 <= i < len(lines) and i not in keep and size + len(lines[i]) + 1 <= most:
            keep.add(i)
            size += len(lines[i]) + 1
    for i in range(len(lines)):                                   # how it begins
        if size > cap // 4:
            break
        take(i, cap)
    scored = sorted((i for i in range(len(blocks)) if has[i]),
                    key=lambda i: -sum(rare[w] for w in has[i]) * (2 if blocks[i][0] == "h" else 1))
    for i in scored:
        for j in (i, *range(i + 1, i + (8 if blocks[i][0] == "h" else 2)), i - 1):      # under a heading is what it is about
            take(j, cap - cap // 8)
    for i, (kind, _) in enumerate(blocks):                        # what else there is
        if kind == "h":
            take(i, cap)
    for i in range(len(lines)):
        take(i, cap)
        if size > cap - 100:
            break
    out, last = [], -1
    for i in sorted(keep):
        if i != last + 1:
            out.append("[...]")
        out.append(lines[i])
        last = i
    return "\n".join(out + (["[...]"] if last + 1 < len(lines) else []))


def page_text(words=()):
    """What the window of the newest snapshot says, "" when it can't be read."""
    At = _at()
    win = _shown
    if win is None:
        return ""
    title = win.get_name()
    if _read[0] == (win, title) and time.monotonic() - _read[1] < READ_KEPT:
        return pick(_read[2], words)
    until = time.monotonic() + READ_SECS
    if BROWSERS.search(title or "") and (told := _web.blocks(title)):
        _read[:] = (win, title), time.monotonic(), told
        return pick(told, words)
    try:
        blocks = []
        if win.get_collection_iface() is not None:
            docs = win.get_matches(At.MatchRule.new(At.StateSet.new([]), At.CollectionMatchType.ALL, {}, At.CollectionMatchType.ALL,
                                                    [At.Role.DOCUMENT_WEB], At.CollectionMatchType.ANY, [], At.CollectionMatchType.ALL, False),
                                   At.CollectionSortOrder.CANONICAL, 0, True)
            for doc in docs:
                if "showing" in _states(doc) and _is_site(doc):
                    blocks += _web_blocks(doc, until)
        if not blocks:
            blocks = _window_blocks(win, until)
    except Exception as exc:
        log("the page's words: %s" % exc)
        return ""
    _read[:] = (win, title), time.monotonic(), blocks
    return pick(blocks, words)


ALARM_ROW = "Alarm in the list"


def _gtk(a):
    try:
        return (a.get_attributes() or {}).get("toolkit") == "GTK"
    except Exception:
        return False


WORDLESS = "(its words can't be read)"


def _wordless(a):
    """Clocks found two places called Cairo and told nobody what they were: a person sees there are two, and the first is the one."""
    try:
        up = a.get_parent()
        if not _gtk(a) or a.get_child_count() == 0 or up is None or up.get_role_name() != "list" or not 0 < up.get_child_count() < 13:
            return ""
        inside, n = [a.get_child_at_index(i) for i in range(min(a.get_child_count(), 6))], 0
        while inside and n < 30:                       # a row with a switch or a box in it is a setting, not something that was found
            x, n = inside.pop(), n + 1
            if x is None:
                continue
            if x.get_role_name() in TYPABLE or x.get_role_name() in ("button", "toggle button", "switch", "combo box", "check box", "slider"):
                return ""
            inside.extend(x.get_child_at_index(i) for i in range(min(x.get_child_count(), 6)))
        return "result %d %s" % (a.get_index_in_parent() + 1, WORDLESS)
    except Exception:
        return ""


def _by_the_minutes(a):
    """The switch next to the hours and minutes of an alarm draws its AM or PM and says neither."""
    try:
        up = a.get_parent()
        for _ in range(3):
            if up is None:
                return False
            if any(k is not None and k.get_role_name() == "spin button" and k.get_name() == "Minutes"
                   for k in (up.get_child_at_index(i) for i in range(min(up.get_child_count(), 6)))):
                return True
            up = up.get_parent()
    except Exception:
        pass
    return False


def _alarm_row(a):
    """An alarm in Clocks has no name, so it couldn't be opened to change it. With more than one it isn't said which is which."""
    seen, stack = 0, [a]
    try:
        while stack and seen < 20:
            x = stack.pop()
            seen += 1
            if x.get_role_name() == "switch" and x.get_name() == "Enable Alarm":
                saved = [t for t in _clocks_saved() if t.startswith("Saved alarm: ")]
                return ALARM_ROW + (", " + saved[0][13:].removesuffix(" (on)") if len(saved) == 1 else ", number %d" % (a.get_index_in_parent() + 1))
            stack.extend(k for k in (x.get_child_at_index(i) for i in range(min(x.get_child_count(), 6))) if k is not None)
    except Exception:
        pass
    return ""


def _clocks_saved():
    """What Clocks has saved, in its own settings: its window draws the times and tells no other program what they are. So an alarm
    that was saved looked like one that wasn't, and was set all over again."""
    out = []
    try:
        from gi.repository import Gio
        src = Gio.SettingsSchemaSource.get_default()
        if src is None or src.lookup("org.gnome.clocks", True) is None:
            return out
        got = Gio.Settings.new("org.gnome.clocks")
        for x in got.get_value("alarms").unpack()[:12]:
            days = [("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[d - 1] for d in x.get("days") or [] if 0 < d < 8]
            out.append(" ".join(f"Saved alarm: {int(x['hour']) % 12 or 12}:{int(x['minute']):02d} {'PM' if int(x['hour']) > 11 else 'AM'}{' ' + ', '.join(days) if days else ''} {x.get('name') or ''}".split())[:120]
                       + (" (on)" if x.get("ring_time") else ""))
        for x in got.get_value("timers").unpack()[:6]:
            s = int(x["duration"])
            out.append(f"Timer in the list, set for {s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}")
        places = got.get_value("world-clocks")
        if places.n_children():
            import gi
            gi.require_version("GWeather", "4.0")
            from gi.repository import GLib, GWeather
            world = GWeather.Location.get_world()
            for k in range(min(places.n_children(), 8)):
                it = places.get_child_value(k).lookup_value("location", None)
                where = world.deserialize(it) if it is not None else None
                if where is not None and (tz := where.get_timezone()) is not None:
                    out.append(f"World clock: {where.get_name()}, it is {GLib.DateTime.new_now(tz).format('%-I:%M %p on %A')} there")
    except Exception:
        pass                                  # another version of Clocks: its window is still there to read
    return out


def snapshot(window="", keep=None, words=None):
    """Text: the open windows, then one window's elements (the focused one, or `window`, or the app just opened) and
    GNOME's own (top bar, dock, open menus). keep = a window to list again, if it is still there. words = their: what a
    browser's page has further up or down for them is listed too; an empty list = only its headings."""
    global _shown, _active_then, _next_id, _page, _main
    At = _at()
    had = {v: k for k, v in _elems.items()}          # what is still there keeps its number
    _elems.clear()
    desk = At.get_desktop(0)
    shell = next((a for a in (desk.get_child_at_index(i) for i in range(desk.get_child_count()))
                  if a is not None and a.get_name() == "gnome-shell"), None)
    wins = _windows()
    windows = ["%s: %s" % (a, t or "(untitled)") for a, t, _, _ in wins]
    focused, why = None, "Focused"
    if window:
        hit = [w for w, shown in zip(wins, windows) if window.lower() in shown.lower()]     # Clocks has no title
        if not hit and (want := _danger().loose_name(window)):
            hit = [w for w, shown in zip(wins, windows) if want in _danger().loose_name(shown)]
        if hit:
            focused, why = hit[-1][:3], ("Shown (asked for)" if hit[-1][3] else
                                         "Shown (asked for, still behind another window: the app tool brings it to the front)")
    if focused is None and keep is not None:
        focused = next((w[:3] for w in wins if w[2] == keep), None)
        if focused is not None and "active" not in _states(focused[2]):
            why = "Shown (in the background: click and type by id work anyway)"
    if focused is None:
        focused = next((w[:3] for w in wins if w[3]), None)
    bubbles = []
    mini, behind = _player(wins)
    if mini is not None and not window and focused is not None and focused[2] == mini[2]:      # its few buttons are listed
        focused, bubbles = behind[:3], [mini[2]]                                              # over the window it floats on
    ask, under = _site_asks(wins) if focused is None else (None, None)
    if ask is not None and under is not None:
        focused, bubbles = under[:3], [ask[2]]
    elif focused is None and _front[0] is not None:       # a bubble of the browser's took the front and names itself nowhere
        bubbles = [w[2] for w in wins if w[2] not in _front[1] and w[2].get_parent() == _front[0] and "showing" in _states(w[2])]
        if bubbles:
            focused = next((w[:3] for w in wins if w[2] == _shown), None) if _shown in _front[1] else None
    if focused is None and _target:
        hit = [w for w in wins if w[0] == _target]
        if hit:
            focused, why = hit[-1][:3], "Shown (just opened, in the background: click and type by id work anyway)"
    _shown = focused[2] if focused else None
    _active_then = next((w[2] for w in wins if w[3]), None)
    _main = _main if mini is not None else _active_then or _main
    budget = {"n": 0, "until": time.monotonic() + WALK_SECS}
    found, beyond = [], None
    if focused is not None and BROWSERS.search(focused[0]) and (page := _web.look(focused[1])) is not None:
        budget["page"], beyond, budget["dropped"] = _web.rows(page, words, _opened, LIST_MAX, TEXT_MAX, FURTHER, HEADINGS, LATE)
    for a in bubbles if focused is not None else ():
        _walk(a, "app", found, budget)
    if focused is not None:
        _walk(focused[2], "app", found, budget)
        for page in _pages.get(focused[2], ()) if focused[0] == "Steam" else ():
            _walk(page, "app", found, budget)
    if budget.get("doc") is not None:
        _web_doc[:] = [focused[2], budget["doc"]]
        found.extend(beyond)
    elif words is not None and focused is not None and BROWSERS.search(focused[0]):
        for a, role, text in _further(focused[2], words, {f[3] for f in found}):
            found.append((a, "app", "further " + role, text, {"sensitive"}))
    if shell is not None:
        _walk(shell, "shell", found, budget)
    once = set()                             # Opera has its question for a site in two places of the same window
    found = [f for f in found if not (f[0], f[1]) in once and not once.add((f[0], f[1]))]
    if not any(f[1] == "app" and f[2] in TYPABLE and re.search(r"= ['\"]\s*\w", f[3]) for f in found):      # nothing was searched for: a setting's row
        found = [f for f in found if not f[3].endswith(WORDLESS)]
    lines = ["GNOME on Wayland. Open windows: " + ("; ".join(windows) or "none")]
    lines.append("%s: %s: %s" % (why, focused[0], focused[1] or "(untitled)") if focused else
                 NO_NAMES if _unreadable(wins) else "Focused: nothing (the desktop or a GNOME menu)" + (
                     ". GNOME's overview is open over the windows: escape puts it away" if windows and _overview() else ""))
    if focused:
        lines.append("Its app: %s" % " ".join(str(_app_name(focused[0])).split()))
    for a, title, win, _ in wins:
        if BROWSERS.search(a) and _ASKS_FOR.search(title) and win.get_role_name() == "dialog" and "showing" in _states(win):
            lines.append("The browser is asking about a website: %s. Its buttons are below; Block, Never allow or Close "
                         "gives the site nothing." % title[:200])
    kind_now = None
    for a, kind, role, text, st in found:
        base = kind.split("-")[0]
        if base != kind_now:
            if base != "app" and kind_now == "app" and focused and "clocks" in focused[0].lower():
                lines.extend("    " + x for x in _clocks_saved())
            lines.append("-- in that window --" if base == "app" else "-- GNOME (top bar, dock, open menus) --")
            kind_now = base
        if kind.endswith("-text"):
            lines.append("    %s" % " ".join(text.split())[:120])     # one line: no page can write an [N] row itself
            continue
        n = had.pop((a, kind, text), 0)
        if not n:
            _next_id += 1
            n = _next_id
        _elems[n] = (a, kind, text)
        flags = [f for f in ("checked", "selected", "pressed", "expanded", "focused") if f in st]
        if role in ("switch", "check box") and "checked" not in st:     # off said nothing at all, so it couldn't be told
            flags.append("off")
        elif kind == "app" and role in ("button", "push button") and not BROWSERS.search(focused[0]) and (is_now := _row_on(a)):
            flags.append(is_now)                                        # Settings' rows: "Clocks ... On"
        if "sensitive" not in st:
            flags.append("disabled")
        if role == "slider" and not isinstance(a, _web.Thing) and (level := _level(a)) is not None:       # a person sees where its knob is
            flags.append("at %d percent" % level)
        if role == "spin button" and not isinstance(a, _web.Thing) and (held := _number(a)):              # "make it three": was it typed?
            flags.append(held)
        shown = " ".join(text.split())        # the rules read this line: no odd spaces, and the end of a long one too
        if len(shown) > 300:
            shown = shown[:180] + " … " + shown[-110:]
        lines.append("[%d] %s %r%s" % (n, role, shown, (" (" + ", ".join(flags) + ")") if flags else ""))
    if _saved_login(found):
        lines.append(SAVED_LOGIN)
    if len(found) >= LIST_MAX or budget["n"] >= WALK_NODES:
        lines.append("(list cut at %d; the rest is still there)" % len(found))
    elif budget.get("dropped") or time.monotonic() > budget["until"]:
        lines.append(NOT_ALL)                 # a yes for a purchase goes no further on such a page (voiceok.only_confirms)
    lines.append("click id=N presses an element; type id=N text=... fills a field; snapshot window=... shows another "
                 "window.")
    _page = "\n".join(lines)
    return _page


_to_bar = float("-inf")  # when ctrl+l or ctrl+t was pressed from here, and nothing since that could move the keyboard away


def _focused(win):
    """The element with the keyboard in this window, None = unknown. Chromium answers in one question (a walk through a
    page took 0.2 s before every key); GTK4 can't, so there it is looked for."""
    if _pages and win in _pages:
        return next((a for a in (_focused_in(p) for p in _pages[win]) if a is not None and "focused" in _states(a)
                     and not a.get_role_name().startswith("document")), None) or _focused_in(win)
    return _focused_in(win)


def _focused_in(win):
    At = _at()
    try:
        if win.get_collection_iface() is not None:
            has = At.StateSet.new([])
            has.add(At.StateType.FOCUSED)
            every = At.CollectionMatchType.ALL
            hits = win.get_matches(At.MatchRule.new(has, every, {}, every, [], every, [], every, False),
                                   At.CollectionSortOrder.CANONICAL, 0, True)
            # every page a browser has up says it is focused, its new tab page too: the thing inside one is what counts
            real = [a for a in hits if not a.get_role_name().startswith("document") and not _suggestion(a)]
            if len({_on_page(a) for a in real}) > 1:
                # DuckDuckGo's box went on saying it after ctrl+l. No page can take the keyboard out of the bar
                if time.monotonic() - _to_bar < 10 and (bar := [a for a in real if not _on_page(a) and (a.get_name() or "").lower().startswith("address")]):
                    return bar[-1]
                return None                          # the page's and the browser's own both claim it: not known
            if hits:
                return (real or hits)[-1]
    except Exception:
        pass
    found, stack, n, until = None, [win], 0, time.monotonic() + WALK_SECS / 2
    while stack and n < WALK_NODES and time.monotonic() < until:
        a = stack.pop()
        n += 1
        try:
            st = _states(a)
            if "focused" in st:                      # the deepest one wins: a page is focused and so is its field
                found, stack = a, []
            elif "showing" not in st and a is not win:
                continue
            if a.get_name() == "Filter Search Results" and a.get_role_name() == "button":
                return a.get_parent()                # Files' search box never says it has the keyboard, and what is typed
                #                                      while it is up goes there from anywhere in that window
            kids = [c for c in (a.get_child_at_index(i) for i in range(min(a.get_child_count(), 200))) if c]
            stack = [*kids, *stack] if len(kids) > 30 else [*stack, *reversed(kids)]     # a folder full of files goes last:
            # looking through it took all the time there was, and the search box was never seen
        except Exception:
            continue
    return found


def _suggestion(a):
    """a is in the list Opera drops under its address bar. The list is a page of the browser's own and its lit row says
    it has the keyboard, which the address bar has. The address comes from the browser: no site can claim it."""
    try:
        for _ in range(40):
            if a is None:
                return False
            if a.get_role_name() == "document web":
                uri = str(dict(a.get_document_attributes() or {}).get("URI") or "")
                return re.match(r"(?:chrome|opera|browser)://address-bar-dropdown(?:/|$)", uri) is not None
            a = a.get_parent()
    except Exception:
        pass
    return False


def _on_page(a):
    """a is part of a web page, not of the browser around it: a page can call its own box "Address"."""
    for _ in range(80):
        if a is None:
            return False
        if a.get_role_name() == "document web":
            return True
        a = a.get_parent()
    return True


BROWSERS = re.compile(r"\b(opera|chrome|chromium|firefox|brave|edge|vivaldi|zen|librewolf|epiphany)\b", re.I)


def _in_site(a):
    """a belongs to a website, not to the browser's own buttons and boxes. Unsure = True, so it is judged.."""
    try:
        for _ in range(80):
            if a is None:
                return False
            if a.get_role_name() == "document web":
                uri = str(dict(a.get_document_attributes() or {}).get("URI") or "")
                return re.match(r"(?:chrome|opera|browser)://", uri) is None
            a = a.get_parent()
    except Exception:
        pass
    return True


FIND_FOR = 4.0         # seconds
BAR_FOR = 30.0         # seconds: the big model takes a few for each step
_find_in = None        # (the browser window whose find box was just opened, what had the keyboard before, when): Opera's isn't
#                        in the tree, so nobody can see it


def _forget_click():
    global _clicked
    _clicked = None


_clicked = None          # (the window, the name, when) of the box last pressed by name: a page can draw it anew, unnamed
CLICKED_FOR = 60.0       # seconds


def _about_box(a, out):
    """What a web page says about the box with the keyboard, for the rules that decide whether Enter in it sends
    something: its words, what its code calls it, whether it is a search field or sits in the page's search area."""
    told = dict(a.get_attributes() or {})
    says = [told.get("placeholder", ""), a.get_description() or ""]
    if _clicked is not None and not out["name"] and _clicked[0] == _active() and time.monotonic() - _clicked[2] < CLICKED_FOR:
        says.append(_clicked[1])
    out["page"] = "1"
    out["says"] = [" ".join(x.split())[:80] for x in says if x.strip()]
    out["code"] = " ".join(told.get(k, "") for k in ("id", "class", "html-input-name"))[:200]
    if a.get_state_set().contains(_at().StateType.MULTI_LINE):
        out["multi"] = "1"
    up = a
    for _ in range(12):
        if up is None or up.get_role_name() == "document web":
            break
        if up is a and told.get("text-input-type") == "search" or "search" in (dict(up.get_attributes() or {}).get("xml-roles") or "").split():
            out["search"] = "1"
            break
        up = up.get_parent()


def focus():
    """JSON: where the keyboard goes right now: the active window's app and title, the focused element's role and name
    ("" = unknown). AUTOGOD asks this before it types or presses a key (danger._desktop); the model never sees it."""
    until = time.monotonic() + 0.4
    while not (out := _focus_now())["role"] and time.monotonic() < until:
        time.sleep(0.04)                         # a tab that was just opened has the keyboard in a moment, and while the
        # list under the address bar comes up no window says it is in front: Enter asked for an okay
    if _find_in is not None and not out["role"] and time.monotonic() - _find_in[2] < BAR_FOR:
        _wait(lambda: out.update(_focus_now()) or out["role"], 0.8)      # on its way to the find box: nothing had it, and it asked
    if _find_in is not None and out["role"] not in TYPABLE and time.monotonic() - _find_in[2] < FIND_FOR and (
            (win := _active()) == _find_in[0] and _focused(win) == _find_in[1]):     # a page that took ctrl+f for itself moved it
        out["find"] = "1"
    # the find bar, when it can be seen: ctrl+f moved the keyboard from somewhere known to a field no website has
    if _find_in is not None and _find_in[1] is not None and out["role"] in TYPABLE and not out["bar"] \
            and time.monotonic() - _find_in[2] < BAR_FOR and (win := _active()) == _find_in[0] \
            and (a := _focused(win)) is not None and a != _find_in[1] and not _in_site(a):
        out["findbar"] = "1"
    try:
        if out["role"] in TYPABLE and not out["bar"] and (win := _active()) is not None and (a := _focused(win)) is not None \
                and _in_site(a):
            _about_box(a, out)
    except Exception as exc:
        log("about that box: %s" % exc)
    return json.dumps(out)


def _focus_now():
    wins = _windows()
    win = next((w for w in wins if w[3]), None) or _site_asks(wins)[1]       # the keys go there once the question is closed
    out = {"app": win[0] if win else "", "title": win[1] if win else "", "role": "", "name": "", "bar": ""}
    if win is None and time.monotonic() - _overview_at < 20 and _overview():      # super was pressed from here: its search has the keyboard
        return {**out, "app": "GNOME Shell", "title": "Overview", "role": "entry", "name": "Search apps and files"}
    try:
        if win and (a := _focused(win[2])) is not None:
            role = a.get_role_name()
            if role == "invalid":                # the page has just drawn that field anew: it is asked for again (focus)
                return out
            if role not in TYPABLE and "editable" in _states(a):
                role = "entry"
            out["role"], out["name"] = role, " ".join(_label(a).split())[:80]
            if (role in TYPABLE and out["name"].lower().startswith("address") and not _on_page(a)
                    and BROWSERS.search(win[0])):              # a wallet's "Address" isn't one
                out["bar"] = _field_text(a)[2:] or "''"       # the browser's own address bar, and what is in it
    except Exception as exc:
        log("focus: %s" % exc)
    return out


def _centre(a):
    At = _at()
    e = a.get_extents(At.CoordType.SCREEN)
    if e.width <= 0 or e.height <= 0:
        raise RuntimeError("that element has no size on screen right now: take a new snapshot")
    k = _shell_scale()
    return int((e.x + e.width / 2) * k), int((e.y + e.height / 2) * k)


FIRES = 0.3            # GTK4 holds a button down 0.25 s before it acts, and drops a second press of it meanwhile
_pressed = {}          # element -> when it was last pressed through AT-SPI
_fires_at = 0.0        # when the newest of those has acted


def _do(a, index):
    """An element's own press action, never twice inside GTK4's hold (12 x 12 lost its second 1 and 2)."""
    global _fires_at
    now = time.monotonic()
    for old in [k for k, t in _pressed.items() if now - t > FIRES]:
        del _pressed[old]
    if a in _pressed:
        time.sleep(max(0.0, _pressed[a] + FIRES - now))
    if not a.do_action(index):
        return False
    _pressed[a] = time.monotonic()
    _fires_at = _pressed[a] + FIRES
    return True


def _open_row(a, name, file=False, opens=True):
    """Open a file or folder of the Files window in front by its path bar: ctrl+l has the folder it is in, selected."""
    win = _active()
    if win is None or _frame_of(a) != win or "nautilus" not in _app_name(win.get_parent().get_name() or "").lower() + (win.get_parent().get_name() or "").lower():
        return ""
    kbd_chord("ctrl+l")

    def path():
        f = _focused(win)
        t = _field_text(f) if f is not None and f.get_role_name() in ("text", "entry") else ""
        return t[3:-1] if t.startswith("= '/") else ""
    if not _wait(path, 1.0):
        kbd_chord("esc")
        return ""
    kbd_type(path().rstrip("/") + "/" + name)
    time.sleep(0.15)                          # its list of suggestions comes up under the field
    kbd_chord("enter")
    if file:                                  # that only selects a file: once it is, enter opens it
        def picked():
            f = _focused(win)
            return f is not None and f.get_role_name() in ROWS and _label(f).startswith(name + ".")
        if not _wait(picked, 1.5):
            return ""
        if not opens:
            return "selected %r by its path" % name
        kbd_chord("enter")
    return "opened %r by its path" % name


def _to_tab(a):
    """Go to a browser's tab by its place in the row: ctrl+1 to ctrl+8, ctrl+9 for the last. "" when that didn't do it."""
    if _on_page(a):                           # a page's own tabs are not the browser's
        return ""
    row, win = a.get_parent(), _frame_of(a)
    if row is None or win is None or "active" not in _states(win) or not BROWSERS.search(win.get_parent().get_name() or ""):
        return ""
    tabs = []

    def gather(e, deep):                      # pinned ones and tab groups sit in a panel of their own
        for k in (e.get_child_at_index(i) for i in range(min(e.get_child_count(), 200))):
            if k is not None and k.get_role_name() == "page tab":
                tabs.append(k)
            elif k is not None and deep:
                gather(k, deep - 1)
    while row.get_role_name() != "page tab list" and row.get_parent() is not None and row.get_parent() != win:
        row = row.get_parent()
    gather(row, 2)
    if a not in tabs:
        return ""
    n = tabs.index(a) + 1
    if n <= 8 or n == len(tabs):
        kbd_chord("ctrl+%d" % min(n, 9))
    else:
        kbd_chord("ctrl+8")
        for _ in range(n - 8):
            kbd_chord("ctrl+tab")
    return "went to tab %d %r" % (n, _label(a)[:60]) if _wait(lambda: "selected" in _states(a), 0.6) else ""


def _grab(a):
    """Give a the keyboard. GTK4 has no such thing and says so with an error: by a click then."""
    try:
        return a.get_component_iface() is not None and bool(a.grab_focus())
    except GLib.Error:
        return False


def _shut_in(a):
    """The name of the closed tab or fold a is inside of, "" for none. The page says which: its panel is labelled or
    controlled by it, and "couldn't get to 'By Train'" came three times for a heading in a closed one.
    It is only named, never pressed here: a page can call its Buy button that, and only a press they or a model asks for
    is checked first."""
    At, shut = _at(), ""
    try:
        for _ in range(40):
            a = a.get_parent()
            if a is None or a.get_role_name() == "document web":
                break
            for r in a.get_relation_set() or []:
                if r.get_relation_type() not in (At.RelationType.LABELLED_BY, At.RelationType.CONTROLLED_BY):
                    continue
                for t in (r.get_target(i) for i in range(min(r.get_n_targets(), 4))):
                    role, st = t.get_role_name(), t.get_state_set()
                    if role == "page tab" and not st.contains(At.StateType.SELECTED) or role in (
                            "push button", "button", "toggle button") and st.contains(At.StateType.EXPANDABLE) \
                            and not st.contains(At.StateType.EXPANDED):
                        shut = _label(t) or shut              # the outer one last: that is the first to press
    except Exception as exc:
        log("what it is shut inside of: %s" % exc)
    return shut


MENU_WAIT = 0.4        # seconds what is in a menu gets to be there


def _menu(a, role):
    """A page's menu was just pressed. Many open only under the pointer, and the press alone brought nothing: it
    scrolled about looking for what was in it."""
    try:
        At, st = _at(), a.get_state_set()
        opens = st.contains(At.StateType.HAS_POPUP) or st.contains(At.StateType.EXPANDABLE)
        if role == "combo box" or not (opens or role == "menu item"):
            return
        up = a.get_parent()
        for _ in range(80):
            if up is None or up.get_role_name() == "document web":
                break
            up = up.get_parent()
        if up is None or not _is_site(up):     # an app's own menus open by the press
            return
        try:
            pt, _, above = _app_point(a)
            if not _covered(pt, above):
                k = _shell_scale()
                ptr_move(pt[0] * k, pt[1] * k)
        except RuntimeError as exc:
            log("no pointer over that menu: %s" % exc)
        if opens:
            time.sleep(MENU_WAIT)
    except Exception as exc:
        log("that menu: %s" % exc)


_opened = None           # a list on a web page that was pressed: its choices are told in the next look, and picked without opening it
_web_doc = [None, None]  # the window, and the accessible of the page in it, that the add-on told the newest look


def _not_done(eid, why):
    return "element %s changed since the snapshot (%s): take a new snapshot" % (eid, why) if "page changed" in why else "couldn't press element %s: %s" % (eid, why)


_menu_open = None                              # the middle of the window whose menu is open under the mouse


def _off_the_menu():
    """The mouse goes off the menu it opened, like a person's: it lay over the page for the rest of the job."""
    global _menu_open
    at, _menu_open = _menu_open, None
    if at:
        try:
            ptr_move(*at)
        except Exception:
            pass


def _press_web(eid, count, button):
    """A press on a web page, by the page's own add-on."""
    global _clicked, _opened, _menu_open
    a, _, was = _elems[eid]
    opened, _opened = _opened, None
    if a.raw == "select" and button == "left" and a != opened:
        _opened = a
        return "opened the list %r: its choices are in the next snapshot" % was[:60]
    r = _web.press(a, count, button)
    win, doc = _web_doc
    if r.get("gesture"):                       # full screen, a file to pick, a menu that opens under the mouse: only for a true press
        At = _at()
        every, any_ = At.CollectionMatchType.ALL, At.CollectionMatchType.ANY
        for x in doc.get_matches(At.MatchRule.new(At.StateSet.new([]), every, {}, every, [At.Role.PUSH_BUTTON, At.Role.TOGGLE_BUTTON], any_, [], every, False),
                                 At.CollectionSortOrder.CANONICAL, 0, True) if doc is not None else ():
            called = " ".join((x.get_name() or "").split())
            if called != a.same and not (a.same and called.startswith(a.same + ": ")):      # "Upload file: No file chosen"
                continue
            if r.get("hover"):
                try:
                    (ox, oy, w, h), k = _app_point(x)[1], _shell_scale()
                    did = "clicked [%s] %s %r%s" % (eid, a.role, was[:60], _click_app(x))
                    _menu_open = int((ox + w / 2) * k), int((oy + h * 0.7) * k)
                    return did
                except RuntimeError:
                    pass
            if (acts := _real_actions(x)) and _do(x, acts[0][0]):
                return "pressed [%s] %s %r" % (eid, a.role, was[:60])
        if not r.get("hover"):
            raise RuntimeError("couldn't press element %s: use the keyboard" % eid)
        r = _web.press(a, count, button, force=True)            # its menu may open for a plain press too
    if r.get("err"):
        raise RuntimeError(_not_done(eid, r["err"]))
    _off_the_menu()
    if r.get("unsure"):
        return "pressed [%s] %s %r, but the page hasn't answered yet: look at the screen before you press it again" % (eid, a.role, was[:60])
    if a.role in _web.TYPED:
        _clicked = win, re.split(r"\s*= ['\"]", was)[0], time.monotonic()
        there = lambda: (f := _focused(win)) is not None and _in_site(f)
        if _active() == win and not _wait(there, 0.25):      # the address bar still had the keyboard
            try:
                doc.get_component_iface().grab_focus()
            except Exception:
                pass
            _web.press(a, 1)
            _wait(there, 0.3)
        return "focused the %s %r: type now" % (a.role, was[:60])
    return "went to %r on the page" % was[:60] if a.role == "heading" else "pressed [%s] %s %r" % (eid, a.role, was[:60])


def press(eid, count=0, button="left"):
    """Press element eid from the newest snapshot. Returns what was done."""
    global _clicked
    _clicked = None
    if eid in _elems and isinstance(_elems[eid][0], _web.Thing):
        return _press_web(eid, count, button)
    if eid in _elems and button == "left" and _elems[eid][0].get_role_name() in (*TYPABLE, "combo box"):
        a, _, was = _elems[eid]
        try:
            _clicked = _frame_of(a), re.split(r"\s*= ['\"]", was)[0], time.monotonic()
        except Exception:                      # only for a box's name later: never in the way of the press
            pass
    if eid not in _elems:
        raise RuntimeError("no element %s in the newest snapshot: take a snapshot first" % eid)
    a, kind, was = _elems[eid]
    role = a.get_role_name()
    text = _label(a)
    if role == "heading":                     # nothing to press: it is shown, whatever a page has put on it
        if not _bring(a, True):
            shut = _shut_in(a)
            raise RuntimeError("couldn't get to %r on that page: %s" % (was[:60], "it is inside %r, which is closed: press "
                               "that first" % shut[:60] if shut else "take a new snapshot"))
        return "went to %r on the page" % was[:60]
    if role not in TYPABLE and "editable" in _states(a):
        role = "entry"                        # YouTube's search box is a "combo box" you type in; _walk calls it this too
    if was.startswith("(no name") and role not in TYPABLE:    # listed by its page's code: it must still say the same
        if _unworded(a, role, bool(_real_actions(a))) != was:
            raise RuntimeError("element %s changed since the snapshot: take a new snapshot" % eid)
        text = was
    elif (role != "terminal" and not was.startswith(text)) if role in TYPABLE else (
            _CLOCK.sub("0:0", _said(a, role)) != _CLOCK.sub("0:0", was) and (not was or _own_words(a) != was)):   # it was checked
        # by its old name; a field's own words may have changed since
        raise RuntimeError("element %s changed since the snapshot: take a new snapshot" % eid)
    if button == "left" and kind == "app" and "showing" in _states(a) and _popup(a):
        return _pick(a, text)
    if (box := _dropdown(a)) is not None:     # its own "select" is taken back when the list closes: by arrow keys, like a person
        all_, win = [x for x, _ in _choices(box)], _active()
        if a not in all_ or win is None or win != _frame_of(box) or not any("focused" in _states(x) for x in all_):
            raise RuntimeError("that list isn't the one with the keyboard: take a new snapshot")
        kbd_chord("home")                     # from the top: which one it says is lit is late when it was just opened
        for _ in range(all_.index(a)):
            kbd_chord("down")
        def lit():                            # read afresh: a cached answer said "not lit" of the lit row
            getattr(a, "clear_cache_single", lambda: None)()
            return "focused" in _states(a)
        if not _wait(lit, 0.5):
            kbd_type(text[:24])               # a slow one: by its first letters, like a person
        def taken():                          # the list never said it was lit, and it had been picked all along
            getattr(a, "clear_cache_single", lambda: None)()
            return "selected" in _states(a)
        if not _wait(lambda: lit() or taken(), 0.6):
            raise RuntimeError("couldn't get to %r in that list: take a new snapshot" % text[:60])
        getattr(box, "clear_cache_single", lambda: None)()
        if "expanded" not in _states(box):    # closed by itself: enter would open it again
            return "picked %r" % text[:60]
        kbd_chord("enter")                    # takes it and closes the list
        _wait(lambda: "expanded" not in _states(box), 0.4)
        return "picked %r" % text[:60]
    if kind == "app" and "showing" not in _states(a) and _on_page(a) and _frame_of(a) == _active():
        _bring(a)                             # further up or down the page
    if not _wait(lambda: "showing" in _states(a), 0.7):       # still scrolling into view, or a page it was on was swapped
        raise RuntimeError("element %s changed since the snapshot (it is no longer on screen): take a new snapshot" % eid)
    if button != "left" and kind.startswith("app"):
        return "%s-clicked [%s] %s %r%s" % (button, eid, role, text[:60], _click_app(a, 1, button))
    row = re.search(r"^(.*)\. (Folder|File)$", was) if role in ROWS and button == "left" else None
    if row and (count > 1 or not count or row[2] == "File") and not _shell_windows():         # nothing to aim a click by
        if how := _open_row(a, row[1], row[2] == "File", count > 1 or row[2] == "Folder"):
            return how
    if role == "page tab" and button == "left" and count < 2 and (how := _to_tab(a)):
        return how
    if count > 1 and kind.startswith("app"):
        return "double-clicked [%s] %s %r%s" % (eid, role, text[:60], _click_app(a, count))
    if not count and role in ROWS and was.endswith(". Folder"):       # pressing a folder means opening it
        return "opened the folder %r%s (count 1 only selects it)" % (text[:60], _click_app(a, 2))
    if (role in TYPABLE or role in ROWS) and _pages and (k := _steam_scale()):
        _ensure_pointer()                     # Steam says a press worked, and then a row does nothing and typing goes nowhere
        e = a.get_extents(_at().CoordType.SCREEN)
        x, y = int((e.x + e.width / 2) * k), int((e.y + e.height / 2) * k)
        ptr_move(x - 12, y)
        time.sleep(0.08)
        ptr_click(x, y, "left", 1)
        time.sleep(0.1)
        return "clicked the %s %r%s" % (role, text[:60], ": type now" if role in TYPABLE else "")
    if button == "left" and kind == "app" and role.endswith("button") and re.search("[\u25be\u25bc]$", text):
        try:                                  # a menu that opens under the mouse: a press alone shows nothing of it
            return "clicked [%s] %s %r%s" % (eid, role, text[:60], _click_app(a))
        except RuntimeError:
            pass
    acts = _real_actions(a)
    if acts:
        names = [n for _, n in acts]
        pick = next((acts[names.index(w)] for w in ("click", "press", "activate", "toggle", "jump", "select")
                     if w in names), acts[0])
        if _do(a, pick[0]):
            if role in TYPABLE and (win := _active()) is not None and not _wait(lambda: _focused(win) == a, 0.4):
                _grab(a)                      # what is typed next is judged by where the keyboard is: be there first
                _wait(lambda: _focused(win) == a, 0.3)
            if role not in TYPABLE:
                _menu(a, role)
            return "pressed [%s] %s %r (%s)" % (eid, role, (text or was)[:60], pick[1])      # GTK menu rows have no name
    if role in TYPABLE:
        if (win := _active()) is not None and _focused(win) == a:
            return "the %s %r has the keyboard already: type now" % (role, text[:60])
        if _grab(a):
            return "focused the %s %r: type now" % (role, text[:60])
    if kind == "shell":                    # GNOME's own elements know their real place on screen
        x, y = _centre(a)
        ptr_click(x, y)
        return "clicked [%s] %s %r at its centre" % (eid, role, text[:60])
    if kind == "app":
        try:
            how = _click_app(a)
            if role in ROWS and re.search(r"\. (Folder|File)$", was):
                how += ". That only selects it: click with count 2 opens it"
            return "clicked [%s] %s %r%s" % (eid, role, text[:60], how)
        except RuntimeError as exc:
            raise RuntimeError("couldn't press element %s (%s %r): %s" % (eid, role, text[:60], exc))
    raise RuntimeError("element %s (%s %r) has no action to press; use the keyboard (Tab, Return) or a screenshot "
                       "and x/y" % (eid, role, text[:60]))


def fill(eid, text):
    """Put text into field eid from the newest snapshot, without focus or the keyboard."""
    if eid not in _elems:
        raise RuntimeError("no element %s in the newest snapshot: take a snapshot first" % eid)
    a = _elems[eid][0]
    if isinstance(a, _web.Thing):
        r = _web.fill(a, text)
        if r.get("err"):
            raise RuntimeError(_not_done(eid, r["err"]))
        return "filled [%s] with %d chars" % (eid, len(text))
    if a.get_role_name() == "slider":
        return _set_slider(eid, a, text)
    if a.get_editable_text_iface() is None or not a.set_text_contents(text):
        _type_into(eid, a, text.rstrip("\r\n"))
    return "filled [%s] with %d chars" % (eid, len(text))


def _set_slider(eid, a, text):
    """A slider takes a number of its own range: a click only puts its knob in the middle."""
    value, v = _at().Value, a.get_value_iface()
    try:
        to = float(text.rstrip("%").replace(",", ""))
        if text.endswith("%"):                  # that far along it, whatever its numbers are
            low = value.get_minimum_value(a)
            to = low + (value.get_maximum_value(a) - low) * to / 100
    except ValueError:
        to = None
    if v is None or to is None or not value.get_minimum_value(a) <= to <= value.get_maximum_value(a):
        raise RuntimeError("element %s is a slider%s" % (eid, "" if v is None else " from %g to %g" % (
            value.get_minimum_value(a), value.get_maximum_value(a))))
    value.set_current_value(a, to)
    if not _wait(lambda: abs(value.get_current_value(a) - to) < 0.5, 0.8):
        raise RuntimeError("the slider of element %s didn't go there" % eid)
    return "set [%s] to %g" % (eid, to)


def _type_into(eid, a, text):
    """A field on a web page has no way to have its words set ("element 162 isn't a field that takes text"): press it, and type over what is in it like a person. Nothing is typed unless it has the keyboard, and
    no Enter."""
    no = "element %s isn't a field that takes text: click it, then type without id" % eid
    if "editable" not in _states(a) or a.get_role_name() == "terminal" or "\n" in text:
        raise RuntimeError(no)
    press(eid)
    win = _active()
    if win is None or win != _frame_of(a) or not _wait(lambda: _focused(win) == a, 0.5):
        raise RuntimeError(no)
    kbd_chord("ctrl+a")
    if not text:
        kbd_chord("Delete")
    elif bad := kbd_type(text):
        raise RuntimeError("typed into element %s, but not these: %r" % (eid, "".join(bad)))
    elif (box := _line()) is not None and box == a:
        _put_right(box, text, False)


# -- what was typed is what is there
# ---------------------------------------------------------------------------------------
# "reddit.com/r/pcgaming" arrived as "eddit.com/r/pcgaming" (first spoken exam): a box can have the keyboard
# and still be getting ready, and takes back the first letter. So a box of one line is read after typing, and put right.
_fresh_bar = False       # ctrl+t or ctrl+l was the last thing done: what is typed next is all the address bar should hold
_typed = None            # (the box last typed in, what it should read), until something else is done: looked at before Enter
READ_BACK = 500          # a box with more in it than this is left alone


def _line():
    """The box of one line that has the keyboard and can be read, else None. Never a password's. One of more lines too
    while there is nothing in it, or only what was just typed ("et I'll be there" in a new mail)."""
    try:
        win = _active()
        a = _focused(win) if win is not None else None
        if a is None or a.get_role_name() == "password text" or _SECRET.search(a.get_name() or "") or a.get_text_iface() is None:
            return None
        st = a.get_state_set()
        if not st.contains(_at().StateType.EDITABLE) or a.get_role_name() == "terminal":
            return None
        if st.contains(_at().StateType.SINGLE_LINE) or _typed is not None and _typed[0] == a:
            return a
        return None if (_reads(a) or "").strip() or _reads(a) is None else a
    except Exception:
        return None


def _many(a):
    """A box of more than one line."""
    try:
        return not a.get_state_set().contains(_at().StateType.SINGLE_LINE)
    except Exception:
        return False


def _reads(a):
    try:
        At = _at()
        return At.Text.get_text(a, 0, At.Text.get_character_count(a)).replace("\u00a0", " ")
    except Exception:
        return None


def _to_be(a, typed):
    """What box a will read once typed goes in where its caret or selection is. None: not one to check."""
    At = _at()
    try:
        now = _reads(a)
        if now is None or len(now) > READ_BACK:
            return None
        if At.Text.get_n_selections(a):
            sel = At.Text.get_selection(a, 0)
            start, end = sel.start_offset, sel.end_offset
        else:
            start = end = At.Text.get_caret_offset(a)
        return now[:start] + typed + now[end:] if 0 <= start <= end <= len(now) else None
    except Exception:
        return None


def _same_box(a, b):
    """The box typed in, or the one its page put in its place: Wikipedia's search turns from an entry into a combo box at the first
    letter, and "octopus" was searched as "topus". A box with no name is only itself."""
    try:
        if a != b:                               # two "Add a comment" on one page are not one box: it stands where the other stood
            At = _at()
            p, q = (x.get_extents(At.CoordType.WINDOW) for x in (a, b))
            if p.width > 0 and (abs(p.y - q.y) > 40 or abs(p.x - q.x) > 120):
                return False
        return a == b or bool((b.get_name() or "").strip()) and b.get_name() == a.get_name() and {a.get_role_name(), b.get_role_name()} <= {"entry", "text", "combo box", "search box"}
    except Exception:
        return False


def _put_right(a, want, bar, secs=0.3):
    """Wait for box a to read want, and type it again over what is in it when it lost letters (the address bar: when it
    reads anything else). A page that rewrites what is typed into it is left to. True: it had to be typed again."""
    global _typed
    many = _many(a)
    want = want.strip("\n") if many else want
    _typed = a, want
    # the bar puts its own "https://" before what was typed ("not what was typed", and the search was never sent)
    _bare = lambda x: re.sub(r"^(?:https?://)?(?:www\.)?|/$", "", x.strip().casefold())       # noqa: E731

    def right():
        got = _reads(_line() or a)
        return got is not None and ((got.strip("\n") if many else got).casefold() == want.casefold() or bar and _bare(got) == _bare(want))
    if _wait(right, secs):
        return False
    b = _line()                              # a page can have drawn its box anew: the same one by what it is, or none
    if b is None or not (_same_box(a, b) or (b.get_role_name(), b.get_name()) == (a.get_role_name(), a.get_name())):
        return False
    got = (_reads(b) or "").strip("\n") if many else _reads(b)
    if not bar and not (got and _lost_letters(got, want)):
        return False
    log("the box read %r, not %r: typed again" % (_reads(b), want))
    if many:                                 # only what was typed goes: never everything in a page's own editor
        for _ in got:
            kbd_chord("BackSpace")
    else:
        kbd_chord("ctrl+a")
    kbd_type(want)
    if bar:
        kbd_chord("Delete")
    _typed = b, want
    if not _wait(right, 0.5) and bar:
        _typed = None
        raise RuntimeError("the address bar reads %r, not what was typed: nothing was sent" % _reads(b))
    return True


def _lost_letters(got, want):
    """got is want with some of it missing, in order: what a box that dropped keys holds. Not what a page rewrote."""
    rest = iter(want.casefold())
    return len(got) < len(want) and all(ch in rest for ch in got.casefold())


def _before_enter():
    """A last look at the box just typed in, before what is in it is sent."""
    if _typed is not None and (a := _line()) is not None and _same_box(_typed[0], a):
        got = _reads(a)
        if got and _lost_letters(got, _typed[1]):
            _put_right(a, _typed[1], bool(_focus_now()["bar"]), 0.0)


def _from_the_start(a):
    """Something is selected from the first letter on, as ctrl+l and a click leave the address bar. Where it ends can't
    be compared with the text: Opera counts the address as shown, without its https://."""
    At = _at()
    try:
        return bool(At.Text.get_n_selections(a)) and At.Text.get_selection(a, 0).start_offset == 0 < At.Text.get_selection(a, 0).end_offset
    except Exception:
        return False


def _bar_ready(key):
    """The address bar has the keyboard the way ctrl+t (empty) or ctrl+l (selected) leaves it. Not merely "a bar has
    it": before the new tab came, the old tab's did."""
    if not _focus_now()["bar"] or (a := _line()) is None:
        return False
    return not _reads(a) or key == "ctrl+l" and _from_the_start(a)


MOVES_TO = re.compile(r"(ctrl|control)\+(l|t|f|k|e|w|tab|n)$|^(tab|shift\+tab|f6|/)$", re.I)     # keys that put the keyboard elsewhere
_session_env = None


def _data_dirs():
    """Where installed apps are listed. This server is started with a bare environment, so Flatpak's lists were missing
    and "open Spotify" found nothing. Read by Gio once, so it is set before the first use."""
    home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    have = [d for d in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if d]
    return ":".join(dict.fromkeys([home + "/flatpak/exports/share", "/var/lib/flatpak/exports/share", *have]))


os.environ["XDG_DATA_DIRS"] = _data_dirs()


def _session_vars():
    """WAYLAND_DISPLAY and friends from the user's GNOME Shell: an app opened from here needs them to reach the screen
    (an MCP server gets only HOME/PATH/SHELL/TERM/USER)."""
    global _session_env
    if _session_env is None:
        _session_env = {}
        want = ("WAYLAND_DISPLAY", "DISPLAY", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "XAUTHORITY",
                "XDG_SESSION_DESKTOP", "DESKTOP_SESSION")
        try:                       # the session's own list. GNOME Shell's process never had DISPLAY in its environment, so
            got = _get_bus().call_sync(        # an X11 app (Steam) opened from here had nowhere to show
                "org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.DBus.Properties", "Get",
                GLib.Variant("(ss)", ("org.freedesktop.systemd1.Manager", "Environment")), None,
                Gio.DBusCallFlags.NONE, 2000, None).unpack()[0]
            _session_env = {k: v for k, _, v in (kv.partition("=") for kv in got) if k in want}
        except GLib.Error as exc:
            log("no session environment from systemd: %s" % exc)
        for pid in os.listdir("/proc") if not _session_env else ():
            if not pid.isdigit():
                continue
            try:
                with open("/proc/%s/comm" % pid) as f:
                    if f.read().strip() != "gnome-shell":
                        continue
                with open("/proc/%s/environ" % pid, "rb") as f:
                    for kv in f.read().split(b"\0"):
                        k, _, v = kv.decode(errors="replace").partition("=")
                        if k in want:
                            _session_env[k] = v
                if _session_env:
                    break
            except OSError:
                continue
    return _session_env


def _main_one(wins):
    """The window they mean among one app's: the one in front, else the biggest. Opera lists its bubbles and drop-downs as
    windows too, and raising one of those failed, so "open Opera" opened a second Opera."""
    def area(w):
        try:
            e = w[2].get_extents(_at().CoordType.WINDOW)
            return max(e.width, 0) * max(e.height, 0)
        except Exception:
            return 0
    return next((w for w in wins if w[3]), None) or max(enumerate(wins), key=lambda x: (area(x[1]), x[0]))[1]


def _flatpak_up(app_id):
    """This Flatpak is running already."""
    try:
        return app_id.removesuffix(".desktop") in _run("flatpak", "ps", "--columns=application").split()
    except Exception:
        return False


_BROWSER = re.compile(r"opera|chrom|firefox|brave|\bedge|vivaldi|zen_browser|librewolf|epiphany", re.I)


BLIND = "it can't be read until it is closed and opened again"


def _dock_key(app_id):
    """GNOME's own key for this app's place in the dock (super+6), "" when it has none."""
    try:
        n = Gio.Settings.new("org.gnome.shell").get_strv("favorite-apps").index(app_id) + 1
        keys = Gio.Settings.new("org.gnome.shell.keybindings").get_strv("switch-to-application-%d" % n) if n < 10 else []
    except Exception:
        return ""
    return "super+%d" % n if "<Super>%d" % n in keys else ""


def _blind_browser(info, ctx, url):
    """A browser that is open but shows nothing of itself (their Opera fell out of the accessibility bus the evening before,
    and every "open a tab" was refused). No key goes into a window nobody can see: the address goes to the
    browser itself, which puts it in a new tab of the window it has, and the dock's own key brings that window up."""
    global _target
    called = info.get_display_name()
    key = _dock_key(info.get_id() or "")
    if url or not key:                       # started with no address it makes one more window
        info.launch_uris([url or "about:blank"], ctx)
        time.sleep(0.4)
    if key:
        kbd_chord(key)
    _target = None
    return "opened %s: %s%s, so nothing in it can be pressed or typed: only app with a url works in it." % (
        called, "%s is in a new tab. " % url if url else "" if key else "it has an empty new tab. ", BLIND)


_SAME_JOB = {"gedit": "Text Editor", "notepad": "Text Editor", "textedit": "Text Editor", "text app": "Text Editor", "notes app": "Text Editor",
             "file manager": "Files", "file explorer": "Files", "explorer": "Files", "finder": "Files", "calc": "Calculator", "clock": "Clocks",
             "task manager": "System Monitor", "control panel": "Settings"}


def open_app(name, url=""):
    """Open an app by name ('settings', 'Files', 'org.gnome.Calculator'). url: a page for a browser, in a new tab."""
    if url and url != "about:blank" and not re.fullmatch(r"https?://[^\s\x00-\x1f\"'<>\\]+", url):
        raise ValueError("url must be a web address that starts with http:// or https://")
    panel = ""
    if m := re.fullmatch(r"Settings: ([a-z]+(?:-[a-z]+)?)", name):      # that page of it, open or not
        name, panel = "org.gnome.Settings", m[1]
    hits = [i for group in (Gio.DesktopAppInfo.search(name) or []) for i in group]
    info = None
    for did in hits:
        cand = Gio.DesktopAppInfo.new(did)
        if cand is not None and not cand.get_nodisplay():
            info = cand
            break
    if info is None:                        # by the name of its program, as the list of windows has it
        for did in (name, name + ".desktop"):
            try:
                info = info or Gio.DesktopAppInfo.new(did)
            except TypeError:
                pass
        info = info or next((i for i in Gio.AppInfo.get_all() if not i.get_nodisplay() and name.casefold() in (
            (i.get_id() or "")[:-len(".desktop")].casefold(), os.path.basename((i.get_executable() or "").split(" ")[0]).casefold())), None)
    if info is None:                        # "GNOME Weather", "gnome-sound-settings": the same without the brand
        plain = re.sub(r"^(?:gnome|org\.gnome\.)[\s_-]*|[\s_-]*app$", "", name.strip(), flags=re.I)
        plain = "Settings" if re.search(r"\bsettings$", re.sub(r"[_-]", " ", plain), re.I) else plain
        if plain and plain.casefold() != name.casefold():
            return open_app(plain, url)
        if other := _SAME_JOB.get(name.strip().casefold()):          # the name of the one before it, or of another system's
            return open_app(other, url)
        raise RuntimeError("no app matches %r" % name)
    ctx = Gio.AppLaunchContext()
    for k, v in _session_vars().items():
        ctx.setenv(k, v)
    global _target
    if url and not _BROWSER.search(info.get_id() or ""):
        raise ValueError("%s is not a browser: url is for one" % info.get_display_name())
    was = _windows()
    mine = [w for w in was if _app_name(w[0]) == info.get_display_name()]
    if panel and (info.get_id() or "") == "org.gnome.Settings.desktop":
        info = Gio.AppInfo.create_from_commandline("gnome-control-center " + panel, "Settings", Gio.AppInfoCreateFlags.NONE)
        if mine:                                    # it goes to that page in the window that is there
            info.launch([], ctx)
            time.sleep(0.3)
    if mine:                                # already open: that one, not a second Calculator
        w = _main_one(mine)
        if bring_forward(w[2], w[0]):
            _target = w[0]
            if url:
                info.launch_uris([url], ctx)
            return "opened %s: its window is up as %r." % (info.get_display_name(), w[1])
    before = [w[0] for w in was]
    up_already = _flatpak_up(info.get_id() or "")
    screen = _shell_windows()
    if up_already and _BROWSER.search(info.get_id() or ""):       # launching it again only gives them one more window
        if mine:
            raise RuntimeError("%s is open, but its window can't be brought to the front" % info.get_display_name())
        return _blind_browser(info, ctx, url)
    line = info.get_commandline() or ""
    if (info.get_id() or "").lower() in ("com.valvesoftware.steam.desktop", "steam.desktop") and line:
        line = re.sub(r"@@u?|%[a-zA-Z]", "", line).replace(" run ", " run --env=ACCESSIBILITY_ENABLED=1 ", 1) if "flatpak" in line \
            else re.sub(r"%[a-zA-Z]", "", line)
        # its own switch for showing its buttons to a program: without it Steam is one blank window
        Gio.AppInfo.create_from_commandline(line.strip() + " -cef-force-accessibility", "Steam", Gio.AppInfoCreateFlags.NONE).launch([], ctx)
    elif url:
        info.launch_uris([url], ctx)
    else:
        info.launch([], ctx)
    exe = os.path.basename((info.get_executable() or "").split()[0]) if info.get_executable() else ""
    until, moved = time.monotonic() + (2.0 if up_already else 8.0), 0.0
    while time.monotonic() < until:         # for its window to reach the accessibility tree
        # some never do (Spotify, Steam): the front window is then one that nobody lists
        if not any(w[3] for w in _windows()) and _shell_windows() != screen:
            moved = moved or time.monotonic()
            if time.monotonic() - moved > 1.0:
                _target = exe
                return "opened %s: it is in front, but it shows no names: only the keyboard and a screenshot work in it." % (
                    info.get_display_name())
        else:
            moved = 0.0
        wins = _windows()              # its own program's window, else an app that has one more window than before
        new = [w for w in wins if w[0] == exe] or [w for w in wins if [x[0] for x in wins].count(w[0]) > before.count(w[0])]
        if new:
            _target = new[-1][0]

            def front_one():              # an app with several windows (a second Calculator): the one in front is it
                return next((w for w in _windows() if w[0] == _target and w[3]), None)
            _wait(front_one, 0.8 if len(wins) > len(before) else 0.3)
            new = [front_one() or new[-1]]
            front = "" if bring_forward(new[-1][2], new[-1][0]) else " It is behind other windows; click and type by id."
            return "opened %s: its window is up as %r.%s" % (info.get_display_name(), new[-1][1], front)
        time.sleep(0.2)
    _target = exe
    return "opened %s (%s). It may take a second to show: snapshot then." % (info.get_display_name(), info.get_id())


# ---------------------------------------------------------------------------
# MCP tool definitions + dispatch.
# ---------------------------------------------------------------------------
# What needs no looking at the screen: desktops, windows, music, volume.
# ---------------------------------------------------------------------------
MEDIA = {"play": "Play", "pause": "Pause", "next": "Next", "previous": "Previous"}
WINDOW = {"close": "alt+F4", "minimize": "super+h", "maximize": "alt+F10"}
VOLUME = ("up", "down", "mute", "unmute")


def _run(*argv):
    r = subprocess.run(argv, capture_output=True, text=True, timeout=5, env={**os.environ, **_session_vars()})
    if r.returncode:
        raise RuntimeError("%s: %s" % (argv[0], (r.stderr or r.stdout).strip()[:200] or "failed"))
    return r.stdout.strip()


def _desktops():
    """(the one they are on, how many), from 1. Mutter tells X11 programs, and its bindings go one step at a time."""
    got = re.findall(r"= (\d+)", _run("xprop", "-root", "_NET_CURRENT_DESKTOP", "_NET_NUMBER_OF_DESKTOPS"))
    if len(got) != 2:
        raise RuntimeError("GNOME doesn't say which desktop is up")
    return int(got[0]) + 1, int(got[1])


def go_desktop(to):
    """To another desktop. "window 3" takes the window in front along."""
    along, to = to.startswith("window "), to.removeprefix("window ").strip()
    now, count = _desktops()
    if not to:
        return "on desktop %d of %d" % (now, count)
    want = {"next": now + 1, "previous": now - 1}.get(to) or (int(to) if to.isdigit() else 0)
    if not 1 <= want <= count:
        raise RuntimeError("there is no desktop %s: there are %d, and this is %d" % (to or "named", count, now))
    tries = 0
    while along and (at := _desktops()[0]) != want and tries < 3 * count:      # one pressed while the last is still sliding is lost
        kbd_chord("super+shift+pagedown" if want > at else "super+shift+pageup")
        _wait(lambda at=at: _desktops()[0] != at, 0.35)
        time.sleep(0.05)
        tries += 1
    for _ in range(0 if along else abs(want - now)):
        kbd_chord("super+pagedown" if want > now else "super+pageup")
        time.sleep(0.03)
    if not _wait(lambda: _desktops()[0] == want, 1.0):
        raise RuntimeError("asked for desktop %d and it is still %d" % (want, _desktops()[0]))
    return "on desktop %d of %d" % (want, count)


def media(do, app=""):
    """Play, pause or skip in the player they name, else the one playing, else the last one there is."""
    bus = _get_bus()

    def ask(name, path, iface, method, args=None):
        return bus.call_sync(name, path, iface, method, args, None, Gio.DBusCallFlags.NONE, 2000, None).unpack()
    P, PLAYER = "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player"
    names = [n for n in ask("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ListNames")[0]
             if n.startswith("org.mpris.MediaPlayer2.")]
    found = []
    for n in names:
        try:
            state = ask(n, P, "org.freedesktop.DBus.Properties", "Get", GLib.Variant("(ss)", (PLAYER, "PlaybackStatus")))[0]
            who = ask(n, P, "org.freedesktop.DBus.Properties", "Get",
                      GLib.Variant("(ss)", ("org.mpris.MediaPlayer2", "Identity")))[0]
        except GLib.Error:
            continue
        found.append((n, str(who), str(state)))
    if app:
        found = [f for f in found if app.casefold() in (f[1] + " " + f[0]).casefold()]
    if not found:
        raise RuntimeError("nothing%s has music or video open" % (" called %s" % app if app else ""))
    front = "" if app or len(found) < 2 else next((w[0].casefold() for w in _windows() if w[3]), "")
    if front:                                        # two of them: "play it" is the one they are looking at (a sort keeps the rest in order)
        web = re.search(r"opera|chrom|brave|edge|vivaldi", front)
        found.sort(key=lambda f: not ("mediaplayer2.chromium" in f[0].casefold() if web else front.split()[0] in f[0].casefold()))
        if do == "play" and (web or front.split()[0] in found[0][0].casefold()) and found[0][2] != "Playing":
            found = found[:1]                        # stopped is not paused, and starting their music instead is worse than nothing
    n, who, state = next((f for f in found if f[2] == ("Paused" if do == "play" else "Playing")), found[0 if front else -1])
    ask(n, P, PLAYER, MEDIA[do])
    return "%s: %s" % (who, do)


def volume(to):
    sink = "@DEFAULT_AUDIO_SINK@"
    if to in ("mute", "unmute"):
        _run("wpctl", "set-mute", sink, "1" if to == "mute" else "0")
    elif to in ("up", "down"):
        _run("wpctl", "set-volume", "-l", "1.0", sink, "10%" + ("+" if to == "up" else "-"))
    elif re.fullmatch(r"\d{1,3}%?", to) and int(to.rstrip("%")) <= 100:
        _run("wpctl", "set-volume", sink, to.rstrip("%") + "%")
    else:
        raise RuntimeError("volume takes up, down, mute, unmute or a number from 0 to 100")
    return "volume: " + _run("wpctl", "get-volume", sink).replace("Volume: ", "")


def brightness(to):
    """The screen's own brightness keys, a step at a time. No root: asked to dim the screen, the big model wrote to the
    kernel with sudo."""
    import glob

    def now():
        for d in glob.glob("/sys/class/backlight/*"):
            with open(d + "/brightness") as a, open(d + "/max_brightness") as b:
                return round(100 * int(a.read()) / max(1, int(b.read())))
        raise RuntimeError("this screen has no brightness to change from here")

    def step(way):
        was = now()
        _ensure_kbd()
        for v in (1, 0):
            _kbd.write(E.EV_KEY, E.KEY_BRIGHTNESSUP if way == "up" else E.KEY_BRIGHTNESSDOWN, v)
            _kbd.syn()
        return _wait(lambda: now() != was, 0.5)
    if to in ("up", "down"):
        for _ in range(2):
            step(to) or step(to)              # the first key of a keyboard that was just plugged in can get lost
    elif re.fullmatch(r"\d{1,3}%?", to) and int(to.rstrip("%")) <= 100:
        want, way = int(to.rstrip("%")), "up" if int(to.rstrip("%")) > now() else "down"
        for _ in range(25):
            if abs(now() - want) <= 2 or (now() > want) == (way == "up") or not (step(way) or step(way)):
                break
    else:
        raise RuntimeError("brightness takes up, down or a number from 0 to 100")
    return "brightness: %d%%" % now()


def window(do, app=""):
    """Close, minimize or maximize the window in front, or the one of the app they name. Never a terminal: AUTOGOD or a
    job of theirs may be running in one of its tabs."""
    def in_front():
        return next((w for w in _windows() if w[3]), None)

    def is_it(w):
        return app.casefold() in ("%s %s %s" % (w[0], _app_name(w[0]), w[1])).casefold() or app.casefold() == ("%s: %s" % w[:2]).casefold()
    w = in_front()
    if app and not (w and is_it(w)):
        hits = [x for x in _windows() if is_it(x) and x[1]] or [x for x in _windows() if is_it(x)]
        if not hits:
            raise RuntimeError("no window of %s is open on this desktop" % app)
        w = _main_one(hits)
        if not bring_forward(w[2], w[0]):
            raise RuntimeError("%s is open but could not be brought to the front" % app)
        w = in_front()
        if w is None or not is_it(w):
            raise RuntimeError("%s did not come to the front, so nothing was done" % app)
    if w is None:
        raise RuntimeError("no window is in front: say which app")
    name = str(_app_name(w[0]))
    if re.search(r"^\W*AUTOGOD", w[1]) or re.search(r"ptyxis|terminal|console|kgx|konsole|kitty|alacritty|ghostty|wezterm|foot|xterm|tilix|warp|tmux", w[0] + name, re.I):
        raise RuntimeError("the window in front is a terminal, which may be running AUTOGOD or a job: say which app to %s" % do)
    before = len(_windows())
    kbd_chord(WINDOW[do])

    def gone():
        try:
            return len(_windows()) < before
        except Exception:                         # it went away while it was being counted
            return False
    if do == "close" and not _wait(gone, 2.0):
        raise RuntimeError("%s is still open: it may be asking something" % name)
    return "%s: %s" % (name, {"close": "closed", "minimize": "minimized", "maximize": "maximized or restored"}[do])


def system(do, value=""):
    do, value = str(do).lower().strip(), " ".join(str(value or "").split())
    if do == "desktop":
        return go_desktop(value.lower())
    if do == "volume":
        return volume(value.lower())
    if do == "brightness":
        return brightness(value.lower())
    if do in MEDIA:
        return media(do, value)
    if do in WINDOW:
        return window(do, value)
    raise RuntimeError("system can't do %r" % do)


# ---------------------------------------------------------------------------
TOOLS = [
    {
        "name": "system",
        "description": "Do one of these at once, without looking at the screen: go to a desktop (workspace), play / pause / "
                       "skip music or video, change the volume or the screen's brightness, close / minimize / maximize a window.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "do": {"type": "string", "enum": ["desktop", *MEDIA, "volume", "brightness", *WINDOW]},
                "value": {"type": "string",
                          "description": "desktop: its number, next or previous. volume: up, down, mute, unmute or 0-100. brightness: up, down or 0-100. "
                                         "The others: the app, or nothing for the one playing or in front."},
            },
            "required": ["do"],
        },
    },
    {
        "name": "boxes",             # mcp_link.HIDDEN too: where to draw the marks
        "description": "JSON: where elements of the newest snapshot are on the screen.",
        "inputSchema": {"type": "object", "properties": {"ids": {"type": "array", "items": {"type": "integer"}},
                                                         "pixels": {"type": "boolean", "description": "in a screenshot's pixels"}}},
    },
    {
        "name": "focus",             # mcp_link.HIDDEN keeps this one from the model
        "description": "JSON: the app, window title and field the keyboard goes to right now.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "snapshot",
        "description": "List what is on screen BY NAME: the open windows, the focused window's buttons, rows, "
                       "tabs and fields, and GNOME's top bar, dock and open menus, each with an id for click. "
                       "Use this to look before acting; every action's result already ends with the new screen, so "
                       "never snapshot after one. Faster and surer than a screenshot. "
                       "This is GNOME on Wayland and it works: no need to check the display.",
        "inputSchema": {"type": "object", "properties": {
            "window": {"type": "string", "description": "Optional: part of a window's name from the list, to show "
                                                       "that window instead of the focused one."}}},
    },
    {
        "name": "app",
        "description": "Open an app by name, or bring it forward if it is already open, e.g. 'Settings', 'Files', 'Calculator', 'Text Editor'. If the job goes on "
                       "inside the app, put your best guess at the labels in press: one call instead of three, and a "
                       "wrong guess costs nothing. Where things are in Settings: dark mode = Appearance, Dark (Default is "
                       "light); night light = Displays, Night Light, Night Light; do not disturb = Notifications, Do Not "
                       "Disturb; screen size, scale, HDR = Displays; battery, power mode = Power; version, updates, "
                       "users, date = System. A switch flips when pressed: read in the answer how it ended up.",
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string"},
                           "url": {"type": "string", "description": "For a browser that says it can't be read: the page to open in a new tab "
                                                                    "(https://...), about:blank for an empty one."},
                           "press": {"type": "array", "items": {"type": "string"},
                                     "description": "Labels to press once it is open, in order (a page, a row of "
                                                    "buttons; a page inside another needs both, outer first). It waits for each to appear; at the first that "
                                                    "isn't there it stops and shows you the screen. [] only when "
                                                    "opening it is the whole job."}},
            "required": ["name", "press"],
        },
    },
    {
        "name": "screenshot",
        "description": "Capture the entire desktop and return it as an image. "
                       "A red crosshair marks the current mouse position. Call "
                       "this before clicking so your coordinates match what you "
                       "see.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_width": {"type": "integer",
                              "description": "Optional: downscale to this width "
                                             "in px (coords stay full-res). 0 = "
                                             "full resolution."}
            },
        },
    },
    {
        "name": "click",
        "description": "Press things on screen. names=[...] presses them one after another by their exact label in app, "
                       "and waits for one that isn't there yet, so a whole path or a row of buttons is ONE call. "
                       "ids=[...] does the same by the newest snapshot's [N]. Give x, y only for what has no name.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "The app they are in. It is brought forward first when "
                                                         "another one is in front."},
                "names": {"type": "array", "items": {"type": "string"},
                          "description": "Exact labels, in the order to press them. Use this for several presses: "
                                         "a label can't be mixed up, a number can."},
                "ids": {"type": "array", "items": {"type": "integer"},
                        "description": "Elements' [N] from the newest snapshot, only for ones that have no label "
                                       "or share it with another."},
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "button": {"type": "string", "enum": ["left", "right", "middle"],
                           "default": "left"},
                "count": {"type": "integer",
                          "description": "2 for a double-click on the last thing pressed: opens a file. A folder "
                                         "opens with one press."},
            },
        },
    },
    {
        "name": "move",
        "description": "Move the mouse to (x, y) without clicking.",
        "inputSchema": {
            "type": "object",
            "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}},
            "required": ["x", "y"],
        },
    },
    {
        "name": "drag",
        "description": "Press at (x1, y1), drag to (x2, y2), release.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x1": {"type": "integer"}, "y1": {"type": "integer"},
                "x2": {"type": "integer"}, "y2": {"type": "integer"},
                "button": {"type": "string", "default": "left"},
            },
            "required": ["x1", "y1", "x2", "y2"],
        },
    },
    {
        "name": "scroll",
        "description": "Scroll the wheel at (x, y). Positive dy scrolls up, "
                       "negative scrolls down; dx scrolls horizontally.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "integer"}, "y": {"type": "integer"},
                "dy": {"type": "integer", "default": -3},
                "dx": {"type": "integer", "default": 0},
            },
        },
    },
    {
        "name": "type",
        "description": "Type a UTF-8 string at the current focus. Newlines press "
                       "Enter. Non-US-layout characters use the IBus hex method "
                       "(best-effort).",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"},
                           "id": {"type": "integer", "description": "Optional: a field's [N] from snapshot to fill "
                                                                   "directly (works without focus)."}},
            "required": ["text"],
        },
    },
    {
        "name": "key",
        "description": "Press a key chord, e.g. 'ctrl+c', 'alt+Tab', 'Return', "
                       "'super', 'ctrl+shift+t', 'alt+F4'. Multiple chords may be "
                       "separated by spaces.",
        "inputSchema": {
            "type": "object",
            "properties": {"keys": {"type": "string"}},
            "required": ["keys"],
        },
    },
]


ACTS = {"app", "click", "drag", "scroll", "type", "key", "system"}
SETTLE = (0.15, 0.25)        # seconds a window gets to redraw after an action; the second only when nothing changed yet


def _active():
    return next((w[2] for w in _windows() if w[3]), None)


def look_after(name, before, was_active, was_shown):
    """The screen after an action, so the model never spends a step asking for it. It lists the
    window acted on, also when that one is in the background, unless the action brought another one to the front."""
    text = before
    time.sleep(max(0.0, _fires_at - time.monotonic()))
    for secs in SETTLE:
        time.sleep(secs)
        now = _active()
        keep = was_shown if now == was_active else None
        if name == "app" and _target:
            keep = next((w[2] for w in reversed(_windows()) if w[0] == _target), None)
        text = snapshot(keep=keep)
        if text != before:
            break
    return text


_last_look = ""


def call_tool(name, args):
    """One tool call. An action's result ends with the new screen, unless look=false (AUTOGOD sends that between the
    presses of one click call: a new snapshot would renumber the ids the rest of them were checked by)."""
    global _last_look, _find_in, _typed, _fresh_bar, _overview_at, _to_bar
    if name == "key":                         # one spelling from here on: what is judged is what is pressed
        args = {**args, "keys": " ".join("+".join(c) for c in _danger().chords(args.get("keys", "")))}
    if name in ACTS and name not in ("type", "key"):
        _to_bar = float("-inf")
    if name in ACTS and name != "type" and not (name == "key" and re.fullmatch(r"(?:shift\+)?(?:enter|return)", str(args.get("keys")), re.I)):
        _find_in = None
    if (job := args.get("hands_ms")) is not None and name in ACTS and _took_over(job):
        raise RuntimeError("they took the mouse or keyboard themselves")
    if name in ("type", "key", "scroll") and args.get("id") is None:
        _off_player()                        # keys meant for the browser, not for the little video floating over it
    if name == "key" and re.search(r"(?:^|\s)super\b", str(args.get("keys")), re.I):
        _overview_at = time.monotonic()
    if job is not None and name in ("type", "key", "scroll") and not _in_sight() and not (
            name == "key" and re.fullmatch(r"super", str(args.get("keys")), re.I)       # with no window open it was refused: "write this down"
            or _overview() and (time.monotonic() - _overview_at <= 20 or name == "key" and re.fullmatch(r"esc(?:ape)?", str(args.get("keys")), re.I)
                             or time.monotonic() - _overview_at > 20 and not _overview(shut=True) and _in_sight())):
        raise RuntimeError("the window in front can't be read, so nothing was pressed in it")
    if job is not None and name in ("type", "key", "scroll") and not re.fullmatch(
            r"(?:shift\+)?(?:escape|esc|tab|enter|return|space|super\S*)", str(args.get("keys")), re.I):
        _wave_off()                              # their words weren't about it, and the key was for the page
    if name in ACTS and not args.get("ruled") and not args.get("names") and not args.get("ids"):
        check(name, args)
    if name in ACTS and name not in ("type", "key"):
        _typed, _fresh_bar = None, False
    look = name in ACTS and args.get("look", True)
    was = (_active(), _shown) if look else None
    out = _call_tool(name, args)
    if look:
        try:
            _last_look = look_after(name, _last_look, *was)
            out.append({"type": "text", "text": _last_look})
        except Exception as exc:              # the action itself worked: say that, not that it failed
            _elems.clear()
            out.append({"type": "text", "text": "(the new screen could not be read: %s. Take a snapshot.)" % exc})
    elif name == "snapshot":
        _last_look = out[0]["text"]
    return out


# what is left to the caller's own judgement: these rules can't say what it does, only that they can't tell
CANT_TELL = ("this clicks a spot", "this drags", "this clicks something that has no name", "this types somewhere it can't",
             "this does something on your screen")


def check(name, args):
    """Refuse what AUTOGOD's rules would stop to ask about. For a client that sent the call straight here (a Claude seat):
    there is nobody here to ask, so what spends, sends, deletes or touches AUTOGOD's own window is left for them to press.
    AUTOGOD's own seats were judged, and asked, before the call came (ruled=true)."""
    danger = _danger()
    looking_at = json.loads(focus()) if name in ("type", "key") else None
    if danger.own_window(name, args, _page, looking_at):
        raise RuntimeError("refused: that is AUTOGOD's own window")
    why = danger.mcp("desktop", name, args, _page, looking_at) or ""
    if why and danger.auto_call(why, here=True) != "yes" and not why.startswith(CANT_TELL):
        raise RuntimeError("refused: %s. Tell the user, and leave this one for them to do by hand" % why)


def press_all(names=(), ids=(), app="", count=0):
    """Several presses from one call, for a client that sends the list as it is (a Claude seat). AUTOGOD's own seats never
    get here with one: tools._presses sends them one by one, each past the rules."""
    done = []
    if app and names:
        front = next((w for w in _windows() if w[3]), None)
        if front is None or app.casefold() not in (front[0].casefold(), str(_app_name(front[0])).casefold()):
            if BLIND in (up := open_app(app)):
                raise RuntimeError(up)
            snapshot(keep=next((w[2] for w in reversed(_windows()) if w[0] == _target), None))
    for want in names or ids:
        eid = want
        if names:
            for wait in (0.0, 0.15, 0.4):
                time.sleep(wait)
                if wait or not _elems:
                    snapshot(keep=_shown)
                same = [n for n, (_, kind, text) in _elems.items()
                        if re.sub(r"\. (Folder|File)$", "", text).casefold() == str(want).casefold()]
                same = same or _danger().same_names(str(want), {n: e[2] for n, e in _elems.items()})
                inside = [n for n in same if _elems[n][1].startswith("app")] or same
                if inside:
                    break
            if len(inside) != 1:
                raise RuntimeError("%s%d things on screen are called %r: take a snapshot" % (
                    "pressed %s, then: " % ", ".join(done) if done else "", len(inside), want))
            eid = inside[0]
        check("click", {"id": int(eid)})
        press(int(eid), count if want == (names or ids)[-1] else 0)
        done.append(str(want))
    return "pressed " + ", ".join(done)


def _call_tool(name, args):
    global _find_in, _typed, _fresh_bar, _to_bar
    if name != "snapshot":
        _read[0] = None                          # something is done: the words may be others now
    if name == "screenshot":
        b64, note = take_screenshot(max_width=int(args.get("max_width", 0) or 0))
        return [
            {"type": "image", "data": b64, "mimeType": "image/png"},
            {"type": "text", "text": note},
        ]
    if name == "focus":
        return [{"type": "text", "text": focus()}]
    if name == "system":
        return [{"type": "text", "text": system(args.get("do"), args.get("value"))}]
    if name == "snapshot" and args.get("read"):              # the words of the window listed last, nothing renumbered
        return [{"type": "text", "text": page_text([str(w) for w in args.get("words") or ()][:12])}]
    if name == "snapshot":
        return [{"type": "text", "text": snapshot(str(args.get("window") or ""),
                                                      _shown if args.get("again") and _active() == _active_then else None,
                                                      None if args.get("words") is None else [str(w) for w in args["words"]][:12])}]
    if name == "app":
        said = open_app(str(args["name"]), str(args.get("url") or ""))
        if args.get("press") and BLIND not in said:
            snapshot(keep=next((w[2] for w in reversed(_windows()) if w[0] == _target), None))
            said += " " + press_all(names=args["press"])
        return [{"type": "text", "text": said}]
    if name == "click" and (args.get("names") or args.get("ids")):
        return [{"type": "text", "text": press_all(args.get("names") or (), args.get("ids") or (), str(args.get("app") or ""),
                                                   int(args.get("count") or 0))}]
    if name == "click" and args.get("id") is not None:
        return [{"type": "text", "text": press(int(args["id"]), int(args.get("count") or 0), str(args.get("button") or "left"))}]
    if name == "click":
        if args.get("x") is None or args.get("y") is None:
            raise ValueError("click needs id, or x and y")
        ptr_move(args["x"] - 24, args["y"])        # as in _click_app: a press that comes with the pointer's first motion is lost
        time.sleep(0.12)
        ptr_move(args["x"], args["y"])
        time.sleep(0.12)
        ptr_click(args["x"], args["y"], args.get("button", "left"),
                  int(args.get("count", 1)))
        return [{"type": "text", "text": "clicked %s x%d at (%d,%d)" % (
            args.get("button", "left"), int(args.get("count", 1)),
            args["x"], args["y"])}]
    if name == "move":
        ptr_move(args["x"], args["y"])
        return [{"type": "text", "text": "moved to (%d,%d)" % (args["x"], args["y"])}]
    if name == "drag":
        ptr_drag(args["x1"], args["y1"], args["x2"], args["y2"],
                 args.get("button", "left"))
        return [{"type": "text", "text": "dragged (%d,%d)->(%d,%d)" % (
            args["x1"], args["y1"], args["x2"], args["y2"])}]
    if name == "scroll":
        if args.get("x") is None and (win := _active()) is not None:       # over the window in front, not wherever the
            try:                                                           # mouse was left
                (x, y), _, _ = _app_point(win)
                ptr_move(x * _shell_scale(), y * _shell_scale())
            except Exception as exc:
                log("scroll where the mouse is: %s" % exc)
        ptr_scroll(args.get("x"), args.get("y"), int(args.get("dy", -3)),
                   int(args.get("dx", 0)))
        return [{"type": "text", "text": "scrolled dy=%s dx=%s" % (
            args.get("dy", -3), args.get("dx", 0))}]
    if name == "type" and args.get("id") is not None:
        return [{"type": "text", "text": fill(int(args["id"]), str(args["text"]))}]
    if name == "type":
        text = str(args["text"])
        words = text.rstrip("\r\n")
        bar = bool(words) and bool(_focus_now()["bar"])
        box = _line() if words and not re.search(r"[\t\r\n]", words) else None
        said = words.translate(_PLAIN)
        if bar:                                  # it holds only this when it was empty or about to be written over
            want = said if box is not None and (_fresh_bar or not _reads(box) or _from_the_start(box)) else None
        else:
            want = None if box is None else _to_be(box, said)
        _typed, _fresh_bar, again = None, False, False
        bad = kbd_type(words) if words else []
        if bar:                                  # the browser finishes an address with a page they once had open, and Enter
            kbd_chord("Delete")                  # went to an old video instead of YouTube: Delete takes that off
        if want is not None and not bad:
            again = _put_right(box, want, bar)
        if text != words:
            if want is not None:
                _before_enter()
            _typed = None
            bad = (bad or []) + (kbd_type(text[len(words):]) or [])
        msg = "typed %d chars" % len(args["text"]) + (" (the box had lost some: typed again)" if again else "")
        if bad:
            msg += " (unsupported: %r)" % ("".join(bad))
        return [{"type": "text", "text": msg}]
    if name == "boxes":
        got = boxes(args.get("ids") or ())
        if args.get("pixels") and (k := _shell_scale()) != 1.0:       # their screen shows 1.25 of them for each logical one
            got = json.dumps({n: [round(v * k) for v in b] for n, b in json.loads(got).items()})
        return [{"type": "text", "text": got}]
    if name == "key":
        for chord in args["keys"].split():
            if chord.lower() == "enter":
                _before_enter()
            elif MOVES_TO.search(chord):
                _forget_click()
            _typed, _fresh_bar = None, False
            win = _active()
            before = was = _focused(win) if win is not None and MOVES_TO.search(chord) else None
            _to_bar = time.monotonic() if re.fullmatch(r"ctrl\+[tl]", chord.lower()) else _to_bar if chord.lower() == "enter" else float("-inf")
            at = _focused(win) if win is not None and re.fullmatch(r"(?:ctrl\+)?(?:home|end)", chord.lower()) and BROWSERS.search(
                (win.get_parent().get_name() or "")) else None
            kbd_chord(chord)
            if at is not None and at.get_role_name() in ("push button", "button", "toggle button", "link"):
                # a button of a bar that stays on top had the keyboard: the page never moved, and they were told it was
                # at the
                # top. The wheel goes to the page whatever has the keyboard
                try:
                    (x, y), _, _ = _app_point(win)
                    ptr_move(x * _shell_scale(), y * _shell_scale())
                    for _ in range(150):
                        _ptr.write(E.EV_REL, E.REL_WHEEL, 1 if chord.lower().endswith("home") else -1)
                        _ptr.syn()
                        time.sleep(0.003)
                except Exception as exc:
                    log("the wheel after %s: %s" % (chord, exc))
            if win is not None and chord.lower() == "ctrl+f" and BROWSERS.search((win.get_parent().get_name() or "")):
                _find_in = win, before, time.monotonic()
            if win is not None and re.fullmatch(r"ctrl\+[tl]", chord.lower()) and BROWSERS.search((win.get_parent().get_name() or "")):
                # a new tab under load took 0.7 s to have the keyboard, and what came next had nowhere to go
                if not _wait(lambda: _bar_ready(chord.lower()), 0.7):
                    kbd_chord("ctrl+l")
                    _wait(lambda: _bar_ready("ctrl+l"), 1.0)
                _fresh_bar = True
            elif was is not None:            # the next key is judged by where the keyboard is: wait until it has moved
                _wait(lambda: _active() != win or _focused(win) != was, 0.3)
        return [{"type": "text", "text": "pressed %s" % args["keys"]}]
    raise ValueError("unknown tool %r" % name)


# ---------------------------------------------------------------------------
# JSON-RPC stdio loop.
# ---------------------------------------------------------------------------
_out = None              # the real stdout, kept for the protocol


def own_stdout():
    """Keep stdout to ourselves: an app opened from here writes to what it inherits, and Opera's "Opening in existing
    browser session" landed in the middle of the protocol."""
    global _out
    _out = os.fdopen(os.dup(1), "w", encoding="utf-8")      # not handed on to programs started from here
    os.dup2(2, 1)


def send(obj):
    out = _out or sys.stdout
    out.write(json.dumps(obj) + "\n")
    out.flush()


DRAIN_EVERY = 1.0        # seconds between readings of what the apps report while nobody asks for anything


def _drain():
    """Read the updates every app sends to whoever reads the screen. Unread they pile up in the accessibility bus, and
    when its room is gone it throws the apps out: Opera, Spotify and GNOME could not be seen again until each was
    restarted (after an evening of AUTOGOD left open)."""
    if _atspi is None:
        return                                   # not connected yet, so nothing is sent here
    ctx, until = GLib.MainContext.default(), time.monotonic() + 0.5
    while time.monotonic() < until and ctx.iteration(False):
        pass


def _lines(fd=0):
    """What AUTOGOD asks, line by line, with the apps' updates read in between."""
    buf = b""
    while True:
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            yield line.decode("utf-8", "replace")
        if not select.select([fd], [], [], DRAIN_EVERY)[0]:
            try:
                _drain()
            except Exception as exc:
                log("drain: %s" % exc)
            continue
        got = os.read(fd, 65536)
        if not got:
            if buf:
                yield buf.decode("utf-8", "replace")
            return
        buf += got


def main():
    log("ready; %d tools" % len(TOOLS))
    _watch_media()
    _web.start()
    for line in _lines():
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        mid = msg.get("id")
        method = msg.get("method")
        try:
            if method == "initialize":
                send({"jsonrpc": "2.0", "id": mid, "result": {
                    "protocolVersion": msg.get("params", {}).get(
                        "protocolVersion", "2024-11-05"),
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "autogod-desktop-linux", "version": "0.1.0"},
                }})
                threading.Thread(target=warm, daemon=True).start()
            elif method in ("notifications/initialized", "initialized"):
                pass
            elif method == "ping":
                send({"jsonrpc": "2.0", "id": mid, "result": {}})
            elif method == "tools/list":
                send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
            elif method == "tools/call":
                params = msg.get("params", {})
                try:
                    content = call_tool(params.get("name"),
                                        params.get("arguments") or {})
                    send({"jsonrpc": "2.0", "id": mid,
                          "result": {"content": content, "isError": False}})
                except Exception as exc:
                    log("tool error:", traceback.format_exc())
                    send({"jsonrpc": "2.0", "id": mid, "result": {
                        "content": [{"type": "text",
                                     "text": "ERROR: %s" % exc}],
                        "isError": True}})
            elif mid is not None:
                send({"jsonrpc": "2.0", "id": mid, "error": {
                    "code": -32601, "message": "method not found: %s" % method}})
        except Exception:
            log("fatal in loop:", traceback.format_exc())
            if mid is not None:
                send({"jsonrpc": "2.0", "id": mid, "error": {
                    "code": -32603, "message": "internal error"}})


def _selftest():
    """Validate tool schemas and protocol wiring with no display/hardware.

    Used by CI; exits 0 on success, 1 on failure.
    """
    expected = {"focus", "boxes", "system", "snapshot", "app", "screenshot", "click", "move", "drag", "scroll", "type", "key"}
    names = {t["name"] for t in TOOLS}
    assert names == expected, "tool set mismatch: %s" % (names ^ expected)
    for t in TOOLS:
        assert t["inputSchema"]["type"] == "object", t["name"]
    json.dumps({"tools": TOOLS})  # must be JSON-serializable
    # exercise the pure (hardware-free) parsing paths
    assert MOD_KEYS["ctrl"] and NAMED_KEYS["f5"] and CHAR_MAP["A"][1] is True
    print("selftest OK: %d tools %s" % (len(TOOLS), sorted(names)))


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
        sys.exit(0)
    try:
        own_stdout()
        main()
    finally:
        for _dev in (_kbd, _ptr):
            if _dev is not None:
                try:
                    _dev.close()
                except Exception:
                    pass
