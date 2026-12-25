"""Hide secret-shaped strings in text before a cloud model sees it (tool output only; files are never changed).
Plain regexes, no entropy guessing: a git hash or a sha256 sum is not a secret and stays."""
from __future__ import annotations

import re

MARKER = "[secret hidden]"
NOTE = f"\n[note] {MARKER}: a secret in this output was hidden before you saw it. The file or source itself is unchanged."

_NAME = r"[A-Za-z0-9_.-]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|PRIVATE_KEY|ACCESS_KEY)[A-Za-z0-9_.-]*"
_PW_NAME = r"[A-Za-z0-9_.-]*(?:PASSWORD|PASSWD|PASSPHRASE)[A-Za-z0-9_.-]*"
# An unquoted value that is code, not a secret: a call or subscript (os.environ["X"], getpass()) or a lower-case
# dotted name (config.api_key, self.token). Case-sensitive on purpose, so a mixed-case JWT still counts as a secret.
_NOT_CODE = r"(?-i:(?![A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*[ \t]*[\[(])(?![a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)+(?![\w.\-/+=])))"
# a password field holding a type, a flag or nothing: password: str, password_required: true
_NOT_WORD = r"(?!(?:true|false|null|none|nil|yes|no|str|bytes|int|bool|any|optional)\b)"

# (pattern, replacement); a group in the replacement keeps what must stay readable (the name, the word Bearer)
_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\Z)",
                re.S), MARKER),
    (re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}"), MARKER),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})"), MARKER),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), MARKER),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), MARKER),
    (re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"), MARKER),
    (re.compile(r"(?i)(\bBearer[ \t]+)(?!\[secret)[A-Za-z0-9._~+/=-]{8,}"), r"\1" + MARKER),
    (re.compile(r"(?i)(\bAuthorization[ \t]*[:=][ \t]*(?:Basic|Token)[ \t]+)[A-Za-z0-9._~+/=-]{8,}"), r"\1" + MARKER),
    # a password is a secret at any length (hunter2): quoted 1+ characters, unquoted 3+ that isn't code or a type/flag word
    (re.compile(r"(?i)(\b" + _PW_NAME + r"[\"']?[ \t]*[:=][ \t]*)(?!\[secret hidden\])(?:\"[^\"\r\n]+\"|'[^'\r\n]+'|"
                + _NOT_CODE + _NOT_WORD + r"[^\s\"',;()\[\]]{3,})"), r"\1" + MARKER),
    # NAME=value, NAME: value, "NAME": "value" (8+ characters, so max_tokens: 4096 stays); the value is the rest of an unquoted word or a quoted string
    (re.compile(r"(?i)(\b" + _NAME + r"[\"']?[ \t]*[:=][ \t]*)(?!\[secret hidden\])(?:\"[^\"\r\n]{8,}\"|'[^'\r\n]{8,}'|"
                + _NOT_CODE + r"[^\s\"',;]{8,})"), r"\1" + MARKER),
]


def hide(text: str) -> tuple[str, int]:
    """(text with secrets replaced by MARKER, how many were replaced)."""
    if not text:
        return text, 0
    total = 0
    for rx, repl in _RULES:
        text, n = rx.subn(lambda m, r=repl: m.expand(r), text)
        total += n
    return text, total
