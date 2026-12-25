"""Markdown to Telegram HTML (phone mode)."""
from autogod_code.tgfmt import plain, to_html


def test_inline():
    assert to_html("**done**, see `a<b>` and [docs](https://x.io/a?b=1&c=2)") == \
        '<b>done</b>, see <code>a&lt;b&gt;</code> and <a href="https://x.io/a?b=1&amp;c=2">docs</a>'


def test_code_inside_bold_untouched():
    assert to_html("`**not bold**`") == "<code>**not bold**</code>"


def test_headings_bullets_and_escaping():
    assert to_html("## Plan\n- one & two\n* three") == "<b>Plan</b>\n• one &amp; two\n• three"


def test_fence():
    assert to_html("```py\nif a < b:\n    pass\n```") == "<pre>if a &lt; b:\n    pass</pre>"


def test_table_goes_monospace():
    out = to_html("| Box | Temp |\n|---|---|\n| **atlas** | 61 |")
    assert out == "<pre>Box    Temp\natlas  61</pre>"


def test_snake_case_is_not_italic():
    assert to_html("run my_tool_name now") == "run my_tool_name now"
    assert to_html("a *real* one") == "a <i>real</i> one"


def test_plain():
    assert plain("## Hi\n- **a** [b](https://c.d)") == "Hi\n• a b (https://c.d)"
