"""Their other agents by voice: which sentence is about one, what is typed in, and never the wrong answer to a question."""
import asyncio
import json
import shutil
import subprocess
import time

import pytest

from autogod_code import crew
from autogod_code.crew import Session

ROWS = [Session("claude", "OpenAI Skydive", "working"), Session("claude", "YouTube stuff", "idle"), Session("codex", "Kids App Store tycoon game", "waiting")]


@pytest.mark.parametrize("said, yes", [
    ("yo go tell that openai skydive session to try this new idea", True), ("ask the youtube one if the render is done", True), ("how are my agents doing", True),
    ("start a new claude in the farm folder", True), ("what's skydive doing", True), ("tell all the claudes to commit their work", True), ("stop the tycoon game session", True), ("start a new sonnet in the family web project", True), ("tell all of them to use less memory", True),
    ("open youtube", False), ("what's the weather", False), ("play some music", False), ("go to claude.ai", False), ("scroll down", False), ("tell me a joke", False), ("make it full screen", False)])
def test_which_sentence_is_about_a_session(said, yes):
    assert crew.maybe(said, ROWS) == yes


def test_it_means_the_last_one_only_when_there_is_one():
    assert crew.maybe("also tell it to hurry up", [], "OpenAI Skydive") and not crew.maybe("also tell it to hurry up", [], "")


TRUST = """ Trust this folder?
 /home/x/try
 Files here can run code without asking. Learn more
 ❯ No, exit
   Yes, I trust this folder
 enter to confirm · esc to cancel"""
CODEX = """  Trust this folder?
› 1. Trust and continue
  2. Back to Agent Command Center
  enter continue · esc back"""
IDLE = """● pear
✻ Worked for 0s · done 1:44 PM
──────────
❯ 
──────────
  ⏵⏵ auto mode on (shift+tab to cycle)"""


RULE = "─" * 60
BOX = f"{RULE}\n❯ \n{RULE}\n  ⏵⏵ auto mode on"
PERMIT = f"""● Bash(rm -rf build)
{RULE}
 Bash command
   rm -rf build
 Do you want to proceed?
 ❯ 1. Yes
   2. Yes, and don't ask again for rm commands in
      /home/x/try
   3. No, and tell Claude what to do differently (esc)

 Esc to cancel · Tab to amend"""
LONG = "Which way?\n❯ 1. Short\n" + "\n".join(f"     words about it {i}" for i in range(30)) + "\n  2. Long\nEnter to select · Esc to cancel"


def test_what_a_terminal_shows():
    assert crew.state_of(TRUST) == crew.state_of(CODEX) == crew.state_of(PERMIT) == crew.state_of(LONG) == "waiting"
    assert crew.question(TRUST).rows == ("No, exit", "Yes, I trust this folder") and crew.question(TRUST).lit == 0
    assert crew.question(CODEX).rows == ("Trust and continue", "Back to Agent Command Center")
    q = crew.question(PERMIT)
    assert len(q.rows) == 3 and q.rows[0] == "Yes" and q.rows[2].startswith("No") and "rm -rf build" in q.asks and q.lit == 0
    assert crew.question(LONG).rows == ("Short", "Long")
    assert not any(crew.may_type("claude", x) for x in (TRUST, CODEX, PERMIT, LONG, "$ ", ""))


def test_words_on_the_screen_are_no_question():
    page = "● Do you want to commit these changes?\n❯ 1. Yes, delete\n  2. No\n" + BOX
    assert crew.question(page) is None and crew.state_of(page) == "idle" and crew.may_type("claude", page)
    assert crew.state_of("✻ Thinking… (12s · esc to interrupt)\n" + BOX) == "working" and crew.may_type("claude", "✻ Thinking… (12s · esc to interrupt)\n" + BOX)


def test_the_same_rows_under_another_command_are_another_question():
    assert not crew.question(PERMIT).same(crew.question(PERMIT.replace("rm -rf build", "rm -rf ~/work")))


