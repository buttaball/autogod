"""The one permission: what needs the user's yes. No modes and nothing on screen; everything else just runs.

It asks only when an action can't be undone, leaves the box or reaches people, spends money, or breaks a machine
rule. Each check returns the reason in plain words ("" = run it). The file tools ask about secret files and writes
outside the project in tools.py; a shell command gets the same two checks here (command() reads the paths out of the
command line). Blocked folders are refused by policy.command_blocked before this runs. Rules, never a model: a judge
would cost seconds on every command.
"""
from __future__ import annotations

import fnmatch
import functools
import glob
import itertools
import os
import re
import shlex
import socket
import subprocess
import tempfile
from pathlib import Path

from . import policy as pol
from .site import GAMING_HOST, LOWLEVEL_WHY, OWN_SSH_ALIASES

# -- commands ------------------------------------------------------------------------------------------------------

_I = re.IGNORECASE
# git and its own options before the subcommand (git -C dir, --git-dir=x, --no-pager, -P), so `git -C . reset --hard`
# and `git --no-pager push --force` meet the same rules as the plain forms
_G = (r"\bgit(?:\.exe)?(?:\s+(?:-[Cc]\s+\S+|--(?:git-dir|work-tree|namespace|exec-path|config-env|super-prefix)"
      r"(?:=\S+|\s+\S+)|-[-\w]+))*\s+")


def _ab(word: str, least: int) -> str:
    """--word and every abbreviation git accepts for it, down to `least` letters (git reset --har is --hard)."""
    tail = "".join(f"(?:{c}" for c in word[least:]) + ")?" * (len(word) - least)
    return rf"--{word[:least]}{tail}(?![\w-])"


_INTERP = (r"(?:python[\d.]*|py|pypy3?|ipython3?|node|nodejs|deno|bun|ruby|perl|php|lua|rscript|osascript|tclsh"
           r"|(?:ba|z|da|k)?sh|fish|pwsh|powershell)")
# (pattern, reason): checked in order on the whole command, first hit wins
_RULES: list[tuple[re.Pattern, str]] = [(re.compile(p, _I | re.M), why) for p, why in [
    (r"\b(wrmsr|rdmsr|flashrom|fwupdmgr|sensors-detect|i2cset|isaset|superiotool)\b",
     LOWLEVEL_WHY),
    (r"\bnvidia-smi\b.*\s(-pl|--power-limit|-lgc|--lock-gpu-clocks|-ac|--applications-clocks|-pm)\b",
     "this changes a GPU's power or clocks"),
    (r"\breg(\.exe)?\s+(add|delete|import|load|unload|restore|copy)\b|\bregedit\b"
     r"|(set|new|remove|rename)-item(property)?\b.*\b(hk(lm|cu|cr|u|cc)\b|registry::)",
     "this writes the Windows registry"),
    (r"\b(mkfs(\.\w+)?|diskpart|wipefs|sgdisk|parted|fdisk)\b|\bformat(\.com)?\s+[a-z]:|\bdd\b.*\bof=",
     "this rewrites a disk"),
    (r"\b(shutdown|reboot|poweroff|halt|stop-computer|restart-computer)\b", "this shuts down or restarts a machine"),
    (r"\bkill\s+(-\S+\s+)*-1\b|\b(pkill|killall)\s+(-\S+\s+)*-u\b", "this stops every program you run on this machine"),
    (r"\b(pct|qm)\s+destroy\b|\bzfs\s+destroy\b|\blvremove\b"
     r"|\bdocker\s+(rm|rmi|volume\s+rm|(system|container|image|volume)\s+prune)\b|\bdocker[- ]compose\b.*\bdown\b.*\s-v\b"
     r"|\bdrop\s+(table|database|schema)\b|\btruncate\s+table\b|\bdelete\s+from\b",
     "this destroys a container, volume or database"),
    (r"\b(apt|apt-get|dnf|yum)\s+(remove|purge|autoremove)\b|\bpacman\s+-R|\b(winget|choco|scoop|brew)\s+uninstall\b"
     r"|\b(pip3?|pipx)\s+uninstall\b|\bpython[\d.]*(\.exe)?\s+-m\s+pip\s+uninstall\b|\buv\s+(pip\s+uninstall|tool\s+uninstall)\b"
     r"|\b(conda|mamba)\s+(remove|uninstall)\b|\bcargo\s+uninstall\b|\b(npm|pnpm|yarn)\s+(uninstall|remove|rm)\b.*\s(-g|--global)\b",
     "this uninstalls software"),
    (_G + r"push\b.*(\s(?-i:-\w*f\w*)|\s--force\S*|\s" + _ab("mirror", 2) + r")(?=\s|$)|" + _G + r"push\b.*\s\+\S",
     "this force-pushes: it overwrites history on the remote"),
    (_G + r"push\b.*(\s" + _ab("delete", 2) + r"|\s(?-i:-[a-zA-Z]*d)(?=\s|$)|\s" + _ab("prune", 3) + r"|\s:\S)",
     "this deletes a branch on the remote"),
    (_G + r"reset\b.*\s" + _ab("hard", 1), "this throws away uncommitted changes"),
    (_G + r"clean\b.*\s(-\w*f|" + _ab("force", 1) + ")", "this deletes untracked files git can't bring back"),
    (_G + r"rm\b.*\s(-\w*f\w*|" + _ab("force", 1) + r")(\s|$)", "this deletes files and throws away their uncommitted changes"),
    (_G + r"(checkout|switch)\b.*(\s(-f|" + _ab("force", 1) + "|" + _ab("discard-changes", 2) + r")(\s|$)|\s--(\s|$))"
     r"|" + _G + r"checkout\s+\.(\s|$)|" + _G + r"restore\b(?!.*\s" + _ab("staged", 3) + r")|" + _G + r"restore\b.*(\s"
     + _ab("worktree", 1) + r"|\s(?-i:-\w*W))|" + _G + r"worktree\s+remove\b.*\s(-\w*f|" + _ab("force", 1) + ")",
     "this throws away uncommitted changes"),
    (_G + r"branch\b.*\s(?-i:-[a-zA-Z]*D)|" + _G + r"branch\b(?=.*\s(?:(?-i:-[a-zA-Z]*d[a-zA-Z]*)|" + _ab("delete", 2)
     + r")(?:\s|$))(?=.*\s(?:(?-i:-[a-zA-Z]*f[a-zA-Z]*)|" + _ab("force", 1) + r")(?:\s|$))",
     "this deletes a branch that may not be merged"),
    (_G + r"stash\s+(drop|clear)\b", "this deletes stashed work"),
    (_G + r"(filter-branch|filter-repo|update-ref\s+-d|reflog\s+(expire|delete)|gc\b.*--prune=now)",
     "this rewrites or permanently deletes git history"),
    (r"\|\s*(sudo\s+)?(ba|z|da)?sh\b|\b(iex|invoke-expression)\b.*\b(iwr|irm|invoke-webrequest|invoke-restmethod|downloadstring)\b"
     r"|(<\(|\$\(|`)\s*(curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod)\b",     # bash <(curl ..), eval "$(curl ..)"
     "this runs code downloaded from the internet"),
    # an interpreter (or source / .) reading its program from a process substitution: the code only exists at run time
    (r"(?:^|[;&|(]\s*|\bsudo\s+)(?:\S*/)?(?:" + _INTERP + r"|source|\.)(?:\.exe)?\s+(?:-\S+\s+)*<\(",
     "this runs code that is only built when it runs"),
    # one-shot git settings (-c, --config-env, GIT_CONFIG_* and the GIT_* program variables) and clone/init templates
    (r"\bgit(?:\.exe)?(?:\s+(?:(?-i:-C)\s+\S+|--[\w-]+(?:=\S+)?|-[A-Za-z]))*?\s+(?-i:-c)\s+\S|\bgit\b.*\s--config-env\b"
     r"|" + _G + r"(clone|submodule\s+add)\b.*\s(?:(?-i:-c)|--config)(?:\s|=)|" + _G + r"(clone|init)\b.*\s--template\b"
     r"|\bGIT_(?:CONFIG_(?:PARAMETERS|COUNT|KEY_\d+|GLOBAL|SYSTEM)|SSH_COMMAND|SSH|EXTERNAL_DIFF|ASKPASS|PROXY_COMMAND"
     r"|TEMPLATE_DIR|EXEC_PATH|(?:SEQUENCE_)?EDITOR(?!=(?:true|:|cat)(?:\s|$)))=",
     "this changes a git setting that can run other programs (hooks, pager, ssh command)"),
    (r"\b(find|fd|fdfind)\b.*\s-(exec|execdir|ok|okdir|x|X|-exec|-exec-batch)\s+(?!(cat|grep|egrep|rg|head|tail|wc|ls|stat"
     r"|file|echo|printf|md5sum|sha\d*sum|basename|dirname|realpath|du)\b)",
     "this runs a command on every file find matches"),
    (r"\bsetx\b|\bschtasks(\.exe)?\s+/(create|delete|change)\b|\bsc(\.exe)?\s+(stop|delete|create|config)\b"
     r"|\bnet(\.exe)?\s+(stop|user|localgroup)\b|\bnetsh\b|\bbcdedit\b|\bcrontab\b(?![^;&|\n]*\s-l\b)",
     "this changes system settings, services or users"),
    (r"\b(npm|pnpm|yarn|pip3?|conda|mamba|poetry|uv|gem|bundle|composer)\s+config\s+(set|--set|add|--add|edit|-e|delete"
     r"|unset|--remove|rm|--append|--prepend)\b|\bpython[\d.]*(\.exe)?\s+-m\s+pip\s+config\s+(set|edit|unset)\b",
     "this changes a tool's settings for your whole account (registry, index, scripts)"),
    (r"\bgh\s+[\w-]+\s+(create|merge|comment|delete|edit|close|review|upload|fork|rename|reopen|ready|transfer|lock"
     r"|unlock|pin|unpin|set|add|remove|rerun|cancel|enable|disable|archive|unarchive|sync|run|deploy|update-branch"
     r"|develop|revert|import)(?![\w-])"
     r"|\bgh\s+api\b.*(\s(-X\s*|--method[=\s]+)(POST|PUT|PATCH|DELETE)\b|\s(-f|-F|--field|--raw-field|--input)\s)",
     "this posts to GitHub"),
    (r"\b(npm|pnpm|yarn)\s+publish\b|\btwine\s+upload\b|\bcargo\s+publish\b|\bdocker\s+push\b|\bgh\s+release\b",
     "this publishes a package or image"),
    (r"\b(sendmail|mailx?)\s|\bsend-mailmessage\b|" + _G + r"(send-email|imap-send)\b", "this sends an email"),
    (r"\brsync\b.*\s--delete", "rsync --delete removes files at the destination"),
    # credential stores: what they print goes straight to the model
    (_G + r"credential(?:-\w+)?\s+(fill|get)\b|\bgh\s+auth\s+(token\b|status\b.*\s(-t|--show-token)\b)"
     r"|(?:^|[;&|(]\s*)pass\s+(show|otp|-c)\b|(?:^|[;&|(]\s*)pass\s+(?!(ls|list|find|search|init|git|insert|generate|edit|rm"
     r"|mv|cp|grep|help|version)\b)[\w@./-]+\s*(?:$|[;&|)])|\bsecret-tool\s+(lookup|search)\b"
     r"|\bsecurity\s+(find-(generic|internet)-password\b.*\s-[wg]\b|dump-keychain\b)|\bbw\s+(get|export|unlock|list\s+items)\b"
     r"|\bop\s+(read|inject|run|item\s+get|document\s+get)\b|\baws\s+configure\s+(get|export-credentials)\b"
     r"|\baws\s+sts\s+get-session-token\b|\bgcloud\s+auth\s+(application-default\s+)?print-(access|identity)-token\b"
     r"|\baz\s+account\s+get-access-token\b|\bkubectl\s+config\s+view\b.*--raw|\bkubectl\s+get\s+secrets?\b.*\s-o"
     r"|\bdocker-credential-\w+\s+(get|list)\b|\bvault\s+(read|kv\s+get)\b|\bkeyring\s+get\b"
     r"|\bgpg2?\b.*\s(--export-secret-(sub)?keys|-d|--decrypt)\b",
     "this prints a stored password or token, which would reach the model"),
    # cloud resources and deploys: they spend money, delete data or put something in front of people
    (r"\baws\s+[\w-]+\s+(create|delete|run|terminate|put|update|modify|start|stop|reboot|attach|detach|authorize|revoke"
     r"|deregister|register|publish|invoke|deploy|remove|reset|restore|associate|disassociate|import|copy|request"
     r"|purchase|allocate|release|cancel|send|set|tag|untag)-?[\w-]*\b|\baws\s+s3\s+(rm|rb|mv)\b"
     r"|\bgsutil\s+(-\S+\s+)*(rm|rb|mv)\b|\bgcloud\b.*\s(create|delete|deploy|update|set-iam-policy|add-iam-policy-binding"
     r"|resize|reset)\b|\bgcloud\s+storage\s+(rm|mv)\b|\baz\b.*\s(create|delete|update|start|stop|restart|deploy|purge)\b"
     r"|\b(terraform|tofu)\s+(apply|destroy|import|taint|state\s+(rm|mv|push))\b|\bpulumi\s+(up|destroy|import)\b"
     r"|\bkubectl\b.*\s(delete|apply|create|replace|patch|scale|drain|cordon|uncordon|set|edit|rollout\s+(restart|undo))\b"
     r"|\bhelm\s+(install|uninstall|upgrade|delete|rollback)\b|\b(fly|flyctl)\s+(deploy|launch|destroy|apps\s+destroy|scale)\b"
     r"|\bvercel\b(?!\s+(dev|build|env\s+pull|whoami|ls|list|inspect|logs|login|link|pull|--version|-v)\b)"
     r"|\bnetlify\s+deploy\b|\bheroku\s+(create|destroy|apps:destroy|ps:scale|releases:rollback|run)\b"
     r"|\bwrangler\s+(deploy|publish|delete|secret)\b|\bfirebase\s+deploy\b|\brailway\s+(up|deploy)\b"
     r"|\bdoctl\b.*\s(create|delete)\b|\brclone\s+(delete|deletefile|purge|rmdir|rmdirs|dedupe)\b"
     r"|\bs3cmd\s+(del|rm|rb)\b|\bazcopy\s+remove\b",
     "this changes cloud resources or deploys: it can cost money, delete data or reach people"),
]]

