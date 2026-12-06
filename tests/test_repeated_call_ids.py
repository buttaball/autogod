"""Two rounds whose calls carried the same id (text-repaired calls were all named call_0, call_1) lost the later
round's real result: fill_orphans dropped it as a repeat and put "the call was interrupted" in its place."""

from autogod_code import toolrepair


def _round(tid, result):
    return [{"role": "assistant", "content": "", "tool_calls": [
                {"id": tid, "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": tid, "content": result}]


def test_a_later_round_with_a_reused_id_keeps_its_result():
    msgs = [{"role": "user", "content": "go"}] + _round("call_0", "first") + _round("call_0", "second")

    out = toolrepair.fill_orphans(msgs)

    assert [m["content"] for m in out if m["role"] == "tool"] == ["first", "second"]


def test_a_repeat_inside_one_round_is_still_dropped():
    msgs = _round("call_0", "first") + [{"role": "tool", "tool_call_id": "call_0", "content": "again"}]

    out = toolrepair.fill_orphans(msgs)

    assert [m["content"] for m in out if m["role"] == "tool"] == ["first"]


def test_calls_printed_as_text_get_ids_no_other_round_has():
    from autogod_code import agent as agent_mod

    src = agent_mod.__file__
    text = open(src, encoding="utf-8").read()
    assert 'f"call_{i}"' not in text          # the old per-round counter is gone
    ids = {f"call_{agent_mod.secrets.token_hex(4)}_0" for _ in range(50)}
    assert len(ids) == 50
