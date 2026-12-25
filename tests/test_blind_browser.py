"""Their browser is open and shows nothing of itself (every "open a tab" was refused). The page goes to it by
address, no key goes into a window nobody can see. All fakes."""
from types import SimpleNamespace

import pytest
from test_desktop_holes import Node, server  # noqa: F401 (a fixture)
from test_duplex import world  # noqa: F401 (a fixture)
from test_hands import Card
from test_instant_lane import HIM, lane  # noqa: F401 (a fixture)

from autogod_code import danger, hands, instant

P, T, O = (lambda k: hands.Cmd("press", k)), (lambda t: hands.Cmd("type", t)), hands.Cmd("open", "Opera GX")


@pytest.mark.parametrize("cmds,where", [
    ([O, P("ctrl+t"), T("youtube.com"), P("enter")], "https://youtube.com"),
    ([P("ctrl+t")], "about:blank"), ([O], None), ([O, P("ctrl+w")], None), ([P("ctrl+t"), T("half")], None),
    ([P("ctrl+t"), T("cheap gpus & ram"), P("enter")], "https://www.google.com/search?q=cheap+gpus+%26+ram"),
    ([P("ctrl+t"), T("youtube.com/results?search_query=cheap gpus"), P("enter")], "https://youtube.com/results?search_query=cheap%20gpus"),
    ([P("ctrl+l"), T("http://localhost:8080/x"), P("enter")], "http://localhost:8080/x"),
    ([P("ctrl+t"), T("javascript:alert(1)"), P("enter")], "https://www.google.com/search?q=javascript%3Aalert%281%29"),
    ([P("ctrl+t"), T("file:///etc/passwd"), P("enter")], "https://www.google.com/search?q=file%3A%2F%2F%2Fetc%2Fpasswd")])
def test_where_the_commands_go(cmds, where):
    assert hands.address(cmds) == where


@pytest.mark.parametrize("cmds,said,part", [
    ([P("ctrl+t")], "Open a new tab and go to YouTube.", True), ([P("ctrl+t")], "Open a new tab.", False), (None, "x and y", False),
    ([P("ctrl+t"), T("youtube.com"), P("enter")], "Open a new tab and go to YouTube.", False)])
def test_an_answer_to_half_a_sentence_is_not_the_whole_job(cmds, said, part):
    assert hands.only_the_start(cmds, said) is part


def test_keep_going_is_the_last_scroll_once_more():
    down, tab = hands.Cmd("scroll", "down", 9), P("ctrl+w")
    assert hands.again("Keep going.", [down]) == [down] and hands.again("A little more please.", [down, down]) == [down]
    assert hands.again("Again.", [tab]) is None and hands.again("Keep going.", []) is None
    assert hands.again("Keep going with the essay.", [down]) is None and hands.again("Again.", [P("ctrl+pgdn")]) == [P("ctrl+pgdn")]


def test_a_folder_he_names_is_opened_not_only_files():
    page = "GNOME on Wayland. Open windows: none\nFocused: nothing (the desktop or a GNOME menu)"
    got = hands.checked([hands.Cmd("open", "Files")], "Open my downloads folder.", page)
    assert [c.kind for c in got] == ["open", "look"] and len(hands.checked([hands.Cmd("open", "Files")], "Open files.", page)) == 1


def test_skipping_ahead_is_not_a_click_in_the_middle_of_the_bar():
    page = "GNOME on Wayland. Open windows: Opera GX: a\nFocused: Opera GX: a\n-- in that window --\n[7] slider 'Seek slider'"
    click = hands.Cmd("click", "", 7)
    assert hands.checked([click], "Skip forward.", page) == [P("right")] * 2
    assert hands.checked([click], "Go back a little.", page) == [P("left")] * 2


@pytest.mark.parametrize("said,label,presses", [("Mute it.", "Unmute (m)", False), ("Mute it.", "Mute (m)", True), ("Pause the video.", "Play (k)", False),
                                                ("Play it.", "Play (k)", True), ("Play it.", "Pause (k)", False), ("Unmute it.", "Unmute (m)", True)])
