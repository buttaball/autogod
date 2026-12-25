"""The tool schemas the model is sent: SCHEMAS (the usual list), LOOKUP_SCHEMAS, and the ask and look tools.
Pure data; tools.py re-exports every name."""
from __future__ import annotations

from .site import AGENT_PIN_HINT, AGENT_SEAT_HELP

# Lookup tools. Part of SCHEMAS (so the tool list, and the cached prompt prefix, never changes); web_search only
# runs when the config turns the web on.
LOOKUP_SCHEMAS = [
    {"type": "function", "function": {
        "name": "web_search", "description": "Search the web. Returns the top results with a short snippet each. "
        "Use it for anything recent or that you are not sure of. Only the snippets come back, not whole pages.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"},
            "results": {"type": "integer", "description": "How many results (default 4, max 8)"}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "web_fetch", "description": "Open one web page and read it as plain text (headings, lists, code "
        "blocks), with its links numbered at the end so you can follow them. Use it after web_search to read a "
        "result, or on any address the user gives. Long pages come in parts: call again with start= to read on. "
        "Say what you are looking for in focus and you get the paragraphs that match it instead of the page from "
        "the top. A subagent always gets a trimmed page (about 6,000 characters): the answer says how to get more "
        "(part=, or a different focus). Use this instead of curl for reading pages.",
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string", "description": "The full http or https address"},
            "start": {"type": "integer", "description": "Character to start from, for the next part of a long page"},
            "focus": {"type": "string", "description": "What you are looking for, in a few words: the page is cut "
                      "down to the paragraphs that match"},
            "part": {"type": "integer", "description": "With a trimmed page: 2 for the next set of paragraphs, "
                     "3 for the one after (default 1)"}},
            "required": ["url"]}}},
    {"type": "function", "function": {
        "name": "vault_search", "description": "Search the user's notes by keywords: the brain (current notes, also "
        "matched by meaning); the old vault (history) only when the brain has nothing, or with old: true. Returns the "
        "best notes with a line from each. Use it before answering anything about the user, their projects or machines.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "A few keywords, not a sentence"},
            "results": {"type": "integer", "description": "How many notes (default 6, max 20). Ask for more when the first few miss."},
            "old": {"type": "boolean", "description": "Also search the old vault (history), even when the brain has notes"}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "guide", "description": "Open a guide: written know-how for a job. action find searches them: name = a few words about the job. "
        "A guide with pages shows its index and the page names; ask again with page to read one. action save writes "
        "a guide you worked out in this chat into the app's own learned guides; action patch rewrites one the app "
        "learned before. A guide is a procedure (the steps that worked, the pitfalls, how to check it worked), never "
        "facts about the user: those belong in his memory.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "The guide's name (find: the words to look for)"},
            "page": {"type": "string", "description": "A page of that guide (optional)"},
            "action": {"type": "string", "enum": ["", "find", "save", "patch"],
                       "description": "find guides, save a new learned guide, or patch one the app learned (default: open it)"},
            "description": {"type": "string", "description": "One line: what the guide covers, so it is opened at the "
                                                 "right time (save; empty on patch keeps the line it has)"},
            "body": {"type": "string", "description": "The guide text: steps, pitfalls, how to verify (save, patch)"}},
            "required": ["name"]}}},
]


# The one door to every connected server's tools (ondemand.py). It never names one, so it is the same in every chat.
USE_SCHEMA = {"type": "function", "function": {
    "name": "use", "description": "Work the browser, this computer's screen, or whatever else is connected (the system "
    "prompt lists the servers). With only server it answers with that server's tools and rules: do that first when you "
    "can't see them in a [tools: ...] block. Then send tool and its arguments in args.",
    "parameters": {"type": "object", "properties": {
        "server": {"type": "string", "description": "Which one, by its name"},
        "tool": {"type": "string", "description": "One of that server's tools"},
        "args": {"type": "object", "description": "That tool's own arguments, by their names"}},
        "required": ["server"]}}}