_REMOTE = re.compile(r"\b(ssh|plink|pct\s+(exec|enter)|docker\s+exec|kubectl\s+exec|wsl)\b", _I)
_CD = re.compile(r"(^|[;&|]\s*|\b)(cd|pushd|set-location)\s", _I)
# a delete is rm & co. at the start of a command, also behind a wrapper that runs the next word (env, timeout 5, nice -n 5)
_WRAP = (r"\b(?:sudo|doas|xargs|env|nohup|time|nice|ionice|exec|busybox|command(?!\s+-[vV])|builtin|stdbuf|timeout)"
         r"(?:\s+(?:-\S+|\w+=\S*|\d+[smhd]?))*\s+")
# also on a new line, after {, !, then/do/else, and with a folder in front (/bin/rm). The delete calls of python/node/perl
# code are checked in _inline, so `grep -rn rmtree src` is a search, not a delete
_DELETE = re.compile(r"(^|[;&|(`'\"{}!]\s*|\b(?:then|do|else)\s+|" + _WRAP + r")(?:[\w.~-]*/)*"
                     r"(rm|rmdir|del|erase|rd|remove-item|ri|unlink|shred|rimraf)\b"
                     r"|\bfind\b.*\s(-delete|-(exec|execdir)\s+(rm|shred|unlink|truncate)\b)", _I | re.M)
_DEL_HEADS = {"rm", "rmdir", "del", "erase", "rd", "remove-item", "ri", "unlink", "shred", "rimraf", "srm", "wipe"}
_SEND = re.compile(r"\b(curl|wget|invoke-webrequest|invoke-restmethod|iwr|irm)\b", _I)
_SENDS_DATA = re.compile(r"\s(-[a-zA-Z]*X\s*(POST|PUT|PATCH|DELETE)|-[a-zA-Z]*[dFT]|--data\S*|--form|--upload-file|--json"   # case matters; -sd = -s -d
                         r"|(?i:-Method\s+(Post|Put|Patch|Delete)|-Body)|--post-data|--post-file|--body-data|--body-file|-K|--config"
                         r"|--method[=\s]*(?i:post|put|patch|delete))\b")
_SUBST = re.compile(r"\$\(|`|\$\{?[A-Za-z_]")              # command output or a variable spliced into the line
_LOOKUP = {"nslookup", "dig", "host", "ping", "ping6", "resolve-dnsname", "traceroute", "tracert"}   # a name lookup can carry data
_URL_HOST = re.compile(r"https?://([^/:\s'\"]+)", _I)
_MODELS = re.compile(r"\b(llama-server|llama-cli|ollama\s+(run|serve)|vllm|koboldcpp|text-generation-launcher|sglang"
                     r"|comfyui)\b", _I)
_SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish", "cmd", "powershell", "pwsh", "su", "script", "runuser"}
_SHELL_Q = re.compile(r"\b(?:(?:ba|z|da|k)?sh|fish|su|script|cmd|powershell|pwsh)(?:\.exe)?\s+(?:[-/]\w+\s+)*?[-/](?:\w*c|command|k)\s+"
                      r"""(["'])(.*)\1""", _I | re.S)
_CDS = {"cd", "pushd", "chdir", "set-location", "sl"}
_CONNECT = {"telnet", "nc", "ncat", "netcat", "ftp", "tftp", "socat", "websocat", "nmap", "masscan"}   # raw network tools: always ask
_OWN_ALIASES = set(OWN_SSH_ALIASES)                                 # ssh aliases for his own boxes (cluster_hosts adds more)
_REMOTE_ARG = re.compile(r"^(?:[\w.-]+@)?[\w.-]{2,}:")                # host:path for scp/rsync (not a C: drive)
# commands whose every path argument is written, moved or deleted (curl/wget write wherever -o points)
_WRITE_ALL = {"rm", "rmdir", "del", "erase", "rd", "remove-item", "ri", "unlink", "shred", "rimraf", "mv", "move",
              "move-item", "mi", "rename-item", "ren", "rni", "mkdir", "md", "touch", "tee", "truncate", "chmod", "chown",
              "chgrp", "setfacl", "chattr", "new-item", "ni", "set-content", "add-content", "ac", "out-file", "clear-content", "ln", "mklink",
              "curl", "wget", "invoke-webrequest", "iwr", "invoke-restmethod", "irm"}
_WRITE_DEST = {"cp", "copy", "copy-item", "cpi", "xcopy", "robocopy", "install", "rsync", "scp", "pscp", "expand-archive"}   # last path
# >, >>, >|, 2>, &>, &>>, <> and >&file; not the descriptor copies (2>&1, >&-)
_REDIRECT = re.compile(r"""(?<![<>\w&])(?:\d*<?|&)>>?[|&]?\s*(?![&\d-]*(?:\s|$|[;|)]))("[^"]+"|'[^']+'|[^\s;|&<>]+)""")
_CODE_EXT = {".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".rs", ".go", ".c", ".h", ".cpp", ".java", ".cs", ".sh", ".ps1",
             ".bat", ".md", ".rst", ".html", ".css"}      # a source file named tokens.py is code, not a secret
_CODE_INTERP = r"(?:python[\d.]*|py|pypy3?|ipython3?|node|nodejs|deno|bun|ruby|perl|php|lua|rscript)"
# code handed to an interpreter on the command line: -c / -e / -r / perl's -pe and -E / deno eval
_INLINE = re.compile(r"(?:^|[\s;&|(])(?:[\w.~-]*/)*" + _CODE_INTERP + r"(?:\.exe)?\s+(?:-\S+\s+)*?"
                     r"(?:-[a-z]*[ce]|--eval|-r|eval)(?:\s+|(?=['\"]))(.*)$", _I | re.S)
# ... or on stdin: a here-doc, a here-string, or a pipe into an interpreter that has no script file
_HEREDOC_CODE = re.compile(r"(?:^|[\s;&|(])(?:[\w.~-]*/)*" + _CODE_INTERP + r"(?:\.exe)?\b[^\n|;&]*?<<-?\s*(['\"]?)(\w+)\1"
                           r"[^\n]*\n(.*?)(?:\n\s*\2\s*(?:\n|$)|$)", _I | re.S)
_HERESTR_CODE = re.compile(r"(?:^|[\s;&|(])(?:[\w.~-]*/)*" + _INTERP + r"(?:\.exe)?\b[^\n|;&]*?<<<\s*(.*)$", _I | re.S)
_PIPE_CODE = re.compile(r"\|\s*(?:sudo\s+(?:-\S+\s+)*)?(?:[\w.~-]*/)*(" + _INTERP + r")(?:\.exe)?((?:\s+-[\w-]*)*)\s*(?=$|[;&|)\n])",
                        _I)
_INLINE_DEL = re.compile(r"\.(?:remove|unlink|rmdir|removedirs|rmtree|rmSync|unlinkSync|rmdirSync|rm_rf|rm_r|rm_f|rm"
                         r"|delete|remove_dir_all|remove_file|truncate)\s*\(|\b(?:unlink|rmtree|rmdir|removedirs)\b"
                         r"|\bFile\.delete\b|\bFileUtils\.rm", _I)
_INLINE_EXEC = re.compile(r"\b(?:exec|eval|compile|Function|system|popen|spawn\w*|execSync|instance_eval)\b")
_INLINE_DECODE = re.compile(r"b64decode|base64|fromhex|unhexlify|codecs\.decode|decompress|marshal|rot.?13|Buffer\.from"
                            r"|\batob\b|decode_base64|\bunpack\b|fromCharCode|\bchr\s*\(|\[::-1\]|\\x[0-9a-f]{2}", _I)
