"""Tool results the model reads back in. The tools ran in 1-75 ms; what cost
seconds was reading big results back in before the next step. vault_search skips the 1-8 s old-vault scan when the
brain has notes; grep stops at GREP_CHARS with a count per file; read pages by READ_LINES."""
import asyncio

from autogod_code import search, tools
from autogod_code.grep_tool import grep_result
from autogod_code.policy import Policy


def _runner(tmp_path, monkeypatch, brain):
    monkeypatch.setattr(tools, "find_shell", lambda _: ["fake-shell"])
    scanned = []

    def vault(query, root, n, blocked, secs, gate):
        scanned.append(query)
        return "old/note.md\n  a line from the old vault"

    async def brain_fn(query, url, notes, n):
        if isinstance(brain, Exception):
            raise brain
        return brain

    monkeypatch.setattr(search, "vault", vault)
    monkeypatch.setattr(search, "brain", brain_fn)
    r = tools.Tools(Policy([], [], tmp_path), tmp_path, None)
    r.vault_dir, r.memory_dir, r.brain_search_url = tmp_path, tmp_path, "http://brain"
    return r, scanned


def test_brain_hit_skips_the_old_vault_scan(tmp_path, monkeypatch):
    r, scanned = _runner(tmp_path, monkeypatch, "notes/saturn.md\n  saturn is the P100 box")
    res = asyncio.run(r.t_vault_search("saturn"))
    assert res.ok and "saturn is the P100 box" in res.text
    assert scanned == [] and "old: true" in res.text


def test_old_true_still_scans_the_old_vault(tmp_path, monkeypatch):
    r, scanned = _runner(tmp_path, monkeypatch, "notes/saturn.md\n  saturn is the P100 box")
    res = asyncio.run(r.t_vault_search("saturn", old=True))
    assert scanned == ["saturn"] and "old vault" in res.text and "saturn is the P100 box" in res.text


def test_brain_empty_or_down_falls_back_to_the_old_vault(tmp_path, monkeypatch):
    r, scanned = _runner(tmp_path, monkeypatch, "")
    assert "a line from the old vault" in asyncio.run(r.t_vault_search("x")).text and scanned == ["x"]
    r, scanned = _runner(tmp_path, monkeypatch, RuntimeError("brain search is down"))
    res = asyncio.run(r.t_vault_search("y"))
    assert scanned == ["y"] and "brain search is down" in res.text and "old-vault results only" in res.text


def test_a_cut_grep_says_how_many_matches_each_file_had():
    hits = [f"src/big.py:{i}: x = {i}" + " pad" * 20 for i in range(1, 150)] + ["src/small.py:3: x = 0"]
    body, n = grep_result(hits, 200, 0, False, len(hits), tools.GREP_CHARS)
    assert len(body) < tools.GREP_CHARS + 600
    assert "[matches by file: src/big.py 149, src/small.py 1]" in body


def test_read_pages_by_read_lines(tmp_path):
    f = tmp_path / "long.txt"
    f.write_text("".join(f"line {i}\n" for i in range(1, 3001)), encoding="utf-8")
    r = tools.Tools(Policy([], [], tmp_path), tmp_path, None)
    res = asyncio.run(r.t_read(str(f)))
    assert tools.READ_LINES == 1000 and f"lines 1-{tools.READ_LINES} of 3000" in res.text