def test_a_button_that_would_do_the_opposite(said, label, presses):
    page = f"GNOME on Wayland. Open windows: Opera GX: a\nFocused: Opera GX: a\n-- in that window --\n[7] button '{label}'"
    assert (hands.checked([hands.Cmd("click", "", 7)], said, page)[0].kind == "click") is presses


@pytest.fixture
def opera(server):  # noqa: F811
    ran = []
    info = SimpleNamespace(get_nodisplay=lambda: False, get_id=lambda: "com.opera.opera-gx.desktop", get_display_name=lambda: "Opera GX",
                           get_executable=lambda: "/bin/sh", get_commandline=lambda: "sh", launch=lambda f, c: ran.append("window"),
                           launch_uris=lambda u, c: ran.append(u[0]))
    server.Gio.DesktopAppInfo = SimpleNamespace(search=lambda n: [["x"]], new=lambda d: info)
    server.Gio.AppLaunchContext = lambda: SimpleNamespace(setenv=lambda k, v: None)
    server._session_vars, server._shell_windows, server._flatpak_up = dict, tuple, lambda i: True
    server._atspi = SimpleNamespace(get_desktop=lambda i: SimpleNamespace(get_child_count=lambda: 0))
    server._windows = list
    server._dock_key = lambda i: "super+6"
    server.kbd_chord = lambda k: ran.append(k)
    server.ran = ran
    return server


def test_an_open_browser_nobody_can_read_gets_the_page_by_address(opera):
    said = opera.open_app("Opera GX", "https://youtube.com")
    assert opera.ran == ["https://youtube.com", "super+6"] and opera.BLIND in said and said.startswith("opened Opera GX:")


def test_opening_it_only_brings_it_up(opera):
    opera.open_app("Opera GX")
    assert opera.ran == ["super+6"]
    opera.ran.clear()
    opera._dock_key = lambda i: ""
    opera.open_app("Opera GX")
    assert opera.ran == ["about:blank"], "never one more window"


@pytest.mark.parametrize("url", ["file:///etc/passwd", "javascript:alert(1)", "--incognito", "https://a b", "opera://settings"])
def test_only_web_pages(opera, url):
    with pytest.raises(ValueError):
        opera.open_app("Opera GX", url)
    assert opera.ran == []


def test_labels_are_not_looked_for_in_it(opera):
    with pytest.raises(RuntimeError, match="can't be read"):
        opera.press_all(names=["Sign in"], app="Opera GX")


@pytest.mark.parametrize("answer,want,says", [
    (["open Opera GX", "press ctrl+t", "type youtube.com", "press enter"], "https://youtube.com", "Went to youtube.com in a new tab."),
    (["press ctrl+t"], "about:blank", "Opened a new tab."),
    (["press ctrl+t", "type best pizza in seattle", "press enter"], "https://www.google.com/search?q=best+pizza+in+seattle",
     "Searched for best pizza in seattle in a new tab.")])
def test_by_voice(lane, monkeypatch, answer, want, says):  # noqa: F811
    run, desk, turns = lane
    monkeypatch.setattr(instant, "_browser", "Opera GX")
    sent, blind = [], "it can't be read until it is closed and opened again"

    async def call(name, args, see=False):
        tool = name.rsplit("__", 1)[1]
        if tool == "snapshot":
            return "GNOME on Wayland. Open windows: none\nFocused: nothing (the desktop or a GNOME menu)", True, []
        sent.append((tool, args.get("url") or args.get("keys") or args.get("text") or ""))
        if tool == "app":
            return f"opened Opera GX: {blind}, so nothing", True, []
        return "ERROR: the window in front can't be read, so nothing was pressed in it", False, []
    desk.call = call

    async def script(app, pilot, io, said, hear):
        Card(app, answer)
        hear("Pull up a new tab in my browser for me.", HIM)
        await pilot.pause(1.6)
        assert ("app", want) in sent and not any(t == "type" for t, _ in sent)
        assert " ".join(said).startswith(says) and "restarted" in " ".join(said) and turns == []
    run(script)


