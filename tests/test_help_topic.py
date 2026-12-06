"""/help <topic> opens a page of the manual for the user, the same text the model reads; /guides lists every kind
(Jack, 2026-11-18)."""
from autogod_code import guides, learn


def make(tmp_path):
    mine = tmp_path / "brain" / "guides"
    mine.mkdir(parents=True)
    (mine / "deploys.md").write_text("---\ndescription: how I ship\n---\n# Deploys\nback up first", encoding="utf-8")
    return tmp_path / "brain"


def test_a_manual_page_by_name_or_start(tmp_path):
    md = make(tmp_path)
    ok, text = guides.topic(md, "subagents")
    assert ok and "subagent" in text.lower() and not text.startswith("---")
    assert guides.topic(md, "sub") == (ok, text)


def test_a_folder_guide_lists_its_pages(tmp_path):
    ok, text = guides.topic(make(tmp_path), "autogod")
    assert ok and "Pages: " in text and "keys" in text


def test_ambiguous_and_unknown_say_what_exists(tmp_path):
    md = make(tmp_path)
    ok, text = guides.topic(md, "s")
    assert not ok and "Several topics match" in text and "screen" in text and "subagents" in text
    ok, text = guides.topic(md, "zzz")
    assert not ok and "Topics:" in text and "keys" in text


def test_your_own_guide_and_the_guides_list(tmp_path):
    md = make(tmp_path)
    ok, text = guides.topic(md, "deploys")
    assert ok and text.startswith("# Deploys")
    kinds = guides.kinds(md)
    assert ("yours", "deploys", "how I ship") in kinds and any(k == "built-in" and n == "autogod" for k, n, _ in kinds)
    shown = learn.show(kinds)
    assert "Built-in" in shown and "Yours (~/brain/guides)" in shown and "deploys: how I ship" in shown