# a shell command run from code; its first argument should be a plain string or a list of them
_INLINE_SHELL = re.compile(r"(?:\bsubprocess\.\w+|\bos\.(?:system|popen|exec\w*|spawn\w*)|(?<![\w.])(?:system|popen|exec"
                           r"|execSync|execFileSync|spawnSync|spawn|execFile|shell_exec|passthru|proc_open|getoutput"
                           r"|getstatusoutput|check_output|check_call|Popen))\s*\(\s*([^()]*)\)")
_LITERAL_ARG = re.compile(r"""\s*(?:(['"])[^'"]*\1|\[\s*(?:(['"])[^'"]*\2\s*,?\s*)*\])\s*(?:,.*)?""", re.S)
_INLINE_SEND = re.compile(r"\b\w*(requests|httpx|aiohttp|session|client|axios|http)\w*\.(post|put|patch|delete|request)\s*\("
                          r"|\burlopen\(\s*[^,()]+,|\bRequest\(.*\bdata\s*=|\bsmtplib\b|\bftplib\b|\bsocket\.\w*(connect|send)"
                          r"|\.sendall?\(|\bfetch\(.*\bmethod\b|XMLHttpRequest|\bsendmail\b", _I | re.S)
_INLINE_WRITE = re.compile(r"\bos\.(rename|replace|remove|unlink|rmdir|removedirs|makedirs|mkdir|symlink|link|chmod|truncate)\b"
                           r"|\bshutil\.\w+|\.(write_text|write_bytes|rename|replace|unlink|rmdir|mkdir|touch|symlink_to)\("
                           r"|\b(write|append|rename|rm|unlink|mkdir|copy)\w*(File|Sync)\b|\bfs\.\w+"
                           r"|\bopen\([^)]*,\s*(mode\s*=\s*)?[rbt]*['\"][^'\"]*[wax+]|\b(set|add)-content\b|\bout-file\b", _I | re.S)
_SCRATCH_NAME = re.compile(r"^_?(tmp|temp|scratch|junk|probe|debug)|[_.](tmp|temp|scratch|probe)([_.]|$)"
                           r"|\.(tmp|log|bak|orig|swp|pyc|out)$", _I)
JUNK = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "node_modules", "dist", "build"}
# command words that only read, or make something new without touching what's there
SAFE = {"ls", "dir", "cat", "type", "head", "tail", "less", "more", "wc", "grep", "egrep", "rg", "find", "echo", "printf",
        "pwd", "cd", "pushd", "popd", "which", "where", "whereis", "stat", "file", "du", "df", "tree", "sort", "uniq",
        "cut", "diff", "cmp", "comm", "jq", "yq", "date", "whoami", "hostname", "uname", "env", "printenv", "ps",
        "tasklist", "nvidia-smi", "ping", "tracert", "traceroute", "nslookup", "dig", "curl", "wget", "ssh", "git", "gh",
        "tailscale", "journalctl", "mkdir", "md", "touch", "true", "false", "sleep", "test", "[", "exit", "basename",
        "dirname", "realpath", "readlink", "nproc", "free", "uptime", "lsblk", "sensors", "get-childitem", "gci",
        "get-content", "gc", "select-string", "sls", "test-path", "get-item", "get-process", "get-service",
        "resolve-path", "measure-object", "write-output", "write-host", "get-date", "get-command", "format-table",
        "format-list", "out-string", "select-object", "where-object", "sort-object"}
_SAFE_SUB = {"systemctl": {"status", "is-active", "is-enabled", "list-units", "show", "cat"},
             "docker": {"ps", "logs", "images", "inspect", "stats", "version", "info"},
             "pip": {"list", "show", "freeze", "--version"}, "python": {"--version", "-V"}, "node": {"-v", "--version"},
             "sed": {"-n"}}


def command(cmd: str, root: Path, policy: pol.Policy | None = None, made: frozenset[str] | set[str] = frozenset()) -> str:
    """Why this shell command needs a yes, or "" to run it. policy = the config's secret patterns (default patterns
    when None); made = files this session created itself (pol.norm form), which it may delete again unasked.

    The rules read the line twice: as written, and as the shell will see it once quoting is gone (_plain), so
    r''m, \rm, $'\x72m', "--force" and /bin/rm meet the same rules as rm and --force."""
    policy = policy or _default_policy(root)
    plain = _plain(cmd)
    for view in dict.fromkeys((cmd, plain)):
        if why := _check(view, root, policy, made, view == plain):
            return why
    return ""


def _check(cmd: str, root: Path, policy: pol.Policy, made, plain: bool) -> str:
    for rx, why in _RULES:
        if rx.search(cmd):
            return why
    remote = bool(_REMOTE.search(cmd))
    if why := (_sends(cmd) or _inline(cmd, root) or _public_push(cmd, root) or _hidden_command(cmd)
               or _downloaded_run(cmd) or _installs(cmd) or _listens(cmd) or _cloud_copy(cmd)):
        return why
    if GAMING_HOST and not remote and _MODELS.search(cmd) and socket.gethostname().upper() == GAMING_HOST.upper():
        return f"this runs a model on {GAMING_HOST}'s GPU (gaming box rule)"
    if _deletes(cmd) and not (not remote and not _CD.search(cmd) and _deletes_only_junk(cmd, root, made)):
        return "this deletes files on another machine" if remote else "this deletes files git can't bring back"
    if why := (_connects(cmd, policy) or _git_checkout_path(cmd, root) or _git_config(cmd, root) or _secrets(cmd, root, policy)
               or _bulk_secret_read(cmd, root) or _outside_writes(cmd, root, unknown=plain) or _mounts(cmd, root)):
        return why
    if not remote and not in_git(root) and not _only_safe(cmd):
        return "this folder isn't in git, so nothing can undo what this does"
    return ""


# -- the line as the shell sees it -----------------------------------------------------------------------------------
_OPS = ("&>>", "<<<", "<<-", "&&", "||", ";;", "|&", ">>", "<<", ">|", "&>", "<>", ">&", "<&", ";", "|", "&", "(", ")",
        "<", ">", "\n")
_REDIR_OPS = {"&>>", "<<<", "<<-", ">>", "<<", ">|", "&>", "<>", ">&", "<&", "<", ">"}
_KEYWORDS = {"then", "do", "else", "elif", "if", "while", "until", "fi", "done", "esac", "{", "}", "!", "time", "coproc"}
_QUOTE_ME = re.compile(r"[\s;&|<>()'\"`]")
_ANSI = re.compile(r"\\(x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{1,4}|U[0-9a-fA-F]{1,8}|[0-7]{1,3}|c.|.)", re.S)
_ANSI_CHARS = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "v": "\v"}


def _ansi(m: re.Match) -> str:
    e = m[1]
    if e[0] in "xuU" and len(e) > 1:
        return chr(min(int(e[1:], 16), 0x10FFFF))
    if e[0] in "01234567":
        return chr(int(e, 8))
    if e[0] == "c" and len(e) == 2:
        return chr(ord(e[1]) & 31)
    return _ANSI_CHARS.get(e, e)


def _close(s: str, i: int) -> int:
    """s[i] is "(": the index just past its matching ")", skipping quoted text (len(s) when it never closes)."""
    depth, q = 0, ""
    while i < len(s):
        c = s[i]
        if q:
            if c == "\\" and q == '"':
                i += 1
            elif c == q:
                q = ""
        elif c in "'\"":
            q = c
        elif c == "\\":
            i += 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return len(s)


def _lex(s: str, depth: int) -> list[tuple[str, str, bool, bool]]:
    """(kind, text, space before, quoted specials) for each operator and word; words come back unquoted."""
    out: list[tuple[str, str, bool, bool]] = []
    i, n, sp = 0, len(s), False
    while i < n:
        c = s[i]
        if c in " \t\r":
            sp, i = True, i + 1
            continue
        if c == "\\" and s[i + 1:i + 2] == "\n":
            sp, i = True, i + 2
            continue
        if c == "#" and (not out or sp or out[-1][0] == "op"):
            j = s.find("\n", i)
            i = n if j < 0 else j
            continue
        if c in "<>" and s[i + 1:i + 2] == "(":                      # process substitution
            j = _close(s, i + 1)
            out.append(("word", f"{c}({_plain(s[i + 2:j - 1], depth + 1)})", sp, False))
            sp, i = False, j
            continue
        op = next((o for o in _OPS if s.startswith(o, i)), None)
        if op:
            out.append(("op", op, sp, False))
            sp, i = False, i + len(op)
            continue
        val: list[str] = []
        special = False
        while i < n and s[i] not in " \t\r" and not (s[i] in "<>" and s[i + 1:i + 2] == "(") \
                and not any(s.startswith(o, i) for o in _OPS):
            c = s[i]
            if c == "\\":
                if s[i + 1:i + 2] == "\n":
                    i += 2
                    continue
                val.append(s[i + 1:i + 2])
                i += 2
            elif c == "'":
                j = s.find("'", i + 1)
                j = n if j < 0 else j
                val.append(s[i + 1:j])
                special |= bool(_QUOTE_ME.search(s[i + 1:j]))
                i = j + 1
            elif c == "$" and s[i + 1:i + 2] == "'":
                j = i + 2
                while j < n and s[j] != "'":
                    j += 2 if s[j] == "\\" else 1
                text = _ANSI.sub(_ansi, s[i + 2:j])
                val.append(text)
                special |= bool(_QUOTE_ME.search(text))
                i = j + 1
            elif c == '"':
                j, part = i + 1, []
                while j < n and s[j] != '"':
                    if s[j] == "\\" and j + 1 < n:
                        part.append(s[j + 1] if s[j + 1] in '$`"\\\n' else s[j:j + 2])
                        j += 2
                    elif s.startswith("$(", j):
                        k = _close(s, j + 1)
                        part.append(f"$({_plain(s[j + 2:k - 1], depth + 1)})")
                        j = k
                    else:
                        part.append(s[j])
                        j += 1
                text = "".join(part)
                val.append(text)
                special |= bool(_QUOTE_ME.search(text.replace("$(", "")))
                i = j + 1
            elif s.startswith("$(", i):
                j = _close(s, i + 1)
                val.append(f"$({_plain(s[i + 2:j - 1], depth + 1)})")
                i = j
            elif c == "`":
                j = s.find("`", i + 1)
                j = n if j < 0 else j
                val.append(f"`{_plain(s[i + 1:j], depth + 1)}`")
                i = j + 1
            else:
                val.append(c)
                i += 1
        out.append(("word", "".join(val), sp, special))
        sp = False
    return out


def _requote(text: str) -> str:
    """Quotes back around a word that needs them, keeping code readable: 'x' when it has no ', "x" when it has no
    ", $, ` or \\, else the shell's own escaping."""
    if "'" not in text:
        return f"'{text}'"
    if not re.search(r'["$`\\]', text):
        return f'"{text}"'
    return shlex.quote(text)


