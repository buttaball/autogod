"""`autogod setup`: what this machine still needs for voice and for working the screen, and the parts of it that can be
put in without root. What needs root is printed, never run.

    autogod setup            look only: what is there, what is missing, what to do about it
    autogod setup voice      the two speech engines, into ~/.autogod/kyutai (about 7 GB), and the open mic's parts
    autogod setup desktop    lets the brain work this screen (GNOME on Wayland): adds the desktop server to config.yaml
    autogod setup browser    the add-on that reads web pages fast (Opera, Chrome and other Chromium browsers)
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

SPEECH_PYTHON = "3.13"
SPEECH = ("moshi==0.2.13", "pocket-tts==4.0.1", "tokenizers>=0.21,<1")     # tokenizers 1.0 dropped a call pocket-tts makes
MODELS = ("from huggingface_hub import snapshot_download as get; get('kyutai/stt-1b-en_fr')",
          "from pocket_tts import TTSModel as T; T.load_model().get_state_for_audio_prompt('michael')")
OPEN_MIC = ("livekit>=1.4,<2", "silero-vad-lite>=0.4,<0.5", "onnxruntime>=1.20")
SYSTEM_PYTHON = "/usr/bin/python3"      # PyGObject and evdev come from the distribution, not from pip
DESKTOP_SERVER = Path(__file__).with_name("desktop_linux.py")
ADDON = Path(__file__).with_name("browser")
FEDORA = "sudo dnf install python3-gobject at-spi2-core python3-evdev python3-pillow python3-cairo python3-xlib portaudio tmux"
UBUNTU = ("sudo apt install python3-venv python3-gi gir1.2-atspi-2.0 python3-evdev python3-pil python3-gi-cairo python3-cairo "
          "python3-xlib libportaudio2 tmux")
UINPUT = """echo uinput | sudo tee /etc/modules-load.d/uinput.conf
echo 'KERNEL=="uinput", SUBSYSTEM=="misc", TAG+="uaccess", OPTIONS+="static_node=uinput"' | sudo tee /etc/udev/rules.d/70-uinput.rules
sudo modprobe uinput && sudo udevadm control --reload && sudo udevadm trigger"""
ACCESS = "gsettings set org.gnome.desktop.interface toolkit-accessibility true"


def _works(code: str, python: str = SYSTEM_PYTHON) -> bool:
    try:
        return subprocess.run([python, "-c", code], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _packages() -> str:
    return FEDORA if shutil.which("dnf") else UBUNTU if shutil.which("apt") else f"{FEDORA}\n(or the same from your distribution)"


def _accessibility() -> bool:
    try:
        return subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", "toolkit-accessibility"],
                              capture_output=True, text=True, timeout=5).stdout.strip() == "true"
    except (OSError, subprocess.SubprocessError):
        return False


def _mic() -> bool:
    try:
        import sounddevice as sd
        sd.query_devices(kind="input")
    except Exception:       # noqa: BLE001 - no PortAudio, no sound card, no microphone: the same answer
        return False
    return True


def _configured() -> bool:
    from .config import load
    from .danger import is_desktop
    return any(is_desktop(name) for name in load().mcp_servers)


def checks() -> list[tuple[str, str, bool, str]]:
    """(group, part, there, what to do)."""
    from . import ears, speak, voice
    from .config import load
    cfg = load()
    gnome = "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper() and os.environ.get("XDG_SESSION_TYPE") == "wayland"
    out = [
        ("voice", "a microphone", _mic(), "plug one in" + (f", or: {_packages()}" if sys.platform == "linux" else "")),
        ("voice", "speech to text", not voice.ready(cfg.voice_server), "autogod setup voice"),
        ("voice", "a voice to answer with", bool(cfg.speak_url or speak.beside(cfg.voice_server)), "autogod setup voice"),
        ("voice", "the open mic (talk over it)", not ears.available(), "autogod setup voice"),
        ("screen", "GNOME on Wayland", gnome, "the screen tools work there only; everything else works anywhere"),
    ]
    if gnome:
        out += [
            ("screen", "the system's own parts", _works("import gi, evdev, PIL; gi.require_version('Atspi', '2.0'); "
                                                       "from gi.repository import Atspi"), _packages()),
            ("screen", "the virtual mouse and keyboard", os.access("/dev/uinput", os.W_OK),
             "this lets any program you run press keys, so know that first. Then:\n" + UINPUT),
            ("screen", "accessibility is on (optional: some apps need it)", _accessibility(), ACCESS + "    then reopen your apps"),
            ("screen", "the desktop server in config.yaml", _configured(), "autogod setup desktop"),
            ("screen", "tmux (other agents by voice)", bool(shutil.which("tmux")), _packages()),
            ("screen", "the browser add-on (optional)", _addon_home().joinpath("key").is_file(), "autogod setup browser"),
        ]
    return out


def look() -> int:
    ready = {"voice": True, "screen": True}
    for group, part, ok, todo in checks():
        print(f"  {'ok     ' if ok else 'MISSING'}  {group:<7} {part}")
        if not ok:
            ready[group] = ready[group] and "(optional" in part
            print("\n".join(f"           {'->' if i == 0 else '  '} {ln}" for i, ln in enumerate(todo.splitlines())))
    print()
    print("voice:  " + ("ready. Open autogod and type /voice" if ready["voice"] else "not yet"))
    print("screen: " + ("ready. Turn on /voice and tell it what to do" if ready["screen"] else "not yet"))
    return 0


def _run(args: list) -> bool:
    print("  $ " + " ".join(str(a) for a in args), flush=True)
    return subprocess.run([str(a) for a in args]).returncode == 0


def setup_voice() -> int:
    from . import voice
    env = voice.venv_python().parent.parent
    print(f"The speech engines go into {env}: about 7 GB with PyTorch, and their models on first use.")
    print("Speech to text (Kyutai STT 1B) wants an NVIDIA GPU with about 3 GB free. The voice (Pocket TTS) runs on the CPU.")
    if not shutil.which("nvidia-smi"):
        print("No NVIDIA GPU found here: speech to text will likely be too slow to talk to. voice_server in config.yaml can\n"
              "point at another machine that has one.")
    # uv brings a Python of its own: the engines have no ready-made packages for the newest one (3.14), and building
    # them takes a compiler and an hour, or fails
    pip = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check"]
    uv = [sys.executable, "-m", "uv"]
    stopped = "The install stopped; nothing else was changed. Run it again to pick up where it was."
    if not _run([*pip, "uv"]) or not (voice.venv_python().exists() or _run([*uv, "venv", "--python", SPEECH_PYTHON, env])):
        print(stopped)
        return 1
    if not _run([*uv, "pip", "install", "--python", voice.venv_python(), "--only-binary", ":all:", *SPEECH]):
        print(stopped)
        return 1
    if not _run([*pip, *OPEN_MIC]):
        print("The open mic's parts didn't install: /voice will take turns instead of letting you cut in.")
    print("The models come next, about 3 GB, so the first /voice doesn't sit there downloading.", flush=True)
    if not all([_run([voice.venv_python(), "-c", code]) for code in MODELS]):
        print("A model didn't download. /voice tries again the first time you talk, or run this once more.")
    print("\nDone. Undo: python -m autogod_code.voice remove\n")
    return look()


def setup_desktop() -> int:
    if sys.platform != "linux":
        print("The desktop server is for Linux with GNOME on Wayland.")
        return 1
    from .config import CONFIG, ensure_home
    if _configured():
        print(f"A desktop server is already in {CONFIG}.\n")
        return look()
    ensure_home()
    import io
    import time

    from ruamel.yaml import YAML
    y = YAML(typ="rt")
    y.preserve_quotes, y.width = True, 4096
    y.indent(mapping=2, sequence=4, offset=2)
    old = CONFIG.read_text(encoding="utf-8")
    entry = {"command": [SYSTEM_PYTHON, str(DESKTOP_SERVER)]}
    data = y.load(old)
    if isinstance(data, dict) and isinstance(data.get("mcp_servers"), dict):
        data["mcp_servers"]["desktop"] = entry
        buf = io.StringIO()
        y.dump(data, buf)
        new = buf.getvalue()
    elif isinstance(data, dict) and "mcp_servers" in data:
        print(f"mcp_servers in {CONFIG} isn't a list of servers, so nothing was changed. Fix that line first.")
        return 1
    else:
        new = old.rstrip("\n") + ("\n\n# The screen: added by `autogod setup desktop`. Remove these lines to take it away.\n"
                                  f"mcp_servers:\n  desktop:\n    command: [\"{SYSTEM_PYTHON}\", \"{DESKTOP_SERVER}\"]\n")
    backup = CONFIG.with_name(f"{CONFIG.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(CONFIG, backup)
    CONFIG.write_text(new, encoding="utf-8", newline="")
    print(f"Added the desktop server to {CONFIG} (the old file is {backup.name}).\n")
    return look()


def _addon_home() -> Path:
    return Path(os.environ.get("OPERA_MCP_HOME") or Path.home() / ".opera-mcp")


def setup_browser() -> int:
    if not ADDON.is_dir():
        print("The browser add-on is not in this copy.")
        return 1
    done = subprocess.run([sys.executable, "-m", "opera_mcp.install"], cwd=ADDON)
    print("It has only been tried in Opera GX on Linux. In Chrome the page is chrome://extensions.")
    print("With it on, AUTOGOD can read and press what you can in that browser, on every site you are signed in to.")
    return done.returncode


def main(args: list[str]) -> int:
    parts = {"voice": setup_voice, "desktop": setup_desktop, "browser": setup_browser}
    if not args:
        return look()
    if len(args) > 1 or args[0] not in parts:
        print(__doc__.split("\n\n", 1)[1])
        return 2
    return parts[args[0]]()
