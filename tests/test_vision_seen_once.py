"""Pictures in the chat: only the newest tool picture is
sent, an older one is a fixed note, their own attachments always go, and nothing in history changes except at the one
predictable moment a new tool picture arrives."""
import os

from PIL import Image

from autogod_code import vision
from autogod_code.policy import Policy

URL = "data:image/png;base64,"


def _pol(tmp_path):
    return Policy([], [], tmp_path)


def _mem(*names):
    vision._MEM.clear()
    for n in names:
        vision._MEM[n] = URL + n[-2:]


def _png(p, colour):
    Image.new("RGB", (8, 8), colour).save(p)
    return p


def _is_pixels(m):
    return isinstance(m["content"], list)


def test_only_the_newest_tool_picture_is_sent(tmp_path):
    _mem("mem:a-1", "mem:b-2", "mem:u-3")
    msgs = [{"role": "user", "content": "look", "images": [{"path": "mem:u-3"}]},
            {"role": "tool", "content": "shot 1", "images": [{"path": "mem:a-1"}]},
            {"role": "assistant", "content": "ok"},
            {"role": "tool", "content": "shot 2", "images": [{"path": "mem:b-2"}]}]
    out = vision.wire(msgs, _pol(tmp_path), tmp_path, True)
    assert _is_pixels(out[0])                                      # their own picture: always sent
    assert out[1]["content"] == "shot 1\n" + vision.SEEN.format(name="mem:a-1")
    assert _is_pixels(out[3])                                      # the newest screenshot: sent
    assert "images" not in out[1] and msgs[1]["images"]            # stored messages untouched
    del vision._MEM["mem:a-1"]                                     # evicted or a restart: the old note doesn't change
    assert vision.wire(msgs, _pol(tmp_path), tmp_path, True)[1] == out[1]
    assert vision.wire(msgs, _pol(tmp_path), tmp_path, False)[1] == out[1]     # nor on a seat that can't see


def test_history_only_changes_when_a_new_tool_picture_arrives(tmp_path):
    _mem("mem:a-1", "mem:b-2", "mem:c-3")
    pol = _pol(tmp_path)
    msgs = [{"role": "user", "content": "go"},
            {"role": "tool", "content": "shot 1", "images": [{"path": "mem:a-1"}]}]
    first = vision.wire(msgs, pol, tmp_path, True)
    msgs += [{"role": "assistant", "content": "thinking " * 50}, {"role": "user", "content": "and now?"}]
    grown = vision.wire(msgs, pol, tmp_path, True)
    assert grown[:2] == first                                      # more chat, no new picture: nothing earlier moves
    msgs.append({"role": "tool", "content": "shot 2", "images": [{"path": "mem:b-2"}]})
    two = vision.wire(msgs, pol, tmp_path, True)
    assert two[0] == first[0] and two[1] != first[1] and not _is_pixels(two[1])    # the one swap, at one message
    msgs += [{"role": "assistant", "content": "x"}, {"role": "tool", "content": "shot 3", "images": [{"path": "mem:c-3"}]}]
    three = vision.wire(msgs, pol, tmp_path, True)
    assert three[:4] == two[:4] and not _is_pixels(three[4]) and _is_pixels(three[6])


def test_a_picture_followed_by_a_long_stretch_of_work_is_left_alone(tmp_path):
    """Swapping it would make the server re-read everything after it: too dear for one picture."""
    _mem("mem:a-1", "mem:b-2", "mem:c-3")
    pol = _pol(tmp_path)
    msgs = [{"role": "tool", "content": "shot 1", "images": [{"path": "mem:a-1"}]},
            {"role": "tool", "content": "x" * (vision.SWAP_CHARS + 1)},
            {"role": "tool", "content": "shot 2", "images": [{"path": "mem:b-2"}]}]
    out = vision.wire(msgs, pol, tmp_path, True)
    assert _is_pixels(out[0]) and _is_pixels(out[2])
    msgs += [{"role": "assistant", "content": "short"}, {"role": "tool", "content": "shot 3", "images": [{"path": "mem:c-3"}]}]
    later = vision.wire(msgs, pol, tmp_path, True)
    assert later[:2] == out[:2]                                    # the same choice on every later request
    assert not _is_pixels(later[2]) and _is_pixels(later[4])


def test_several_pictures_in_the_newest_message_all_go(tmp_path):
    _mem("mem:a-1", "mem:b-2")
    out = vision.wire([{"role": "tool", "content": "two", "images": [{"path": "mem:a-1"}, {"path": "mem:b-2"}]}],
                      _pol(tmp_path), tmp_path, True)
    assert len(out[0]["content"]) == 3