@pytest.mark.parametrize("said, row, yes", [("yeah go ahead", "Yes", True), ("yes", "Yes, and don't ask again for rm commands in", False), ("yes and always allow that", "Yes, and don't ask again for rm commands in", True),
                                            ("no don't do that", "No, and tell Claude what to do differently (esc)", True), ("no", "Yes", False), ("tell it I like pears", "Yes", False), ("the short one", "Short", True),
                                            ("i'm not sure", "Yes", False), ("i can't allow that", "Yes", False), ("hold on is that ok", "Yes", False), ("ok what does it want", "Yes", False), ("what is it doing first", "Yes", False),
                                            ("yeah that's all", "Yes, allow all edits during this session", False), ("yes", "Yes, and use auto mode", False), ("sure", "Yes, and bypass permissions", False),
                                            ("don't delete the database", "Delete the database", False), ("yes tell the tycoon game yes", "Yes", True), ("sure go for it", "Yes", True), ("yeah let it", "Yes", True),
                                            ("stop asking me", "Yes, and don't ask again", False), ("bypass", "Yes, and don't ask again", False), ("you sure", "Yes", False), ("can you trust this", "Yes", False),
                                            ("ok so do it", "Yes", True), ("sure thing", "Yes", True), ("alright", "Yes", True), ("yeah go ahead", "Yes, and don’t ask again for: python3 -c", False), ("yeah go ahead", "Yes, and switch to auto mode", False), ("yep go ahead and do it for me", "Yes", True), ("yes and don't ask again", "Yes, and don't ask again", True)])
def test_only_his_own_words_pick(said, row, yes):
    assert crew.picks(said, row, "Tycoon game") == yes


def test_his_own_words_go_along():
    long = "yo tell the skydive session to try the new idea where the menu opens by itself when I look at it"
    assert crew.message("Try a menu that opens when I look at it.", long).startswith("Try a menu") and long in crew.message("Try a menu that opens when I look at it.", long)
    assert crew.message("Commit your work.", "tell it to commit") == "Commit your work." and crew.message("", long) == long


def test_a_start_line_holds_his_words_as_one_argument():
    argv = crew.start_argv("claude", "farm fix", "/tmp", '--help; rm -rf $HOME', "sonnet")
    i = argv.index("claude")
    assert argv[i:i + 7] == ["claude", "-n", "farm fix", "--model", "sonnet", "--", "--help; rm -rf $HOME"]
    assert crew.start_argv("claude", "x", "/tmp", "!rm the logs;")[-9] == "rm the logs\\;"


FAKE = """
import os, sys, termios, tty
out, mode = sys.argv[1], sys.argv[2]
rule = chr(0x2500) * 60
box = lambda x="": rule + "\\r\\n" + chr(0x276f) + " " + x.replace("\\n", "\\r\\n  ") + "\\r\\n" + rule + "\\r\\n  auto mode on"
ask = lambda cmd, lit: rule + "\\r\\n " + cmd + "\\r\\n Do you want to proceed?\\r\\n" + "\\r\\n".join((" " + chr(0x276f) if i == lit else "  ") + f" {i + 1}. {x}" for i, x in enumerate(("Yes", "No"))) + "\\r\\n\\r\\n Esc to cancel"
def draw(x): sys.stdout.write("\\x1b[2J\\x1b[H" + x); sys.stdout.flush()
tty.setraw(0); sys.stdout.write("\\x1b[?2004h")
typed, lit, asks = "delete the old " if mode == "draft" else "", 0, mode == "asks"
while True:
    draw(ask("rm -rf build", lit) if asks else box(typed))
    k = os.read(0, 4096).decode()
    if asks:
        if k in ("\\x1b[B", "\\x1bOB"): lit = 1
        elif k == "\\r": open(out, "a").write(f"ANSWER {lit}\\n"); asks = False
        continue
    if k.startswith("\\x1b[200~"):
        typed += k[6:].split("\\x1b[201~")[0].replace("\\r", "\\n")
        asks = mode == "late"
    elif set(k) == {"\\x15"}: typed = ""
    elif k == "\\r": open(out, "a").write(f"SENT {typed}\\n"); typed = ""
"""


