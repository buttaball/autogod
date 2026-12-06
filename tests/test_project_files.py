"""A project's own rules: AUTOGOD.md, else AGENTS.md, else CLAUDE.md, nearest folder first, never the home folder's
(the brain), and a big file is cut at a heading with the rest named (Jack, 2026-11-18)."""
from pathlib import Path

from autogod_code import prompt


def repo(tmp_path):
    r = tmp_path / "proj"
    (r / ".git").mkdir(parents=True)
    (r / "src").mkdir()
    return r


def test_agents_md_is_read_and_autogod_md_wins(tmp_path):
    r = repo(tmp_path)
    (r / "AGENTS.md").write_text("use tabs", encoding="utf-8")
    (r / "CLAUDE.md").write_text("use spaces", encoding="utf-8")
    assert prompt.project_notes(r / "src") == (r / "AGENTS.md", "use tabs")
    (r / "AUTOGOD.md").write_text("mine", encoding="utf-8")
    assert prompt.project_notes(r / "src") == (r / "AUTOGOD.md", "mine")


def test_claude_md_alone(tmp_path):
    r = repo(tmp_path)
    (r / "CLAUDE.md").write_text("run make test", encoding="utf-8")
    assert prompt.project_notes(r) == (r / "CLAUDE.md", "run make test")


def test_never_the_home_folder(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / "AGENTS.md").write_text("the brain", encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: home)
    assert prompt.project_notes(home) == (None, "")
    (home / "code").mkdir()
    assert prompt.project_notes(home / "code") == (None, "")


def test_a_big_file_is_cut_at_a_heading_and_names_the_rest(tmp_path):
    r = repo(tmp_path)
    body = "# Rules\n" + "a" * 6000 + "\n## Deploy\n" + "b" * 3000 + "\n## Secrets\nnever print keys\n"
    (r / "AGENTS.md").write_text(body, encoding="utf-8")
    f, t = prompt.project_notes(r)
    assert t.startswith("# Rules") and "aaa" in t       # Deploy would cross the cap: cut before its heading
    assert "## Deploy" not in t and "never print keys" not in t
    assert "Its other sections: Deploy; Secrets" in t and f"Read {f}" in t
    assert len(t) < prompt.PROJECT_CAP + 400


def test_the_prompt_names_the_file(tmp_path, monkeypatch):
    r = repo(tmp_path)
    (r / "AGENTS.md").write_text("use tabs", encoding="utf-8")
    (tmp_path / "memory").mkdir()
    monkeypatch.setattr(prompt, "machine_name", lambda: "fixture")
    assert f"# AGENTS.md (project rules from {r / 'AGENTS.md'})\nuse tabs" in prompt.system_prompt(tmp_path / "memory", r, ["sh"])