def test_letting_a_site_have_his_place_asks():
    for x in ("Allow", "Allow while visiting the site", "Allow this time"):
        assert "location, camera" in danger._press("button", x)
        assert danger.auto_call(danger._press("button", x), here=True) == "no"
    assert not danger._press("button", "Allow all cookies") and not danger._press("button", "Never allow")


def test_a_sites_question_does_not_make_it_blind(server):  # noqa: F811
    page = Node("frame", "Asks where you are - Opera", [Node("push button", "Green button")], ("showing",))
    ask = Node("dialog", "www.google.com wants to: Know your location", [Node("push button", "Never allow")], ("showing",))
    server._atspi = SimpleNamespace(CoordType=SimpleNamespace(WINDOW=1, SCREEN=0), get_desktop=lambda i: Node(
        "desktop", kids=[Node("application", "Opera GX", [page, ask])]))
    server._main = page
    got = server.snapshot()
    assert "Focused: Opera GX: Asks where you are" in got and "'Green button'" in got and "'Never allow'" in got
    pressed = []
    server.kbd_chord = lambda k: (pressed.append(k), ask.states.clear() if hasattr(ask.states, "clear") else setattr(ask, "states", ()))
    server._wave_off()
    assert pressed == ["Escape"]
    server._wave_off()
    assert pressed == ["Escape"], "only while it is there"


def test_back_from_a_page_that_got_its_own_tab():
    back, opened = [P("alt+left")], [P("ctrl+t"), T("reddit.com"), P("enter")]
    assert hands.back_from_a_tab(back, opened, "Opera GX") == [P("ctrl+tab")]
    assert hands.back_from_a_tab(back, opened, "Firefox") == back == hands.back_from_a_tab(back, [P("enter")], "Opera GX")
    assert hands.back_from_a_tab(None, opened, "Opera GX") is None


def test_my_browser_is_the_one_he_has():
    assert hands.my_browser("Switch to my browser.", "Opera GX") == "Open Opera GX."
    for x in ("Open my browser and go to Reddit.", "Close my browser.", "Which browser is best?"):
        assert hands.my_browser(x, "Opera GX") == x


ADS = """GNOME on Wayland. Open windows: Opera GX: g
Focused: Opera GX: g
-- in that window --
    Sponsored Results
[61] link 'Shop now amazon.com https://www.amazon.com'
[62] button 'Why this ad?'
[63] link 'Fan Shop'
[67] link 'Racquets head.com https://www.head.com'
[68] button 'Why this ad?'"""


def test_the_first_result_is_not_an_ad():
    def got(said, page): return hands.checked([hands.Cmd("click", "", 61)], said, page)
    organic = ADS + "\n[70] link 'Best rackets Tennis Warehouse https://tw.com › rackets'\n[73] button 'About this result'\n[71] link 'Rackets Wikipedia https://en.wikipedia.org'\n[74] button 'About this result'"
    assert got("Click the first result.", organic)[0].n == 70 and got("Open the second link.", organic)[0].n == 71
    assert [c.kind for c in got("Click the first result.", ADS)] == ["scroll", "look"]
    assert got("Click on the Amazon one.", organic)[0].n == 61, "he asked for it"


def test_a_tab_is_looked_at_before_it_is_typed_in():
    page = "GNOME on Wayland. Open windows: Opera GX: a\nFocused: Opera GX: a\n-- in that window --\n[7] page tab 'Amazon.com'\n[8] entry 'Search'"
    C = hands.Cmd
    got = hands.checked([C("click", "", 7), T("tennis balls"), P("enter")], "Go to Amazon, then search for tennis balls.", page)
    assert [c.kind for c in got] == ["click", "look"]
    assert [c.kind for c in hands.checked([C("click", "", 8), T("x y"), P("enter")], "Search for x y.", page)] == ["click", "type", "press"]


