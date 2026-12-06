"""/server: GPU load, memory, temperature and power for every machine in the cluster, asked over ssh in parallel.
Read-only: one `nvidia-smi --query-gpu` per host, 8 s cap each. A host that does not answer is shown as DOWN."""
from __future__ import annotations

import subprocess
from concurrent.futures import ThreadPoolExecutor

QUERY = "nvidia-smi --query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,power.limit --format=csv,noheader,nounits"


def _ask(host: str) -> tuple[str, list[list[str]] | None, str]:
    try:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host, QUERY],
                           capture_output=True, text=True, timeout=12)
    except Exception as e:  # timeout, no ssh
        return host, None, type(e).__name__
    if r.returncode != 0:
        return host, None, (r.stderr.strip().splitlines() or ["failed"])[-1][:60]
    rows = [[c.strip() for c in ln.split(",")] for ln in r.stdout.splitlines() if ln.strip()]
    return host, rows, ""


def _f(x: str) -> float:
    """A number nvidia-smi sent; NaN when it is something else ("[N/A]"), which shows as ? and adds nothing up."""
    try:
        return float(x)
    except ValueError:
        return float("nan")


def _s(x: str, width: int, digits: int = 0, scale: float = 1.0) -> str:
    v = _f(x)
    return f"{'?':>{width}}" if v != v else f"{v / scale:>{width}.{digits}f}"


def report(hosts: list[str] | None = None) -> str:
    hosts = hosts or []
    if not hosts:
        return "No cluster set: add cluster_hosts to config.yaml."
    with ThreadPoolExecutor(max_workers=len(hosts)) as ex:
        answers = list(ex.map(_ask, hosts))
    lines, total_w, total_gpus = [], 0.0, 0
    for host, rows, err in answers:
        if rows is None:
            lines.append(f"{host:<8} DOWN ({err})")
            continue
        host_w = 0.0
        for i, row in enumerate(rows):
            if len(row) < 7:
                lines.append(f"{host if i == 0 else '':<8} ? (unreadable row: {','.join(row)[:50]})")
                continue
            name, util, mu, mt, temp, pw, pl = row[:7]
            name = name.replace("NVIDIA GeForce ", "").replace("Tesla ", "").replace("-PCIE", "").replace(" SUPER", "S")
            host_w += _f(pw) if _f(pw) == _f(pw) else 0.0
            total_gpus += 1
            lines.append(f"{host if i == 0 else '':<8} {name:<14} {_s(util, 3)}%  {_s(mu, 4, 1, 1024)}/{_s(mt, 4, 1, 1024)} GB  "
                         f"{_s(temp, 3)}C  {_s(pw, 4)}/{_s(pl, 3)} W")
        total_w += host_w
    lines.append(f"{'TOTAL':<8} {total_gpus} GPUs · {total_w:.0f} W drawn now")
    return "\n".join(lines)
