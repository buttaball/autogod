"""The local model cookbook: scan this computer and say which of the three local models it can run, at what quant
(Jack, 2026-11-18: "a local model cookbook thing where you can like scan your computer and then determine the best
model to run"). A basic first cut; Jack will say how to really build it.

The models (Jack's words, same day): Qwen3.8 125B and Qwen3.6 35B are MoE and run on Strata; Qwen3.8 27B is dense,
not Strata (llama.cpp). Sizes are worked out, not looked up: parameters x bits per weight / 8 for each quant, so they
are approximate. Nothing below Q3 is ever offered (never-run-models-below-q3). Speed is a guess and says so.

The scan only reads: nvidia-smi's GPU list, total RAM, free disk on the home drive, the CPU. No GPU work.
"""
from __future__ import annotations

import ctypes
import json
import os
import time
import platform
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import config

MIN_VRAM_GB = 8.0          # below this nothing is offered (Jack, 2026-11-18: "it requires 8 gigabytes of VRAM or more")
HEADROOM_GB = 2.0          # VRAM kept free for the context cache and the runtime
RAM_SHARE = 0.6            # of the RAM a model may take. Set so the two real setups come out as they run: the
                           # big GPU server (V100 32 GB, 32 GB RAM) and the gaming PC (12 GB, 64 GB) both run the 125B
                           # at IQ3_XXS, and IQ3_S needs about 64 GB of RAM on the GPU server (its RAM is the ceiling)
GIB = 1024 ** 3            # every size here is GiB, the unit cards and RAM are sold in

# (name, bits per weight): llama.cpp's own figures, Q3 and up only, smallest first
QUANTS = (("IQ3_XXS", 3.06), ("IQ3_S", 3.44), ("Q4_K_M", 4.85), ("Q5_K_M", 5.69), ("Q6_K", 6.56), ("Q8_0", 8.5))


@dataclass(frozen=True)
class Model:
    name: str
    params_b: float            # billions of parameters (all of them, for a MoE)
    moe: bool
    runner: str                # what runs it


MODELS = (
    Model("Qwen3.8 125B", 125, True, "Strata"),
    Model("Qwen3.6 35B", 35, True, "Strata"),
    Model("Qwen3.8 27B", 27, False, "llama.cpp, dense, not Strata"),
)


@dataclass
class Machine:
    gpus: list[tuple[str, float]] = field(default_factory=list)   # (name, VRAM GB)
    ram_gb: float = 0.0
    disk_free_gb: float = 0.0
    disk: str = ""
    cpu: str = ""
    problems: list[str] = field(default_factory=list)             # what the scan could not read

    @property
    def vram_gb(self) -> float:
        """The biggest single card: one model runs on one card here."""
        return max((v for _, v in self.gpus), default=0.0)


@dataclass(frozen=True)
class Pick:
    model: Model
    quant: str
    size_gb: float
    where: str                 # "in VRAM" / "in VRAM + RAM" / "streamed from disk"
    speed: str                 # fast / ok / slow: a guess


def size_gb(m: Model, bpw: float) -> float:
    return m.params_b * 1e9 * bpw / 8 / GIB


def _ram_gb() -> float:
    if os.name == "nt":
        class Status(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        s = Status()
        s.dwLength = ctypes.sizeof(Status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)):
            raise OSError("GlobalMemoryStatusEx failed")
        return s.ullTotalPhys / GIB
    with open("/proc/meminfo", encoding="utf-8") as f:
        for line in f:
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024 / GIB
    raise OSError("no MemTotal in /proc/meminfo")


def scan() -> Machine:
    """This computer, read-only. Anything it cannot read is named in problems, never guessed."""
    m = Machine(cpu=platform.processor() or platform.machine())
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=15,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if out.returncode != 0:
            m.problems.append(f"nvidia-smi failed: {(out.stderr or out.stdout).strip()[:120]}")
        for line in out.stdout.splitlines():
            name, _, mib = line.rpartition(",")
            if name.strip() and mib.strip().isdigit():
                m.gpus.append((name.strip(), int(mib) / 1024))                 # MiB -> GiB
    except FileNotFoundError:
        m.problems.append("no NVIDIA GPU found (nvidia-smi isn't installed)")
    except (OSError, subprocess.SubprocessError) as e:
        m.problems.append(f"nvidia-smi: {e}")
    try:
        m.ram_gb = _ram_gb()
    except OSError as e:
        m.problems.append(f"RAM: {e}")
    home = Path.home()
    m.disk = home.anchor or "/"
    try:
        m.disk_free_gb = shutil.disk_usage(home).free / GIB
    except OSError as e:
        m.problems.append(f"disk: {e}")
    return m