def test_skipping_ahead_does_not_press_play():
    page = "GNOME on Wayland. Open windows: Opera GX: a\nFocused: Opera GX: a\n-- in that window --\n[7] button 'Play keyboard shortcut k'"
    assert hands.checked([hands.Cmd("click", "", 7)], "Skip forward.", page) == [P("right")] * 2
    assert hands.checked([hands.Cmd("click", "", 7)], "Play it.", page)[0].kind == "click"


@pytest.mark.parametrize("said,ask", [("Open a new tab and go to", "Go where"), ("Search for", "Search for what"), ("Click on the", "Click what"),
                                      ("Go to Reddit.", ""), ("There's something about TNT, click on that.", ""), ("Open this.", ""), ("Zoom in.", ""), ("Close this tab.", ""), ("Look it up.", ""), ("Scroll up.", "")])
def test_half_a_sentence_is_asked_about_never_guessed(said, ask):
    assert hands.broken_off(said).startswith(ask) and bool(hands.broken_off(said)) is bool(ask)


def test_the_missing_word_finishes_the_sentence(lane, monkeypatch):  # noqa: F811
    run, desk, turns = lane
    monkeypatch.setattr(instant, "_browser", "Opera GX")
    desk.pages = ["GNOME on Wayland. Open windows: Opera GX: a\nFocused: Opera GX: a\n-- in that window --\n[7] link 'Home'"]

    async def script(app, pilot, io, said, hear):
        card = Card(app, ["press ctrl+t"], ["press ctrl+t", "type reddit.com", "press enter"])
        hear("Open a new tab and go to", HIM)
        await pilot.pause(3.0)
        assert said and said[0].startswith("Go where?") and not [t for t, _ in desk.sent if t != "snapshot"]
        hear("Reddit.", HIM)
        await pilot.pause(1.6)
        assert turns == []                              # and needs no model: the card had nothing ready for it
        assert [t for t, _ in desk.sent if t != "snapshot"] == ["key", "type", "key"]
    run(script)


def test_only_the_missing_word_goes_on():
    assert hands.goes_on("Reddit.") and hands.goes_on("The New York Times.") and hands.goes_on("Wikipedia dot org.")
    for x in ("Close this tab.", "Never mind.", "Nothing.", "What time is it?", "Scroll down.", "No.", "Stop.", "Undo that.", "Open Spotify."):
        assert not hands.goes_on(x), x


def test_a_folder_is_the_one_in_files():
    assert hands.my_folder("Open my downloads folder.") == "Open Files and go to Downloads."
    assert hands.my_folder("Show me the photos folder.") == "Open Files and go to Pictures."
    assert hands.my_folder("Go to my music folder, please.") == "Open Files and go to Music."
    assert hands.my_folder("Open my downloads.") == "Open Files and go to Downloads."      # never the browser's own list
    for x in ("Open the projects folder.", "Delete my downloads folder."):
        assert hands.my_folder(x) == x


def test_pause_with_no_button_tells_the_player():
    page = "GNOME on Wayland. Open windows: Opera GX: a\nFocused: Opera GX: a\n-- in that window --\n[7] link 'Home'"
    assert hands.checked([P("k")], "Pause it.", page) == [hands.Cmd("media", "pause")]
    assert hands.checked([P("space")], "Play the video.", page) == [hands.Cmd("media", "play")]
    assert hands.checked([P("k")], "Press k.", page) == [P("k")]


@pytest.mark.parametrize("front,video,music,do,told", [
    ("Opera GX", "Stopped", "Paused", "play", "chromium"), ("Opera GX", "Paused", "Paused", "play", "chromium"),
    ("Opera GX", "Paused", "Playing", "pause", "spotify"), ("Opera GX", "Playing", "Playing", "pause", "chromium"),
    ("Spotify", "Paused", "Paused", "play", "spotify"), ("Files", "Stopped", "Paused", "play", "spotify")])