def _plain(cmd: str, depth: int = 0) -> str:
    """The command line with its quoting undone the way the shell would undo it (r''m, \rm, $'\x72m' -> rm), the
    folder dropped from a command word (/bin/rm -> rm), compound-command keywords (if/then/do/{ ...) turned into
    separators, and alias values put where they would run. Text that needs quotes keeps them."""
    if depth > 3 or len(cmd) > 20000:
        return cmd
    parts: list[str] = []
    at_cmd, target, skip, skip_to, alias, declare = True, False, 0, "", False, False
    names: dict[str, str] = {}                     # x=value set earlier in the line: $x / ${x} read as that value
    for kind, text, sp, special in _lex(cmd, depth):
        lead = " " if sp else ""
        if kind == "word" and names and "$" in text:
            text = re.sub(r"\$(?:\{(\w+)\}|(\w+))", lambda m: names.get(m[1] or m[2], m[0]), text)
            special = special or bool(_QUOTE_ME.search(text))
        if kind == "word" and (at_cmd or declare) and (a := re.fullmatch(r"([A-Za-z_]\w*)=(.*)", text, re.S)):
            if not re.search(r"[$`(]", a[2]):
                names[a[1]] = a[2]
        if kind == "op":
            parts.append(lead + text)
            if text in _REDIR_OPS:
                target = True
            else:
                at_cmd, skip_to, alias, declare = True, "", False, False
            continue
        word = _requote(text) if special else text
        if target:
            target = False
        elif skip:
            skip -= 1
            continue
        elif skip_to:
            if text == skip_to:
                skip_to = ""
                parts.append(" ;")
            continue
        elif alias and "=" in text:
            parts.append(" ; " + text.partition("=")[2] + " ;")
            continue
        elif at_cmd:
            if text in _KEYWORDS:
                parts.append(" ;")
                continue
            if text in ("for", "select", "case"):
                skip_to = "in" if text == "case" else "do"
                parts.append(" ;")
                continue
            if text == "function":
                skip = 1
                parts.append(" ;")
                continue
            if re.fullmatch(r"[A-Za-z_]\w*=.*", text, re.S):
                parts.append(lead + word)
                continue
            at_cmd = False
            alias = text == "alias"
            declare = text in ("export", "declare", "local", "readonly", "typeset")
            if "/" in text and not special and not text.startswith(("$", "`")):
                word = text.rsplit("/", 1)[1] or text
        parts.append(lead + word)
    return "".join(parts).strip()


@functools.lru_cache(maxsize=8)
def _default_policy(root: Path) -> pol.Policy:
    return pol.Policy([], [], root)


def _head(w: list[str]) -> str:
    return Path(w[0].replace("\\", "/")).name.lower().removesuffix(".exe")


def _commands(cmd: str, depth: int = 0):
    """Each simple command as (text, words), including the ones inside `bash -c "..."` and `cmd /c ...`."""
    for seg in _segments(cmd):
        w = _words(seg)
        if not w:
            continue
        if depth < 2 and re.search(r"\s", w[0]):          # watch 'rm x', parallel 'rm {}': the word is a command line
            yield from _commands(" ".join(w), depth + 1)
            continue
        yield seg, w
        i = next((i for i, x in enumerate(w) if i and re.fullmatch(r"[-/](\w*c|command|k)", x, _I)), 0)
        if depth < 2 and _head(w) in _SHELLS and i and i + 1 < len(w):
            yield from _commands(" ".join(w[i + 1:]), depth + 1)
    if depth < 2:
        for m in _SHELL_Q.finditer(cmd):
            yield from _commands(m[2], depth + 1)


def _args(words: list[str]) -> list[str]:
    """The path-like arguments of one command: no flags, URLs or /s style switches."""
    out = [x.replace("\\", "/") for x in words]
    return [x for x in out if x and not x.startswith("-") and "://" not in x and not re.fullmatch(r"/[a-z]", x, _I)]


def _scratch(t: str, q: Path, base: Path) -> bool:
    """Throwaway places a command may write: the null device, /tmp, the temp folder (unless the project lives in it)."""
    if t.lower() in ("/dev/null", "/dev/stdout", "/dev/stderr", "nul", "$null", "con"):
        return True
    if any(pol.under(base, s) for s in _scratch_dirs()):
        return False
    return t.startswith(("/tmp/", "/var/tmp/")) or any(pol.under(q, s) for s in _scratch_dirs())


@functools.lru_cache(maxsize=1)
def _scratch_dirs() -> tuple[Path, ...]:
    return (Path(tempfile.gettempdir()).resolve(), Path("~/.autogod/tmp").expanduser().resolve())


def _other_drive(t: str) -> bool:
    """A C:/... path on a machine that has no drive letters. Linux would read it as a folder named `C:` inside the
    project, so the outside check passed it; it is a Windows place, never the project, and it asks."""
    return os.name != "nt" and re.match(r"[a-z]:[\\/]", t, _I) is not None


def _real(root: Path) -> Path:
    return Path(os.path.realpath(root))


def _cd(w: list[str], cwd: Path) -> Path:
    """Where a cd / pushd leaves the shell: its folder, home when it has none (cd, cd ~)."""
    if len(w) < 2 or w[1] in ("~", "--"):
        return _real(Path.home())
    if w[1] == "-":
        return cwd
    return pol.resolve_token(_pwd(w[1], cwd).replace("\\", "/"), cwd) or cwd


def _pwd(t: str, cwd: Path) -> str:
    """$PWD, ${PWD}, $(pwd) and `pwd` are the folder the command runs in (the process's own PWD may be elsewhere)."""
    return re.sub(r"\$\{?PWD\}?|\$\(pwd\)|`pwd`", lambda _: str(cwd).replace("\\", "/"), t)


def _outside_writes(cmd: str, root: Path, also: tuple[Path, ...] = (), unknown: bool = False) -> str:
    """A command that writes, moves, copies into or deletes something outside the project folder (the file tools ask
    for the same). It follows `cd`, redirects (>, >>) and the usual writer commands. also = more folders that count
    as inside (a subagent's report folder). unknown: a target still holding a $variable asks (only meaningful on
    the _plain view, where variables set earlier in the line are already filled in).
    Every target inside the project that lies in .git asks too: hooks and config there run programs."""
    base = cwd = _real(root)
    for seg, w in _commands(cmd):
        head = _head(w)
        if head in _CDS:
            cwd = _cd(w, cwd)
            continue
        args = _args(w[1:])
        targets: list[str] = []
        if head in _WRITE_ALL or _in_place(head, w):
            targets = args
        elif head in _WRITE_DEST and args:
            targets = args[1:2] if head == "robocopy" else args[-1:]
        if head in ("scp", "pscp", "rsync"):
            targets = [t for t in targets if not _REMOTE_ARG.match(t)]      # the remote end isn't a local path
        targets += _flag_targets(head, w)
        targets += [_unquote(m[1]).replace("\\", "/") for m in _REDIRECT.finditer(seg)]
        for t in targets:
            if _other_drive(t):
                return f"this changes files outside the project folder ({t})"
            t = _pwd(t, cwd)
            if unknown and ("$" in os.path.expandvars(t) or "`" in t):
                return f"this writes to a place only known when it runs ({t})"
            q = pol.resolve_token(t, cwd)
            if q is None or _scratch(t, q, base):
                continue
            if not pol.under(q, base) and not any(pol.under(q, a) for a in also):
                return f"this changes files outside the project folder ({q})"
            if pol.under(q, base) and any(x.lower() == ".git" for x in q.parts[len(base.parts):]):
                return "this writes into .git, where hooks and settings run programs on the next git command"
    return ""


def _in_place(head: str, w: list[str]) -> bool:
    """sed -i, perl -i / -pi, ruby -i, gawk -i inplace: every file named is rewritten."""
    rest = w[1:]
    if head == "sed":
        return any(re.fullmatch(r"-\w*i\S*|--in-place\S*", x) for x in rest)
    if head in ("perl", "ruby"):
        return any(re.fullmatch(r"-[a-zA-Z]*i\S*", x) for x in rest)
    if head in ("gawk", "awk"):
        return any(x == "inplace" or x.endswith("inplace") for x in rest)
    return False


# output flags that name a file or folder to write (gcc -o, sort -o, --output=, tar -C, unzip -d, cp -t); not for the
# commands whose -o means something else
_OUT_MAIN = re.compile(r"--?(o|out|output|outfile|out-file|output-file|outdir|out-dir|output-dir|output-document|dest"
                       r"|destination|target-dir|target-directory|log-file|logfile)", _I)
_O_NOT_OUTPUT = {"grep", "egrep", "fgrep", "rg", "ag", "ssh", "scp", "sftp", "ps", "mount", "jq", "yq", "pgrep", "pkill",
                 "lsof", "top", "ls", "sed", "awk", "curl", "wget", "python", "python3", "node", "pytest", "xargs",
                 "tail", "head", "find", "mosh", "rsync", "docker", "podman", "kubectl", "gh"}


def _flag_targets(head: str, w: list[str]) -> list[str]:
    out, rest = [], w[1:]
    for i, x in enumerate(rest):
        name, eq, val = x.partition("=")
        if not eq:
            val = rest[i + 1] if i + 1 < len(rest) else ""
        if not x.startswith("-") or not val or val.startswith("-"):
            continue
        if head == "git" and name not in ("--output", "-o", "--output-directory"):
            continue
        if (_OUT_MAIN.fullmatch(name) and not (name in ("-o", "-O") and head in _O_NOT_OUTPUT)) \
                or (head in ("tar", "bsdtar") and name in ("-C", "--directory")) or (head == "unzip" and name == "-d") \
                or (head in ("cp", "mv", "ln", "install") and name in ("-t", "--target-directory")):
            out.append(val.replace("\\", "/"))
    if head in ("7z", "7za"):
        out += [x[2:] for x in rest if x.startswith("-o") and len(x) > 2]
    if head in ("tar", "bsdtar") and any(re.fullmatch(r"-?[a-zA-Z]*c[a-zA-Z]*|--create", x) for x in rest[:2]):
        for i, x in enumerate(rest):                      # the archive a tar -c writes: -f x / czf x / --file=x
            if x.startswith("--file="):
                out.append(x[7:])
            elif re.fullmatch(r"-?[a-zA-Z]*f", x) and i + 1 < len(rest):
                out.append(rest[i + 1])
    if head == "zip":
        pos = _args(rest)
        out += pos[:1]
    if head == "git" and (i := _git_sub(w)):
        pos = [x for x in w[i + 1:] if not x.startswith("-")]
        if w[i] == "clone" and len(pos) >= 2:
            out.append(pos[1])
        elif w[i] == "worktree" and pos[:1] == ["add"] and len(pos) >= 2:
            out.append(pos[1])
    return out


# -- a subagent's fence --------------------------------------------------------------------------------------------
# A subagent works in one folder (its own git worktree, or the parent's folder) and nobody is there to say yes, so
# what would ask is refused. But with approvals skipped nothing asks, and even with them on a command could step
# outside without one of the writer commands above: `cd <main repo> && git commit -am x`, `git -C <main> apply`,
# `python gen.py --out <main>/a.py`, `git stash` (one stash list for every copy of the repository). fence() refuses
# those from the command's text. It is a fence, not a sandbox: a script can still open any path it likes.
# The main session never runs this (Tools.fence is None there).
_DIR_FLAGS = {"git": {"-C", "--git-dir", "--work-tree"}, "make": {"-C", "--directory"}, "gmake": {"-C", "--directory"},
              "tar": {"-C", "--directory"}, "bsdtar": {"-C", "--directory"}, "ninja": {"-C"},
              "patch": {"-d", "--directory", "-o", "--output"}, "unzip": {"-d"}, "7z": {"-o"}, "cmake": {"-B", "--build"},
              "npm": {"--prefix", "-C"}, "pnpm": {"-C", "--dir"}, "yarn": {"--cwd"}, "cargo": {"--manifest-path", "--target-dir"}}
