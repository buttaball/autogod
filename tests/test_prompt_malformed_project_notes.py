from autogod_code import prompt


def test_malformed_project_notes_do_not_prevent_prompt_construction(tmp_path, monkeypatch):
    memory = tmp_path / "memory"
    memory.mkdir()
    (tmp_path / "AUTOGOD.md").write_bytes(b"notes: \xff\n")
    monkeypatch.setattr(prompt, "machine_name", lambda: "fixture")

    result = prompt.system_prompt(memory, tmp_path, ["mock-shell"])

    assert "# Working here" in result