def test_play_is_the_player_in_front(server, monkeypatch, front, video, music, do, told):  # noqa: F811
    base, sent = "org.mpris.MediaPlayer2.", []
    players = {base + "spotify": ("Spotify", music), base + "chromium.instance2": ("Opera", video)}

    class Bus:
        def call_sync(self, name, path, iface, method, args, *a):
            if method == "ListNames":
                got = (list(players),)
            elif method == "Get":
                got = (players[name][1 if "PlaybackStatus" in str(args) else 0],)
            else:
                sent.append((name[len(base):].split(".")[0], method))
                got = ()
            return SimpleNamespace(unpack=lambda: got)
    monkeypatch.setattr(server, "_get_bus", Bus)
    monkeypatch.setattr(server, "GLib", SimpleNamespace(Variant=lambda k, v: v, Error=OSError), raising=False)
    monkeypatch.setattr(server, "Gio", SimpleNamespace(DBusCallFlags=SimpleNamespace(NONE=0)), raising=False)
    monkeypatch.setattr(server, "_windows", lambda: [(front, "x", None, True)])
    server.media(do)
    assert sent == [(told, do.capitalize())]


def test_fillers_are_not_part_of_a_name():
    assert hands.heard("Go to like downloads.") == "Go to downloads."
    assert hands.heard("Zoom in like a couple times.") == "Zoom in a couple times."
    assert hands.heard("Flip back to the Godot one and uh hit issues.") == "Flip back to the Godot one and hit issues."
    assert hands.heard("Like this video.") == "Like this video." and hands.heard("I like it.") == "I like it."


NEWS = """GNOME on Wayland. Open windows: Opera GX: News
Focused: Opera GX: News
-- in that window --
[13] button 'Back'
[33] button 'Movies'
    (the web page starts here)
[60] button 'Zoom In'
[61] link 'Sports'
[90] further heading 'Politics'
-- GNOME (top bar, dock, open menus) --"""


def test_a_bookmark_is_not_the_page():
    C = hands.Cmd
    assert hands.checked([C("click", "", 33)], "Pull up the politics stuff.", NEWS)[0].kind == "look"
    for n, said in ((33, "Open movies."), (13, "Take me back."), (61, "Show me the games."), (90, "Go to politics.")):
        assert hands.checked([C("click", "", n)], said, NEWS)[0] == C("click", "", n), said


def test_two_notches_is_two():
    C = hands.Cmd
    assert hands.checked([C("click", "", 60)], "Zoom in like two notches.", NEWS) == [C("click", "", 60)] * 2
    assert hands.checked([P("ctrl+=")], "Zoom in a couple times.", NEWS) == [P("ctrl+=")] * 2
    assert hands.checked([C("click", "", 61)], "Open the two times table.", NEWS) == [C("click", "", 61)]


def test_talk_with_a_job_in_it_is_for_the_screen():
    for x in ("How hot's the oven supposed to be, like scroll to where it says that.", "There's a version dropdown thing up top, switch it to three point twelve.",
              "Now the other tab up there, expanded or whatever.", "Can you break these up by division instead?", "Jump to the bit about sequences.",
              "There's a line about curiosity. Find that."):
        assert hands.for_the_screen(x, False, NEWS), x
    for x in ("How do I sort a list in Python?", "Tell me about the French Revolution.", "What do you think about that?"):
        assert not hands.for_the_screen(x, False, NEWS), x


def test_taking_a_filter_off_does_not_ask():
    assert not danger._press("button", "Remove filter by white") and not danger._press("button", "Clear all filters")
    assert danger._press("button", "Remove account") and danger._press("button", "Remove filter and delete account")
    assert not danger._press("further heading", "Delete your account") and danger._press("further button", "Delete your account")


def test_a_part_that_was_gone_to_is_not_looked_for_again():
    C = hands.Cmd
    assert hands.checked([C("click", "", 90), C("look", "the politics section")], "Go down to the politics part.", NEWS) == [C("click", "", 90)]
    assert len(hands.checked([C("click", "", 90), C("look", "the first link")], "Go to politics and open the first link.", NEWS)) == 2