_OUT_FLAG = re.compile(r"--?(o|out|output|outfile|out-file|output-file|outdir|out-dir|output-dir|dest|destination"
                       r"|target|target-dir|target-directory|directory|prefix|log-file|logfile|report)", _I)
_STASH_READS = {"list", "show"}


def fence(cmd: str, root: Path, also: tuple[Path, ...] = ()) -> str:
    """Why a subagent's shell command is refused, or "" to let it go on to the normal checks. root = the folder it
    works in; also = folders outside it that it may still write (its report folder). Reading outside is fine
    (`cat /other/file`); stepping outside to run things, or pointing a writer or an output flag outside, is not."""
    base = cwd = _real(root)
    extra = tuple(_real(a) for a in also)

    def out(t: str, at: Path) -> Path | None:
        """The real path of token t when it lies outside the fence, else None."""
        t = t.replace("\\", "/")
        q = pol.resolve_token(t, at)
        if q is None or _scratch(t, q, base) or pol.under(q, base) or any(pol.under(q, a) for a in extra):
            return None
        return q

    for _, w in _commands(cmd):
        head = _head(w)
        if head in _CDS:
            if len(w) > 1 and w[1] != "-":
                if q := out(w[1], cwd):
                    return (f"`{w[0]} {w[1]}` leaves your working folder ({q}). To read something outside, name it by "
                            "its full path instead")
                cwd = pol.resolve_token(w[1].replace("\\", "/"), cwd) or cwd
            continue
        dirs = _DIR_FLAGS.get(head, set())
        rest = w[1:]
        for i, x in enumerate(rest):
            if not x.startswith("-"):
                continue
            name, eq, val = x.partition("=")
            if not eq:
                val = rest[i + 1] if i + 1 < len(rest) and not rest[i + 1].startswith("-") else ""
                if not val and len(x) > 2 and x[:2] in dirs and not x.startswith("--"):
                    name, val = x[:2], x[2:]                      # -C/path glued together
            if not val or not (name in dirs or _OUT_FLAG.fullmatch(name)):
                continue
            if q := out(val, cwd):
                return f"`{head} {name} {val}` points outside your working folder ({q})"
        if head == "git":
            words, skip = [], False
            for x in rest:                                        # the subcommand: past git's own options
                if skip:
                    skip = False
                elif x in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"):
                    skip = True
                elif not x.startswith("-"):
                    words.append(x)
            if words[:1] == ["stash"] and not (len(words) > 1 and words[1] in _STASH_READS):
                return ("git stash is one list shared by every copy of the repository, so it would hide or move other "
                        "people's work. Commit on your branch instead")
    if why := _outside_writes(cmd, root, also) or _outside_writes(_plain(cmd), root, also):
        return why.replace("the project folder", "your working folder").removeprefix("this ")
    return ""


def _unquote(s: str) -> str:
    return s[1:-1] if len(s) > 1 and s[0] in "'\"" and s[-1] == s[0] else s


def _inline(cmd: str, root: Path) -> str:
    """Code handed to python/node/perl/ruby/php on the command line (-c / -e), in a here-doc or here-string, or piped
    in: it asks when it posts data to a web address, writes outside the project, deletes files, runs code it decodes
    first, or runs a shell command it builds at run time. Code piped in from anything but a plain echo/printf/here-doc
    can't be read at all, so that asks too."""
    codes = [m[1] for m in _INLINE.finditer(cmd)] + [m[3] for m in _HEREDOC_CODE.finditer(cmd)]
    if any(re.match(r"""\s*["']?\s*(\$[({\w]|`)""", c) for c in codes):
        return "this runs code that is only built when it runs"
    for m in _HERESTR_CODE.finditer(cmd):
        if re.match(r"""\s*["']?\s*(\$|`)""", m[1]):
            return "this runs code that is only built when it runs"
        codes.append(m[1])
    for m in _PIPE_CODE.finditer(cmd):
        if m[2] and re.search(r"\s-(c|e|m|r|E|-eval|-command)\b", m[2]):
            continue
        before = _last_command(cmd[:m.start()])
        w = _words(before)
        if w and _head(w) in ("echo", "printf") and not re.search(r"\$|`", before):
            codes.append(before)
        elif w and _head(w) == "cat" and "<<" in before:
            codes.append(cmd[m.end():])
        else:
            return f"this pipes code it can't read into {m[1]}"
    for code in codes:
        if why := _code(code, root):
            return why
    return ""


def _last_command(text: str) -> str:
    """The last simple command of a line, split only on separators outside quotes (echo "a; b" stays whole)."""
    q, cut, i = "", 0, 0
    while i < len(text):
        c = text[i]
        if q:
            if c == "\\" and q == '"':
                i += 1
            elif c == q:
                q = ""
        elif c in "'\"":
            q = c
        elif c in ";\n" or (c == "|" and text[i - 1:i] != ">") or text.startswith("&&", i):
            cut = i + (2 if text.startswith("&&", i) or text.startswith("||", i) else 1)
            i = cut - 1
        i += 1
    return text[cut:].strip()


def _code(code: str, root: Path) -> str:
    if _INLINE_SEND.search(code):
        hosts = _URL_HOST.findall(code)
        if not hosts:
            return "this code sends data to a web address it can't check"
        for h in hosts:
            if not _own_host(h):
                return f"this code sends data to {h}"
    if re.search(r"\bgetattr\s*\([^)]*\+|\bglobals\(\)\s*\[|__builtins__|\bvars\([^)]*\)\s*\[", code):
        return "this code builds the name of what it calls at run time, so it can't be checked"
    if _INLINE_EXEC.search(code) and _INLINE_DECODE.search(code):
        return "this code decodes more code and runs it, so it can't be checked"
    for m in _INLINE_SHELL.finditer(code):
        if not _LITERAL_ARG.fullmatch(m[1]) or re.search(r"\$\{|%\s*\(|\.format\(|\bf['\"]", m[1]):
            return "this code runs a shell command it builds at run time, so it can't be checked"
    if _INLINE_DEL.search(code):
        return "this code deletes files git can't bring back"
    if _INLINE_WRITE.search(code):
        base = _real(root)
        for t in pol.command_tokens(code):
            if "/" in t or t.startswith("~"):
                if _other_drive(t):
                    return f"this code changes files outside the project folder ({t})"
                q = pol.resolve_token(t, base)
                if q is not None and not _scratch(t, q, base) and not pol.under(q, base):
                    return f"this code changes files outside the project folder ({q})"
    return ""


def _connects(cmd: str, policy: pol.Policy) -> str:
    """Talking to a machine that isn't one of his own: ssh/scp/sftp/rsync to any other host, and the raw network tools
    (nc, telnet, ftp) always. His own boxes (cluster_hosts, the site.OWN_SSH_ALIASES aliases, the tailnet) run
    unasked; what the remote command reads or deletes is still checked as text by the other rules."""
    own = {h.rpartition("@")[2].lower() for h in policy.own_hosts} | _OWN_ALIASES
    for m in re.finditer(r"/dev/(?:tcp|udp)/([^/\s]+)", cmd):         # bash's own sockets: cat x > /dev/tcp/host/80
        if not (m[1].lower() in own or _own_host(m[1])):
            return f"this connects to {m[1]}, which isn't one of your own"
    for _, w in _commands(cmd):
        head = _head(w)
        if head == "openssl" and any(x in ("s_client", "s_server") for x in w[1:]):
            return "this connects to another machine"
        hosts: list[str] = []
        if head in ("ssh", "plink", "mosh", "sftp", "ssh-copy-id"):
            args, skip = [], False
            for x in w[1:]:
                if skip:
                    skip = False
                elif re.fullmatch(r"-[iploJFLRDbcEeSWwPm]", x):   # option with a separate value
                    skip = True
                elif not x.startswith("-"):
                    args.append(x)
            hosts = args[:1]
        elif head in ("scp", "pscp") or (head == "rsync" and any(_REMOTE_ARG.match(x) for x in w[1:])):
            hosts = [x.split(":")[0] for x in w[1:] if _REMOTE_ARG.match(x)]
            if head != "rsync" and not hosts:
                continue                                   # a local copy: the outside-the-project check handles it
        elif head in _CONNECT:
            return "this connects to another machine"
        else:
            continue
        for h in hosts or [""]:
            h = h.strip("[]").rpartition("@")[2].lower()
            if not (h in own or _tailnet(h)):
                return f"this connects to {h or 'another machine'}, which isn't one of your own"
    return ""


def _tailnet(h: str) -> bool:
    m = re.fullmatch(r"100\.(\d+)\.\d+\.\d+", h)
    return bool(m and 64 <= int(m.group(1)) <= 127)


def _git_checkout_path(cmd: str, root: Path) -> str:
    """`git checkout somefile` (no --) overwrites the file with the committed one."""
    for _, w in _commands(cmd):
        if _head(w) == "git" and (i := _git_sub(w)) and w[i] == "checkout":
            rest = [x for x in w[i + 1:] if not x.startswith("-")]
            if any((root / x).exists() for x in rest[:3] if len(x) < 260 and not re.search(r"[:*?<>|]", x)):
                return "this throws away uncommitted changes"
    return ""


def _is_secret(p: Path, policy: pol.Policy) -> bool:
    """policy.is_secret, minus things that only look like one: source files with `token` in the name, .env.example."""
    if not policy.is_secret(p):
        return False
    name = p.name.lower()
    if name.endswith((".example", ".sample", ".template", ".dist", ".tpl")):
        return False
    if p.suffix.lower() in _CODE_EXT:
        extra = policy.secret[len(pol.SECRET_PATTERNS):]
        return any(fnmatch.fnmatch(name, x.lower()) for x in extra) or any(
            part.lower() in pol.SECRET_DIRS or "vaultwarden" in part.lower() for part in p.parts)
    return True


def _secrets(cmd: str, root: Path, policy: pol.Policy) -> str:
    """A command line that names a secret file (.env, keys, tokens, the config's secret_patterns): it would read it.
    Names are read from the project folder, and again from where a `cd` in the line went (cd ~ && cat .s*/*)."""
    base = _real(root)
    places = [(cmd, base)]
    if _CD.search(cmd):
        cwd = base
        for seg, w in _commands(cmd):
            if _head(w) in _CDS:
                cwd = _cd(w, cwd)
            elif cwd != base:
                places.append((seg, cwd))
    for text, at in places:
        if why := _secret_tokens(text, at, policy):
            return why
    return ""


def _secret_tokens(cmd: str, base: Path, policy: pol.Policy) -> str:
    for t in pol.command_tokens(cmd):
        if not ("/" in t or t.startswith(("~", ".")) or re.search(r"[*?]", t) or _exists(base, t)):
            continue                                  # a bare word only counts when it is a file here (not `echo token`)
        q = pol.resolve_token(t, base)
        if q is None:
            continue
        found = [Path(g) for g in itertools.islice(glob.iglob(str(q)), 200)] if re.search(r"[*?]", t) else [q]
        for f in found:
            if _is_secret(f, policy):
                return f"this touches a secret file ({f.name}): keys or passwords could reach the model"
    return ""