@pytest.fixture
def pane(monkeypatch, tmp_path):
    """A stand-in for Claude Code in a real tmux of its own."""
    if not shutil.which("tmux"):
        pytest.skip("needs tmux")
    monkeypatch.setattr(crew, "SOCK", f"agtest{abs(hash(str(tmp_path)))}")
    monkeypatch.setitem(crew.RUNS, "claude", crew.re.compile(r"python[\d.]*"))
    (tmp_path / "f.py").write_text(FAKE)
    T, out = ["tmux", "-L", crew.SOCK], tmp_path / "out"
    out.write_text("")

    def up(mode):
        subprocess.run([*T, "-f", "/dev/null", "new-session", "-d", "-x", "100", "-y", "40", "python3", str(tmp_path / "f.py"), str(out), mode], check=True)
        time.sleep(0.5)
        i, pid = subprocess.run([*T, "list-panes", "-a", "-F", "#{pane_id} #{pane_pid}"], capture_output=True, text=True).stdout.split()
        return Session("claude", "x", pane=i, root=int(pid)), out
    yield up
    subprocess.run([*T, "kill-server"], capture_output=True)


def test_typed_and_sent(pane):
    s, out = pane("plain")
    assert asyncio.run(crew.send(s, "/exit try $HOME `ls` \"it\"; and\nthe second line\x1b[31m;")) == ""
    assert out.read_text() == "SENT exit try $HOME `ls` \"it\"; and\nthe second line[31m;\n"


def test_no_enter_on_a_question_that_came_up_while_typing(pane):
    s, out = pane("late")
    assert "asked" in asyncio.run(crew.send(s, "hello")) and out.read_text() == ""


def test_what_he_typed_himself_is_never_sent_along(pane):
    s, out = pane("draft")
    assert "half typed" in asyncio.run(crew.send(s, "add a readme")) and out.read_text() == ""
    crew.LEFT[s.pane] = "delete the old "              # but words of ours that got stuck make room
    assert asyncio.run(crew.send(s, "add a readme")) == "" and out.read_text() == "SENT add a readme\n"


def test_a_suggestion_in_the_box_is_no_draft():
    box = lambda x: f"{RULE}\n❯ {x}\n{RULE}\n  auto mode on"       # noqa: E731
    assert crew.draft("claude", box("\x1b[7mT\x1b[0m\x1b[2mry \"fix the tests\"\x1b[0m")) == "" == crew.draft("claude", box(""))
    assert crew.draft("claude", box("\x1b[39mfix the tests\n  and this")) == "fix the tests and this"


def test_the_question_he_heard_and_no_other(pane):
    s, out = pane("asks")

    async def go():
        q = await crew.asked(s)
        other = q._replace(asks=q.asks.replace("build", "~/work"))
        return await crew.send(s, "hi"), await crew.choose(s, other, 0), await crew.choose(s, q, 1)
    sent, wrong, right = asyncio.run(go())
    assert "waiting" in sent and "something else" in wrong and right == "" and out.read_text() == "ANSWER 1\n"


def test_never_into_a_shell_or_another_pane(pane, monkeypatch):
    s, out = pane("plain")
    monkeypatch.setitem(crew.RUNS, "claude", crew.re.compile("claude"))
    assert "isn't running" in asyncio.run(crew.send(s, "touch x"))
    monkeypatch.setitem(crew.RUNS, "claude", crew.re.compile(r"python[\d.]*"))
    s.root += 1
    assert "isn't running" in asyncio.run(crew.send(s, "touch x")) and out.read_text() == ""