def test_an_overwritten_screenshot_never_swaps_the_old_picture(tmp_path):
    vision._cache.clear()
    p = _png(tmp_path / "shot.png", "red")
    ref = vision.make_ref(p, tmp_path)
    assert ref["mtime"] == p.stat().st_mtime_ns
    msgs = [{"role": "user", "content": "see", "images": [ref]}]
    before = vision.wire(msgs, _pol(tmp_path), tmp_path, True)
    _png(p, "blue")
    os.utime(p, ns=(ref["mtime"] + 5_000_000_000,) * 2)
    assert vision.wire(msgs, _pol(tmp_path), tmp_path, True) == before          # still the red one, from memory
    vision._cache.clear()                                                        # a restart: the red pixels are gone
    gone = vision.wire(msgs, _pol(tmp_path), tmp_path, True)[0]["content"]
    assert gone == "see\n[image shot.png not shown: the file was changed after it was shown]"
    ref2 = vision.make_ref(p, tmp_path)                                          # looked at again: the blue one, sent
    both = vision.wire(msgs + [{"role": "user", "content": "again", "images": [ref2]}], _pol(tmp_path), tmp_path, True)
    assert both[0]["content"] == gone and _is_pixels(both[1])


def test_an_unchanged_file_is_read_again_after_a_restart(tmp_path):
    vision._cache.clear()
    p = _png(tmp_path / "a.png", "red")
    msgs = [{"role": "user", "content": "see", "images": [vision.make_ref(p, tmp_path)]}]
    before = vision.wire(msgs, _pol(tmp_path), tmp_path, True)
    vision._cache.clear()
    assert vision.wire(msgs, _pol(tmp_path), tmp_path, True) == before


def test_a_reference_from_an_older_session_still_works(tmp_path):
    vision._cache.clear()
    p = _png(tmp_path / "a.png", "red")
    old = {"path": "a.png", "bytes": p.stat().st_size, "w": 8, "h": 8}          # no "mtime"
    assert _is_pixels(vision.wire([{"role": "user", "content": "see", "images": [old]}], _pol(tmp_path), tmp_path, True)[0])


def test_a_new_picture_never_swaps_an_earlier_one_mid_chat(tmp_path):
    """ saturn's hybrid model re-read 153K tokens on every screenshot swap. New pictures stay pixels."""
    _mem("mem:a-1", "mem:b-2", "mem:c-3")
    pol = _pol(tmp_path)
    msgs = [{"role": "user", "content": "go"},
            {"role": "tool", "content": "shot 1", "images": [{"path": "mem:a-1", "hold": True}]}]
    first = vision.wire(msgs, pol, tmp_path, True)
    msgs += [{"role": "assistant", "content": "x"}, {"role": "tool", "content": "shot 2", "images": [{"path": "mem:b-2", "hold": True}]}]
    two = vision.wire(msgs, pol, tmp_path, True)
    assert two[:2] == first and _is_pixels(two[1]) and _is_pixels(two[3])


def test_an_old_picture_is_not_swapped_by_a_new_one_either(tmp_path):
    """A chat resumed after the update: its last old-style picture stays as it was when the first new one arrives."""
    _mem("mem:a-1", "mem:b-2")
    pol = _pol(tmp_path)
    msgs = [{"role": "tool", "content": "shot 1", "images": [{"path": "mem:a-1"}]}]
    first = vision.wire(msgs, pol, tmp_path, True)
    msgs += [{"role": "assistant", "content": "x"}, {"role": "tool", "content": "shot 2", "images": [{"path": "mem:b-2", "hold": True}]}]
    assert vision.wire(msgs, pol, tmp_path, True)[0] == first[0]


def test_a_compact_turns_every_tool_picture_but_the_newest_into_the_note(tmp_path):
    _mem("mem:a-1", "mem:b-2", "mem:c-3", "mem:u-4")
    pol = _pol(tmp_path)
    msgs = [{"role": "user", "content": "look", "images": [{"path": "mem:u-4", "hold": True}]},
            {"role": "tool", "content": "shot 1", "images": [{"path": "mem:a-1", "hold": True}]},
            {"role": "tool", "content": "x" * (vision.SWAP_CHARS + 1)},
            {"role": "tool", "content": "shot 2", "images": [{"path": "mem:b-2"}]},
            {"role": "tool", "content": "shot 3", "images": [{"path": "mem:c-3", "hold": True}]}]
    marked, n = vision.mark_seen(msgs)
    assert n == 2 and msgs[1]["images"][0].get("hold") and "seen" not in msgs[1]["images"][0]   # stored dicts untouched
    out = vision.wire(marked, pol, tmp_path, True)
    assert _is_pixels(out[0]) and _is_pixels(out[4])                    # their own picture and the newest shot
    assert out[1]["content"] == "shot 1\n" + vision.SEEN.format(name="mem:a-1")
    assert not _is_pixels(out[3])
    assert vision.mark_seen(marked) == (marked, 0)                      # a second compact changes nothing


def test_new_references_carry_hold(tmp_path):
    vision._cache.clear()
    assert vision.make_ref(_png(tmp_path / "s.png", "red"), tmp_path)["hold"] is True
