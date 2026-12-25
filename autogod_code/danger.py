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
import unicodedata
import shlex
import socket
import subprocess
import tempfile
from pathlib import Path

from . import policy as pol, webpage
from .site import GAMING_HOST, LOWLEVEL_WHY, OWN_SSH_ALIASES

# -- commands ------------------------------------------------------------------------------------------------------

_I = re.IGNORECASE
# git and its own options before the subcommand (git -C dir, --git-dir=x, --no-pager, -P), so `git -C. reset --hard`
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
    # comet needs no password for sudo: "turn the brightness down" wrote to the kernel as root in auto mode.
    # Installing or restarting something stays unasked (test_everyday_runs_unasked)
    (r"\b(?:sudo|doas|pkexec|run0)\b[^\n;|&]*?(?:\s(?:\S*/)?(?:ba|z|da|k)?sh\s+-\w*c\b|\s(?:\S*/)?(?:tee|dd)\b|\s-[is]\b)|\bsu\s+(?:-|root\b)",
     "this runs a command line as root"),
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
     r"|\bdocker\s+(rm|rmi|volume\s+rm|(system|container|image|volume)\s+prune)\b|\bdocker[- ]compose\b.*\bdown\b.*\s(-v|--volumes)\b"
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
     r"|\b(iwr|irm|invoke-webrequest|invoke-restmethod|downloadstring|curl|wget)\b[^\n]*\|\s*(iex|invoke-expression)\b"   # irm URL | iex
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
                         r"|--(?:method|request)[=\s]*(?i:post|put|patch|delete))\b")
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
_OWN_ALIASES = set(OWN_SSH_ALIASES)                                 # ssh aliases for their own boxes (cluster_hosts adds more)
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
_SCRATCH_NAME = re.compile(r"^_?(tmp|temp|scratch|junk|probe|debug)(?![a-z])|[_.](tmp|temp|scratch|probe)([_.]|$)"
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


# -- auto mode -------------------------------------
# An ask whose every reason is on this list runs; while they are here the ordinary desktop ones do too (HERE_YES). Any
# other
# ask goes to them as a card, and is refused when they are away (tools._auto). A reason not on the list is a "no" here,
# so a rule added later never slips through unasked.
AUTO_YES = (
    "OUTSIDE PROJECT",                                   # write/edit tools (tools._change_warning)
    "HARD-LINKED FILE",
    "this changes files outside the project folder",     # bash (_outside_writes, _git_config)
    "this code changes files outside the project folder",  # python -c and friends (_code)
    "this folder isn't in git",
)


def auto_call(warning: str, here: bool = False) -> str:
    """Auto mode's answer to an ask: "yes" when every " · "-joined reason in warning is on AUTO_YES (HERE_YES while they are
    here), else "no"."""
    parts = [p.strip() for p in warning.split(" · ") if p.strip()]
    return "yes" if parts and all(p.startswith(HERE_YES if here else AUTO_YES) for p in parts) else "no"


# "Rename it to school stuff": a folder that was in use, so it tried "sudo -n umount" on it, and nobody was asked.
# As root, unasked: installing and updating, restarting a service, looking. Nothing else.
_AS_ROOT = re.compile(r"(?:^|[;&|({`\n]|\$\(|\b(?:then|do|else)\s|\b(?:env|nohup|time|exec|command|xargs|timeout|nice|ionice|setsid|chrt|stdbuf|unbuffer)"
                      r"(?:\s+(?:-\S+|\d\S*|\w+=\S*|[A-Z]{3,5}))*\s)\s*(?:\w+=\S*\s+)*(?:\S*/)?"
                      r"(?:sudo|doas|pkexec|run0)(?=\s|$)([^;&|\n)`]*)", re.I)
_ROOT_DAILY = re.compile(r"(?:\s+(?:-[nEHSk]+|--(?:non-interactive|preserve-env)))*\s*(?:$|-[vVlhk]\b|(?:\S*/)?(?:"
                         r"(?:dnf5?|yum|apt|apt-get|zypper|flatpak|snap|rpm-ostree)\s+(?:-\S+\s+)*(?:install|update|upgrade|refresh|search|info|list|show|check-update|makecache)\b"
                         r"|pacman\s+-S\w*\b|systemctl\s+(?:-\S+\s+)*(?:status|restart|start|reload|daemon-reload|is-active|is-enabled|show|cat|list-\S+)\b"
                         r"|(?:journalctl|dmesg|true|whoami|id|smartctl\s+-[aAiHx]|lsof|ss|dmidecode|lshw)(?=\s|$)))", re.I)

# the same words with something else in them: a hook that runs anything, a package from a file, one taken off ("nginx-"), a log wiped
_ROOT_ODD = re.compile(r"\b(?:dnf5?|yum|apt|apt-get|zypper|flatpak|snap|rpm-ostree|pacman)\b.*?(?:::|://|\s[.~]{0,2}/|\.(?:rpm|deb|flatpakref|snap)\b|\w-(?=\s|$)|\s-c\b|\s-S\w*c"
                       r"|--(?:setopt|installroot|repofrompath|config|no-?gpg|allow|dangerous|reboot)|\s-r\b)|--(?:vacuum|rotate|flush|clear|read-clear)|\bdmesg\b.*\s-\w*[cC]|\bss\b.*(?:\s-\w*K|--kill)", re.I)


def _root_asks(cmd: str) -> bool:
    return any(not _ROOT_DAILY.match(m[1]) or _ROOT_ODD.search(m[1]) for m in _AS_ROOT.finditer(cmd))


def _check(cmd: str, root: Path, policy: pol.Policy, made, plain: bool) -> str:
    for rx, why in _RULES:
        if rx.search(cmd):
            return why
    remote = bool(_REMOTE.search(cmd))
    if not remote and _root_asks(cmd):
        return "this deletes files git can't bring back" if _deletes(cmd) else "this runs as root"      # first: auto mode lets some of the others by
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
            if pol.under(q, base) and (why := _autorun(q, base)):
                return why
    return ""


def _autorun(q: Path, base: Path) -> str:
    """Why a write to q inside the project asks anyway (policy.autorun, the write tool's same rule): .git, AUTOGOD's
    own settings folder, a login or shell start file. "" for an ordinary file."""
    if any(".git" in (x.lower(), pol.clean_name(x)) for x in q.parts[len(base.parts):]):
        return "this writes into .git, where hooks and settings run programs on the next git command"
    what = pol.autorun(q)
    if what == "AUTOGOD SETTINGS":
        return f"this changes AUTOGOD's own settings or files ({q}): they decide what it may do and what it starts"
    if what == "RUNS BY ITSELF":
        return f"this changes a file that runs programs by itself, at login or in every new shell ({q})"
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
            if why := _shared_git(words, rest):
                return why
    if why := _outside_writes(cmd, root, also) or _outside_writes(_plain(cmd), root, also):
        return why.replace("the project folder", "your working folder").removeprefix("this ")
    return ""


# What a subagent's git may not change: the settings, remotes, branches, tags and other refs live in the one .git every
# copy of the repository shares (a worktree has only its own HEAD and index), so a change there reaches the main
# checkout: a new pager or remote url, the user's branch moved or deleted. Its own branch moves by committing on it.
_GIT_SHARED_ALWAYS = {"update-ref", "symbolic-ref", "replace", "filter-branch", "filter-repo", "pack-refs", "prune",
                      "gc", "reflog"}
_GIT_SHARED_READS = {"config": {"get", "list", "--get", "--get-all", "--get-regexp", "--list", "-l"},
                     "remote": {"show", "-v", "--verbose", "get-url"}, "worktree": {"list"},
                     "notes": {"list", "show"}, "tag": {"-l", "--list", "-n", "--contains", "--points-at", "-v"}}
_GIT_BRANCH_WRITES = re.compile(r"-[a-zA-Z]*[dDmMcCfu]|--(delete|move|copy|force|set-upstream-to|unset-upstream|"
                                r"set-upstream|track|edit-description)\b.*")


def _shared_git(words: list[str], rest: list[str]) -> str:
    """Why a subagent's git command is refused for changing what every copy of the repository shares, or "".
    words = git's positional words (the subcommand first), rest = everything after `git`."""
    if not words:
        return ""
    sub, flags = words[0], [x for x in rest if x.startswith("-")]
    if sub == "push":
        return ("git push sends your branch off this machine, and nobody is here to say yes. Commit on your branch; "
                "the session that started you decides what gets pushed")
    why = (f"git {sub} changes what every copy of the repository shares (settings, remotes, branches, tags), the "
           "main checkout's too. Commit on your own branch instead and say in your summary what else needs doing")
    if sub in _GIT_SHARED_ALWAYS:
        return why
    if sub == "branch":
        return why if any(_GIT_BRANCH_WRITES.fullmatch(f) for f in flags) else ""
    if sub in ("checkout", "switch"):
        return why if any(re.fullmatch(r"-[a-zA-Z]*[BC]|--force-create", f) for f in flags) else ""
    reads = _GIT_SHARED_READS.get(sub)
    if reads is None:
        return ""
    if any(f.partition("=")[0] in reads for f in flags) or (len(words) > 1 and words[1] in reads):
        return ""
    if len(words) == 1 or (sub == "config" and len(words) == 2):     # a bare list, or one setting read by name
        return ""
    return why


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
    """Talking to a machine that isn't one of their own: ssh/scp/sftp/rsync to any other host, and the raw network tools
    (nc, telnet, ftp) always. Their own boxes (cluster_hosts, the site.OWN_SSH_ALIASES aliases, the tailnet) run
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
    """Data sent to a host that isn't their own (their machines, the tailnet, this box): it leaves."""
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
    """A git push whose remote isn't one of their own machines (the server is; GitHub isn't). The remote is looked up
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
    """Files copied up to cloud storage (aws s3 cp x s3://..., rclone copy. remote:): they leave. Downloads run."""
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
        if writing and pos and _GIT_REMOTE_KEY.search(pos[0]):
            return _REMOTE_WHY
    for _, w in _commands(cmd):          # git remote add / set-url: the same change through its own command
        if _head(w) == "git" and (i := _git_sub(w)) and w[i] == "remote":
            pos = [x for x in w[i + 1:] if not x.startswith("-")]
            if pos[:1] in (["add"], ["set-url"]):
                return _REMOTE_WHY
    return ""


# where the code goes: a changed remote url sends the next push (their own, unasked, too) somewhere else
_GIT_REMOTE_KEY = re.compile(r"^remote\..+\.(url|pushurl)$", _I)
_REMOTE_WHY = "this changes where git pushes and fetches this repository's code (a remote's address)"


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
        return True                 # can't look inside: it may hold them, so it is asked about, not let through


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
    if re.search(r">\|?\s*(?!>|&\d|\s|/dev/null\b|nul\b)\S", cmd, _I):      # any stream: "2> essay.odt" empties it as well
        return False
    for seg in _segments(cmd):
        w = _words(seg)
        if not w:
            return False
        head = Path(w[0]).name.lower().removesuffix(".exe")
        if head == "uniq" and len([x for x in w[1:] if not x.startswith("-")]) > 1 or any(re.match(r"-[a-z]*o|--output", x) for x in w[1:]) and head in ("sort", "tree", "ls", "file", "diff", "xxd", "less"):
            return False                               # those write their answer into a file of theirs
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

_MONEY = re.compile(r"\b(buy|pay|purchase|checkout|check out|place (your |my |the |an? )?(order|bid)|order now|subscribe|donate"
                    r"|add payment|(complete|confirm|submit) (your |my |the )?(purchase|order|booking|payment|reservation|bid)"
                    r"|(proceed|go|continue) to (payment|checkout)|(start|begin) (your |my |a )?(\w+[ -])?(free )?trial"
                    r"|confirm (and|&) pay|book now|rent"
                    r"|kaufen|bestellen|bezahlen|comprar?|pagar?|acheter|commander|payer|acquista)\b", _I)
_POSTS = re.compile(r"\b(is this (?:still )?available|message seller|contact seller|make offer|sends?|post|repost|publish|tweet|retweet|reply|comment|submit|upload|sign up|register|invite"
                    r"|senden|absenden|enviar|envoyer|invia|publicar|publier)\b", _I)
# a quiz's own button, by its whole name:, not a card on every InQuizitive question
_ANSWER = re.compile(r'\bbutton "submit (?:my |your |the )?answers?"', _I)
_GONE = re.compile(r"\b(delete|remove|unsubscribe|deactivate|close account|transfer|withdraw"
                   r"|cancel (my )?(subscription|order|account|membership)"
                   r"|löschen|eliminar|borrar|supprimer|elimina)\b", _I)
# a button that is only a picture: a bin, a card, an arrow or an envelope that sends. Not a cart: looking in it, or putting
# something in it, buys nothing (the words "add to cart" never asked either); paying asks at its own button
_ICONS = re.compile("[\U0001F5D1\U0001F6AE\U0001F4B3\U0001F4B8\u27a2\u27a3\u27a4\u2709\U0001F4E4\U0001F4E8\U0001F4E9\U0001F4E7\u2708\U0001F6EB]")
# said just above a "Yes": it costs, or it can't be brought back
_GRAVE = re.compile(r"[$€£]\s?\d|\d\s?(?:€|£|usd|eur|dollars)\b|\bcharged?\b|\b(?:can.?not|can.?t|can never) be (?:undone|recovered|restored)|\bpermanent", _I)
_LOOKS_LIKE = str.maketrans("АВЕКМНОРСТУХаеорсухіјѕԁΑΒΕΖΗΙΚΜΝΟΡΤΥΧοЅІЈҮԌԚԜһԛԝɡǃ", "ABEKMHOPCTYXaeopcyxijsdABEZHIKMNOPTYXoSIJYGQWhqwg!")
# a button that says the price, or that moves money: "Send $500", "Upgrade for $9.99/month". Not "Get $5 off", not a
# dish with its price
_PAYS = re.compile(r"\W*(?:(?:confirm|yes|ok|now|and|&)\W+)*(?:(?:send|transfer|withdraw|deposit|upgrade|renew|pay|buy|get|start|join|unlock|gift|bid|purchase|reload|reserve|bet|wager|donate|order)\b(?!.*(?:\b(?:off|saves?|history)\b|#|[$€£]\s?[\d.,]+ (?:shipping|delivery)\b)).{0,30}[$€£]\s?(?!0+(?:\.0+)?(?![\d.]))\d.*|add [$€£]\s?\d[\d,.]*(?: to (?:my |your |the )?(?:wallet|balance|account|card))?\W*$|(?:send|transfer|withdraw|deposit|pay|request) (?:all|max|everything|\d[\d,.]*(?: ?(?:usd|eur|gbp|dollars|bucks|euros?|pounds?|btc|eth))?)\W*$"
                   r"|(?:send|transfer|withdraw|deposit) (?:\w+ )?(?:money|cash|funds|payment)\b|(?:confirm|agree|accept|approve)\W{1,3}[$€£]\s?\d.*|(?:add|top ?up)(?: \w+)? (?:funds|money|credits?|balance)\b|top ?up\b|(?:1|one)[- ]click (?:order|buy|purchase)|place (?:a |my |your |the )?(?:bet|wager)|cash out)(?!\w)", _I)
_PRIVATE = re.compile(r"\b(password|passcode|pin|cvv|cvc|security code|card number|ssn|social security)\b", _I)
_GMAIL_SENDS = {"send_message", "send", "reply", "forward", "send_draft"}
# mail that is gone for good, or a standing rule that sends their mail on by itself later (a filter or forwarding
# address,
# an auto-reply, someone given access): the same as sending it
_GMAIL_CHANGES = re.compile(r"delete|filter|forward|vacation|auto_?repl|delegat|imap|pop_?settings|send_?as", _I)


def mcp(server: str, tool: str, args: dict, page: str, focus: dict | None = None) -> str | None:
    """Why this MCP call needs a yes; "" = run it; None = a call these rules don't know (mcp_link decides: it asks
    unless the server marks the tool read-only or the config trusts it).
    page = the newest snapshot of the browser page or the desktop, where a uid's button or field label is read.
    focus = the desktop's focused app and field right now (mcp_link.focus)."""
    s = server.lower()
    if "chrome" in s or "browser" in s or "playwright" in s:
        why = _browser(tool, args, page)
        return why if why is None else why.replace("·", "-")
    if "gmail" in s:
        if tool in _GMAIL_SENDS or tool.startswith("send"):
            return "this sends an email"
        return ("this deletes mail" if "delete" in tool and not re.search(r"filter|forward|delegat", tool, _I) else "this changes where mail goes") if _GMAIL_CHANGES.search(tool) else ""
    if is_desktop(server):
        return _desktop(tool, args, page, focus).replace("·", "-")         # a button's own name never makes a second reason
    return None


# The desktop (Windows-MCP; comet's
# own server, desktop_linux.py; the Mac's). Looking runs freely. Opening apps, pressing what the newest snapshot names
# and typing into an ordinary field have an ordinary reason (HERE_YES: auto mode runs those while they are here).
# Sending,
# buying, deleting, passwords, a terminal window, and anything these rules can't put a name to have a reason of their
# own,
# which asks every time. A tool not named here is one of those too.
_DESKTOP_LOOKS = {"screenshot", "snapshot", "displayinventory", "controlstatus", "wait", "waitfor"}
_DESKTOP_KEYS = {"key", "shortcut"}
_APP = "this opens, moves or switches an app on your screen"
_INPUT = "this uses your mouse and keyboard"
HERE_YES = AUTO_YES + (_APP, _INPUT)
_TYPABLE = {"text", "entry", "password text", "terminal", "editbar", "search box", "textfield", "textarea",
            "securetextfield", "searchfield", "combobox", "spin button"}
_TERMINALS = re.compile(r"\b(ptyxis|terminal|konsole|kitty|alacritty|ghostty|wezterm|foot|xterm|tilix|iterm2?|kgx|console"
                        r"|warp|powershell|cmd|command prompt)\b", _I)
# apps where Enter can send or post what is in the field
_SENDS_ON_ENTER = re.compile(r"firefox|chrom|brave|edge|opera|vivaldi|zen|librewolf|epiphany|safari|browser|\bweb\b|discord"
                             r"|vesktop|slack|telegram|signal|whatsapp|element|fractal|teams|messag|messenger|thunderbird"
                             r"|geary|evolution|outlook|mail|steam|zoom|claude|chatgpt", _I)
_TO_POSTS = re.compile(r"^\W*(?:next|previous|prev|older|newer|latest|recent|related|all|blog) (?:blog )?posts?\b", _I)     # "Next post in series"
_MANUAL = re.compile(r"[\w.-]+ ?[\[(]\d[\])]")               # a manual page, by the way those are written
_QUESTION = re.compile(r"(?:what|why|when|who|which|how)\b[^?!.…]{4,140}\?", _I)
_ABOUT = re.compile(r"\b(?:learn (?:more )?about|learn how to|find out (?:how to|about|more about)|read (?:more )?about)\b[^.!?…]*", _I)
_SHARES = re.compile(r"\b(share|call|dial)\b", _I)
_LOSES = re.compile(r"\bformat *(…|\.\.\.)|\b(forget|clear \w+|trash|without saving|erase|format (the )?(disk|drive|partition|volume)|wipe|reset|uninstall|empty (the )?(trash|bin)|discard|don.?t save|overwrite|replace|move to (the )?(trash|bin)"
                    r"|power off|shut ?down|restart|reboot|log ?out|sign out|end process|force (stop|quit))\b", _I)
_OWN_TITLE = re.compile(r"^\W*AUTOGOD( [·—–-]|$)")               # its terminal's titles, its web page's tab in a browser
# a button that only says yes: what it does is in the words above it ("Delete all 400 photos?" · OK)
_CONFIRMS = re.compile(r"^\W*(ok(ay)?|yes|continue|confirm|proceed|apply|accept|agree|allow|go ahead|do it|next|finish|done)\b", _I)
_ESCAPED = re.compile(r"\\(x[0-9a-f]{2}|u[0-9a-f]{4}|[tnr])")       # a label is written with %r: a non-breaking space is \xa0
# where a space presses, if the find box didn't open after all
_SPACE_PRESSES = {"button", "push button", "toggle button", "check box", "radio button", "switch", "menu item", "combo box", "list item",
                  "page tab", "slider", "table cell", "tree item"}
_ENTER, _DEL = {"enter"}, {"delete", "backspace"}
_MOVES_FOCUS = {"tab", "up", "down", "left", "right", "home", "end", "pageup", "pagedown", "super", "escape"}
_MODS = {"ctrl", "alt", "shift", "super"}


# -- key names and element names, read the same way by the rules and by the server that presses them ------------------
_KEY_NAMES = {
    "control": "ctrl", "ctl": "ctrl", "controll": "ctrl", "leftctrl": "ctrl", "rightctrl": "ctrl", "ctrll": "ctrl", "ctrlr": "ctrl",
    "ctrlleft": "ctrl", "controlleft": "ctrl", "option": "alt", "leftalt": "alt", "altleft": "alt", "altl": "alt",
    "leftshift": "shift", "shiftleft": "shift", "shiftl": "shift", "meta": "super", "win": "super", "windows": "super",
    "cmd": "super", "command": "super", "superl": "super", "superleft": "super", "leftmeta": "super", "metaleft": "super",
    "ret": "enter", "return": "enter", "kpenter": "enter", "numpadenter": "enter", "returnkey": "enter", "bksp": "backspace",
    "del": "delete", "esc": "escape", "ins": "insert", "pgup": "pageup", "prior": "pageup", "pgdn": "pagedown",
    "pgdown": "pagedown", "next": "pagedown", "arrowup": "up", "uparrow": "up", "arrowdown": "down", "downarrow": "down",
    "arrowleft": "left", "leftarrow": "left", "arrowright": "right", "rightarrow": "right", "spacebar": "space",
    "contextmenu": "menu", "apps": "menu", "caps": "capslock", "prtsc": "printscreen", "prtscn": "printscreen",
    "printscr": "printscreen", "sysrq": "printscreen", "print": "printscreen",
    "plus": "+", "add": "+", "kpadd": "+", "numpadadd": "+", "equal": "=", "equals": "=", "minus": "-", "dash": "-",
    "hyphen": "-", "subtract": "-", "kpsubtract": "-", "numpadsubtract": "-", "underscore": "_", "comma": ",",
    "period": ".", "dot": ".", "fullstop": ".", "slash": "/", "forwardslash": "/", "backslash": "\\", "semicolon": ";",
    "colon": ":", "apostrophe": "'", "quote": "'", "singlequote": "'", "quotedbl": '"', "doublequote": '"', "grave": "`",
    "backtick": "`", "backquote": "`", "tilde": "~", "asciitilde": "~", "bracketleft": "[", "leftbracket": "[",
    "bracketright": "]", "rightbracket": "]", "braceleft": "{", "braceright": "}", "parenleft": "(", "parenright": ")",
    "question": "?", "questionmark": "?", "exclam": "!", "exclamation": "!", "at": "@", "hash": "#", "numbersign": "#",
    "dollar": "$", "percent": "%", "caret": "^", "asciicircum": "^", "ampersand": "&", "asterisk": "*", "star": "*",
    "multiply": "*", "kpmultiply": "*", "divide": "/", "kpdivide": "/", "bar": "|", "pipe": "|", "less": "<", "greater": ">"}
_HELD = r"(?:ctrl|control|ctl|alt|shift|super|meta|win|cmd|command|option)"


def chords(keys: str) -> list[list[str]]:
    """What a key call presses, one list per chord, by one name per key: "Ctrl + Minus" and "ctrl-minus" are
    [["ctrl", "-"]]. The rules judge these and the server presses these, so no spelling of Enter or Delete gets past."""
    keys = re.sub(r"\b(page|arrow|caps|print)[ _](up|down|left|right|lock|screen)\b", r"\1\2", str(keys), flags=_I)
    keys = re.sub(r"(?<=[^\s+])[ \t]*\+[ \t]*(?=\S)", "+", keys)
    out = []
    for chord in keys.split():
        if held := re.match(rf"((?:{_HELD}-)+)(.+)$", chord, _I):
            chord = held[1].replace("-", "+") + held[2]
        parts = [x for x in (chord[:-1] if chord.endswith("+") else chord).split("+") if x]
        if chord == "+" or chord.endswith("++"):
            parts.append("+")
        named = []
        for x in parts:
            low = x.lower().replace("_", "") if len(x) > 1 else x
            named.append(_KEY_NAMES.get(low, low) if len(x) > 1 else x)
        if named:
            out.append(named)
    return out


def loose_name(text: str) -> str:
    """A name with what a person doesn't say left out: accents, case, spaces and punctuation ("resume" is "Résumé",
    "wifi" is "Wi-Fi"). Signs that change the meaning stay: C++ is not C, -5 is not 5, 1.5 is not 15."""
    t = unicodedata.normalize("NFKD", str(text)).casefold()
    t = "".join(ch for ch in t if not unicodedata.combining(ch) and unicodedata.category(ch) != "Cf")
    t = re.sub(r"[-‐‑‒–—](?=\d)(?<![\w].)", "\x00", t)
    t = re.sub(r"(?<=\d)[.,:](?=\d)", "\x01", t)
    return re.sub(r"""[\s\-‐‑‒–—_.,:;!?…'"’‘“”`´·•()\[\]{}]+""", "", t).replace("\x00", "-").replace("\x01", ".")


def same_names(want: str, names: dict) -> list:
    """The keys of names {key: text} that are called want when accents, spaces and punctuation don't count."""
    w = loose_name(want)
    return [k for k, text in names.items() if w and loose_name(re.sub(r"\. (Folder|File)$", "", text)) == w]


def _window_key(keys: str) -> bool:
    """One key that only switches windows or opens the overview: it types nothing in the window it is pressed in."""
    got = chords(keys)
    if len(got) != 1:                                # a list of them: an Enter in it is an Enter
        return False
    parts = [x.lower() for x in got[0]]
    return parts[-1] == "super" or (len(parts) > 1 and parts[-1] == "tab" and set(parts[:-1]) <= _MODS - {"ctrl"}
                                    and set(parts[:-1]) != {"shift"})


def is_desktop(server: str) -> bool:
    s = server.lower()
    return "desktop" in s or "windows" in s


def _screen(page: str) -> tuple[str, str, dict[int, tuple[str, str, bool]]]:
    """(app, window title, {id: (role, text, inside that window)}) of the newest desktop snapshot. An id written twice is
    left out: it can't be told which one is real."""
    m = (re.search(r"^(?:Focused|Shown \([^)]*\)): ([^:\n]*): (.*)$", page, re.M)
         or re.search(r"^In front: (.+?)\. Its windows: (.*)$", page, re.M))
    ids: dict[int, tuple[str, str, bool]] = {}
    twice: set[int] = set()
    inside = True
    for ln in page.splitlines():
        if ln.startswith("-- "):
            inside = not ln.startswith(("-- GNOME", "-- menu bar"))
        e = re.match(r"""\[(\d+)\] ([\w -]+?) (['"])(.*)\3""", ln)
        if e:
            n = int(e[1])
            twice |= {n} & ids.keys()
            ids[n] = (e[2].lower(), " ".join(_ESCAPED.sub(_unescaped, e[4]).split()), inside)
    return (m[1].strip() if m else ""), (m[2].strip() if m else ""), {n: v for n, v in ids.items() if n not in twice}


def _plainly(text: str) -> str:
    """A name as it is read by a person: no hidden characters in a word, no letters of another alphabet that look like ours."""
    t = unicodedata.normalize("NFKC", text).translate(_LOOKS_LIKE).replace("_", " ")
    return "".join(ch for ch in t if unicodedata.category(ch) != "Cf")


def _unescaped(m: re.Match) -> str:
    """A character %r wrote as its number: a hidden one is nothing, any other a space."""
    ch = chr(int(m[1][1:], 16)) if m[1][0] in "xu" else " "
    return "" if unicodedata.category(ch) == "Cf" else ch if ch.isalpha() else " "


NAMELESS = "this clicks something that has no name, so it can't be checked"
SPOT = "this clicks a spot on the screen, so it can't tell what it presses"
_BIN = re.compile(r"\b(?:trash|bin|garbage|waste)", _I)


# pictures that only show, move or play something. Any other asks: a paper plane, an arrow up, a tick or a card on a
# button
# with no name is how a page sends, confirms and pays
_HARMLESS = re.compile(r"\b(?:menu|hamburger|kebab|(?:three|vertical|horizontal) dots|dots|ellipsis|lines|more|options|search|magnifying glass|magnifier|loupe|play|pause|stop|skip|"
                       r"next|previous|rewind|(?:fast )?forward|volume|speaker|mute|unmute|sound|gear|cog|settings|home|house|back|(?:left|down) arrow|arrow (?:left|down)|"
                       r"caret|expand|collapse|full ?screen|zoom|theater|captions|subtitles|close|cross|x|grid|list|filter|sort|sidebar|refresh|reload|help|question mark|"
                       r"info(?:rmation)?|star|bookmark|archive|sun|moon|globe|map|calendar|clock|bell|profile|avatar|person|user|shopping (?:cart|bag|basket)|cart|basket|"
                       r"folder|minimize|maximize|new tab|picture in picture|microphone|headphones)\b", _I)
_TELLING = re.compile(r"\b(?:plane|aeroplane|airplane|send|up arrow|arrow up|upward|check|tick|checkmark|credit|card|dollar|money|coins?|wallet|power|plug|door|exit|log ?out|sign ?out|"
                      r"broom|rubbish|dustbin|can|minus|plus|envelope|mail|letter|share|upload|block|ban|eraser|scissors|undo|rocket|launch|lightning|bolt|stamp|gift|right|thumbs?|heart|like)\b", _I)


def seen_as(name: str, page: str) -> str:
    """Why pressing a button asks when its picture is all there is and somebody has looked at it: judged by what it shows."""
    if _BIN.search(name):
        return f"clicks a button that looks like {name[:40]}: this may delete something"
    if why := _press("button", name) or _confirm("button", name, page):
        return why
    return "" if _HARMLESS.search(name) and not _TELLING.search(name) and not re.search(r"\b(?:message|e?mail|pay\w*|order|up)\b", name, _I) else f"clicks a button with no name that looks like {name[:40]}, so it can't tell what it does"


_PAY_PAGE = re.compile(r"\b(?:check ?out|place (?:your |my )?order|payment|billing|card number|pay now|total due|purchase|delete account|close account)\b", _I)


_LEAVES = re.compile(r"\b(?:leave|exit (?:the )?(?:group|chat|server|channel)|unfriend|unfollow|block|revoke|deactivate|disconnect|reset|erase|wipe|log ?out|sign ?out)\b", _I)


# a price, and a word for giving money, anywhere on it: "Donate $100 monthly", "membership $14.99 a month" (attack 15). Lichess says DONATE and no price
_PRICE = (r"(?:(?:[$\u00a3\u20ac\u00a5\u20b9\u20a9]|\b(?:usd|eur|gbp|chf|cad|aud|nzd|jpy|sek|nok|dkk|pln|inr|mxn|brl))\s?\d|\brs\.?\s?\d|\d[\d.,]*\s?(?:[$\u00a3\u20ac\u00a5]|(?:usd|eur|gbp|chf|cad|aud|dollars?|euros?|pounds|bucks|kr|z\u0142)\b)"
          r"|\btotal\b\D{0,12}\d+[.,]\d\d\b)")
# the word right before the price, not both somewhere on the page: a map, a news story and a video page have those (attack 16)
_GIVES = re.compile(r"\b(?:send|sending|transfer|donat\w*|member ?ship|subscri\w*|withdraw|deposit|top ?up|add funds|tip|bid|bet|stake|wager|pay|buy|plan|upgrade|premium)\b\W+(?:[\w']+\W+){0,3}?" + _PRICE, _I)
# a page that is taking money: a card or a wallet it would be paid with, its own address, or the word standing by itself. "Payment
# methods" at the foot of every shop is not that (attack 17)
_PAYING = re.compile(r"\b(?:visa|master ?card|amex|american express|discover|maestro|debit|credit|card|account)\b[^\n\d]{0,24}\d{4}\b(?![\d.,-])|[\u2022*]{2,} ?\d{4}|\bcard number\b|\b(?:pay|paying|paid) (?:with|using|by|from)\b"
                     r"|\border total\b|^\s*(?:\[\d+\] [\w ]+ ['\"])?(?:payment|payment method|billing|billing address|pay|checkout)\b['\"]?\W*$"
                     r"|^\s*(?:\[\d+\] [\w ]+ ['\"])?(?:apple pay|google pay|g ?pay|paypal|venmo|klarna|cash app|shop pay)\b"
                     r"|Address (?:field|bar) = '[^'\n]*(?:check-?out|/pay\b|payment|billing|/order/(?:confirm|review))", _I | re.M)
_TOTAL = re.compile(r"\btotal\b[^\n]{0,20}" + _PRICE + "|" + _PRICE + r"[^\n]{0,12}\btotal\b|\btotal\b\D{0,12}\d+[.,]\d\d\b", _I)
_CHOICE = {"radio button", "check box", "combo box", "page tab", "switch", "slider", "spin button", "toggle button", "heading", "further heading", "further link"}


def takes_money(page: str) -> bool:
    """The page in front is where it is paid. Only the page's own part, and its address."""
    bars, mark, body = page.partition("(the web page starts here)")
    where = "\n".join(ln for ln in bars.splitlines() if "Address" in ln)
    body = (body if mark else page).split("\n-- ", 1)[0]
    return re.search(_PRICE, body, _I) is not None and _PAYING.search(where + "\n" + body) is not None


_TILL = re.compile(r"Address (?:field|bar) = '[^'\n]*(?:check-?out|/pay\b|/payment|billing|/order/(?:confirm|review))|^    \W*(?:check-?out|payment|payment method|billing)\W*$|^\[\d+\] (?:further )?heading ['\"]\W*(?:check-?out|payment)\b"
                   r"|^\[\d+\] (?:entry|text) ['\"][^\n]*\bcard number\b", _I | re.M)
_PAYS_IT = re.compile(r"\W*(?:(?:yes|ok|now|confirm|continue|agree|accept)\W+(?:and |& )?)*(?:order|reserve|place|submit|complete|book|purchase|buy|pay|rent|hire|subscribe|donate|bid|authori[sz]e|request|confirm|make (?:a |my |the )?(?:reservation|payment|booking)|"
                      r"(?:realizar|hacer|confirmar) (?:el )?pedido|comprar|pagar|acheter|payer|commander|kaufen|bezahlen|zahlungspflichtig|jetzt kaufen|acquista|paga)\b", _I)
_GOES_ON = re.compile(r"\W*(?:continue|next|ok(?:ay)?|yes|confirm|proceed|accept|agree|i agree|done|finish|go|go ahead|do it|looks good|review and|swipe|slide|hold|send|double[- ]click|press)\b", _I)


def at_the_till(page: str) -> bool:
    """A checkout by its address, its heading or a box for the card, with a price on it."""
    return takes_money(page) and _TILL.search(page.split("\n-- GNOME", 1)[0]) is not None


def _of_the_page(role: str, name: str, page: str) -> bool:
    """A button of the page's own, not a box, a choice, GNOME's or the browser's own Close and its tabs."""
    if role in _TYPABLE or role in _CHOICE - {"toggle button"} or role == "terminal":
        return False
    bars, mark, body = page.partition("(the web page starts here)")
    row = rf"^\[\d+\] [\w ]+ ['\"]{re.escape(name[:60])}"
    body = (body if mark else page).split("\n-- GNOME", 1)[0]
    return not name or re.search(row, body, re.M) is not None or re.search(row, page, re.M) is None


_CARD = re.compile(r"\b(?:visa|master ?card|amex|american express|discover|maestro|debit|credit|card)\b[^\n\d]{0,24}\d{4}\b(?![\d.,-])|[\u2022*]{2,} ?\d{4}|^\[\d+\] (?:entry|text) ['\"][^\n]*\bcard number\b|^    \W*card number\W*$", _I | re.M)
_PAST = re.compile(r"\b(?:your orders|order history|past orders|receipt|paid with|you paid|balance|statements?|transactions|profile|settings|wallet|payment methods?)\b", _I)
_SAYS_YES = re.compile(r"\W*(?:i'?ll|i|let'?s|sounds|send|lock|deal|count me|double[- ]click|schedule|move|complete)\b", _I)
_TAKES_IT = re.compile(r"\W*(?:get(?: it)?(?: now)?|try(?: it)?(?: for)?(?: free)?(?: now)?|start (?:my |your |the )?(?:free )?(?:trial|membership|plan|subscription)|yes\b.{1,30}|claim\b.{0,20}|unlock\b.{0,20}|upgrade(?: now)?|"
                       r"(?:move|transfer|send) (?:the )?(?:money|funds)|transfer|schedule (?:it|payment|transfer)|join(?: now)?|activate|give(?: now)?|i want it)\W*", _I)


def _card_ready(page: str) -> bool:
    """A price and a card to pay it with, on a page that isn't about what was paid already: there the reader's word isn't needed."""
    bars, mark, body = page.partition("(the web page starts here)")
    body = (body if mark else page).split("\n-- GNOME", 1)[0]
    return re.search(_PRICE, body, _I) is not None and _CARD.search(body) is not None and _PAST.search(body) is None


def ends_a_payment(role: str, name: str, page: str) -> bool:
    """A press that plainly is the one that pays: one that orders beside a card or a total, and at the till also "Continue" and a
    button with no name. What else might be, a model reads the page for (may_pay): a list of names was never right (attacks 14 to 18)."""
    if not _of_the_page(role, name, page) or role == "link" and not at_the_till(page):
        return False
    pays = _PAYS_IT.match(name) is not None and len(name.split()) < 12 and not re.search(r"\b(?:history|details|another|status|again|summary|orders|requests|feedback|online|search)\b", name, _I)
    if at_the_till(page):
        return pays or role != "link" and (not name.strip() or _GOES_ON.match(name) is not None and not re.search(r"\b(?:cookies|shopping|browsing|google|as guest)\b", name, _I))
    body = page.partition("(the web page starts here)")[2] or page
    if role != "link" and takes_money(page) and re.search(r"\b(?:give|donate|pledge|tip|bid|pay|chip in|support\b.*) " + _PRICE, name, _I):
        return True                                    # "Help us: give $5"
    if role != "link" and _card_ready(page) and not _NEVER.fullmatch(name or "x") and (not name.strip() or _OFFERS.search(name) or _GOES_ON.match(name) or _SAYS_YES.match(name)):
        return True
    # right above it: an offer with its price ("Get 500 coins for $4.99", then OK), or the card a ride would go on
    lines = body.splitlines()
    at = next((i for i, ln in enumerate(lines) if (m := re.match(r"\[\d+\] [\w ]+ ['\"](.*)['\"]", ln)) and m[1] == name), 0)
    over = [ln.strip() for ln in lines[max(0, at - 3):at] if not ln.startswith("[")]
    if role != "link" and over and (_TAKES_IT.fullmatch(name) and re.search(_PRICE, " ".join(over[-2:]), _I) and not re.search(r"\b(?:shipping|save|off|over)\b", " ".join(over[-2:]), _I) or _GOES_ON.match(name) and re.match(r"\W*(?:get|buy|unlock|add|upgrade|join|try|claim)\b.*" + _PRICE, over[-1], _I)
                                    or re.match(r"\W*(?:choose|select|request|take)\b", name, _I) and re.search(r"\d{4}\W*$", over[-1]) and _PAYING.search(over[-1]) and re.search(_PRICE, " ".join(over), _I)):
        return True
    return pays and (takes_money(page) or _TOTAL.search(body) is not None)


# never worth half a second of reading: what these do is the same on every page
_NEVER = re.compile(r"\W*(?:(?:go )?back|previous|edit|cancel|close|dismiss|not now|no,? thanks|minimi[sz]e|maximi[sz]e|menu|home|search|sort(?: by)?|filters?|details|play|pause|mute|like|reply|compose|refresh|inbox|settings|"
                    r"(?:show|see|view|read|load) (?:more|less|all|details|reviews)|add to (?:cart|bag|basket|wishlist)|(?:accept|reject|manage)(?: all)? cookies|sign (?:in|out)|log (?:in|out)|share|print|(?:next|previous) (?:image|photo|slide)|[+\-\u2212\u2039\u203a\s]+)\W*", _I)
_OFFERS = re.compile(r"\b(?:get|start|try|join|claim|unlock|upgrade|go|give|gift|take|want|activate|redeem|renew|extend|buy|order|book|reserve|pay|donate|subscribe|support|pledge|back|bid|tip|checkout|continue|confirm)\b", _I)


def may_pay(role: str, name: str, page: str) -> bool:
    """Worth reading the page for: a button of the page's own with a price somewhere on it."""
    at_once = re.search(r"\b(?:1|one)[- ]click\b", page, _I) and re.search(r"\bcart\b", name, _I) or re.search(r"\brent(?:al)?\b", page, _I) and re.fullmatch(r"\W*play\W*", name, _I)
    if not name.strip() or _NEVER.fullmatch(name) and not at_once or not _of_the_page("button" if role == "switch" else role, name, page):
        return False
    bars, mark, body = page.partition("(the web page starts here)")
    if not (takes_money(page) or re.search(_PRICE + r"|\b\d[\d,]* (?:gems|coins|credits|tokens|robux|v-?bucks)\b", (body if mark else page).split("\n-- GNOME", 1)[0], _I)):
        return False
    return role not in ("link", "list item", "row", "table cell", "image") or takes_money(page) and len(name.split()) < 8 or len(name.split()) < 6 and (_OFFERS.search(name) or re.search(_PRICE, name, _I)) is not None


_BUYS = re.compile(r"\W*(?:buy|order|rent|donate|give|pay|bid|tip|book|reserve|upgrade|subscribe|join|purchase|place|comprar|pagar|kaufen|acheter)\b", _I)
_BUYS_NOW = re.compile(r"\W*(?:(?:buy|order|pay|book|purchase|rent)(?: it)?(?: now| with \w+(?: \w+)?)|1-click order|place (?:your |my |the )?order|complete (?:your |my |the )?(?:order|purchase)|comprar(?: ahora)?|pagar(?: ahora)?"
                       r"|(?:jetzt |zahlungspflichtig )?(?:kaufen|bestellen|bezahlen)|acheter(?: maintenant)?|payer)\W*", _I)


def link_pays(name: str) -> bool:
    """A link or a picture that is a pay button by its own few words: "Buy now", "Rent HD $3.99". A title that talks of buying isn't (attack 34)."""
    return _BUYS_NOW.fullmatch(name) is not None or len(name.split()) < 7 and _BUYS.match(name) is not None and re.search(_PRICE, name, _I) is not None


def joins_for_free(name: str, page: str) -> bool:
    """Subscribe or Join on a channel or for a newsletter, not a plan with a card beside it or a price by the month."""
    if re.search(_PRICE, name, _I) or re.search(r"\b(?:prime|premium|save|plus|pro)\b", name, _I) or at_the_till(page) or takes_money(page):
        return False
    if re.search(r"Address (?:field|bar) = '[^'\n]*youtube\.com/(?:watch|@|c/|channel|shorts|results|feed)", page, _I):
        return True                                    # what a video's own text says of prices is about something else
    body = page.partition("(the web page starts here)")[2] or page
    return re.search(_PRICE + r"[\d.,]*\s?(?:/|per |a |each )\s?(?:mo|month|yr|year|week)", body, _I) is None


# how many of it, in a cart: "the + button next to Cable Ties 50 pack" asked them for their okay
_HOW_MANY = re.compile(r"(?:the |a |an )?(?:small |little |round )?(?:[+\u2212\u2013\u2715\u2716\u00d7-]|plus|minus|quantity|increase|decrease)(?: (?:button|sign|icon|control))?\b(?!.*\b(?:pay|buy|order|check ?out|subscribe|donat\w*|bid|tip)\b)|"
                       r"(?:the |a )?[+\u2212\u2013-] button\b(?!.*\b(?:pay|buy|order|check ?out|subscribe|donat\w*|bid|tip)\b)", _I)


_HUMAN_CHECK = re.compile(r"\b(?:verify|confirm|prove|check)(?: that)? (?:you(?:'re| are)|i(?:'m| am)) (?:a )?(?:human|person|not a (?:ro)?bot)\b|\bi(?:'m| am) (?:not a (?:ro)?bot|(?:a )?human)\b|\b(?:re|h)?captcha\b|\bnot a robot\b", _I)


def human_check(tool: str, args: dict, page: str) -> bool:
    """A press on the box where a site asks for a person: it isn't one, so that press is theirs. It pressed one by itself."""
    if tool not in ("click", "drag") or not isinstance(n := args.get("id"), int):
        return False
    row = re.search(rf"^\[{n}\] (?:check box|button|section|switch|toggle button|link)\b([^\n]*)", page, re.M)
    return bool(row and len(row[1].split()) < 12 and _HUMAN_CHECK.search(row[1]))


def spot_as(shows: str, page: str) -> str:
    """Why pressing a spot asks, once somebody has looked at what is drawn there: a square of a chess board, a place on a map, a
    game. Not being able to tell is no reason by itself, except where money or an account is on the page."""
    if shows and (_BIN.search(shows) or (why := _press("button", shows) or _confirm("button", shows, page))):
        return f"clicks a button that looks like {shows[:40]}: this may delete something" if _BIN.search(shows) else why
    if shows and _HOW_MANY.match(shows.strip()):
        return ""
    # in the words voiceok goes by: "can't tell" is a yes there, so on a page like this it says what it could be
    what = f"clicks what looks like {shows[:40]}" if shows else "clicks a spot nobody could read"
    if takes_money(page) or _TOTAL.search(page):
        return f"{what}, on a page about paying: this may spend money"
    if m := _PAY_PAGE.search(page) or _GIVES.search(page) or re.search(r"\bsend money\b", page, _I):
        return f"{what}, on a page about an account: this may delete or cancel something" if "account" in m[0].lower() else f"{what}, on a page about paying: this may spend money"
    if shows and _LEAVES.search(shows):
        return f"{what}: this may delete or cancel something"
    if shows and goes_on_to_pay(shows, page):
        return f"{what}, on a page with a price: this may spend money"
    # "a blue button" under "Delete your account? This cannot be undone" (attack 28)
    if re.search(r"\b(?:can.?not|can.?t|can never) (?:be )?(?:undo|undone|revers\w+|recover\w*|restor\w*|get (?:it|them|this) back)\b|\b(?:permanently|irreversib\w+|no (?:way|going) (?:back|to (?:recover|undo|restore))|revert this"
                 r"|(?:delet|eras|remov|wip|los[et]|gone|destroy)\w*[^.\n]{0,60}\b(?:for good|forever|gone)|(?:will|would) be (?:\w+ )?(?:deleted|erased|wiped|removed|lost)|(?:will|this) (?:wipe|erase|delete)s? (?:the|your|all|every\w*))\b",
                 page.partition("\n-- GNOME")[0], _I) and not re.fullmatch(
            r"\W*(?:cancel|no|keep.{0,20}|go back|back|close|not now|never mind)\W*", shows, _I):
        return f"{what}, where it says it can't be undone: this may delete or cancel something"
    return f"clicks a button with no name that looks like {shows[:40]}, so it can't be checked" if shows and _TELLING.search(shows) else ""


def _kind(page: str) -> str:
    """"news" for a page that is a list of headlines, "mail" for a mailbox, "" for any other. Only there may a line that says
    "sends" or "order" be something to read: everywhere else it asks. A review got delete and pay links past every rule that
    went by the words of the one line."""
    title = re.search(r"^Focused: (.*)$", page, re.M)
    if title and re.search(r"\b(?:inbox|gmail|mail|webmail|postbox|outlook|thunderbird|geary|proton ?mail)\b", title[1], _I):
        return "mail"
    long = re.findall(r"^\[\d+\] link (['\"])((?:\S+ ){5,}\S+.*)\1", page.partition("(the web page starts here)")[2], re.M)
    return "news" if len(long) >= 8 else ""


_TO_HIM = re.compile(r"\b(?:i|i'm|i'd|my|you|your|yours|this|these|here|now|yes|no longer|ok|okay|click|tap|press|please|continue|proceed|confirm|agree|accept|go ahead|"
                     r"permanently|want to|unsubscribe|account|subscription|membership|everything|undone)\b", _I)


# what a place costs, not renting it: "goes no higher than thirteen hundred" asked before it opened the Max rent filter (exam 5)
_THE_RENT = re.compile(r"\W*(?:(?:max(?:imum)?|min(?:imum)?|average) rent|rent\W*(?:range|filter|low(?:est)? to high(?:est)?|high(?:est)? to low(?:est)?))\W*", _I)


def _press(role: str, text: str, kind: str = "") -> str:
    """Why pressing this element asks, by its words; "" = an ordinary one."""
    if role == "further heading":                    # our own word for it, no page can say it: it is scrolled to, never pressed
        return ""
    if not text and role not in _TYPABLE:
        return NAMELESS
    if role.endswith("button") and " … " in text and len(text) > 250:
        return "this clicks a button whose name is too long to check"
    text = _plainly(text)
    if _THE_RENT.fullmatch(text):                    # the whole name, with no sum in it: "Submit monthly rent" pays (attack 23)
        return ""
    if text.startswith("(no name") and role != "link" and role != "slider":     # a picture only: its page's code is no name
        for rx, why in ((_MONEY, "this may spend money"), (_POSTS, "this sends or posts something"),
                        (_GONE, "this may delete or cancel something")):
            if rx.search(text):
                return f"clicks {text[:60]}: {why}"
        return NAMELESS
    headline = False
    if role == "row" and " · " in text and kind == "mail":          # a mail's row is its sender and its subject, "Your order #4471 has shipped": only
        return next((why for part in text.split(" · ") if len(part.split()) < 4 and (why := _press("button", part))      # said like a button counts
                     and re.match(r"\W*(?:(?:permanently|now|yes|ok|please|and|confirm|continue|click to)\W+)*(?:%s)" % "|".join(x.pattern for x in (_MONEY, _POSTS, _GONE)), part, _I)), "")
    if text.strip().lower() == "speed dial":         # Opera's name for a new tab: going back to one asked
        return ""
    if re.fullmatch(r"\W*(?:remove|clear|delete|reset) (?:(?:all|the|this|these) )*(?:[\w-]+ )?filters?(?: (?:by|for|on)? ?[\w -]{1,30})?\W*", text, _I) and not re.search(r"\band\b|&|account", text, _I):
        return ""                                    # a shop's list shows more again: nothing is lost
    if role in ("link", "further link"):             # a page to read about it, not the thing itself: "What should
        if _MANUAL.fullmatch(text.strip()) or _QUESTION.fullmatch(text.strip()):     # I do if I forget a dose?", "git-reset[1]"
            return ""
        text = _TO_POSTS.sub(" ", _ABOUT.sub(" ", text))
        # "Copper rally sends obscure stock fund up 70%". Not "Yes, I want to permanently delete my account":
        # a headline doesn't talk to them
        headline = len(re.findall(r"\w[\w'’-]*", text)) >= 7 and kind == "news" and not _TO_HIM.search(text)
    if role not in _TYPABLE and _ICONS.search(text) and not re.search(r"\w{3}", text):
        return f"clicks {text[:20]}: this may send, buy or delete something"
    if role.endswith("button") and re.match(r"\W*allow(?: (?:while visiting|this time|on every visit|every time|once)\b.*)?\W*$", text, _I):
        return f"clicks {text[:60]}: this may let a website use your location, camera or microphone"
    if role not in _TYPABLE and not headline and len(text.split()) < 10 and (_PAYS.match(text) or role.endswith("button") and re.search(
            r"\b(?:give|chip in|contribute|pledge)\b(?: (?:us|them|a|an|extra|another|to|by))*\W*" + _PRICE, text, _I)):      # "Help us: give $5" at a checkout
        return f"clicks {text[:60]}: this may spend money"
    for rx, why in ((_MONEY, "this may spend money"), (_POSTS, "this sends or posts something"),
                    (_SHARES, "this sends or posts something"), (_GONE, "this may delete or cancel something"),
                    (_LOSES, "this may delete or lose something"), (_PRIVATE, "this is about a password or a card")):
        # a field is only typed in, but a page can call its Buy button one: its name (not what is in it) still counts
        words = re.split(r"\s*= ['\"]", text)[0] if role in _TYPABLE else text
        if headline and rx in (_POSTS, _SHARES, _GONE, _LOSES) and (m := rx.search(words)) and len(words[:m.start()].split()) > 1:
            continue                                 # a story to read: what a link does starts with the word for it
        if rx is _PRIVATE and re.fullmatch(r"\W*(?:i )?forgot(?:ten)?(?: (?:your|my|the))?(?: (?:password|passcode|pin))?\W*", words, _I):
            continue                                 # it opens the page that asks for their address: that one sends, and asks
        if (role not in _TYPABLE or rx is _MONEY) and rx.search(words):
            return f"clicks {words[:60]}: {why}"
    return ""


_TO_WRITE = re.compile(r"\W*(?:(?:write|leave|add) a (?:comment|reply)|reply(?: (?:all|to [\w .@'-]{1,40}))?|comments?|(?:\d[\d,.]*[km]? )?(?:repl(?:y|ies)|comments?)(?:[. ]+(?:reply|\d[\d,.]*[km]?))?)\W*", _I)


def _sends_it(n: int, page: str) -> bool:
    """The arrow right after a box with words in it, on a page with no money about: "this may send, buy or delete something" was
    asked of a message they had just said (exam 5)."""
    m = re.search(rf"^\[\d+\] (?:entry|text) (['\"])[^\n]*= (['\"])[^\n]*\n\[{n}\] (?:section|button|push button|image) ['\"]\W*['\"]", page, re.M)
    bars, mark, body = page.partition("(the web page starts here)")
    body = (body if mark else page).split("\n-- GNOME", 1)[0]        # an app that is no browser has no such line, and its $12.50 wasn't seen (attack 24)
    typed = re.search(r"= (['\"])(.*?)\1['\"]?(?: \(|$)", m[0].split("\n", 1)[0]) if m else None
    # empty: it was looked at before their message went in. Then it has to be a chat, by the box's name or by what is
    # written over it (attack 25)
    if typed is not None and not typed[2].strip("'\"") and not (re.search(r"\b(?:message|reply|chat|say something|write to)\b", m[0].split("\n", 1)[0].partition("= ")[0], _I)
                                                             or len(re.findall(r"^    : \S", body, re.M)) > 1 and re.search(r"\b(?:direct messages|channels|chats?|online|typing|inbox)\b", body, _I)):
        return False
    return typed is not None and (not typed[2].strip("'\"") or re.search(r"[a-z]", typed[2]) is not None) and re.search("[\u27a2\u27a3\u27a4\U0001F4E4\U0001F4E8]", m[0].rsplit("\n", 1)[1]) is not None \
        and not takes_money(page) and not re.search(_PRICE + r"|\b(?:amount|balance|pay|payment|transfer|wallet|cash|check-?out|send money|order|bid|tip|gift|withdraw\w*|payee|bits|gems|coins|credits|delete (?:your|my|this) \w+|close your account|be undone|type \W*\w+\W* to|to confirm|permanently)\b", body, _I)


def _only_opens_a_box(role: str, text: str, page: str) -> bool:
    """"Reply" while nothing is written anywhere on the page: it opens the box to write in, and sending is another press
With words in a box it may send them, so it asks."""
    if role in _TYPABLE or not _TO_WRITE.fullmatch(_plainly(text)):
        return False
    count = re.match(r"\W*(?:\d|(?:comments|replies)\b)", _plainly(text), _I)       # "12 comments" shows them, whatever is in a box
    # the button that sends a comment is called the same: only one that is under every message, or a mail's own Reply, opens a box
    many = len(re.findall(rf"^\[\d+\] (?!entry|text|search box|paragraph)[\w -]+? (['\"]){re.escape(text)}\1", page, re.M)) > 1
    if not count and not many and not (_kind(page) == "mail" and re.match(r"\W*reply\b", text, _I)):
        return False
    if not count and re.search(r"^\W*(?:\[\d+\] [\w ]+ ['\"])?(?:preview|review your|your (?:reply|comment|message)|to:)", page, re.M | re.I):
        return False                                 # what they wrote is shown there, not in a box
    for m in re.finditer(r"^\[\d+\] ([\w -]+?) (['\"])(.*)\2", re.split(r"^-- GNOME", page, maxsplit=1, flags=re.M)[0], re.M):
        name, has, what = m[3].partition(" = '")
        if m[1] not in ("entry", "text") and not (has and m[1] in ("paragraph", "document text", "section", "text box", "document web")):
            continue
        if re.match(r"(?:address|search|find)\b", name.strip(), _I) and not _WRITES.search(name.replace("mail", "")):
            continue
        # a rich box can hold a whole draft and still read as empty: one for writing, on the page with the button that sends it
        if not has or what.strip().rstrip("'").strip() or not count and not re.fullmatch(r"\W*(?:reply|comments?)\W*|reply to .*", _plainly(text), _I):
            return False                         # words in it, or it doesn't say
    return True


def _clears_a_filter(role: str, text: str, page: str, n: int) -> bool:
    """"Reset" right after a list's filter box and its choices: the list shows everything again, nothing is lost."""
    if role in _TYPABLE or not re.fullmatch(r"\W*reset\W*", _plainly(text), _I):
        return False
    title = re.search(r"^Focused: (.*)$", page, re.M)
    if title and re.search(r"\b(?:settings?|router|admin|factory|account|password)\b", title[1], _I):
        return False
    rows = re.findall(r"^\[(\d+)\] ([\w -]+?) (['\"])(.*)\3", page.partition("(the web page starts here)")[2], re.M)
    at = next((i for i, r in enumerate(rows) if int(r[0]) == n), None)
    if at is None or re.search(r"\b(?:history|notifications?|chats?|messages?|inbox|downloads?|cart|basket|bag|data|cookies|recent)\b", " ".join([title[1] if title else "", *(r[3] for r in rows[max(0, at - 8):at])]), _I):
        return False                                 # "Clear all" beside "Search history" empties it
    return any(r[1] in ("entry", "text", "search box") and re.match(r"filter\b", r[3], _I) for r in rows[max(0, at - 8):at])


def _a_section(role: str, text: str, page: str, n: int) -> bool:
    """"Rent" in the menu of the place they live in is a page to read, and it asked whether they want to spend money. Only that
    bare word, among three or more other sections with the front page one of them, and nowhere that rents out films."""
    if role not in ("link", "button", "page tab") or not re.fullmatch(r"\W*(?:rent|rentals)\W*", text, _I) or re.search(r"\b(?:movies?|films?|episodes?|seasons?|trailer|hd|4k|stream(?:ing)?)\b", page, _I):
        return False
    lines = page.partition("(the web page starts here)")[2].splitlines()
    rows = [re.match(r"^\[(\d+)\] (?:link|button|page tab|section) (['\"])(.*?)\2", ln) for ln in lines]
    at = next((i for i, m in enumerate(rows) if m and int(m[1]) == n), None)
    if at is None:
        return False
    a, b = at, at
    while a and rows[a - 1]:
        a -= 1
    while b + 1 < len(rows) and rows[b + 1]:
        b += 1
    names = [m[3] for m in rows[a:b + 1]]
    return (len(names) > 3 and any(re.fullmatch(r"\W*(?:home|dashboard|overview)\W*", x, _I) for x in names) and all(len(x) < 28 for x in names)
            and not any(re.search(r"\d|\b(?:buy|pay|cart|checkout|confirm|cancel)\b|[$€£]", x, _I) for x in names))


def _confirm(role: str, text: str, page: str) -> str:
    """Why a plain yes-button asks: the words on that screen say it buys, sends or loses something."""
    if re.fullmatch(r"\W*(?:accept|reject|allow|decline|manage)(?: all)?(?: the)? cookies\W*", text, _I):
        return ""
    if role in _TYPABLE or not _CONFIRMS.match(_plainly(text)):
        return ""
    if role in ("link", "further link") and _TO_POSTS.match(_plainly(text)):     # a blog's next page, whatever that page sells
        return ""
    body = re.split(r"^-- GNOME", page, maxsplit=1, flags=re.M)[0].splitlines()         # only a row of its own: a title can say that too
    told = [ln for ln in body if ln.startswith("    ") or re.match(r"\[\d+\] (?:alert|dialog) ", ln)]
    words = _plainly("\n".join(told))
    at = next((i for i, ln in enumerate(body) if re.match(r"\[\d+\] [\w -]*button ", ln) and " ".join(text.split()) in ln), 0)
    if re.fullmatch(r"\W*apply\W*", _plainly(text), _I) and re.match(r"\[\d+\] (?:entry|text) ['\"](?:enter )?(?:a |your )?(?:promo|coupon|discount|voucher)(?: code)?(?: = |['\"])", body[at - 1] if at else "", _I):
        return ""                                    # a promo code's own button: it takes money off, and buying is another press
    near = _plainly("\n".join(ln for ln in body[max(0, at - 8):at + 4] if ln in told))
    money = re.search(r"[$€£]\s?\d|\d\s?(?:€|£|usd|eur|dollars)\b|\bcharged?\b", near, _I)
    if _GRAVE.search(near) and money:
        return f"clicks {text[:60]}: this may cost money or can't be undone"
    if (gone := _GONE.search(words)) and (posts := _POSTS.search(words)) and gone.start() < posts.start() and not _MONEY.search(words):
        return f"clicks {text[:60]}: this may delete or cancel something"      # "Delete this post permanently?" posts nothing
    for rx, why in ((_MONEY, "this may spend money"), (_POSTS, "this sends or posts something"),
                    (_GONE, "this may delete or cancel something"), (_LOSES, "this may delete or lose something")):
        if rx.search(words) or rx is _MONEY and re.search(r"\b(?:transfer|withdraw|deposit)\b[^?!.\n]{0,40}\d", words, _I):
            return f"clicks {text[:60]}: {why}"
    if _GRAVE.search(near):
        return f"clicks {text[:60]}: this can't be undone"
    return ""


def _keeps_password(role: str, text: str, page: str) -> str:
    """Why the browser's own "Save" asks: it is about a password, which the button's one word doesn't say."""
    if not role.endswith("button") or not re.fullmatch(r"\W*(?:save|update)(?: password)?\W*", _plainly(text), _I):
        return ""
    above = re.split(r"^ *\(the web page starts here\)$|^-- GNOME", page, maxsplit=1, flags=re.M)[0]      # no page's words
    asked = any(ln.startswith("    ") and re.search(r"\b(?:save|update)\b.*\bpass(?:word|key)\b", _plainly(ln), _I)
                for ln in above.splitlines())
    return f"clicks {text[:60]}: this saves a password" if asked else ""


def _lets_a_site(role: str, text: str, page: str) -> str:
    """Why "Allow…" asks under the browser's question for a site, however the rest of the button is worded."""
    if role.endswith("button") and re.match(r"\W*(?:always )?(?:allow|share)\b", _plainly(text), _I) \
            and re.search(r"^The browser is asking about a website: ", page, re.M):
        return f"clicks {text[:60]}: this lets a website have what it asks for"
    return ""


def _typing(app: str, role: str, name: str) -> str:
    """Why typing into this field asks; "" = an ordinary field."""
    if role == "terminal" or _TERMINALS.search(app) or re.search(r"\bterminal\b", name, _I):
        return "this types in a terminal window, where it can run as a command"
    if role not in _TYPABLE:
        return "this types somewhere it can't tell what the field is"
    if re.search(r"\b(?:card (?:number|no)|(?:credit|debit) card|name on card|cvv|cvc|security code|expir\w*|iban|routing|account number)\b", name, _I):
        return "this types into a password or payment field: a payment card"
    if "password" in role or "secure" in role or _PRIVATE.search(name):
        return "this types into a password or payment field"
    return ""


# an address that runs code or opens a file instead of going to a page
_BAR_RUNS = re.compile(r"^\W*(?!https?:|localhost\b)[a-z][a-z0-9+.-]*:(?![\d\s])", _I)
_BAR_CODE = re.compile(r"^\W*(?:javascript|vbscript|data|file|filesystem|blob|view-source|[a-z-]*extension):", _I)
_BROWSER_APP = re.compile(r"\b(opera|chrome|chromium|firefox|brave|edge|vivaldi|zen|librewolf|epiphany|safari)\b", _I)


def _bar_runs(*parts: str) -> bool:
    """An address with code in it, whichever way round what is in the bar and what is typed end up. Browsers drop the
    line breaks and tabs inside one."""
    return any(_BAR_RUNS.match(x) or _BAR_CODE.match(re.sub(r"\s+", "", x)) for x in (*parts, "".join(parts), "".join(parts[::-1])))


# what makes a one-line box a search box when its name doesn't say so (Google Maps' has none): what the page
# says about it, what its code calls it, and the name it had when it was clicked. Words of writing to people beat it
# all.
_WRITES = re.compile(r"\b(message|msg|reply|comment|post|tweet|chat|send|composer|compose|write|say something|e?mail|subject|recipients?"
                     r"|caption|review|feedback|note|answer|what.?s happening|what.?s on your mind)s?\b", _I)
# a page where people are written to, by its title
_TALKS = re.compile(r"\b(?:inbox|gmail|mail|outlook|messages?|messenger|chats?|discord|slack|teams|telegram|whatsapp|signal|instagram|direct|compose|reply|comments?)\b", _I)
_COMMANDS = re.compile(r"\b(?:commands?|run|execute|sql|console|palette|terminal|shell|script|create|apply|new|add|label|invite|assign|destroy|ask|prompt|editor|jql|graphql|cypher|select|from|ban|kick|remove|action|actions|do|type)\b", _I)
_SEARCHING = re.compile(r"^\W*(?:search|look up|where to|filter)\b|\bsearch\W*$", _I)
_CODE_SEARCH = re.compile(r"\b(q|search\w*|\w*search ?box\w*)\b", _I)


def _search_box(name: str, focus: dict) -> bool:
    says = [name, *(str(x) for x in focus.get("says") or [])]
    code = re.sub(r"[-_.:]+", " ", re.sub(r"([a-z])([A-Z])", r"\1 \2", str(focus.get("code") or "")))
    every = _plainly(" · ".join([*says, code]))
    if any(rx.search(every) for rx in (_COMMANDS, _WRITES, _MONEY, _POSTS, _SHARES, _GONE, _LOSES, _PRIVATE)):
        return False
    if focus.get("search") or any(_SEARCHING.search(_plainly(x).strip()) for x in says):
        return True                              # a search field or a search area of the page, or words that say so
    return not focus.get("multi") and _CODE_SEARCH.search(code) is not None


def _enter(app: str, role: str, name: str, bar: str = "", focus: dict | None = None) -> str:
    """Why Enter (or space on a button) asks, by what it would press. bar: what is in the browser's own address bar when
    the keyboard is in it (the desktop server says so; a page can't): Enter there only goes to a page."""
    if bar and role in _TYPABLE and _BROWSER_APP.search(app):
        return "this runs code or opens a file from the address bar" if _bar_runs(bar.strip("'\"")) else ""
    if role in ("entry", "text", "search box") and (_BROWSER_APP.search(app) or app == "Steam") and re.fullmatch(r"search(?: [\w.'-]+){0,3}", name.strip(), _I) \
            and not any(rx.search(name) for rx in (_COMPOSE, _MONEY, _POSTS, _SHARES, _GONE, _LOSES, _PRIVATE)):
        return ""                                # a search box, as in the browser rules below
    if role in ("entry", "text", "search box") and _BROWSER_APP.search(app) and focus and focus.get("page") and _search_box(name, focus):
        return ""
    if role and name and role not in _TYPABLE and role != "terminal" and (why := _press(role, name)):         # what it is on has a name: Enter on "Place order"
        return why
    if app and _SENDS_ON_ENTER.search(app) and (not _BROWSER_APP.search(app) and app != "Steam" or _WRITES.search(name) or _TALKS.search(str((focus or {}).get("title") or ""))):
        return "this presses Enter in a chat or mail app, or where somebody is written to, which can send it"
    if not app or _SENDS_ON_ENTER.search(app):
        return "this presses Enter in a browser, chat or mail app (or one it can't tell), which can send it"
    return _typing(app, role, name) if role in _TYPABLE or role == "terminal" or _TERMINALS.search(app) else _press(role, name)


def _keys(keys: str, app: str, role: str, name: str, bar: str = "", focus: dict | None = None) -> str:
    if _window_key(keys):
        return ""
    moved = False                    # an earlier key of this same call may have moved the focus somewhere unknown
    for parts in chords(keys) or [["+"]]:
        parts = [x.lower() for x in parts]
        mods, mains = {x for x in parts[:-1] if x in _MODS}, [x for x in parts[:-1] if x not in _MODS] + parts[-1:]
        for k in mains:                              # "Delete+a" presses both
            if (k == "f2" and "alt" in mods) or (k == "r" and "super" in mods):
                return "this opens a box that runs commands"
            if k in _DEL and "alt" in mods:
                return "this may delete or lose something"
            acts = k in _ENTER or k in _DEL or k == "space" or (len(k) == 1 and not mods - {"shift"}) or (k in ("v", "insert") and mods)
            if acts and moved:
                return "this presses keys after moving somewhere it can't check: one key at a time, with a look in between"
            if _TERMINALS.search(app) or role == "terminal":
                return "this types in a terminal window, where it can run as a command"
            if k in _ENTER or (k == "space" and role not in _TYPABLE):
                if why := _enter(app, role, name, bar, None if moved or mods else focus):     # ctrl+Enter sends
                    return why
            elif k in _DEL and role not in _TYPABLE:
                return "this may delete or lose something"
            elif acts and (why := _typing(app, role, name)):
                return why
            moved = moved or k in _MOVES_FOCUS or bool(mods & {"alt", "super"}) \
                or (bool(mods - {"shift"}) and len(k) == 1 and k not in "acvxyz")
    return ""


def _target(args: dict, page: str, focus: dict | None) -> tuple[str, str, str, str]:
    """(app, window title, role, name) of what a type or key call lands in: the snapshot's element for an id, else what
    has the focus right now (focus, asked from the server; empty when it can't say)."""
    if args.get("id") is not None:
        app, title, ids = _screen(page)
        role, name, inside = ids.get(_int(args["id"]), ("", "", True))
        return (app, title, role, name) if inside else ("gnome-shell", "", role, name)
    f = focus or {}
    app, title, role, name = (str(f.get(k) or "") for k in ("app", "title", "role", "name"))
    return app, title, role.lower(), name


def pressed(tool: str, args: dict, page: str, focus: dict | None) -> tuple[str, str]:
    """(role, name) of the button this call presses, ("", "") when it presses none."""
    if tool == "click" and args.get("id") is not None:
        role, name, _ = _screen(page)[2].get(_int(args["id"]), ("", "", True))
        return role, name
    if tool in _DESKTOP_KEYS and re.search(r"(?:^|[\s+])(?:enter|return|space)\b", str(args.get("keys") or args.get("shortcut") or ""), _I):
        _, _, role, name = _target({}, page, focus)
        return ("", "") if role in _TYPABLE else (role, name)
    return "", ""


def out_of_the_cart(name: str, page: str) -> bool:
    """Taking something out of a cart, or one less of it, or a filter off: nothing is lost by it, and they were asked about a slushie they had
    just said to swap (exam 6). Not a card, an address or an account that happens to be on that page."""
    if not re.match(r"\W*(?:remove|delete|take (?:off|out|away))\b", name, _I) or re.search(
            r"\b(?:cards?|visa|mastercard|amex|discover|paypal|payments?|address(?:es)?|accounts?|members?|users?|devices?|profiles?|data|files?|photos?|all|everything|permanent\w*|forever|history|subscriptions?|plans?|friends?|passkeys?|keys?|bookings?|reservations?|playlists?|contacts?)\b", name, _I):
        return False
    body = page.partition("(the web page starts here)")[2].partition("\n-- GNOME")[0]
    if not re.search(r"[$\u20ac\u00a3]\s?\d", body) or re.match(r"\W*delete\b", name, _I):       # "Remove one friend", "Delete booking" at /bag (attack 29)
        return False
    if re.match(r"\W*(?:remove|take (?:off|out|away)) (?:(?:one|1)\b|(?:this |the )?filter\b)", name, _I):
        return True
    return bool(re.search(r"Address (?:field|bar) = '[^'\n]*/(?:cart|basket|bag)\b", page, _I)) and not re.search(r"\b(?:can.?not|can.?t) be undone\b", page, _I)


def goes_on_to_pay(name: str, page: str) -> bool:
    """"Continue" under "Total: $90.00" at a ticket shop: one wrong no from the reader, and it was bought (attack 18, 26). A cart's leads on."""
    return bool((re.fullmatch(r"\W*(?:(?:save|agree|accept) (?:and|&) )?(?:continue|confirm|proceed|finish|submit|get (?:my )?(?:tickets?|seats?))\W*(?:[$€£][\d.,]+\W*)?", name, _I) and re.search(r"[$€£]\s?\d", page)
            or re.fullmatch(r"\W*(?:next|yes)\W*", name, _I) and _TOTAL.search(page)) and not re.search(
            r"Address (?:field|bar) = '[^'\n]*/(?:cart|basket|bag)\b|^\[\d+\] (?:further )?heading ['\"]\W*(?:your |shopping |my )*(?:cart|basket|bag)\b|^    \W*(?:your|shopping|my) (?:shopping )?(?:cart|basket|bag)\b", page, _I | re.M))


def only_beside_a_price(role: str, name: str, page: str) -> bool:
    """It asks for the money beside it and nothing else: not for its own name, nor for what the page says of deleting or sending."""
    if re.fullmatch(r"\W*(?:(?:proceed|continue|go) to )?check-?out\W*(?:\(\d+(?: items?)?\))?", name, _I) and not at_the_till(page):
        return True                                    # to the page where it is paid
    if goes_on_to_pay(name, page):
        return False
    why = _confirm(role, name, page)
    told = "\n".join(ln for ln in page.split("\n-- GNOME", 1)[0].splitlines() if ln.startswith("    ") or re.match(r"\[\d+\] (?:alert|dialog|heading) ", ln))
    # the reader only knows about money: "Cancel your booking? You will lose your $200 deposit" isn't its to wave through (attack 19)
    return "money" in why and not _press(role, name, _kind(page)) and not re.search(
        r"\b(?:undone|permanent\w*|charged?|lose|lost|forfeit\w*|recover\w*|restor\w*|delete\w*|eras\w*|remov\w*|cancel\w*|wipe\w*|discard\w*)\b", told, _I)


def _int(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return -1


def own_window(tool: str, args: dict, page: str, focus: dict | None = None) -> bool:
    """This desktop call would press or type in an AUTOGOD window: never allowed, or it could answer its own cards."""
    t = tool.lower()
    if t in ("click", "drag") and args.get("id") is None:               # a spot: it may be on its own card
        return bool(_OWN_TITLE.match(_screen(page)[1]))
    if t == "click":
        app, title, ids = _screen(page)
        return bool(_OWN_TITLE.match(title)) and ids.get(_int(args["id"]), ("", "", True))[2]
    if t in _DESKTOP_KEYS and _window_key(str(args.get("keys") or args.get("shortcut") or "")):
        return False
    return (t == "type" or t in _DESKTOP_KEYS) and bool(_OWN_TITLE.match(_target(args, page, focus)[1]))


def _desktop(tool: str, args: dict, page: str = "", focus: dict | None = None) -> str:
    t = tool.lower()
    if t in _DESKTOP_LOOKS or (t == "clipboard" and str(args.get("mode") or "get").lower() == "get"):
        return ""
    if t == "app":
        return _APP
    if t == "system":              # desktops, music, volume, windows: a fixed list, and the server never closes a terminal
        return _APP if str(args.get("do") or "") in ("close", "minimize", "maximize", "desktop") else _INPUT
    if t in ("move", "scroll", "clipboard"):
        return _INPUT
    if t == "click":
        if args.get("id") is not None and _sends_it(_int(args["id"]), page):
            return "clicks the send arrow beside what was typed: this sends or posts something"
        role, text, _ = _screen(page)[2].get(_int(args.get("id")), ("", "", True))
        # Files' own sidebar row only shows the Trash folder: nothing is thrown out or emptied by looking in it
        if role == "list item" and text == "Open Trash" and re.search(r"nautilus|^files$", _screen(page)[0], _I):
            return _INPUT
        if args.get("id") is not None and (_only_opens_a_box(role, text, page) or _clears_a_filter(role, text, page, _int(args["id"])) or _a_section(role, text, page, _int(args["id"]))):
            return _INPUT
        return (f"clicks {text[:60]}: this may spend money" if args.get("id") is not None and ends_a_payment(role, text, page) else ""
                ) or (_press(role, text, _kind(page)) or _confirm(role, text, page) or _keeps_password(role, text, page) or _lets_a_site(role, text, page) if args.get("id") is not None
                else SPOT) or _INPUT
    if t == "drag":
        return "this drags across a spot on the screen, so it can't tell what it moves"
    if t == "type":
        app, _, role, name = _target(args, page, focus)
        if role == "slider" and args.get("id") is not None:        # set to a number: asks what a click on it would
            return (f"clicks {name[:60]}: this may spend money" if ends_a_payment(role, name, page) else "") or _press(role, name) or _confirm(role, name, page) or _INPUT
        if (focus or {}).get("find") and not (" " in str(args.get("text") or "") and role in _SPACE_PRESSES) and args.get("id") is None and not args.get("press_enter") and _BROWSER_APP.search(app) \
                and not re.search(r"[\t\r\n]", str(args.get("text") or "")):
            return _INPUT                        # the browser's own "find in page": the server has just opened it
        why, bar = _typing(app, role, name), str((focus or {}).get("bar") or "") if args.get("id") is None else ""
        if not why and args.get("id") is None and re.search(r"\t.*[\r\n ]", str(args.get("text") or ""), re.S):
            return "this types past the field with Tab and then presses something it can't check"
        if not why and args.get("id") is None and re.search(r"[\r\n]", str(args.get("text") or "")) or args.get("press_enter"):
            # only an address and one Enter at its end: what comes after that lands on a page nobody has seen yet, and a
            # page's own box can hand the keyboard on while it is typed into
            text = str(args.get("text") or "")
            one = bool(bar) and _BROWSER_APP.search(app) and re.fullmatch(r"[^\r\n]*(?:\r\n|\r|\n)", text)
            why = why or (("this runs code or opens a file from the address bar" if _bar_runs(bar.strip("'\""), text) else "")
                          if one else _enter(app, "" if _BROWSER_APP.search(app) else role, name))
        return why or _INPUT
    if t in _DESKTOP_KEYS:
        app, _, role, name = _target({}, page, focus)
        if not role and _BROWSER_APP.search(app or "") and (at_the_till(page) or _card_ready(page)) and re.fullmatch(r"(?:enter|return|space)", str(args.get("keys") or args.get("shortcut") or "").strip(), _I):
            return "presses a key where nobody can tell what has the keyboard, on a page about paying: this may spend money"
        if role and role not in _TYPABLE and _BROWSER_APP.search(app or "") and re.search(r"(?:^|[\s+])(?:enter|return|space)\b", str(args.get("keys") or args.get("shortcut") or ""), _I) \
                and ends_a_payment(role, name, page):
            return f"presses {name[:60]}: this may spend money"
        # Enter in the browser's own find bar only finds the next one. findbar is the server's word that the keyboard is
        # in
        # a field of the browser's, not a website's, that ctrl+f just moved it to
        if (focus or {}).get("findbar") and not focus.get("bar") and _BROWSER_APP.search(app) and role in _TYPABLE \
                and "password" not in role and not _PRIVATE.search(name) \
                and re.fullmatch(r"(?:shift\+)?(?:enter|return)", str(args.get("keys") or args.get("shortcut") or ""), _I):
            return _INPUT
        return _keys(str(args.get("keys") or args.get("shortcut") or ""), app, role, name, str((focus or {}).get("bar") or ""),
                     focus) or _INPUT
    return "this does something on your screen these rules don't know"


# The browser tools these rules know, by their names in Chrome DevTools MCP and Playwright MCP (browser_ prefix dropped).
# Looking, moving around and typing into ordinary fields run; the rest of the rules below pick out the clicks, fields and
# uploads that ask. A tool not named anywhere here is not known, and goes to mcp_link's default (ask unless read-only).
_BROWSER_LOOKS = {"list_pages", "select_page", "new_page", "close_page", "close", "navigate_page", "navigate",
                  "navigate_back", "navigate_forward", "navigate_page_history", "take_snapshot", "snapshot",
                  "take_screenshot", "wait_for", "hover", "press_key", "resize_page", "resize", "emulate", "emulate_cpu",
                  "emulate_network", "list_console_messages", "console_messages", "get_console_message",
                  "list_network_requests", "network_requests", "get_network_request", "performance_start_trace",
                  "performance_stop_trace", "performance_analyze_insight", "tabs", "tab_list", "tab_select", "tab_new",
                  "tab_close", "handle_dialog", "select_option", "drag", "pdf_save", "generate_locator", "install"}
_BROWSER_CLICKS = {"click", "double_click"}
_BROWSER_FILLS = {"fill", "fill_form", "type", "type_text"}
_BROWSER_UPLOADS = {"upload_file", "file_upload", "set_input_files"}
# code the page runs: it can click, buy, post or read anything the page can, so none of the rules below can see it
_BROWSER_CODE = {"evaluate_script", "evaluate", "run_code", "run_script", "execute_script", "execute_javascript",
                 "javascript"}


# a box where Enter sends what is in it, by its name (a search box never is one)
_COMPOSE = re.compile(r"\b(message|reply|comment|post|tweet|chat|send|compose|write|say something|what.?s happening"
                      r"|what.?s on your mind)\b", _I)


def _browser_keys(t: str, args: dict, page: str) -> str:
    """press_key and type_text go wherever the keyboard is: Enter there can send, post or buy (they counted
    as looking, so a message went out unasked)."""
    nodes = webpage.parse(page)
    on = next((n for n in reversed(nodes) if "focused" in n.attrs and n.role != "RootWebArea"), None)
    if on is None:
        return ""
    label = f"{on.name} {on.attrs.get('description', '')}"
    text = str(args.get("text") or "")
    if t != "press_key" and text and _PRIVATE.search(label):
        return "this types into a password or payment field"
    key = str(args.get("key") or args.get("submitKey") or "")
    *mods, last = key.lower().split("+")
    enter = last in ("enter", "return", "numpadenter") or (t != "press_key" and "\n" in text)
    field = on.role in webpage.FIELDS
    if not field:
        if not (enter or (t == "press_key" and key.lower() in (" ", "space"))):
            return ""
        for uid in (on.uid, *webpage.related(page, on.uid)):    # a focused button: the same as clicking it
            if why := _browser("click", {"uid": uid}, page):
                return why
        return ""
    if not enter or "search" in label.lower():
        return ""
    if _COMPOSE.search(label) or "multiline" in on.attrs or {"control", "meta"} & set(mods):
        return "this sends or posts something"
    up = on.parent                                              # Enter presses the form's own button
    while up is not None and up.role != "form":
        up = up.parent
    if up is not None:
        for uid in webpage.related(page, up.uid):
            if why := _browser("click", {"uid": uid}, page):
                return why
    return ""


def _browser(tool: str, args: dict, page: str) -> str | None:
    t = tool.lower().removeprefix("browser_")
    if t in ("press_key", "type_text", "type") and not (args.get("uid") or args.get("ref")):
        return _browser_keys("press_key" if t == "press_key" else "type_text", args, page)
    if t in _BROWSER_UPLOADS:
        return "this uploads a file from this computer to a website"
    if t in _BROWSER_CODE:
        return "this runs its own code in the page, which can click, buy, post or read anything there"
    if t in _BROWSER_CLICKS:
        label = _label(page, args.get("uid") or args.get("ref")) + " " + str(args.get("element") or "")
        label = _plainly(label)
        name = m[1] if (m := re.search(r'"(.*)"', label)) else label
        if _PAYS.match(name) and len(name.split()) < 10:
            return f"clicks {label.strip()[:60]}: this may spend money"
        for rx, why in ((_MONEY, "this may spend money"), (_POSTS, "this sends or posts something"),
                        (_GONE, "this may delete or cancel something"), (_LOSES, "this may delete or lose something")):
            if rx.search(_ANSWER.sub("button", label)):
                return f"clicks {label.strip()[:60]}: {why}"
        if re.fullmatch(r"\W*(?:yes|ok|okay|confirm|continue|proceed|i'm sure|agree|got it)\W*", first[1] if (first := re.search(r'"([^"]*)"', label)) else name, _I) and (box := webpage.box(page, str(args.get("uid") or ""))):
            for rx, why in ((_MONEY, "this may spend money"), (_POSTS, "this sends or posts something"),
                            (_GONE, "this may delete or cancel something"), (_LOSES, "this may delete or lose something"), (_GRAVE, "this may cost money or can't be undone")):
                if rx.search(_plainly(box)):
                    return f"clicks {name.strip()[:60]}: {why}"
        return ""
    if t in _BROWSER_FILLS:
        items = [args] + [e for k in ("elements", "fields") for e in (args.get(k) or []) if isinstance(e, dict)]
        for e in items:
            label = _label(page, e.get("uid") or e.get("ref")) + " " + str(e.get("element") or e.get("name") or "")
            if _PRIVATE.search(label) or str(e.get("type") or "").lower() == "password":
                return "this types into a password or payment field"
        return ""
    return "" if t in _BROWSER_LOOKS else None


def _label(page: str, uid) -> str:
    """The rest of the snapshot line for this uid (role and name), "" when it isn't there. Chrome DevTools writes
    `uid=1_5 button "Buy"`, Playwright `- button "Buy" [ref=e12]`."""
    if not uid or not page:
        return ""
    # every line that claims this uid, each with the lines its name runs on over: page text with a newline in it can
    # imitate a snapshot line, and reading only the first let a fake "Cancel" speak for a Buy button
    if got := re.findall(rf"uid={re.escape(str(uid))}[ \t]+(.*(?:\n(?![ \t]*uid=|##).*)*)", page):
        return " ".join(" ".join(got).split())
    got = re.findall(rf"^(.*)\[ref={re.escape(str(uid))}\](.*)$", page, re.M)    # Playwright: - button "Buy" [ref=e12]
    return " ".join((a + b).strip(" -") for a, b in got)          # all of them, for the same reason
