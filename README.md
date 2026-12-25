# AUTOGOD

**A coding terminal for the models you run yourself.**

AUTOGOD is a full-screen coding agent for your terminal. You open it in a folder, tell it what you want, and it reads
your code, edits files, runs commands, and keeps going until the job is done. You can talk to it while it works.

It was built for one idea: **the model is yours.** Point it at llama.cpp on your own GPU, Ollama on a laptop, a box
in your closet, or any OpenAI-compatible server. If you also pay for Claude or ChatGPT, their official CLIs plug in as
brains too, in the same chat. Your code, your memory files and your conversations stay on your machine.

```
curl -fsSL https://raw.githubusercontent.com/jackdavisonpowell-eng/autogod/main/install/install.sh | sh
```

Windows (PowerShell):

```
irm https://raw.githubusercontent.com/jackdavisonpowell-eng/autogod/main/install/install.ps1 | iex
```

Then open a project folder and type `autogod`. The first launch shows the rules and asks you to type your name to
agree; it stays on your machine (`~/.autogod/launch_agreement.json`) and is asked again only if the rules change.

On Linux with GNOME you can also **talk to it**. Turn on `/voice` and say "open my downloads", "star the email from Maya"
or "ask the other Claude session what it's stuck on", and it does it on your own screen, in your own browser. The
speech engines run on your machine too. See [Voice and screen control](#voice-and-screen-control).

## Why it exists

Most coding agents are built around one company's hosted model, and they assume that model is fast, huge and
always online. Run a local model through them and they fall apart: they re-send the whole conversation every turn,
so a 30B model on a single GPU spends a minute re-reading before it writes a word; an empty `grep` comes back as
FAILED and the model panics; one long command blocks everything.

AUTOGOD is written the other way around, starting from a local model on real hardware:

- **The prompt never changes under the model.** The system prompt is byte-for-byte stable and the time rides in your
  message, so llama.cpp's cache stays warm and a long chat answers in seconds, not minutes.
- **Long commands don't block.** Anything still running after 30 seconds moves to the background as a numbered job.
  The chat keeps going, and the brain wakes up and reports when the job ends.
- **Small models get honest feedback.** A search that finds nothing says "no match", not FAILED. Cut output says how
  to get the rest. Tool calls that come back malformed get repaired instead of crashing the turn.
- **Compaction keeps your cache.** When the context fills up, the summary is written as a continuation of the chat
  the model already holds, so it doesn't re-read the whole thing to summarize it.

## What it does

- **Reads, writes, edits, runs.** `read`, `list`, `grep`, `map` (a repo map), `write`, `edit`, `bash`, plus `todo`
  for a live plan strip, `look` for images on vision models, `web_search` / `web_fetch`, `ask` for question cards when
  it needs a decision from you, and `artifact` to open a chart, mockup or small tool it made in your browser.
- **Subagents.** The brain can hand a written task to a helper. Each helper works in its own git worktree on its own
  branch, and the main brain merges the result. `/agents` shows them; `/agent N` lets you watch one or talk to it.
- **Undo anything.** `/undo` puts back the files the last turn changed. `/rewind` (or Esc Esc) cuts the chat back to
  an earlier message so you can say it differently.
- **Approvals that mean something.** Ordinary work in your project just runs: reading, writing, editing, running
  commands (and `/undo` puts the files back). It asks first only when a rule gives a reason, and says which:
  deleting or anything else that can't be undone, pushing to a remote you don't own, writing outside the project,
  reaching for secrets, sending or spending. `blocked_paths` are folders no tool can ever touch.
- **Memory you can read.** `SOUL.md`, `MEMORY.md` and `CODING.md` in a folder you choose (`~/AUTOGOD`, made on the
  first run; `memory_dir` in `config.yaml` moves it) become the system prompt, read fresh every turn. Edit them with `/memory` or any text editor. Projects can carry their own `AUTOGOD.md`,
  `AGENTS.md` or `CLAUDE.md`.
- **It learns your setup.** The brain writes short guides for itself when it figures something out, and `/guides`
  shows every one with its history, so you can see what it learned and undo it.
- **Many brains, one chat.** Every server you list is a seat. Shift+Tab switches brains mid-conversation and the
  conversation comes along. `/model` adds Claude (through Claude Code) or GPT (through Codex) when those CLIs are
  installed and logged in.
- **Tools from outside.** Any MCP server (Chrome DevTools, your own) connects through `config.yaml`; `/mcp` shows
  what it gave.
- **Keyboard first.** `/` for commands, `@` to pick a file, `!` to run a shell command yourself, Ctrl+R to search
  your history, up-arrow for earlier messages, `/resume` for earlier chats, `/incognito` for a chat that is never saved.
- **Auto mode for long jobs.** When a rule stops a command, your own model checks it against what you typed. If the answer
  is no, the agent carries on without that step instead of waiting for you. You are asked at the third in a row.
- **Voice and hands.** `/voice` is a conversation you can cut into, and it can work your screen. More below.
- **Your other agents, by voice.** Start a Claude Code, Codex or AUTOGOD session, ask what it is doing, answer its
  questions, all out loud.
- **It looks like something.** Ice-blue chrome, live smoke behind the chat, and themes (`/theme`): ice, ember
  (amber with fire), red, pink.

## Connect a model

The first run writes `~/.autogod/config.yaml`. Each model server is a seat. If nothing answers on llama-server's
port (8080) but Ollama is running, the first seat points at Ollama and uses its first chat model. `/model` lists
every model the server holds (Ollama, vLLM, LM Studio...) under its seat, with size and context length; enter on one
switches to it and saves it as the seat's `model:`. `/status` shows which seat, model and context window you are on.

```yaml
default_seat: local

seats:
  local:
    label: "Local"
    url: "http://127.0.0.1:8080/v1"      # llama-server's default
  ollama:
    label: "Ollama"
    url: "http://127.0.0.1:11434/v1"
    model: "qwen3:8b"                    # which model, when the server holds several
    context: 32768                       # its context window, when the server doesn't report it
  gpu-box:
    label: "Big GPU"
    url: "http://gpu-box:8080/v1"        # another machine on your tailnet
    vision: true                         # lets it look at images
```

Any OpenAI-compatible `/v1` endpoint works: llama.cpp (`llama-server`), Ollama, vLLM, LM Studio, SGLang, and hosted
APIs. Addresses are limited to this machine and your Tailscale network by default; anything else (a LAN address, a
hosted API) needs `allow_remote: true`, plus an `api_key_file` if it wants a key. That limit is on purpose: **the seat addresses are the only network
traffic AUTOGOD makes.** No telemetry, no accounts, no phoning home. Web search is off until you turn it on
(`web_search: true`, or `searxng_url` for your own SearXNG).

Models that do well: anything with solid tool calling and thinking, like the Qwen3 family. Give it room: AUTOGOD's
instructions and tools take several thousand tokens before your first message, so use a context of 16K at the very least
and 64K or more for real projects (`-c 65536` on llama-server). **Ollama users:** Ollama's default window is small
and it cuts off anything longer without saying so. Start it with `OLLAMA_CONTEXT_LENGTH=32768 ollama serve` (or set
`num_ctx` in a Modelfile). AUTOGOD finds the window Ollama will use when it connects or you switch models (it loads
the model then, instead of on your first message) and warns in the chat, before you send anything, when it is under 16K.

## Voice and screen control

```
autogod setup            # what is here, what is missing, and how to get it (changes nothing)
autogod setup voice      # the speech engines, on this machine
autogod setup desktop    # lets it work your screen (Linux, GNOME on Wayland)
autogod setup browser    # optional: reads and presses web pages much faster
```

Then open `autogod` and type `/voice`.

**Voice** uses [Kyutai STT](https://github.com/kyutai-labs/moshi) to hear you and
[Pocket TTS](https://github.com/kyutai-labs/pocket-tts) to answer. Hearing wants an NVIDIA GPU with about 3 GB free;
answering runs on the CPU. The install is about 7 GB and stays in `~/.autogod/kyutai`. If your GPU is in another machine,
point `voice_server` at it. Any server with an OpenAI-style `/v1/audio/speech` can be the voice instead: set `speak_url`.

**Screen control** reads the names of the buttons and fields on your screen, not a picture, so a small model on your own GPU
is quick enough to talk to. It needs:

- Linux with GNOME on Wayland. Not other desktops, not macOS, not Windows. Everything else in AUTOGOD works on all three.
- A local Qwen model picked with `/model` for the fast path. Other models still do screen jobs, a step at a time.
- A few system packages and access to a virtual mouse and keyboard. `autogod setup` prints the exact lines for you to
  read and run. It never runs `sudo` itself.

It is the newest part, so expect it to get things wrong sometimes.

**Read this before you turn it on.** It presses real buttons in your real accounts. In voice mode what you say is the
permission: "send it" sends it. It asks out loud before spending money, and before it sends, deletes for good or acts as
root when you didn't ask for that. `voice_asks: money` in `config.yaml` turns that down to payments only. With the
browser add-on, any program running as you could use the same key to read your open pages.

## Commands

| | |
|---|---|
| `/help` | every command and key; `/help <topic>` opens a page of the built-in manual |
| `/model`, Shift+Tab | pick or cycle the brain |
| `/new`, `/resume`, `/incognito` | fresh chat, earlier chat, a chat that is never saved |
| `/undo`, `/rewind`, `/diff` | put files back, cut the chat back, see what changed |
| `/voice` | hands-free talk; esc leaves |
| `/jobs`, `/agents` | background jobs and subagents |
| `/memory`, `/guides` | the system prompt files and what the brain has learned |
| `/compact`, `/status` | squash old turns; where the time and the context went |
| `/theme`, `/export`, `/update` | colours, save the chat as markdown, update this copy |

`autogod --plain` runs the same agent without the full-screen UI.

## Updating

Type `/update`. On Linux and macOS it runs the install line again for you, into the same folders, and offers a
restart. On Windows, close AUTOGOD and run the PowerShell line again. To make `/update` run something else, set
`update_command` in `config.yaml`.

## Building from source

```
git clone https://github.com/jackdavisonpowell-eng/autogod
cd autogod
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m pytest
autogod
```

Python 3.11 or newer. Linux, macOS and Windows.

## License

MIT. See [LICENSE](LICENSE).

Made by Jack Davison Powell.
