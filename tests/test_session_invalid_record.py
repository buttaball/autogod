from autogod_code.sessions import Session


def test_nonobject_jsonl_record_does_not_hide_valid_messages(tmp_path):
    path = tmp_path / "fixture.jsonl"
    path.write_text(
        '{"type":"meta","created":1}\n'
        'null\n'
        '{"type":"msg","msg":{"role":"user","content":"fixture"}}\n',
        encoding="utf-8",
    )

    session = Session.load(path)

    assert session.messages == [{"role": "user", "content": "fixture"}]


def test_torn_lines_are_counted_not_hidden(tmp_path):
    path = tmp_path / "fixture.jsonl"
    path.write_text(
        '{"type":"meta","created":1}\n'
        '{"type":"msg","msg":{"role":"user","content":"a"}}\n'
        '{"type":"msg","msg":{"role":"assis',
        encoding="utf-8",
    )

    session = Session.load(path)

    assert session.messages == [{"role": "user", "content": "a"}]
    assert session.skipped == 1