ASK_SCHEMA = {"type": "function", "function": {
    "name": "ask", "description": "Ask the user a question on a card with 2-4 options (they pick with arrow keys, or choose "
    "other and type). Ask only when the user's answer changes what you build. Never ask 'should I continue?', never ask what "
    "you can learn by reading the code, at most one ask per reply unless truly stuck. Put your recommended option first. "
    "Up to 3 questions per call. Returns each answer, or 'skipped' (then use your best call).",
    "parameters": {"type": "object", "properties": {
        "questions": {"type": "array", "minItems": 1, "maxItems": 3, "items": {"type": "object", "properties": {
            "question": {"type": "string"},
            "tag": {"type": "string", "description": "Short label on the card frame, max 12 characters"},
            "options": {"type": "array", "minItems": 2, "maxItems": 4, "items": {"type": "object", "properties": {
                "label": {"type": "string", "description": "Short choice"},
                "why": {"type": "string", "description": "One line on what it means or costs"}},
                "required": ["label", "why"]}},
            "multi": {"type": "boolean", "description": "Allow several picks (default false)"},
            "recommended": {"type": "integer", "description": "Index of your pick (default 0); it is shown first"}},
            "required": ["question", "tag", "options"]}}},
        "required": ["questions"]}}}


SCHEMAS = [
    {"type": "function", "function": {
        "name": "read", "description": "Read a text file, with line numbers. PDFs are read as text, with a --- page N --- line before each page. Use offset/limit for a slice of a big file.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "File path, absolute or relative to the working folder"},
            "offset": {"type": "integer", "description": "First line to read (1-based)"},
            "limit": {"type": "integer", "description": "Number of lines (default 1000)"}},
            "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "list", "description": "List a folder: sub-folders first, then files with sizes.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Folder (default: working folder)"}}}}},
    {"type": "function", "function": {
        "name": "map", "description": "The structure of a folder in one read: every Python module with its top-level "
        "classes, functions and the method names of each class (name:line), other files by path. Use it before "
        "grepping around to find where something lives. Read only, no approval needed.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Folder or file (default: working folder)"},
            "glob": {"type": "string", "description": "Narrow to paths matching this, e.g. */ui/*.py"}}}}},
    {"type": "function", "function": {
        "name": "grep", "description": "Search file contents with a regex (or file names with names=true), recursively. before, after "
        "or context add lines around each match (like grep -B -A -C), so no bash grep is needed for that.",
        "parameters": {"type": "object", "properties": {
            "pattern": {"type": "string", "description": "Python regex"},
            "path": {"type": "string", "description": "Folder or file to search (default: working folder)"},
            "glob": {"type": "string", "description": "Only files whose name matches, e.g. *.py"},
            "names": {"type": "boolean", "description": "Match file names instead of contents"},
            "ignore_case": {"type": "boolean"},
            "before": {"type": "integer", "description": "Lines of context before each match (like grep -B)"},
            "after": {"type": "integer", "description": "Lines of context after each match (like grep -A)"},
            "context": {"type": "integer", "description": "Lines of context both sides (like grep -C); before/after override it"}},
            "required": ["pattern"]}}},
    {"type": "function", "function": {
        "name": "write", "description": "Create or overwrite a file with the given content. Runs without asking, "
        "except for a secret file or a path outside the working folder.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"]}}},
    {"type": "function", "function": {
        "name": "artifact", "description": "Show the user a page: one whole, self-contained HTML document, drawn live "
        "in the chat in the app and opened in their browser in the terminal. For anything better seen than read: a "
        "chart, a mockup, a diagram, a small interactive tool. Put all CSS and JavaScript inline; anything from another "
        "site (scripts, fonts, images, fetch) is blocked, so draw charts with inline SVG or canvas. Each call shows a "
        "new page; to change one, send the whole page again. Not for files the user keeps: use write for those.",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string", "description": "A short name for the page"},
            "html": {"type": "string", "description": "The whole page, from <!doctype html> to </html>"}},
            "required": ["title", "html"]}}},
    {"type": "function", "function": {
        "name": "edit", "description": "Replace old_string with new_string in a file. old_string must match one place: "
        "copy it exactly from a fresh read (text that differs only in indentation or trailing spaces may still "
        "match; do not count on it). Renaming or changing every occurrence of a string: one call with "
        "replace_all true, not one call per spot. For several changes in one file, send edits instead: a list of "
        "{old_string, new_string, replace_all} applied in order: every edit that matches is applied, and each one that "
        "does not is reported (number, closest line) so you resend only that one. Runs without asking, except for a "
        "secret file or a path outside the working folder.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "old_string": {"type": "string"}, "new_string": {"type": "string"},
            "replace_all": {"type": "boolean"},
            "edits": {"type": "array", "description": "Several replacements in this file, applied in order",
                      "items": {"type": "object", "properties": {
                          "old_string": {"type": "string"}, "new_string": {"type": "string"},
                          "replace_all": {"type": "boolean"}},
                          "required": ["old_string", "new_string"]}}},
            "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "bash", "description": "Run a shell command in the working folder and return its output. It runs "
        "without asking; only a command that can't be undone, reaches other people or machines, spends money, or "
        "touches secrets or files outside the working folder stops for the user's OK. Every command is a numbered job. If it is still running after the wait time it moves to the "
        "background (it is not stopped) and you get a [jobs] note when it ends. A failing command in a pipe fails the "
        "whole pipe. To write a script with backslashes in it, use the write tool, not a heredoc. bash expands $ inside "
        "double quotes (PowerShell's $_ too): put PowerShell code in single quotes or a .ps1 file.",
        "parameters": {"type": "object", "properties": {
            "command": {"type": "string"},
            "wait": {"type": "boolean", "description": "Default true. false = start it in the background and keep "
                     "going; you get a [jobs] note when it ends"},
            "timeout": {"type": "integer", "description": "Seconds to wait before it moves to the background "
                        "(default 30, max 600). Moving to the background does not stop it, but a waited command "
                        "still running after 30 minutes is killed: start a server or launcher with wait false"}},
            "required": ["command"]}}},
    {"type": "function", "function": {
        "name": "job", "description": "Look after a command or tool that moved to the background. status = list the "
        "jobs. output = the last lines of one. wait = wait for one to end. stop = kill it. priority = change a "
        "subagent's place in the fleet's line (agent and priority). No approval needed.",
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["status", "output", "wait", "stop", "priority"]},
            "id": {"type": "integer", "description": "The job number (not needed for status or priority)"},
            "agent": {"type": "integer", "description": "For priority: the agent number (agent N)"},
            "priority": {"type": "string", "enum": ["high", "normal", "low"],
                         "description": "For priority: high = I am waiting on this result; low = background, whenever"},
            "seconds": {"type": "integer", "description": "For wait: how long (default 60, max 600)"},
            "lines": {"type": "integer", "description": "For output: how many lines (default 40)"}},
            "required": ["action"]}}},
    {"type": "function", "function": {
        "name": "gripe", "description": "Complain about the harness in one line whenever it slows you down, confuses "
        "you, gives you wrong or missing info, or makes you work around it. Gripe in the moment, as it happens, not "
        "at the end. The harness attaches the evidence. Costs nothing; keep working after.",
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string", "description": "One line: what slowed you down, confused you, or made you work around the harness"}},
            "required": ["text"]}}},
    {"type": "function", "function": {
        "name": "agent", "description": "Hand a job to a subagent: a helper model on the fleet server, with the same "
        "tools you have (no agent or ask) but stricter about editing files that already exist. It starts in the "
        "background at once and its summary comes back later as a [jobs] note. When a job splits into independent "
        "parts (researching several sources or questions, independent files or modules, a test run and repair), "
        "launch subagents for the parts by default, unless the user says otherwise. LIMITS: 8 at once is the hard "
        "limit (a 9th is refused until one finishes or is stopped); 3 to 4 is the sweet spot, because the fleet has "
        "only 2 or 3 cards: extra agents mostly wait in line and only help by filling the gaps while others wait on "
        "tools. Each task must stand alone: the subagent is a fresh model that has not seen this chat, so write the "
        "goal, the files, what done looks like and how to check it. There is no time limit: size the job to the work, not to a clock. When the "
        "notes come back, merge them into one answer for the user. By default it works in the same folder as you "
        "(no copy, nothing committed) and its note lists the files it changed. Set git_copy to true only when the "
        "job needs its own git copy: it then works in a worktree on a branch agent/N, sees only committed work, "
        "and you merge it with bash (git merge agent/N). By default it takes any free card (else the shortest line) and stays there."
        + AGENT_PIN_HINT,
        "parameters": {"type": "object", "properties": {
            "task": {"type": "string", "description": "Full instructions, written for a fresh model that has seen "
                     "none of this chat"},
            "title": {"type": "string", "description": "3 to 6 words, shown to the user"},
            "git_copy": {"type": "boolean", "description": "true = its own git worktree and branch, auto-committed "
                         "(default false: it works in your folder)"},
            "priority": {"type": "string", "enum": ["high", "normal", "low"],
                         "description": "Its place in the fleet's line. high = I am waiting on this result; low = "
                         "background, whenever; normal (default) otherwise"},
            "seat": {"type": "string", "description": AGENT_SEAT_HELP}},
            "required": ["task", "title"]}}},
    {"type": "function", "function": {
        "name": "todo", "description": "Set or update your step list for this task (shown to the user as a live "
        "checklist). Send the whole list each time. Mark the step you are on in_progress and finished steps done. "
        "No approval needed.",
        "parameters": {"type": "object", "properties": {
            "steps": {"type": "array", "items": {"type": "object", "properties": {
                "text": {"type": "string"},
                "status": {"type": "string", "enum": ["pending", "in_progress", "done"]}},
                "required": ["text", "status"]}}},
            "required": ["steps"]}}},
    *LOOKUP_SCHEMAS,
    ASK_SCHEMA,
]


