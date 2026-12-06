import json
import multiprocessing as mp

import pytest

from autogod_code.sessions import Session

META = '{"type":"meta","created":1}\n'
MSG = '{"type":"msg","msg":{"role":"user","content":"%s"}}\n'


def test_message_added_after_a_torn_last_record_survives_a_reload(tmp_path):
    path = tmp_path / "s.jsonl"
    path.write_text(META + MSG % "one" + '{"type":"msg","msg":', encoding="utf-8")
    s = Session.load(path)
    s.add({"role": "user", "content": "two"})
    got = [m["content"] for m in Session.load(path).messages]
    assert got == ["one", "two"]


def _writer(path, tag, n):
    s = Session.load(path)
    for i in range(n):
        s.add({"role": "user", "content": f"{tag}-{i}"})


def test_two_processes_appending_to_one_session_lose_nothing(tmp_path):
    path = tmp_path / "s.jsonl"
    path.write_text(META + '{"type":"msg","msg":', encoding="utf-8")     # torn tail: both will want to repair it
    ps = [mp.Process(target=_writer, args=(path, t, 60)) for t in "ab"]
    for p in ps:
        p.start()
    for p in ps:
        p.join(60)
    got = {m["content"] for m in Session.load(path).messages}
    assert got == {f"{t}-{i}" for t in "ab" for i in range(60)}


@pytest.mark.parametrize("bad", ['{"type":"msg"}\n', '{"type":"compact","messages":42}\n',
                                 '{"type":"compact","messages":null}\n', '{"type":"compact"}\n'])
def test_malformed_record_is_skipped_and_history_kept(tmp_path, bad):
    path = tmp_path / "s.jsonl"
    path.write_text(META + MSG % "one" + '{"type":"summary","after":1,"text":"sum"}\n' + bad + MSG % "two",
                    encoding="utf-8")
    s = Session.load(path)
    assert [m["content"] for m in s.messages] == ["one", "two"]
    assert s.summaries == [{"after": 1, "text": "sum"}]


def test_valid_compact_record_still_replaces_history(tmp_path):
    path = tmp_path / "s.jsonl"
    keep = {"role": "user", "content": "kept"}
    path.write_text(META + MSG % "one" + json.dumps({"type": "compact", "messages": [keep]}) + "\n", encoding="utf-8")
    assert Session.load(path).messages == [keep]