def test_only_the_shape_it_was_asked_for_is_read():
    assert crew.read_json('<think>{"do":"stop"}</think>{"do":"send","to":[1]}') == {"do": "send", "to": [1]} and crew.read_json("no") == {}
    assert json.dumps(crew.PICK) and json.dumps(crew.WROTE)


@pytest.mark.parametrize("said, i, yes", [("tell the banana session to quit", 1, False), ("tell the open AI sky dive session to stop", 0, True), ("is the you tube one done", 1, True), ("stop the codex", 2, True),
                                          ("tell the tycoon game yes", 2, True), ("stop the weather agent", 0, False), ("stop claude", 0, False),
                                          ("tell the banana one to ship it", 0, False)])
def test_the_one_he_named_or_none(said, i, yes):
    assert crew.sure(said, [ROWS[i]], ROWS) == yes


def test_it_is_the_last_one():
    assert crew.sure("tell it to stop", [ROWS[0]], ROWS, "OpenAI Skydive") and not crew.sure("tell it to stop", [ROWS[0]], ROWS, "")
    assert crew.sure("tell all of them to stop", ROWS, ROWS) and not crew.sure("tell the banana claude to quit", ROWS[:2], ROWS)


def test_did_it_work_is_about_the_last_one_for_a_while():
    assert crew.maybe("did it work", ROWS, "OpenAI Skydive") and crew.maybe("so what did it say", ROWS, "OpenAI Skydive")
    assert not crew.maybe("did it work", ROWS, "") and not crew.maybe("play it", ROWS, "OpenAI Skydive")


def test_a_box_drawn_inside_a_command_is_no_box():
    ask = PERMIT.replace("   rm -rf build", f"   echo\n   {RULE}\n   > quoted\n   {RULE}\n   rm -rf build")
    assert not crew.may_type("claude", ask) and "echo" in crew.question(ask).asks


def test_he_hears_the_command_itself():
    ask = lambda cmd: " ".join(crew.ask_line("Skydive", crew.question(PERMIT.replace("   rm -rf build", "   " + cmd))))       # noqa: E731
    assert ask("rm -rf build/*") == "Skydive asks. Bash command rm dash rf build slash star Do you want to proceed? Yes or no?"
    assert "home slash work slash dot" in ask("rm -rf ~/work/.") and "Should I show the date" in ask("rm -rf x; echo 'Should I show the date?'") and "rm dash rf x then echo" in ask("rm -rf x; echo 'Should I show the date?'")
    long = PERMIT.replace("   rm -rf build", "   echo " + "very " * 80 + "&& rm -rf ~")
    assert crew.ask_line("X", crew.question(long))[-1] == crew.READ_IT and "and then rm dash rf home" in " ".join(crew.ask_line("X", crew.question(long), "", True))
    assert "find dot not dash name keep" in ask("find . ! -name keep -delete")
    assert " ".join(crew.ask_line("X", crew.question(LONG))) == "X asks. Which way? Short, or Long?"


def test_colours_of_what_he_typed():
    box = lambda x: f"{RULE}\n❯ {x}\n{RULE}\n  auto mode on"       # noqa: E731
    assert crew.draft("claude", box("\x1b[38;2;200;2;90mhello there\x1b[0m")) == "hello there" == crew.draft("claude", box("\x1b[38;5;2mhello there"))
    assert crew.draft("claude", box("\x1b[2;38;2;200;200;90mhello there\x1b[0m")) == ""


@pytest.mark.parametrize("said, to, yes", [("tell the banana one to check every file", (0, 1), False), ("tell all of them to check it", (0, 1), True), ("tell both sessions to stop", (0, 1), True),
                                           ("tell everybody to commit", (0, 1, 2), True), ("tell the skydive one and the you tube one to commit", (0, 1), True)])
def test_every_is_of_the_sessions(said, to, yes):
    assert crew.sure(said, [ROWS[i] for i in to], ROWS) == yes


