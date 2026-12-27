# Changelog

## 1.1.1 (2026-12-26)

Getting started, tested on clean Ubuntu, Debian and Fedora.

- **No model yet?** AUTOGOD says so in plain words, keeps looking, and connects by itself when Ollama, llama-server or
  LM Studio comes up. If Ollama has no models, one click downloads one that fits your card.
- **Small Ollama window:** the warning now has a button that fixes it, with no new download.
- **Linux and macOS installer:** says everything that is missing at once, with one line to paste. A try that failed no longer breaks the next
  one (Ubuntu and Debian ended in "No module named pip"). It puts `autogod` on your PATH itself.
- The rules are shown on the first launch, not every launch.

## 1.1.0 (2026-12-25)

The big one: you can talk to it, and it can work your screen.

**Voice**
- `/voice` is a real conversation. Cut in while it talks, or talk while it works. It hears you over its own voice.
- It speaks when there is something worth hearing: an answer, a problem, a question, a result.
- Live captions, on its own screen and over the whole desktop.
- `autogod setup voice` installs the speech engines on your machine.

**Screen control (Linux, GNOME on Wayland)**
- Say what you want done and it opens apps, presses buttons, types, scrolls and picks dates, in your own apps and browser.
  It works from the names of what is on screen, not from screenshots.
- An optional browser add-on makes web pages faster to read and press (`autogod setup browser`).
- Run your other Claude Code, Codex and AUTOGOD sessions by voice.
- `autogod setup` shows what this machine still needs.

**Long jobs**
- Auto mode: when a rule stops a command, the agent carries on without that step instead of waiting for you. You are asked
  at the third in a row.
- A question nobody answers no longer stops a run.
- Questions sit in the chat as text. No pop-ups.
- Browser and screen tools load only when a job needs them, so everyday chats start with a shorter prompt.
- `/update` updates and reopens the same chat.

**Fixes**
- Far less redrawing in the terminal, and no more short freezes.
- Many fixes to the approval rules, the privacy limits on addresses, web fetching, config handling and subagents.

**Changed**
- Python 3.11 or newer is needed now (3.10 is past its end of life).

## 1.0.2 (2026-12-09)

- Pasting one line into the prompt no longer sends it twice (every Linux and macOS terminal paste hit this).
- Fast typing no longer loses words: quick spaces were read as hold-to-talk.
- Thinking from Ollama and vLLM models now shows.
- The Ollama context window is read from Ollama, with a warning under 16K (stock Ollama silently cuts long
  prompts to about 2K tokens).
- Embedding models can no longer be picked as the brain.
- `/update` re-runs the installer. README and `/help` now match what asks before it runs.
- Approvals: about 250 more kinds of shell lines now ask first, among them reads of secret files, git hooks and
  config tricks, uploads through cloud CLIs, `sudo -u` / `xargs` wrappers, network listeners and tunnels,
  inline code (`python -c`, `node -e`), installs from URLs, quoting and variable tricks. Everyday commands
  still run without asking.
- Help pages no longer point at the author's own web app.

## 1.0.1 (2026-12-09)

- Safer approvals: shell lines that send data out (`curl host/$(whoami)`, `curl -d @file`, DNS lookups built from
  command output), run downloaded code (`bash <(curl ...)`, `eval "$(curl ...)"`), or delete behind a wrapper
  (`env rm -rf`, `timeout 5 rm`, `find -exec shred`) now ask first. So do `git -c core.pager=...`,
  `git config core.hooksPath`, `>|` redirects outside the project, writes into `.git/hooks`, and reads of
  `.git-credentials` / `.pypirc`.
- First run: when Ollama is the only model server running, a brand-new config points its seat at it.
- The installers now install this release (tag `v1.0.1`) instead of the moving `main` branch.
  Set `AUTOGOD_REF=main` to get the newest code.
- Cleaned machine-specific values out of a test fixture, search defaults and the guides.

## 1.0.0 (2026-12-06)

The first public release.

- Full-screen coding agent for the terminal: read, list, grep, repo map, write, edit, bash, todo, look, web search
  and fetch, question cards, artifacts, background jobs, subagents in their own git worktrees.
- Any OpenAI-compatible model server as a seat (llama.cpp, Ollama, vLLM, LM Studio...); Claude Code and Codex as
  brains when installed. Shift+Tab switches brains mid-chat.
- Cache-stable prompts for local models; cache-keeping compaction; long commands move to the background.
- Approvals with hard rules, blocked folders, `/undo`, `/rewind`, `/diff`.
- Memory files (SOUL, MEMORY, CODING), per-project notes, self-written guides with history.
- MCP servers, voice input with a local speech server, themes.
- One-line installers for Linux, macOS and Windows.