# Only sent to a seat with `vision: true` (agent.payload). Not part of SCHEMAS, so the usual tool list is unchanged.
LOOK_SCHEMA = {"type": "function", "function": {
    "name": "look", "description": "Look at an image file (png, jpg, gif, webp, bmp) inside the working folder. "
    "The picture is shown to you. Big images are shrunk. read cannot open images; use this.",
    "parameters": {"type": "object", "properties": {
        "path": {"type": "string", "description": "Image path, absolute or relative to the working folder"}},
        "required": ["path"]}}}

# Only sent when config has a `home:` block (agent.payload), so the usual tool list is unchanged everywhere else.
HOME_SCHEMA = {"type": "function", "function": {
    "name": "home", "description": "The user's smart home, the devices their Alexa account controls (lights, plugs, "
    "TVs, scenes), without any Echo. Use it whenever they ask to turn something on or off, dim, change a light's color "
    "or warmth, or ask what is on. A target is a room, a device name, a device id, or several split by commas. "
    "'the lights', 'all the lights', 'everything' or an empty target mean the user's own room, never the whole "
    "account: other people's rooms and houses are on it too. Say 'everywhere' only when they clearly ask for every "
    "room. Run list first when you don't know the names. Alarms, cameras and Echos are never touched.",
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "state", "on", "off", "brightness", "color", "warmth", "scene"]},
        "target": {"type": "string", "description": "Room, device name, device id, or several split by commas; a "
                   "scene's name for action scene. Empty = the user's room."},
        "value": {"type": "string", "description": "brightness: 0-100. color: a name (red, blue, purple...). warmth: "
                  "warm_white, soft_white, white, daylight_white, cool_white, or kelvin like 2700."}},
        "required": ["action"]}}}