def test_what_may_be_talk_moves_nothing_but_a_press_a_scroll_or_a_look():
    C = hands.Cmd
    assert hands.maybe("So where's their GPU stuff?", NEWS) and hands.maybe("My buddy goes here, where do they list the majors?", NEWS)
    for x in ("Thanks man.", "Remind me to call my mom at six.", "What about the bug in the login code?", "Is it gonna rain tomorrow?"):
        assert not hands.maybe(x, NEWS), x
    assert not hands.maybe("So where's their GPU stuff?", NEWS.replace("Focused: Opera GX", "Focused: Ptyxis"))
    for c in (C("click", "", 61), C("scroll", "down", 9), C("look", "the majors"), P("end"), C("window", "maximize")):
        assert hands.only([c]) == [c]
    for c in (C("say", "Hey!"), P("ctrl+t"), C("open", "Calculator"), T("x"), C("window", "close"), P("enter")):
        assert hands.only([c]) == [C("help")]
    assert hands.only(None) == [C("help")]
    assert hands.only([C("click", "", 9), T("tooth pain"), P("enter")]) == [C("help")]
    assert hands.only([P("ctrl+f"), T("panic monster")])[0] == P("ctrl+f")
    assert hands.only([P("ctrl+f"), T("panic monster"), P("enter")]) == [C("help")]
    assert hands.only([C("open", "Calculator"), T("2^10")], "Calculator, two to the tenth power.")[0].kind == "open"
    assert hands.only([C("open", "Calculator")], "What's twenty percent of eighty?") == [C("help")]


def test_the_sites_own_link_before_the_browsers_button():
    page = NEWS.replace("[33] button 'Movies'", "[33] button 'Ask AI'").replace("[61] link 'Sports'", "[61] link 'ask'")
    C = hands.Cmd
    assert [c.n for c in hands.checked([C("click", "", 33), C("click", "", 60)], "Now go to ask and open the first one.", page)][0] == 61
    assert hands.checked([C("click", "", 33)], "Click ask AI.", page) == [C("click", "", 33)]


def test_asked_for_late_in_the_sentence():
    for x in ("My tooth's killing me, take me to the drug info part.", "Yeah, I've never had one, so the brand new one, open that.",
              "I messed up my branch, give me the page on that stash thing.", "Now get me to where the tickets are, just looking."):
        assert hands.for_the_screen(hands.heard(x), False, NEWS), x
    for x in ("Give me an idea for a birthday gift for my dad.", "Show me what we did yesterday in my notes.", "I gotta write an essay about the cold war.",
              "Take a look at the login code and find the bug.", "I have never been that far north in my whole life."):
        assert not hands.for_the_screen(hands.heard(x), False, NEWS), x


def test_going_back_to_an_empty_tab_never_asks():
    from autogod_code import danger
    assert not danger._press("page tab", "Speed Dial")
    assert danger._press("button", "Dial 555 0100") and danger._press("link", "Speed Dial and pay")


def test_a_link_to_read_about_it_never_asks_and_the_thing_itself_does():
    from autogod_code import danger
    for x in ("What should I do if I forget a dose?", "git-reset[1]", "How do I delete my account?", "Taxes Learn about filing federal income tax and how to pay."):
        assert not danger._press("link", x), x
    for role, x in (("link", "Buy Tickets"), ("link", "Delete"), ("link", "Reset"), ("button", "How do I delete my account?"), ("button", "git-reset[1]"),
                    ("link", "Learn about Premium. Buy now"), ("link", "Pay your taxes"), ("link", "Ready? Delete account?"), ("link", "Log out")):
        assert danger._press(role, x), x


def test_the_first_step_is_not_all_of_it():
    C = hands.Cmd
    page = NEWS.replace("[61] link 'Sports'", "[61] button 'Transit \uf0d7'").replace("[33] button 'Movies'", "[33] button 'Back'")
    def kinds(n, said):
        return [c.kind for c in hands.checked([C("click", "", n)], said, page)]
    assert kinds(33, "My mom keeps bugging me about taxes, go find that section.") == ["click", "look"]
    assert kinds(33, "Go back to the last page.") == ["click"]
    assert kinds(61, "Show me the different train lines they got.") == ["click", "look"]
    out = hands.checked([C("open", "Spotify"), C("look", "x")], "Get me the sound page and settings.", page)
    assert out[0] == C("open", "Settings") and out[1].kind == "look"
    assert hands.checked([C("open", "Spotify")], "Open Spotify.", page)[0] == C("open", "Spotify")


