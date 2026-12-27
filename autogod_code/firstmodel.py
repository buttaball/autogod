"""A new install with no model yet: find a model server on this computer, and set a model up through Ollama.

Nothing here runs unless the config still holds its one stock seat (`stock_seat`) or a button is clicked, and every
address is this computer's own. The download itself is made by Ollama, when the user asks for it."""
from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass

import httpx

from .config import FREE, LLAMA_URL, OLLAMA_URL, Config, Seat

LM_STUDIO_URL = "http://127.0.0.1:1234/v1"
PLACES = (("Local", LLAMA_URL), ("Ollama", OLLAMA_URL), ("LM Studio", LM_STUDIO_URL))
WINDOW = 32768                  # the context the copy made here runs with; Ollama's own default is too small for AUTOGOD
# (GB of graphics memory it wants, Ollama tag, download size), biggest first; the last one is for anything smaller
PICKS = ((22, "qwen3.8:27b", "18 GB"), (8, "qwen3.5:9b", "6.6 GB"), (0, "qwen3.5:4b", "3.4 GB"))


@dataclass(frozen=True)
class Found:
    label: str
    url: str
    models: tuple = ()          # empty: the server is up and has no model


def stock_seat(cfg: Config) -> Seat | None:
    """The one local seat of a config nobody has set up, or None: then the user chose their servers, and those stay."""
    local = [s for s in cfg.seats.values() if s.provider == "local" and s.id != FREE]
    if len(local) != 1:
        return None
    s = local[0]
    stock = s.url.rstrip("/") in {url for _, url in PLACES} and not (s.start_command or s.api_key_file or s.model)
    return s if stock else None


async def look(http: httpx.AsyncClient) -> Found | None:
    """The first server on this computer that has a model; else one that is up without any; else None."""
    empty = None
    for label, url in PLACES:
        try:
            r = await http.get(url + "/models", timeout=1.0)
            if r.status_code != 200:
                continue
            body = r.json()
            ids = tuple(str(d["id"]) for d in (body.get("data") or []) if isinstance(d, dict) and d.get("id"))
        except (httpx.HTTPError, ValueError, AttributeError):
            continue            # nothing there, or something that is not a model server
        if ids:
            return Found(label, url, ids)
        empty = empty or Found(label, url)
    return empty


def memory_gb() -> float:
    """Graphics memory in GB: the biggest NVIDIA card, or most of a Mac's shared memory. 0 when it can't be told."""
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=5).stdout
            return int(out) / 1024 ** 3 * 0.7
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"], capture_output=True,
                             text=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return max((int(x) / 1024 for x in out.split() if x.isdigit()), default=0.0)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


def pick(gb: float) -> tuple[str, str]:
    """(Ollama tag, download size) of the model to suggest for this much graphics memory."""
    return next((tag, size) for need, tag, size in PICKS if gb + 0.5 >= need)     # an "8 GB" card reports a bit less


def install_line() -> str:
    if sys.platform.startswith("linux"):
        return "In another terminal:  curl -fsSL https://ollama.com/install.sh | sh"
    return "Download it from https://ollama.com/download and open it."


def no_server_note() -> str:
    return ("AUTOGOD is ready. It just needs a model to talk to, and none is running on this computer yet.\n\n"
            f"The easy way is Ollama, which is free.\n{install_line()}\n\n"
            "Leave this window open. AUTOGOD keeps looking, connects by itself, and can then download a model for you.\n"
            "llama.cpp (port 8080) and LM Studio (port 1234) work too. A model on another machine goes in ~/.autogod/config.yaml.")


def no_model_note(label: str, tag: str, size: str) -> str:
    if label != "Ollama":
        return f"{label} is running, but it has no model loaded. Load one there and AUTOGOD connects by itself."
    return (f"Ollama is running, but it has no models yet. {tag} suits this computer ({size} to download).\n"
            f"Or pick your own:  ollama pull <name>   AUTOGOD connects by itself when it is there.")


def copy_name(model: str) -> str:
    """qwen3.5:9b -> qwen3.5-32k:9b: the same files under a second name, with a window AUTOGOD fits in."""
    name, _, tag = model.partition(":")
    return f"{name}-32k:{tag or 'latest'}"


async def _lines(http: httpx.AsyncClient, url: str, body: dict):
    async with http.stream("POST", url, json=body, timeout=httpx.Timeout(30.0, read=None)) as r:
        if r.status_code != 200:
            raise RuntimeError((await r.aread()).decode("utf-8", "replace")[:200] or f"Ollama answered {r.status_code}")
        async for line in r.aiter_lines():
            if not line.strip():
                continue
            d = json.loads(line)
            if d.get("error"):
                raise RuntimeError(str(d["error"])[:200])
            yield d


async def pull(http: httpx.AsyncClient, root: str, tag: str, say) -> None:
    """Have Ollama download `tag`; say(text) gets the progress."""
    done: dict[str, tuple[int, int]] = {}
    async for d in _lines(http, root + "/api/pull", {"model": tag}):
        if d.get("total") and d.get("digest"):
            done[d["digest"]] = (int(d.get("completed") or 0), int(d["total"]))
            got, of = (sum(v[i] for v in done.values()) for i in (0, 1))
            say(f"Downloading {tag}: {got * 100 // of}%  ({got / 1e9:.1f} of {of / 1e9:.1f} GB)")
        else:
            say(f"Downloading {tag}: {d.get('status', '')}")


async def widen(http: httpx.AsyncClient, root: str, model: str) -> str:
    """Make the 32K copy of a model Ollama already has (no second download) and return its name."""
    name = copy_name(model)
    async for _ in _lines(http, root + "/api/create", {"model": name, "from": model, "parameters": {"num_ctx": WINDOW}}):
        pass
    return name
