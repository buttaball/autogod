"""The nightly dream's diary (autogod_server/core/dream.py on the core writes it): what it merged, dropped and fixed in
the learned guides, and the ranked list of the day's gripes. The core keeps it; this is the wire to read it, with a
copy in ~/.autogod/dream-last.md for when the core does not answer (and for the screen that opens it)."""
from __future__ import annotations

from . import config, shared, site


def cache_path():
    return config.HOME / "dream-last.md"


def latest(n: int = 1, fresh: bool = False) -> tuple[list[dict], bool]:
    """([{date, text, summary}] oldest first, did the core answer). Offline: the copy of the last entry, if any."""
    if shared.enabled():
        if fresh:
            shared.forget_down()
        r = shared.call("GET", "/dreams", params={"n": n})
        if r is not None and r.get("ok"):
            rows = [e for e in r.get("entries") or [] if isinstance(e, dict)]
            if rows:
                try:
                    cache_path().parent.mkdir(parents=True, exist_ok=True)
                    cache_path().write_text(rows[-1].get("text", "") + "\n", encoding="utf-8", newline="\n")
                except OSError:
                    pass
            return rows, True
    try:
        t = cache_path().read_text(encoding="utf-8").strip()
    except OSError:
        return [], False
    head = t.splitlines()[0][3:].strip() if t.startswith("## ") else ""
    sm = next((ln[9:].strip() for ln in t.splitlines() if ln.startswith("Summary: ")), "")
    return ([{"date": head, "text": t, "summary": sm}] if t else []), False


def show() -> str:
    """What /dreams prints: the last night's entry."""
    rows, online = latest(1, True)
    if not rows:
        return ("No dream yet. Every night after the brain keeper, when the cards are idle, the core tidies the learned "
                "guides and ranks the day's gripes; the entry shows up here." if online or not shared.enabled() else
                f"{site.CORE_NAME[:1].upper()}{site.CORE_NAME[1:]} did not answer, and there is no copy of a dream "
                "on this machine yet.")
    return rows[-1]["text"] + ("" if online else f"\n\n(offline copy: {site.CORE_NAME} did not answer)")


def row_text() -> str:
    """The one BRAIN line: Last dream: <date>: N changed, top gripe: ..."""
    rows, _ = latest(1)
    if not rows:
        return "Last dream: none yet. It runs at night when the cards are idle."
    e = rows[-1]
    return f"Last dream: {e.get('date', '')}: {e.get('summary') or 'no summary'}"