def test_up_and_down_is_seen():
    C = hands.Cmd
    assert hands.way_of([C("scroll", "down", 3), C("look", "x")]) == "down" and hands.way_of([P("ctrl+home")]) == "up"
    assert hands.way_of([C("scroll", "down", 3), C("click", "", 5)]) == "" and hands.way_of([C("look", "x")]) == ""


def test_a_part_of_the_page_is_its_heading_and_not_the_link_to_it():
    C = hands.Cmd
    page = NEWS.replace("[33] button 'Movies'", "[33] further heading 'Pay'").replace("[61] link 'Sports'", "[61] link 'Pay'")
    assert hands.checked([C("click", "", 61)], "Show me the money part.", page)[0].n == 33
    assert hands.checked([C("click", "", 61)], "Click the pay link in that section.", page)[0].n == 61


def test_a_folder_named_by_its_path_is_found_by_its_name():
    from types import SimpleNamespace
    from autogod_code import mcp_link
    page = NEWS.replace("[33] button 'Movies'", "[33] list item '/home/user/Downloads'")
    link = SimpleNamespace(servers={"desktop": SimpleNamespace(page=page)})
    assert mcp_link.MCP.find(link, "desktop", "downloads") == (33, "")


def test_two_months_ahead_is_two_and_maps_is_not_the_browser():
    C = hands.Cmd
    page = NEWS.replace("[61] link 'Sports'", "[61] button 'Next Month'")
    out = hands.checked([C("click", "", 61), C("look", "x")], "Bring up the calendar and go like two months ahead.", page)
    assert out[:2] == [C("click", "", 61)] * 2 and [c.kind for c in out].count("click") == 2
    assert hands.checked([C("window", "minimize"), C("open", "Opera GX")], "Hide that, then pull up maps.", page)[-1] == C("open", "Maps")
    assert hands.checked([C("open", "Opera GX")], "Pull up my browser.", NEWS.replace("Opera GX", "Files"))[0] == C("open", "Opera GX")


def test_a_link_to_the_next_post_never_asks_and_posting_does():
    from autogod_code import danger
    assert not danger._press("link", "Next post in series: Chapter Overview") and not danger._press("link", "Latest posts")
    for role, x in (("button", "Next post"), ("link", "Post"), ("link", "Post a reply"), ("link", "Next post and buy now"), ("button", "Post comment")):
        assert danger._press(role, x), x
    page = "    Donate 10 dollars. Your card will be charged."
    assert not danger._confirm("link", "Next post in series: Chapter Overview", page)
    assert danger._confirm("button", "Next", page) and danger._confirm("link", "Next", page)


def test_leaning_back_is_still_him_and_the_television_is_not(tmp_path):
    import json
    from autogod_code import nearness
    f = tmp_path / "v.json"
    f.write_text(json.dumps({"m": -15.5}))
    n = nearness.Nearness("m", f)
    assert n.is_him(-28.0, True) and not n.is_him(-28.0, False)          # 12 under a loud evening
    assert not nearness.Nearness("new", f).is_him(-42.0, True)           # their level isn't known yet
    assert not n.is_him(-36.0, True) and not n.is_him(-50.0, True)       # clearly the room, whoever was here


def test_a_voice_taken_for_the_rooms_gets_no_card_for_the_ordinary(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    import asyncio
    from autogod_code import danger, tools
    from test_auto_desktop import _tools
    t, ask = _tools(tmp_path, monkeypatch)
    monkeypatch.setattr(tools, "_auto_log", lambda *a: None)
    t.room, t.ask = True, AsyncMock(return_value="no")
    for why in (danger._APP, danger._INPUT):
        assert asyncio.run(t._auto("mcp", "x", "", why, "k")) == "yes"
    assert not t.ask.called
    assert asyncio.run(t._auto("mcp", "x", "", "clicks Buy now: this may spend money", "k")) == "no" and t.ask.called