def test_two_that_fit_as_well_are_asked_about():
    two = [Session("claude", "Tycoon game"), Session("claude", "Snake game")]
    assert not crew.sure("stop the game one", [two[0]], two) and crew.sure("stop the snake game", [two[1]], two)


def test_autogod_at_work():
    bar = "┏━ X ━━━━━━━━━━━━━━┓\n┃ ▶              ┃\n┗━━━━━━━━━━━━━━━━┛"
    assert crew.state_of("  ⣀⣤⣶⣿⣶⣤ running the tests  12s\n" + bar) == "working" and crew.state_of("  ⣀⣀⣀⣀⣀⣀ Done 1m 5s\n" + bar) == "idle"
    tube = [Session("claude", "YouTube stuff", folder="/x/tube"), Session("claude", "YouTube Shorts", folder="/x/tube"), Session("claude", "Farm bug", folder="/x/farm"), Session("codex", "Weather", folder="/x/farm")]
    assert crew.sure("tell youtube stuff to stop", [tube[0]], tube) and not crew.sure("tell the youtube one to stop", [tube[0]], tube)
    assert not crew.sure("tell the tube one to stop", [tube[0]], tube) and crew.sure("stop the weather one", [tube[3]], tube)


def test_a_yes_goes_to_the_question_he_heard_last(monkeypatch):
    """The whole way: it asks, they hear it, "yeah go ahead". Nothing before it was read out, nothing after something else was said."""
    import types

    from autogod_code.ui import crewing
    out, chose, s = [], [], Session("claude", "Tycoon game", "waiting", pane="%1", folder="/x/game")
    q = crew.question(PERMIT)
    talk = types.SimpleNamespace(speaking=False, heard=lambda: " ".join(out), recent=lambda: " ".join(out))
    dup = types.SimpleNamespace(hears=False, talk=talk, asking=lambda: False, say=out.append, _speak=out.append)
    lane = types.SimpleNamespace(app=types.SimpleNamespace(_duplex=lambda: dup, chat_note=lambda x: None, busy=False), _hands_seat=lambda: None, forget=lambda: None, _finish=lambda *a, **k: None)
    boss = crewing.Boss(lane)

    async def rows():
        return [s]

    async def asked(_):
        return q

    async def choose(_, seen, n):
        chose.append((seen.same(q), n))
        return ""
    monkeypatch.setattr(crew, "sessions", rows)
    monkeypatch.setattr(crew, "asked", asked)
    monkeypatch.setattr(crew, "choose", choose)
    monkeypatch.setattr(boss, "_watch", lambda s: None)
    lane._hands_seat = lambda: ("seat", "model")

    async def go():
        assert not await boss.take("yeah go ahead") and not chose
        await boss._tell(s, "x", q, crew.ask_line("Tycoon game", q))
        await asyncio.sleep(0.15)
        assert boss.awaits() == "Tycoon game"
        out.append("Something else.")
        assert not await boss.take("yeah go ahead") and not chose
        out.pop()
        for x in ("stop the video", "never mind open youtube", "okay so", "don't pause it"):
            await boss._tell(s, "x", q, crew.ask_line("Tycoon game", q))
            await asyncio.sleep(0.15)
            assert not await boss.take(x) and not chose, x
            assert not await boss.take("yeah") and not chose          # something else came between
        await boss._tell(s, "x", q, crew.ask_line("Tycoon game", q))
        await asyncio.sleep(0.15)
        assert await boss.take("yeah go ahead") and chose == [(True, 0)] and not boss.awaits()
        long = crew.question(PERMIT.replace("   rm -rf build", "   echo " + "very " * 80))
        chose.clear()
        await boss._tell(s, "x", long, crew.ask_line("Tycoon game", long))
        await asyncio.sleep(0.15)
        assert boss.awaits() and not boss.asked.get("Tycoon game")
        out.append("Want me to send it?")              # AUTOGOD's own question: the yes is to that
        assert not await boss.take("yes") and not chose
        boss.asked["Tycoon game"] = (crew.question(LONG)._replace(rows=("Postgres", "SQLite", "Keep the clips")), 0.0)
        assert [boss._answers(x, "Tycoon game") for x in ("keep scrolling", "i hate postgres", "is sqlite faster", "postgres", "use the sqlite one", "keep the clips")] == [False, False, False, True, True, True]
        boss.close()
    asyncio.run(go())