def _exists(base: Path, t: str) -> bool:
    try:
        return (base / t).exists()
    except (OSError, ValueError):
        return False


def _sends(cmd: str) -> str:
    """Data sent to a host that isn't his own (his machines, the tailnet, this box): it leaves."""
    for seg in _segments(cmd):
        w = _words(seg)
        if w and _head(w) in _LOOKUP and _SUBST.search(seg):
            return "this looks up a name built from command output, which can carry data out"
        if w and _head(w) in ("http", "https", "xh", "xhs"):            # httpie / xh: METHOD url key=value
            args = [x for x in w[1:] if not x.startswith("-")]
            method = args.pop(0).upper() if args and args[0].upper() in ("GET", "POST", "PUT", "PATCH", "DELETE") else ""
            url = args.pop(0) if args else ""
            items = [x for x in args if re.match(r"[^=:@/]+(:=@|=@|:=|==|=|@)", x)]
            if items or method not in ("", "GET") or any(x in ("-f", "--form", "--raw", "--multipart") for x in w[1:]):
                host = re.sub(r"^\w+://", "", url).split("/")[0].rsplit(":", 1)[0] if not url.startswith(":") else ""
                if host and not _own_host(host):
                    return f"this sends data to {host}"
            continue
        if not _SEND.search(seg):
            continue
        if not _SENDS_DATA.search(seg):
            if not _SUBST.search(seg):
                continue
            for h in _URL_HOST.findall(seg) or ["?"]:      # a GET can carry data too: https://host/$(cat file)
                if h == "?" or not _own_host(h):
                    return f"this sends command output to {h if h != '?' else 'a web address it can not check'}"
            continue
        hosts = _URL_HOST.findall(seg)
        if not hosts:
            return "this sends data to a web address it can't check"
        for h in hosts:
            if not _own_host(h):
                return f"this sends data to {h}"
    return ""


def _public_push(cmd: str, root: Path) -> str:
    """A git push whose remote isn't one of his own machines (the server is; GitHub isn't). The remote is looked up
    in the repository the push runs in (after cd, git -C); a line that changes where a remote points and then pushes
    asks, since the check can only see the remote as it is now."""
    cwd = _real(root)
    moved = False
    for seg, w in _commands(cmd):
        h = _head(w)
        if h in _CDS:
            cwd = _cd(w, cwd)
            continue
        if h != "git" or not (i := _git_sub(w)):
            continue
        sub, rest = w[i], w[i + 1:]
        if (sub == "remote" and rest[:1] and rest[0] in ("add", "set-url", "rename")) or (sub == "config" and any(
                re.search(r"^remote\..*\.(push)?url$|^url\..*insteadof$", x, _I) for x in rest)):
            moved = True
            continue
        if sub != "push":
            continue
        if moved:
            return "this changes where a git remote points and pushes in the same line"
        where = _git_where(w, cwd)
        if m := re.search(r"\bGIT_(?:DIR|WORK_TREE)=(\S+)", seg):
            q = pol.resolve_token(_unquote(m[1]).replace("\\", "/"), cwd)
            where = (q.parent if q and q.name == ".git" else q) or where
        repo, names, skip = "", [], False
        for j, x in enumerate(rest):
            if skip:
                skip = False
            elif x.startswith("--repo="):
                repo = x[7:]
            elif x in ("--repo", "-o", "--push-option", "--receive-pack", "--exec"):
                skip = True
                if x == "--repo" and j + 1 < len(rest):
                    repo = rest[j + 1]
            elif not x.startswith("-"):
                names.append(x)
        name = repo or (names[0] if names else _git(where, "rev-parse", "--abbrev-ref", "@{u}").partition("/")[0])
        url = name if re.match(r"\w+://|[\w.-]+@", name) else _git(where, "remote", "get-url", "--push", name)
        host = re.sub(r"^\w+://|^[^@/]*@|[:/].*$", "", re.sub(r"^\w+://[^@/]*@", "", url))
        if not url or not _own_host(host):
            return f"this pushes to {host or 'a remote it can not check'}"
    return ""


def _git(root: Path, *a: str) -> str:
    try:
        r = subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True, timeout=5,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _own_host(h: str) -> bool:
    h = h.lower()
    if "." not in h or h.endswith((".ts.net", ".local", ".lan", ".home.arpa")) or h == "localhost":
        return True
    if re.fullmatch(r"(127|10)\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+", h):
        return True
    m = re.fullmatch(r"100\.(\d+)\.\d+\.\d+", h)             # the tailnet: 100.64.0.0/10
    return bool(m and 64 <= int(m.group(1)) <= 127)


def _segments(cmd: str) -> list[str]:
    return [s.strip() for s in re.split(r"&&|\|\||[;\n]|(?<!>)\|", cmd) if s.strip()]     # >| is a redirect, not a pipe


# commands that run the command after them: (their options that take a value, how many plain words come first)
_WRAPPERS: dict[str, tuple[frozenset[str], int]] = {k: (frozenset(v), n) for k, v, n in [
    ("sudo", "-u -g -p -C -D -h -r -t -U -T --user --group --prompt --chdir --host --role --type".split(), 0),
    ("doas", ["-u", "-C"], 0), ("run0", ["-u", "--user"], 0), ("runuser", ["-u", "-g", "-G"], 0),
    ("env", ["-u", "-C", "-S", "--unset", "--chdir", "--split-string"], 0), ("nohup", [], 0), ("eval", [], 0),
    ("time", ["-f", "-o", "--format", "--output"], 0), ("nice", ["-n", "--adjustment"], 0),
    ("ionice", ["-c", "-n", "-p", "--class", "--classdata"], 0), ("exec", ["-a"], 0), ("busybox", [], 0),
    ("toybox", [], 0), ("command", [], 0), ("builtin", [], 0), ("stdbuf", ["-i", "-o", "-e"], 0),
    ("timeout", ["-s", "-k", "--signal", "--kill-after"], 1), ("setsid", [], 0), ("unbuffer", [], 0),
    ("xargs", "-I -n -P -L -d -a -E -s --max-args --max-procs --delimiter --arg-file --max-lines --max-chars".split(), 0),
    ("strace", ["-o", "-e", "-p", "-s", "-u", "-P", "-I"], 0), ("ltrace", ["-o", "-e", "-p", "-s", "-u"], 0),
    ("watch", ["-n", "--interval"], 0), ("flock", ["-w", "-E", "--timeout", "--conflict-exit-code"], 1),
    ("chrt", [], 1), ("taskset", [], 1), ("chroot", [], 1), ("parallel", ["-j", "--jobs"], 0), ("fakeroot", [], 0),
    ("proxychains", ["-f"], 0), ("proxychains4", ["-f"], 0), ("torsocks", [], 0), ("caffeinate", [], 0),
    ("systemd-run", ["-p", "-u", "--unit", "--property", "-E", "--setenv", "--uid", "--gid"], 0),
    ("nsenter", ["-t", "--target"], 0), ("unshare", [], 0), ("firejail", [], 0), ("valgrind", [], 0)]}


def _words(seg: str) -> list[str]:
    """The words of one simple command, past leading VAR=x and the wrappers that run the next word (sudo -u x,
    timeout -s KILL 5, xargs -I {}, eval ...): `sudo -u root rm x` -> [rm, x]."""
    try:
        w = shlex.split(seg, posix=False)
    except ValueError:
        return []
    return _unwrap([x.strip("'\"") for x in w])


def _unwrap(w: list[str]) -> list[str]:
    while w and (re.fullmatch(r"\w+=.*", w[0], re.S) or w[0] == "&"):
        w = w[1:]
    for _ in range(6):
        head = _head(w) if w else ""
        if head not in _WRAPPERS:
            break
        if head in ("command", "type") and any(x in ("-v", "-V") for x in w[1:2]):
            break                                          # command -v x only looks x up
        takes, plain = _WRAPPERS[head]
        rest, i = w[1:], 0
        while i < len(rest):
            x = rest[i]
            if x == "--":
                i += 1
                break
            if x in takes:
                i += 2
            elif x.startswith("-") or (head == "env" and re.fullmatch(r"\w+=.*", x, re.S)):
                i += 1
            else:
                break
        rest = rest[i + plain:] if len(rest) > i + plain else []
        if not rest:
            break
        if head == "eval":
            return _words(" ".join(rest)) or w
        w = rest
    return w


def _lex_commands(cmd: str, depth: int = 0):
    """Each simple command's words as the shell splits them (quotes respected, so `python -c "a; b"` is one command),
    past wrappers, and again for the code of bash -c '...'."""
    words: list[str] = []
    for kind, text, _, _ in _lex(cmd, depth) + [("op", ";", False, False)]:
        if kind == "word":
            words.append(text)
            continue
        if text in _REDIR_OPS:
            words.append("\0")                   # the next word is a redirect target, not an argument
            continue
        w = [x for i, x in enumerate(words) if x != "\0" and (i == 0 or words[i - 1] != "\0")]
        words = []
        while w and w[0] in _KEYWORDS:
            w = w[1:]
        w = _unwrap(w)
        if not w:
            continue
        yield w
        if depth < 2 and _head(w) in _SHELLS:
            i = next((i for i, x in enumerate(w) if i and re.fullmatch(r"[-/](\w*c|command|k)", x, _I)), 0)
            if i and i + 1 < len(w):
                yield from _lex_commands(w[i + 1], depth + 1)


def _deletes_only_junk(cmd: str, root: Path, made=frozenset()) -> bool:
    """Every delete here is a plain local rm/del/Remove-Item of named paths, and each one is gone already, junk
    (temp, caches, build output), tracked by git with no uncommitted changes, or the model's own untracked scratch
    file inside the project. Anything it can't check: False."""
    for seg in _segments(cmd):
        w = _words(seg)
        if not (_DELETE.search(seg) or (w and _head(w) in _DEL_HEADS)):
            continue
        if not w or _head(w) not in ("rm", "rmdir", "del", "erase", "rd", "remove-item", "ri", "unlink"):
            return False
        cmd_style = _head(w) in ("del", "erase", "rd", "rmdir")        # their /s /q switches
        targets = [x for x in w[1:] if not x.startswith("-") and not (cmd_style and re.fullmatch(r"/[a-z]", x, _I))]
        if not targets or any(re.search(r"[*?\[$`%]", t) for t in targets):
            return False
        for t in targets:
            t = re.sub(r"^/([a-z])(/|$)", r"\1:/", t, flags=_I)           # Git Bash /c/... is C:/...
            try:
                q = Path(t).expanduser()
            except RuntimeError:                                          # ~someone who isn't a user here
                return False
            if not _recoverable(q if q.is_absolute() else root / q, root, made):
                return False
    return True