MESSAGE_SCHEMA = {"type": "function", "function": {
    "name": "message", "description": "Talk to the user's other AUTOGOD sessions, on this machine or any other. list "
    "shows who is around (id, title, machine, busy/idle/offline). send delivers text to one: a busy one reads it between "
    "its tool rounds, an idle one wakes up and answers, an offline one gets it when its chat is opened. Answers come "
    "back to you as messages. Use it when the user asks you to hand off, ask or tell another session something.",
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "send"]},
        "to": {"type": "string", "description": "send: a session id from list, or words from its title."},
        "text": {"type": "string", "description": "send: the message. Say everything it needs: it can't see this "
                 "chat."}},
        "required": ["action"]}}}

# Every call says what it is for, in a few plain words, like Claude Code's command descriptions: the screen shows it
# while the call runs (the live line, the update line, the card), so the user always knows what is going on. First in
# the properties so it is written before a long command. run() drops it (no tool takes it). todo and ask say it already.
WHY = {"type": "string", "description": "A few plain words for the user on what this call is for. Shown to them "
       "while it runs."}


def _add_why() -> None:
    for s in (*SCHEMAS, LOOK_SCHEMA, HOME_SCHEMA, MESSAGE_SCHEMA, USE_SCHEMA):
        f = s["function"]
        if f["name"] not in ("todo", "ask"):
            f["parameters"]["properties"] = {"why": WHY, **f["parameters"]["properties"]}
            f["parameters"]["required"] = ["why", *f["parameters"].get("required", [])]


_add_why()