def test_only_the_result_is_said():
    assert crew.result('The agent wrote a two-line poem about a pear: "Pear, you are sweet." It\'s now idle and waiting for the next prompt.') == '"Pear, you are sweet."'
    for x in ("I am waiting for your input before dropping the old table.", "The idle timeout bug is still there.", "Nothing is pending except the password you need to set."):
        assert crew.result("Done with it. " + x).endswith(x)
    assert crew.result("The build failed on line 12. It needs your key.") == "The build failed on line 12. It needs your key."


def test_a_closed_window_ends_its_own_session_and_no_other():
    tail = crew.start_argv("claude", "x", "/tmp")
    assert tail[-4:] == [";", "set-option", "destroy-unattached", "on"] and "client-detached" not in crew.CONF      # the hook ended whichever it liked


def test_an_answer_that_never_starts_is_asked_again():
    from autogod_code.ui import lane
    n = []

    async def ask():
        n.append(1)
        if len(n) == 1:
            await asyncio.sleep(5)
        yield {"a": 1}
        yield {"a": 2}

    async def go():
        return [x async for x in lane._starts(ask, 0.1)]
    assert asyncio.run(go()) == [{"a": 1}, {"a": 2}] and len(n) == 2


def test_a_session_whose_window_did_not_open(tmp_path, monkeypatch):
    import shutil, subprocess, time
    if not shutil.which("tmux"):
        return
    fake = tmp_path / "claude"
    fake.write_text("#!/bin/sh\necho \"got $*\"\nexec cat\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{__import__('os').environ['PATH']}")
    monkeypatch.setattr(crew, "SOCK", "agtestunseen")
    try:
        assert crew.start_unseen("claude", "pear poem", str(tmp_path), "say hi; ok;")
        time.sleep(1)
        out = subprocess.run(["tmux", "-L", "agtestunseen", "capture-pane", "-p", "-t", "pear_poem"], capture_output=True, text=True).stdout
        assert "got -n pear poem -- say hi; ok;" in out
        assert not crew.start_unseen("claude", "pear poem", str(tmp_path))          # the window came up after all: no second one
    finally:
        subprocess.run(["tmux", "-L", "agtestunseen", "kill-server"], capture_output=True)


def test_autogods_smoke_is_no_draft():
    top, foot = "$~ \x1b[31m┏━ STRATA ━━━━━━┓\x1b[0m  &", "$$ ┗━━━━━ ctx - ━┛ +"
    row = lambda x: f"%::&+ \x1b[31m┃\x1b[0m {x} \x1b[31m┃\x1b[0m    *"      # noqa: E731
    assert crew.draft("autogod", "\n".join([top, row("▶         "), foot, "$$%  git: master ;"])) == ""
    assert crew.draft("autogod", "\n".join([top, row("▶ hello you"), row("  and more "), foot])) == "hello you and more"


def test_codex_starts_ready_and_its_long_question_is_told_by_what_it_asks():
    assert "check_for_update_on_startup=false" in crew.start_argv("codex", "x", "/tmp")
    q = crew.Question("Folder access /home/x/y Note: You're in a subdirectory of a Git project. Trusting will apply to the repository root: /home/x Trust this folder? "
                      "Codex can read, edit, and run files here, subject to your permission settings. " + "Folder settings can run code. " * 12, ("Trust and continue", "Quit"), 0)
    line = crew.ask_line("Small sum", q)
    assert line[0].endswith("It comes down to: Trust this folder?") and line[1] == crew.READ_IT