def _recoverable(p: Path, root: Path, made=frozenset()) -> bool:
    try:
        p, root = p.resolve(), root.resolve()
    except OSError:
        return False
    if not p.exists():                       # can't be sure the shell sees the same path: ask
        return False
    if JUNK & set(p.parts):
        return True
    scratch = (Path(tempfile.gettempdir()).resolve(), Path("~/.autogod/tmp").expanduser().resolve())
    if not p.is_relative_to(root) and any(p.is_relative_to(s) for s in scratch):   # scratch, not a project in Temp
        return True
    where = p.parent if p.is_file() else p
    try:
        def git(*a: str) -> str:
            r = subprocess.run(["git", "-C", str(where), *a, "--", str(p)], capture_output=True, text=True, timeout=5,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return r.stdout if r.returncode == 0 else "?"
        tracked = git("ls-files").strip()
        if tracked not in ("", "?"):
            return git("status", "--porcelain", "--ignored") == ""
        # untracked file inside the project that is the model's own scratch (made this session, or named like it)
        return p.is_file() and p.is_relative_to(root) and (pol.norm(p) in made or bool(_SCRATCH_NAME.search(p.name)))
    except (OSError, subprocess.SubprocessError):
        return False


def _deletes(cmd: str) -> bool:
    """A delete anywhere in the line: rm & co. as text, or as the command a wrapper runs (sudo -u x rm, xargs -I {} rm)."""
    return bool(_DELETE.search(cmd)) or any(_head(w) in _DEL_HEADS for _, w in _commands(cmd))


def _hidden_command(cmd: str) -> str:
    """A command whose name only exists when it runs ($x, "$@", $(echo rm), `cat cmd.txt`): no rule can read it. A
    variable the environment already holds ($HOME/bin/tool) is read through."""
    for w in _lex_commands(cmd):
        h = w[0]
        if re.search(r"[*?\[]|\{[^}]*,", h) and not re.fullmatch(r"\[\[?|\{", h):    # /???/r? x, {rm,x}
            return "this runs a command whose name is a pattern the shell expands, so it can't be checked"
        if h.startswith(("$", "`")) or "$(" in h:
            x = os.path.expandvars(h)
            if x == h or "$" in x or "`" in x:
                return "this runs a command whose name is only known when it runs, so it can't be checked"
    return ""


_DL_HEADS = {"curl", "wget", "invoke-webrequest", "iwr"}
_RUNNERS = {"bash", "sh", "zsh", "dash", "ksh", "fish", "source", ".", "python", "python3", "py", "node", "deno", "bun",
            "perl", "ruby", "php", "pwsh", "powershell", "chmod"}


def _downloaded_run(cmd: str) -> str:
    """A file fetched earlier in the same line and then run (curl -o x.sh URL && bash x.sh, chmod +x x; ./x): the same
    thing as curl URL | sh."""
    got: set[str] = set()
    for seg, w in _commands(cmd):
        h = _head(w)
        if h in _DL_HEADS:
            names = {os.path.basename(re.sub(r"[?#].*", "", x.rstrip("/"))) for x in w[1:] if "://" in x}
            explicit = False
            for i, x in enumerate(w[1:], 1):
                nxt = w[i + 1] if i + 1 < len(w) else ""
                if re.fullmatch(r"--output(-document)?=.+", x):
                    got.add(os.path.basename(x.partition("=")[2]))
                    explicit = True
                elif x in ("-o", "--output", "--output-document", "-OutFile") or (
                        re.fullmatch(r"-[a-zA-Z]*o", x) and h == "curl") or (re.fullmatch(r"-[a-zA-Z]*O", x) and h == "wget"):
                    got.add(os.path.basename(nxt))
                    explicit = True
                elif h == "curl" and (x in ("-O", "--remote-name") or re.fullmatch(r"-[a-zA-Z]*O", x)):
                    got |= names
            if h == "wget" and not explicit:
                got |= names
            got |= {os.path.basename(_unquote(m[1])) for m in _REDIRECT.finditer(seg)}
            got.discard("-")
            got.discard("")
        elif got:
            if os.path.basename(w[0]) in got or (h in _RUNNERS and any(os.path.basename(x) in got for x in w[1:])):
                return "this runs code downloaded from the internet"
    return ""


_NPM = {"npm", "pnpm", "yarn", "bun"}


def _installs(cmd: str) -> str:
    """A package install from a web address, a git repository or another index (pip install git+https://..., npm i
    github:x/y, pip -i https://other/simple): installing runs the package's own setup code, fetched from there."""
    for _, w in _commands(cmd):
        h, a = _head(w), w[1:]
        if h.startswith("python") and a[:2] == ["-m", "pip"]:
            h, a = "pip", a[2:]
        if h == "uv" and a[:1] == ["pip"]:
            h, a = "pip", a[1:]
        sub = a[0].lower() if a else ""
        if not ((h in ("pip", "pip3", "pipx", "poetry", "pdm", "uv") and sub in ("install", "add", "inject", "run"))
                or (h in _NPM and sub in ("install", "i", "add", "ci", "x", "dlx")) or h in ("npx", "bunx", "pnpx")
                or (h == "cargo" and sub == "install") or (h == "gem" and sub == "install")
                or (h == "deno" and sub in ("run", "install", "x"))):
            continue
        args = a if h in ("npx", "bunx", "pnpx") else a[1:]
        first = True
        for i, x in enumerate(args):
            val = x
            if x.startswith("-"):
                name, eq, v = x.partition("=")
                if name not in ("-i", "--index-url", "--extra-index-url", "-f", "--find-links", "--registry", "--source",
                                "--git", "--index", "--default-index", "--trusted-host"):
                    continue
                val = v if eq else (args[i + 1] if i + 1 < len(args) else "")
            shorthand = (h in _NPM or h in ("npx", "bunx", "pnpx")) and first and not x.startswith("-") and \
                re.fullmatch(r"[\w-][\w.-]*/[\w.-]+(#\S*)?", val) and not os.path.exists(val)
            if not x.startswith("-"):
                first = h not in ("npx", "bunx", "pnpx") and first
            if "://" in val or val.startswith(("git+", "github:", "gitlab:", "bitbucket:", "git@", "gist:")) or shorthand:
                host = (_URL_HOST.findall(val) or re.findall(r"git@([^:/]+)", val) or ["github.com"])[0]
                if not _own_host(host):
                    return f"this installs code from {host}, and installing runs that code"
    return ""


_LISTEN = re.compile(
    r"--?(?:host|bind|ip|listen|address|addr|bind-address|H)(?:=|\s+)['\"]?(?:0\.0\.0\.0|::|\[::\]|\*|0)(?![\w.:])"
    r"|(?<![\w.])0\.0\.0\.0:\d+|\[::\]:\d+|\bsocat\b.*-LISTEN|\bngrok\s+(http|tcp|tls|start)\b|\bcloudflared\s+tunnel\b"
    r"|\blocaltunnel\b|\blt\s+--port\b|\bbore\s+local\b|\btailscale\s+funnel\b|" + _G + r"(daemon|instaweb)\b"
    r"|\.bind\(\(\s*['\"](?:0\.0\.0\.0)?['\"]"
    r"|\b(?:vite|next\s+dev|astro\s+dev|nuxt\s+dev|webpack\s+serve|ng\s+serve|npm\s+run\s+\S+\s+--)\b[^;&|\n]*--host"
    r"(?:\s+-|\s*(?:$|[;&|\n]))", _I | re.M)


def _loopback(h: str) -> bool:
    h = h.strip("[]").lower()
    return h in ("localhost", "::1", "ip6-localhost") or h.startswith("127.") or _tailnet(h)


def _listens(cmd: str) -> str:
    """A server reachable from other machines: bound to every address (0.0.0.0, --host with no value), a file server
    that does that by default (python -m http.server, http-server, busybox httpd), or a public tunnel (ngrok,
    tailscale funnel). Bound to localhost or the tailnet it runs."""
    why = "this opens a port other machines can reach (bind it to 127.0.0.1 to keep it on this machine)"
    if _LISTEN.search(cmd):
        return why
    for seg, w in _commands(cmd):
        h, rest = _head(w), " ".join(w[1:])
        if (h.startswith("python") and re.search(r"-m\s+http\.server\b", rest)) or h in ("http-server", "live-server", "httpd") \
                or (h in ("npx", "bunx", "pnpx") and re.search(r"\b(http-server|live-server)\b", rest)) \
                or (h == "ruby" and re.search(r"-run\b.*\bhttpd\b", rest)):
            b = re.search(r"(?:--bind|-b|-a|--address|--bind-address|-p)(?:=|\s+)(\[[^\]]+\]|[\w.:-]+)", rest)
            host = b[1].rsplit(":", 1)[0] if b and re.search(r"[.:]|localhost", b[1]) and not b[1].startswith("[") else (b[1] if b else "")
            if not (host and _loopback(host)):
                return why
    return ""


_CLOUD_COPY = {"aws": ("s3", {"cp", "sync"}), "gsutil": ("", {"cp", "rsync"}), "gcloud": ("storage", {"cp", "rsync"}),
               "rclone": ("", {"copy", "copyto", "sync", "move", "moveto", "bisync"}), "s3cmd": ("", {"put", "sync", "cp"}),
               "azcopy": ("", {"copy", "cp", "sync"})}


def _cloud_copy(cmd: str) -> str:
    """Files copied up to cloud storage (aws s3 cp x s3://..., rclone copy . remote:): they leave. Downloads run."""
    for _, w in _commands(cmd):
        h = _head(w)
        if h not in _CLOUD_COPY:
            continue
        group, verbs = _CLOUD_COPY[h]
        pos = [x for x in w[1:] if not x.startswith("-")]
        if group:
            if pos[:1] != [group]:
                continue
            pos = pos[1:]
        if not pos or pos[0] not in verbs or len(pos) < 3:
            continue
        dest = pos[-1]
        if "://" in dest or (re.match(r"[\w-]+:", dest) and not _other_drive(dest) and not re.match(r"[a-z]:$", dest, _I)):
            return f"this copies files up to cloud storage ({dest})"
    return ""


def _git_sub(w: list[str]) -> int:
    """Index of git's subcommand in w (past -C dir, -c x=y, --git-dir=x, --no-pager ...), 0 when there is none."""
    i = 1
    while i < len(w):
        x = w[i]
        if x in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--exec-path", "--super-prefix"):
            i += 2
        elif x.startswith("-"):
            i += 1
        else:
            return i
    return 0


def _git_where(w: list[str], cwd: Path) -> Path:
    """The folder a git command works on: cwd, or what -C / --work-tree / --git-dir point at."""
    sub = _git_sub(w) or len(w)
    i = 1
    while i < sub:
        x = w[i]
        name, eq, val = x.partition("=")
        if x in ("-C", "--work-tree", "--git-dir") and i + 1 < len(w):
            q = pol.resolve_token(w[i + 1].replace("\\", "/"), cwd)
            cwd = (q.parent if x == "--git-dir" and q.name == ".git" else q) if q else cwd
            i += 2
            continue
        if eq and name in ("--work-tree", "--git-dir"):
            q = pol.resolve_token(val.replace("\\", "/"), cwd)
            cwd = (q.parent if name == "--git-dir" and q.name == ".git" else q) if q else cwd
        i += 1
    return cwd


_GIT_EXEC_KEY = re.compile(
    r"^(?:alias|include|includeif|pager|filter|credential|protocol|gpg|difftool|mergetool|instaweb|browser|web|uploadpack"
    r"|url)\."
    r"|\.(?:command|cmd|driver|program|helper|editor|pager|hookspath|textconv|clean|smudge|process|uploadpack|receivepack"
    r"|sshcommand|fsmonitor|askpass|gitproxy|external|path|templatedir|update|alternaterefscommand|packobjectshook"
    r"|browser|proxycommand|variant)$|^core\.worktree$", _I)
_GIT_CFG_VALUE = {"-f", "--file", "--blob", "--type", "--default", "--comment", "--value", "--url"}
_GIT_CFG_READ = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--get-color", "--get-colorbool", "--list", "-l"}


def _git_config(cmd: str, root: Path) -> str:
    """A git config write that makes git run a program later (hooks, filters, diff/merge drivers, include files, aliases,
    pagers, editors, credential helpers), a write to the account-wide (--global) or system file, or --edit.
    Reading settings, and harmless ones like user.name, run."""
    why = "this changes a git setting that can run other programs (hooks, pager, ssh command)"
    base = _real(root)
    for _, w in _commands(cmd):
        if _head(w) != "git" or not (i := _git_sub(w)) or w[i] != "config":
            continue
        flags, pos, j, a = [], [], 0, w[i + 1:]
        while j < len(a):
            x = a[j]
            if x in _GIT_CFG_VALUE:
                flags.append(x)
                if x in ("-f", "--file") and j + 1 < len(a):
                    q = pol.resolve_token(a[j + 1].replace("\\", "/"), base)
                    if q is not None and not pol.under(q, base) and not _scratch(a[j + 1], q, base):
                        return f"this changes files outside the project folder ({q})"
                j += 2
                continue
            (flags if x.startswith("-") else pos).append(x)
            j += 1
        if pos[:1] in (["get"], ["list"]) or any(f.partition("=")[0] in _GIT_CFG_READ for f in flags):
            continue
        if pos[:1] == ["edit"] or any(f in ("-e", "--edit") for f in flags):
            return why
        if pos[:1] in (["set"], ["unset"], ["rename-section"], ["remove-section"]):
            writing, pos = True, pos[1:]
        else:
            writing = len(pos) >= 2 or any(f.startswith(("--unset", "--add", "--replace-all", "--rename-section",
                                                         "--remove-section")) for f in flags)
        if writing and (any(f in ("--global", "--system") for f in flags) or (pos and _GIT_EXEC_KEY.search(pos[0]))):
            return why
    return ""


_RECURSIVE = {"grep": r"-\w*[rR]\w*|--recursive|--dereference-recursive", "egrep": r"-\w*[rR]\w*|--recursive",
              "rg": "", "ag": "", "ack": "", "tar": "", "bsdtar": "", "zip": r"-\w*r\w*", "7z": "", "7za": "",
              "cp": r"-\w*[rRa]\w*|--recursive|--archive", "rsync": "", "scp": r"-\w*r\w*", "find": "", "du": None,
              "tree": None, "ls": None}


def _holds_secrets(q: Path) -> bool:
    """A folder that has the account's keys somewhere inside: the home folder or anything above it, a config folder
    in it, or a folder that holds .ssh / .aws / .gnupg."""
    home = _real(Path.home())
    if pol.under(home, q):
        return True
    if pol.under(q, home) and len(q.relative_to(home).parts) == 1 and q.name.lower() in (".config", ".local", ".mozilla",
                                                                                          "appdata", "library", "snap"):
        return True
    try:
        return any((q / d).exists() for d in (".ssh", ".aws", ".gnupg", ".password-store"))
    except OSError:
        return False


def _bulk_secret_read(cmd: str, root: Path) -> str:
    """A recursive read (grep -r, rg, tar, zip, cp -r, find ... -exec/xargs) of a folder that holds keys: every key in
    it could reach the model or leave in the archive."""
    cwd = _real(root)
    for seg, w in _commands(cmd):
        h = _head(w)
        if h in _CDS:
            cwd = _cd(w, cwd)
            continue
        flag = _RECURSIVE.get(h, None)
        if flag is None:
            continue
        if flag and not any(re.fullmatch(flag, x) for x in w[1:]):
            continue
        if h == "find" and not re.search(r"\s-(exec|execdir|ok|okdir)\b", seg) and not re.search(r"\|\s*xargs\b", cmd):
            continue
        for t in _args(w[1:]):
            q = pol.resolve_token(t, cwd)
            if q is not None and q.is_dir() and _holds_secrets(q):
                return f"this reads all of {q}, which holds your keys (~/.ssh, ~/.aws): they could reach the model"
    return ""


def _mounts(cmd: str, root: Path) -> str:
    """docker/podman run that hands the container files outside the project (-v ~/x:/x, --mount src=/) or the whole
    machine (--privileged, --pid=host). A read-only mount is fine unless it holds keys. $PWD / $(pwd) is the project."""
    base = _real(root)
    for _, w in _commands(cmd):
        if _head(w) not in ("docker", "podman", "nerdctl"):
            continue
        pos = [x for x in w[1:] if not x.startswith("-")]
        if pos[:1] == ["container"]:
            pos = pos[1:]
        if pos[:1] not in (["run"], ["create"]):
            continue
        for j, x in enumerate(w):
            if x == "--privileged" or re.fullmatch(r"--(pid|ipc|userns|uts|cgroupns)=host|--cap-add=(all|sys_admin)", x, _I):
                return "this runs a container with full access to this machine"
            spec = ""
            if x in ("-v", "--volume", "--mount") and j + 1 < len(w):
                spec = w[j + 1]
            elif x.startswith(("--volume=", "--mount=")):
                spec = x.partition("=")[2]
            if not spec:
                continue
            if x.startswith("--mount"):
                kv = dict(p.partition("=")[::2] for p in spec.split(","))
                src, ro = kv.get("src") or kv.get("source", ""), "readonly" in kv or kv.get("ro") in ("", "true", "1")
                if kv.get("type", "volume") != "bind":
                    continue
            else:
                m = re.match(r"([a-zA-Z]:[\\/][^:]*|[^:]*)(?::[^:]*)?(?::(.*))?$", spec)
                src, ro = m[1], "ro" in (m[2] or "").split(",")
            if not src or not (src[0] in "/~.$\\" or _other_drive(src)):
                continue                                          # a named volume
            m = re.match(r"(\$\{?PWD\}?|\$\(pwd\)|`pwd`)(/.*)?$", src)
            q = base / (m[2] or "/").lstrip("/") if m else pol.resolve_token(src.replace("\\", "/"), base)
            if _other_drive(src):
                return f"this gives a container your files outside the project ({src})"
            if q is None or pol.under(q, base) or _scratch(src, q, base):
                continue
            if ro and not _holds_secrets(q) and not pol.Policy([], [], base).is_secret(q):
                continue
            return f"this gives a container your files outside the project ({q})"
    return ""


def _only_safe(cmd: str) -> bool:
    """Every part of the command only reads (or makes a folder or empty file), and nothing writes over a file."""
    if re.search(r"(^|[^>&2])>(?!>|&)\s*(?!/dev/null|nul\b)\S", cmd, _I):
        return False
    for seg in _segments(cmd):
        w = _words(seg)
        if not w:
            return False
        head = Path(w[0]).name.lower().removesuffix(".exe")
        if head == "find" and re.search(r"\s-(exec|ok|fprint)", seg):
            return False
        if head == "sed" and re.search(r"\s-i", seg):
            return False
        if head in SAFE and head != "sed":
            continue
        if not (head in _SAFE_SUB and len(w) > 1 and w[1] in _SAFE_SUB[head]):
            return False
    return True


@functools.lru_cache(maxsize=64)
def in_git(root: Path) -> bool:
    return any((d / ".git").exists() for d in (root, *root.parents))


# -- MCP tools ------------------------------------------------------------------------------------------------------

_MONEY = re.compile(r"\b(buy|pay|purchase|checkout|check out|place (your )?order|order now|subscribe|donate"
                    r"|add payment|complete (purchase|order)|confirm (and|&) pay|book now|rent)\b", _I)
_POSTS = re.compile(r"\b(send|post|publish|tweet|reply|comment|submit|upload|sign up|register|invite)\b", _I)
_GONE = re.compile(r"\b(delete|remove|unsubscribe|deactivate|close account|transfer|withdraw"
                   r"|cancel (my )?(subscription|order|account|membership))\b", _I)
_PRIVATE = re.compile(r"\b(password|passcode|pin|cvv|cvc|security code|card number|ssn|social security)\b", _I)
_GMAIL_SENDS = {"send_message", "send", "reply", "forward", "send_draft"}


def mcp(server: str, tool: str, args: dict, page: str) -> str | None:
    """Why this MCP call needs a yes; "" = run it; None = a server these rules don't know (mcp_link decides).
    page = the newest snapshot of the browser page, where a uid's button or field label is read."""
    s = server.lower()
    if "chrome" in s or "browser" in s or "playwright" in s:
        return _browser(tool, args, page)
    if "gmail" in s:
        return "this sends an email" if tool in _GMAIL_SENDS or tool.startswith("send") else ""
    if "desktop" in s or "windows" in s:
        return _desktop(tool, args)
    return None


# The desktop (Windows-MCP, Jack 2026-11-30: "we need to add real desktop control with screenshots and stuff"). Looking
# runs freely; anything that moves the mouse, types, or opens an app asks, and "allow for this session" in the ask lets
# the rest of the chat run (the ask is per server). The server's own consent countdown still shows before it takes over.
_DESKTOP_LOOKS = {"Screenshot", "Snapshot", "DisplayInventory", "ControlStatus", "Wait", "WaitFor",
                  "screenshot"}   # the laptop's Linux desktop server (GNOME/Wayland, uinput); its other tools all act


def _desktop(tool: str, args: dict) -> str:
    if tool in _DESKTOP_LOOKS or (tool == "Clipboard" and str(args.get("mode") or "get").lower() == "get"):
        return ""
    if tool == "App":
        return "this opens, moves or switches an app on your screen"
    return "this uses your mouse and keyboard"


def _browser(tool: str, args: dict, page: str) -> str:
    if tool == "upload_file":
        return "this uploads a file from this computer to a website"
    if tool == "click":
        label = _label(page, args.get("uid"))
        for rx, why in ((_MONEY, "this may spend money"), (_POSTS, "this sends or posts something"),
                        (_GONE, "this may delete or cancel something")):
            if rx.search(label):
                return f"clicks {label[:60]}: {why}"
    if tool in ("fill", "fill_form"):
        uids = [args.get("uid")] + [e.get("uid") for e in args.get("elements") or [] if isinstance(e, dict)]
        if any(_PRIVATE.search(_label(page, u)) for u in uids if u):
            return "this types into a password or payment field"
    return ""


def _label(page: str, uid) -> str:
    """The rest of the snapshot line for this uid (role and name), "" when it isn't there."""
    if not uid or not page:
        return ""
    m = re.search(rf"uid={re.escape(str(uid))}\s+(.*)", page)
    return m.group(1).strip() if m else ""
