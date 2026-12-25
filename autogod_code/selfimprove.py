"""Self-improve evidence: turn the gripes into one ranked digest for the nightly self-improve run.

Reads the gripes the harness files about itself (tool failures, slow calls, pool waits, compaction trouble, and
anything a model or the user wrote with the gripe tool) and prints:
  * the baseline numbers: gripe counts per day for the last week, split by kind (rule 2: a number before a feature),
  * the ranked pain groups of the last 24 h: one row per kind of gripe, most often first, then the most time lost.

The ranking follows the core's dream.py (same kinds, same normalising, same order) so /dreams and this digest agree.
autogod_code does not import the server, so the small pieces are copied here on purpose.

Usage (anywhere the gripes file is readable):
    python -m autogod_code.selfimprove               # last 24 h digest, human text
    python -m autogod_code.selfimprove --hours 48 --top 5
    python -m autogod_code.selfimprove --json        # machine-readable
    python -m autogod_code.selfimprove --gripes ~/.autogod/gripes.jsonl
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

# The core's shared store (every machine's gripes, uploaded on contact) is the rich source; the local client file
# is the fallback when the core's state dir is not readable from here.
SHARED_GRIPES = Path("/var/lib/autogod/shared/gripes.jsonl")

KINDS = ("fail", "slow", "wait", "compact", "other")

# tool names the harness files gripes about (dream.py's TOOLS, copied)
_TOOLS = {"read", "list", "map", "grep", "write", "edit", "bash", "job", "todo", "ask", "guide", "gripe",
          "agent", "artifact", "vault_search", "web_search", "web_fetch", "look", "home", "message"}


def default_gripes_path() -> Path:
    if SHARED_GRIPES.is_file():
        return SHARED_GRIPES
    from . import config  # lazy: importing this module must not need a config
    local = Path(config.HOME) / "gripes.jsonl"
    return local if local.is_file() else SHARED_GRIPES


def load_gripes(path: Path) -> list[dict]:
    """Every gripe record in the file, newest last; lines that are not JSON objects are skipped."""
    out = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    for ln in text.splitlines():
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def _parse_time(g: dict) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(g.get("time") or "").replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def in_window(gripes: list[dict], hours: float, now: datetime | None = None) -> list[dict]:
    """Gripes newer than `hours` ago. A record with no usable time is kept out (can't place it)."""
    end = now or datetime.now(timezone.utc)
    start = end - timedelta(hours=hours)
    return [g for g in gripes if (_parse_time(g) or end) >= start]


def kind_of(g: dict) -> str:
    """What kind of pain this gripe is: a failed call, a slow one, a pool wait, compaction trouble, or other."""
    t = str(g.get("text") or "")
    if t.startswith(("context", "auto compact")) or "compact" in t:
        return "compact"
    if re.match(r"[a-z_]+ (failed|failed \d+ times)", t) or t.startswith(("loop:", "bash failed")):
        return "fail"
    if re.search(r"(took|over) \d+(?:\.\d+)? s\b", t) and "waited" not in t:
        return "slow"
    if t.startswith("waited over"):
        return "wait"
    return "other"


def tool_of(g: dict) -> str:
    """The tool the gripe is about, or pool/compact/model/harness like dream.py."""
    t = str(g.get("text") or "")
    m = re.match(r"([a-z_]+) (?:failed|took)\b", t)
    if m and m.group(1) in _TOOLS:
        return m.group(1)
    if t.startswith("waited over"):
        return "pool"
    if t.startswith(("context", "auto compact")):
        return "compact"
    return "model" if g.get("source") != "auto" else "harness"


def _secs(g: dict) -> float:
    """Seconds this gripe cost, from the data it carries; nothing is guessed (dream.py's gripe_secs)."""
    t = str(g.get("text") or "")
    m = re.search(r"(?:took|waited over) (\d+(?:\.\d+)?) s\b", t)
    if m:
        return float(m.group(1))
    calls = g.get("last_calls") if isinstance(g.get("last_calls"), list) else []
    if g.get("source") == "auto" and " failed" in t and calls and isinstance(calls[-1], dict) and not calls[-1].get("ok", True):
        try:
            return float(calls[-1].get("secs") or 0)
        except (TypeError, ValueError):
            return 0.0
    return 0.0


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\d+", "#", str(text).lower())).strip()[:100]


def rank(gripes: list[dict]) -> list[dict]:
    """One row per kind of gripe (same tool, similar text), most often first, then the most time lost. dream.py's
    rank_gripes, copied so both agree."""
    groups: list[dict] = []
    for g in gripes:
        tool, key = tool_of(g), _norm(g.get("text"))
        for grp in groups:
            if grp["tool"] == tool and difflib.SequenceMatcher(None, grp["key"], key).ratio() >= 0.6:
                break
        else:
            grp = {"tool": tool, "kind": kind_of(g), "key": key,
                   "text": " ".join(str(g.get("text") or "").split())[:200],
                   "n": 0, "secs": 0.0, "machines": set(), "model": False, "example": ""}
            groups.append(grp)
        grp["n"] += 1
        grp["secs"] += _secs(g)
        if not grp["example"]:
            grp["example"] = grp["text"]
        grp["model"] = grp["model"] or g.get("source") != "auto"
        if g.get("machine"):
            grp["machines"].add(str(g["machine"]))
    groups.sort(key=lambda x: (-x["n"], -(x["secs"] if x["secs"] >= 5 else 0), not x["model"], x["key"]))
    for k, grp in enumerate(groups, 1):
        grp["id"] = k
        grp["secs"] = round(grp["secs"], 1)
        grp["machines"] = sorted(grp["machines"])
        grp.pop("key")
        grp.pop("model")
    return groups


def daily_counts(gripes: list[dict], days: int = 7, now: datetime | None = None) -> list[dict]:
    """Per-day baseline: total and by kind, oldest first, today last. The numbers the loop must move."""
    end = now or datetime.now(timezone.utc)
    rows = []
    for off in range(days - 1, -1, -1):
        day = (end - timedelta(days=off)).date()
        lo = datetime(day.year, day.month, day.day, tzinfo=end.tzinfo)
        hi = lo + timedelta(days=1)
        todays = [g for g in gripes if (t := _parse_time(g)) and lo <= t < hi]
        row = {"day": day.isoformat(), "total": len(todays)}
        for kind in KINDS:
            row[kind] = sum(1 for g in todays if kind_of(g) == kind)
        rows.append(row)
    return rows


def digest(hours: float = 24.0, top: int = 5, days: int = 7, gripes_path: Path | None = None,
           now: datetime | None = None) -> dict:
    """The whole digest as a dict: the source file, the baseline, and the ranked groups of the window."""
    path = Path(gripes_path) if gripes_path else default_gripes_path()
    all_gripes = load_gripes(path)
    window = in_window(all_gripes, hours, now)
    return {
        "gripes_file": str(path),
        "total_records": len(all_gripes),
        "window_hours": hours,
        "window_count": len(window),
        "baseline": daily_counts(all_gripes, days, now),
        "groups": rank(window)[:top],
    }


def render(d: dict) -> str:
    out = [f"self-improve digest: {d['window_count']} gripes in the last {d['window_hours']:g} h "
           f"(file {d['gripes_file']}, {d['total_records']} records)", "", "baseline (per day):"]
    for row in d["baseline"]:
        out.append(f"  {row['day']}  total {row['total']:<3} " + "  ".join(f"{k} {row[k]}" for k in KINDS))
    out.append("")
    if not d["groups"]:
        out.append("no gripes in the window: nothing to fix tonight.")
        return "\n".join(out)
    out.append("ranked pain (most often first; fix the top item that is not already addressed):")
    for g in d["groups"]:
        machines = f" [{', '.join(g['machines'])}]" if g["machines"] else ""
        out.append(f"  #{g['id']} {g['kind']}/{g['tool']}: n={g['n']} secs={g['secs']}{machines}")
        out.append(f"      e.g. {g['example']}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m autogod_code.selfimprove", description=__doc__.splitlines()[0])
    ap.add_argument("--hours", type=float, default=24.0, help="window of gripes to rank (default 24)")
    ap.add_argument("--top", type=int, default=5, help="how many groups to show (default 5)")
    ap.add_argument("--days", type=int, default=7, help="days of baseline to print (default 7)")
    ap.add_argument("--gripes", type=Path, default=None, help="gripes.jsonl to read (default: the core's shared file)")
    ap.add_argument("--json", action="store_true", help="print the digest as JSON")
    a = ap.parse_args(argv)
    d = digest(hours=a.hours, top=a.top, days=a.days, gripes_path=a.gripes)
    print(json.dumps(d, ensure_ascii=False, indent=1) if a.json else render(d))
    return 0


if __name__ == "__main__":
    sys.exit(main())