"""The self-improve digest: window filter, kinds, ranking and the baseline rows."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from autogod_code import selfimprove

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


def _g(text: str, hours_ago: float, source: str = "auto", machine: str = "GAMEBOX") -> dict:
    t = NOW - timedelta(hours=hours_ago)
    return {"source": source, "text": text, "time": t.isoformat(), "machine": machine, "session": "s", "version": "v"}


def test_in_window_keeps_recent_drops_old(tmp_path):
    p = tmp_path / "gripes.jsonl"
    p.write_text("\n".join(__import__("json").dumps(g) for g in
                           [_g("bash failed: x", 1), _g("bash failed: x", 5), _g("edit took 30 s", 30)]), encoding="utf-8")
    gripes = selfimprove.load_gripes(p)
    kept = selfimprove.in_window(gripes, 24, NOW)
    assert len(kept) == 2
    assert all("failed" in g["text"] for g in kept)


def test_kinds_and_tools(tmp_path):
    assert selfimprove.kind_of(_g("bash failed: boom", 1)) == "fail"
    assert selfimprove.kind_of(_g("write took 42 s", 1)) == "slow"
    assert selfimprove.kind_of(_g("waited over 90 s in the pool's line (2 ahead)", 1)) == "wait"
    assert selfimprove.kind_of(_g("auto compact failed: timeout", 1)) == "compact"
    assert selfimprove.kind_of(_g("the edit tool description should push replace_all", 1)) == "other"
    assert selfimprove.tool_of(_g("bash failed: boom", 1)) == "bash"
    assert selfimprove.tool_of(_g("waited over 90 s in the pool's line (2 ahead)", 1)) == "pool"


def test_rank_groups_same_pain_and_orders_by_count(tmp_path):
    p = tmp_path / "gripes.jsonl"
    rows = [_g("bash failed: boom one", 2), _g("bash failed: boom two", 3),
            _g("bash failed: boom three", 4), _g("edit took 60 s", 5),
            _g("waited over 90 s in the pool's line (2 ahead)", 6, source="the user")]
    p.write_text("\n".join(__import__("json").dumps(g) for g in rows), encoding="utf-8")
    groups = selfimprove.rank(selfimprove.load_gripes(p))
    assert groups[0]["tool"] == "bash" and groups[0]["n"] == 3
    assert groups[0]["kind"] == "fail"
    assert {g["tool"] for g in groups[1:]} == {"edit", "pool"}
    assert all(g["id"] == i for i, g in enumerate(groups, 1))


def test_digest_and_baseline(tmp_path):
    p = tmp_path / "gripes.jsonl"
    old = _g("read failed: old", 24 * 5)          # 5 days ago: baseline only, not in the window
    p.write_text("\n".join(__import__("json").dumps(g) for g in
                           [_g("bash failed: boom", 2), old]), encoding="utf-8")
    d = selfimprove.digest(hours=24, top=5, days=7, gripes_path=p, now=NOW)
    assert d["window_count"] == 1 and d["total_records"] == 2
    assert len(d["baseline"]) == 7
    assert d["baseline"][-1]["total"] == 1          # today
    assert sum(r["total"] for r in d["baseline"]) == 2
    assert d["groups"][0]["n"] == 1
    text = selfimprove.render(d)
    assert "self-improve digest" in text and "baseline" in text and "bash" in text


def test_empty_window_says_so(tmp_path):
    p = tmp_path / "gripes.jsonl"
    p.write_text("", encoding="utf-8")
    d = selfimprove.digest(hours=24, gripes_path=p, now=NOW)
    assert "nothing to fix tonight" in selfimprove.render(d)