def best(model: Model, mc: Machine) -> Pick | None:
    """The best way this machine can run the model: the fastest place it fits, then the biggest quant that fits
    there. A MoE on Strata can lean on RAM and even stream from disk (only the active experts work per word); a dense
    model past its card's VRAM crawls, so disk is never offered for it."""
    vram, ram = mc.vram_gb, mc.ram_gb * RAM_SHARE
    tiers = [("in VRAM", vram - HEADROOM_GB, "fast"),
             ("in VRAM + RAM", vram - HEADROOM_GB + ram, "ok" if model.moe else "slow")]
    if model.moe and vram >= 8:
        tiers.append(("streamed from disk", vram - HEADROOM_GB + ram + mc.disk_free_gb * 0.5, "slow"))
    for where, room, speed in tiers:
        fits = [(q, size_gb(model, b)) for q, b in QUANTS if size_gb(model, b) <= room]
        if fits and vram > 0:
            q, s = fits[0] if speed == "slow" and where.startswith("streamed") else fits[-1]   # slow anyway: smallest
            return Pick(model, q, s, where, speed)
    return None


# -- the saved scan: scanned once by itself, kept on this computer (Jack, 2026-11-18: "it should save that on the
# computer, so it doesn't, you don't have to click scan every single time") -----------------------------------------
def _path() -> Path:
    return config.HOME / "cookbook.json"


def save(mc: Machine) -> float:
    """Keep this scan; returns when it was taken. A failed write is raised (the page says it), never hidden."""
    at = time.time()
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        json.dump({"at": at, "gpus": mc.gpus, "ram_gb": mc.ram_gb, "disk_free_gb": mc.disk_free_gb, "disk": mc.disk,
                   "cpu": mc.cpu, "problems": mc.problems}, f)
    os.replace(tmp, p)
    return at


def saved() -> tuple[Machine, float] | None:
    """The last scan kept here and when it was taken; None when there is none (or it can't be read: scan again)."""
    try:
        d = json.loads(_path().read_text(encoding="utf-8"))
        mc = Machine([(str(n), float(v)) for n, v in d["gpus"]], float(d["ram_gb"]), float(d["disk_free_gb"]),
                     str(d["disk"]), str(d.get("cpu") or ""), [str(x) for x in d.get("problems") or []])
        return mc, float(d["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def install_prompt(p: Pick) -> str:
    """What the INSTALL button asks the model already running here to do."""
    return (f"Install {p.model.name} at {p.quant} (about {p.size_gb:.0f} GB) on this computer, to run with "
            f"{p.model.runner}. Find the right GGUF, download it to a fast SSD (never a spinning drive), set it up "
            f"so it runs {p.where.removeprefix('in ')}, then tell me how to start it and how fast it really runs here.")


def report(mc: Machine) -> list[tuple[str, str, Pick | None]]:
    """(text, kind, pick) lines for the page: kind is "head", "pick", "no" or "note"; pick is set on "pick" lines."""
    gpus = ", ".join(f"{n} {v:.0f} GB" for n, v in mc.gpus) or "no NVIDIA GPU"
    out: list[tuple[str, str, Pick | None]] = [
        (f"{gpus} · {mc.ram_gb:.0f} GB RAM · {mc.disk_free_gb:.0f} GB free on {mc.disk}", "head", None)]
    if mc.vram_gb < MIN_VRAM_GB:         # the floor: no model list at all under it
        tenth = int(mc.vram_gb * 10) / 10            # rounded down: 7.99 is "7.9", never "8" under the 8 GB floor
        has = (f"{tenth:.1f}".removesuffix(".0") + " GB") if mc.gpus else "none"
        out.append((f"✕ AUTOGOD's local models need an NVIDIA GPU with {MIN_VRAM_GB:.0f} GB of VRAM or more. This "
                    f"computer has {has}. Use a model on another computer or a cloud seat instead.", "no", None))
        out += [(f"couldn't read {why}", "note", None) for why in mc.problems]
        return out
    picks = [(m, best(m, mc)) for m in MODELS]
    # the best pick: the biggest model that isn't slow here; if every one is slow, the biggest that runs at all
    ok = [p for _, p in picks if p and p.speed != "slow"] or [p for _, p in picks if p]
    top = max(ok, key=lambda p: (p.model.params_b, p.size_gb), default=None)
    for m, p in picks:
        if p is None:
            out.append((f"✕ {m.name}  doesn't fit at Q3 or above  ({m.runner})", "no", None))
            continue
        star = "★ " if p is top else "· "
        out.append((f"{star}{m.name}  {p.quant} ≈{p.size_gb:.0f} GB  {p.where} · {p.speed} (a guess)  "
                    f"({m.runner})", "pick", p))
    if top:
        out.append((f"★ = the best pick here: {top.model.name} at {top.quant}, the biggest model that isn't slow "
                    f"on this machine.", "note", None))
    for why in mc.problems:
        out.append((f"couldn't read {why}", "note", None))
    out.append(("Sizes are parameters x bits per weight, so approximate; speed is a guess until it is measured.",
                "note", None))
    return out
