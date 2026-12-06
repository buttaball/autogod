"""Exit 1 from a search or compare is not a failure; invisible characters never reach the model."""
from autogod_code.messages import scrub_invisible
from autogod_code.tools import _no_match


def test_search_and_compare_exit_1_is_no_match():
    for cmd in ("grep -rn foo src", "rg foo", "cat a | grep foo", "cd x && git diff --stat", "git --no-pager grep x",
                "LC_ALL=C grep x f", "/usr/bin/diff a b", r"C:\tools\rg.exe x", "find . -name '*.py'", "[ -f x ]"):
        assert _no_match(cmd, 1), cmd


def test_other_exit_codes_and_commands_still_fail():
    assert not _no_match("grep foo", 2)                 # 2 is a real grep error
    assert not _no_match("grep foo", 0)
    assert not _no_match("grep foo | wc -l", 1)         # wc set the code
    assert not _no_match("grep foo || exit 1", 1)
    assert not _no_match("python -m pytest", 1)
    assert not _no_match("git push", 1)
    assert not _no_match("git -C . diff", 1)            # unsure which word is the subcommand: stay strict
    assert not _no_match("", 1)


def test_scrub_invisible():
    zw, tag, rlo = chr(0x200B), chr(0xE0041), chr(0x202E)
    text, n = scrub_invisible(f"fix{zw} the{rlo} bug{tag}{tag}")
    assert (text, n) == ("fix the bug", 4)
    family = "\U0001F468\u200d\U0001F469"               # the joiner inside an emoji stays
    assert scrub_invisible(family) == (family, 0)
