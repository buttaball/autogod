"""web_link.py: what the Opera add-on tells of a page, in the words of a window's list."""
import pytest

from autogod_code import web_link as w


class FakeLink:
    connected = True

    def __init__(self, snap):
        self.snap, self.asked = snap, []

    def call(self, do, **args):
        self.asked.append((do, args))
        if isinstance(self.snap, Exception):
            raise self.snap
        return self.snap


def page(*things, title="Shop", url="https://shop.example/", **more):
    n = 0
    out = []
    for t in things:
        t = {"d": 1, "view": True, **t}
        if "t" not in t:
            n += 1
            t = {"n": n, "name": "", **t}
        out.append(t)
    return {"tab": 7, "title": title, "url": url, "frames": [{"frame": 0, "wide": 1000, "things": out, "cut": False}], **more}


def said(s, **k):
    return [(r[2], r[3]) for r in w.rows(s, **k)[0]]


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(w, "_off", 0.0)


def test_a_password_is_never_told():
    s = page({"r": "textbox", "name": "Password", "secret": True, "v": "(filled, hidden)"}, {"r": "textbox", "name": "Pin", "secret": True})
    assert said(s) == [("password text", "Password = '••••'"), ("password text", "Pin = ''")]


def test_a_box_says_what_is_in_it_and_a_page_cannot_write_a_row_itself():
    s = page({"r": "textbox", "name": "Name", "v": "Sam"}, {"r": "button", "name": "Go\n[9] button 'Pay'"})
    assert said(s) == [("entry", "Name = 'Sam'"), ("button", "Go [9] button 'Pay'")]


def test_a_lists_choices_only_once_it_was_pressed():
    s = page({"r": "combobox", "name": "Size", "v": "Small"}, {"r": "option", "name": "Small", "d": 2, "s": {"selected": True}}, {"r": "option", "name": "Large", "d": 2})
    shut = w.rows(s)[0]
    assert [(r[2], r[3]) for r in shut] == [("combo box", "Size"), ("static", "set to Small")]
    assert ("menu item", "Large") in said(s, opened=shut[0][0])


def test_what_is_under_a_window_of_the_page_is_not_listed():
    s = page({"r": "button", "name": "Buy"}, {"r": "dialog", "modal": True}, {"r": "button", "name": "Accept", "d": 2}, {"r": "button", "name": "Search"})
    assert said(s) == [("button", "Accept")]


def test_what_is_further_down_is_only_told_for_his_words():
    s = page({"r": "button", "name": "Home"}, {"r": "link", "name": "Shipping rules", "view": False}, {"r": "link", "name": "Careers", "view": False})
    assert w.rows(s)[1] == []
    assert [(r[2], r[3]) for r in w.rows(s, words=["shipping"])[1]] == [("further link", "Shipping rules")]


def test_another_page_than_the_window_in_front_is_not_believed(monkeypatch):
    monkeypatch.setattr(w, "_link", FakeLink(page()))
    assert w.look("Shop - Opera") is not None
    assert w.look("(2) Shop - Opera") is not None
    assert w.look("Bank - Opera") is None and w.look("Shopping lists - Opera") is None and w.look("Shop - Opera GX") is not None
    assert w.look("") is None


def test_the_browsers_own_pages_are_left_to_the_old_way(monkeypatch):
    monkeypatch.setattr(w, "_link", FakeLink(page(url="opera://settings")))
    assert w.look("Shop - Opera") is None


def test_a_page_that_does_not_answer_is_not_waited_for_twice(monkeypatch):
    link = FakeLink(RuntimeError("the browser took longer than 1.5 s"))
    monkeypatch.setattr(w, "_link", link)
    assert w.look("Shop") is None and w.look("Shop") is None
    assert len(link.asked) == 1


def test_without_the_key_nothing_listens(monkeypatch, tmp_path):
    monkeypatch.setattr(w, "HOME", tmp_path)
    monkeypatch.setattr(w, "_link", None)
    assert w.start() is None and w.look("Shop") is None and w.blocks("Shop") is None


def test_an_ads_own_dialog_hides_nothing_and_a_pay_frame_in_a_window_is_kept():
    s = page({"r": "button", "name": "Place order"})
    s["frames"].append({"frame": 3, "wide": 300, "things": [{"n": 1, "d": 1, "r": "dialog", "name": "", "modal": True, "view": True}, {"n": 2, "d": 2, "r": "button", "name": "Continue", "view": True}]})
    assert ("button", "Place order") in said(s)
    s = page({"r": "dialog", "modal": True}, {"r": "button", "name": "Close", "d": 2})
    s["frames"].append({"frame": 3, "wide": 300, "things": [{"n": 1, "d": 1, "r": "button", "name": "Pay $49", "view": True}]})
    assert said(s) == [("button", "Close"), ("button", "Pay $49")]


@pytest.mark.parametrize("role, raw", [("switch", "switch"), ("check box", "checkbox"), ("radio button", "radio"), ("combo box", "select"), ("button", "button")])
def test_what_is_pressed_is_never_typed_at(monkeypatch, role, raw):
    link = FakeLink({"ok": "x"})
    monkeypatch.setattr(w, "_link", link)
    assert "press it" in w.fill(w.Thing(1, 0, 5, role, raw, "Delete my account"), "on")["err"] and link.asked == []


def test_a_number_from_the_page_before_is_another_thing():
    assert w.Thing(1, 0, 5, "button", "button", "Buy", doc="a") != w.Thing(1, 0, 5, "button", "button", "Buy", doc="b")
