"""Markdown to Telegram HTML for phone mode (replies looked messy on their phone).

The model writes markdown; Telegram shows it raw unless it's sent as HTML. Telegram's HTML is small: <b> <i> <code>
<pre> <a>. Tables have no HTML form there, so they go into <pre> (monospace keeps the columns lined up). Everything
else is escaped. When Telegram still refuses a message, the caller sends plain() instead.
"""
from __future__ import annotations

import html
import re

_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_ITALIC = re.compile(r"(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])")
_HEADING = re.compile(r"^#{1,6}\s+(.*)$")
_BULLET = re.compile(r"^(\s*)[-*+]\s+")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def _inline(line: str) -> str:
    """One line of prose: code spans are cut out first so nothing inside them is touched."""
    out, last = [], 0
    for m in _INLINE_CODE.finditer(line):
        out.append(_prose(line[last:m.start()]))
        out.append(f"<code>{html.escape(m.group(1), quote=False)}</code>")
        last = m.end()
    out.append(_prose(line[last:]))
    return "".join(out)


def _prose(s: str) -> str:
    links = []

    def keep(m):
        links.append(f'<a href="{html.escape(m.group(2))}">{html.escape(m.group(1), quote=False)}</a>')
        return f"\x00{len(links) - 1}\x00"

    s = _LINK.sub(keep, s)
    s = html.escape(s, quote=False)
    s = _BOLD.sub(lambda m: f"<b>{m.group(1) or m.group(2)}</b>", s)
    s = _ITALIC.sub(r"<i>\1</i>", s)
    return re.sub(r"\x00(\d+)\x00", lambda m: links[int(m.group(1))], s)


def to_html(md: str) -> str:
    out, i = [], 0
    lines = md.split("\n")
    while i < len(lines):
        line = lines[i]
        if line.lstrip().startswith("```"):
            body, i = [], i + 1
            while i < len(lines) and not lines[i].lstrip().startswith("```"):
                body.append(lines[i])
                i += 1
            out.append("<pre>" + html.escape("\n".join(body), quote=False) + "</pre>")
            i += 1
            continue
        if line.lstrip().startswith("|"):
            rows = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                if not _TABLE_RULE.match(lines[i]):
                    rows.append([_strip_marks(c.strip()) for c in lines[i].strip().strip("|").split("|")])
                i += 1
            if not rows:
                continue
            widths = [max(len(r[c]) if c < len(r) else 0 for r in rows) for c in range(max(map(len, rows)))]
            text = "\n".join("  ".join((r[c] if c < len(r) else "").ljust(widths[c]) for c in range(len(widths))).rstrip()
                             for r in rows)
            out.append("<pre>" + html.escape(text, quote=False) + "</pre>")
            continue
        h = _HEADING.match(line)
        if h:
            out.append(f"<b>{_inline(h.group(1))}</b>")
        else:
            out.append(_inline(_BULLET.sub(lambda m: m.group(1) + "• ", line)))
        i += 1
    return "\n".join(out)


def _strip_marks(s: str) -> str:
    s = _BOLD.sub(lambda m: m.group(1) or m.group(2), s)
    return _INLINE_CODE.sub(r"\1", s)


def plain(md: str) -> str:
    """The fallback: markdown marks taken out, nothing else changed."""
    s = re.sub(r"^```.*$", "", md, flags=re.MULTILINE)
    s = _LINK.sub(r"\1 (\2)", s)
    s = re.sub(r"^#{1,6}\s+", "", s, flags=re.MULTILINE)
    s = re.sub(r"^(\s*)[-*+]\s+", r"\1• ", s, flags=re.MULTILINE)
    return _strip_marks(s)
