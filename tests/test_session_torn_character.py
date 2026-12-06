"""Session.load opened the file as strict UTF-8, so one torn multi-byte character (a kill in the middle of a write)
made the whole chat unopenable instead of costing one character."""
import json

from autogod_code import sessions


def test_a_torn_character_costs_one_character_not_the_chat(tmp_path):
    path = tmp_path / "chat.jsonl"
    good = json.dumps({"type": "msg", "msg": {"role": "user", "content": "caf\u00e9"}}, ensure_ascii=False).encode("utf-8")
    torn = good.replace("\u00e9".encode("utf-8"), b"\xc3")          # the second byte of the character never landed
    path.write_bytes(json.dumps({"type": "meta", "created": 0, "cwd": ".", "seat": "x"}).encode() + b"\n"
                     + torn + b"\n" + good + b"\n")

    s = sessions.Session.load(path)

    assert [m["content"] for m in s.messages] == ["caf\ufffd", "caf\u00e9"]
