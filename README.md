<p align="center">
  <a href="#install"><img src="art/poster.png" alt="AUTOGOD: a coding agent for the models you run yourself. Failing tests to a proven fix in 17 seconds with Qwen4-35B on one Tesla V100. 0.42 seconds, median, to get what you said on the same card. 353 risky commands caught, every one a test. More than 1,500 tests. Below, two full windows: a finished fix, and the voice screen" width="100%"></a>
</p>

<p align="center">
  <a href="https://github.com/buttaball/autogod/releases/latest"><img src="https://img.shields.io/github/v/release/buttaball/autogod?style=flat-square&label=release&labelColor=0b0d10&color=5f86a0" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-5f86a0?style=flat-square&labelColor=0b0d10" alt="Python 3.11 or newer">
  <img src="https://img.shields.io/badge/runs%20on-Linux%20%2F%20macOS%20%2F%20Windows-5f86a0?style=flat-square&labelColor=0b0d10" alt="Linux, macOS and Windows">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-5f86a0?style=flat-square&labelColor=0b0d10" alt="MIT license"></a>
</p>

<p align="center">
  <a href="#install"><b>Install</b></a> &nbsp;/&nbsp;
  <a href="#why-it-exists"><b>Why</b></a> &nbsp;/&nbsp;
  <a href="#what-it-does"><b>What it does</b></a> &nbsp;/&nbsp;
  <a href="#talk-to-it"><b>Voice</b></a> &nbsp;/&nbsp;
  <a href="#connect-a-model"><b>Connect a model</b></a> &nbsp;/&nbsp;
  <a href="#commands"><b>Commands</b></a>
</p>

Open it in a folder and tell it what you want. It reads your code, edits files, runs commands, and keeps going until
the job is done. **The model is yours:** llama.cpp on your own GPU, Ollama on a laptop, a box in your closet, or any
OpenAI-compatible server. No account, no telemetry, no API bill.

<p align="center">
  <img src="art/demo.gif" alt="AUTOGOD is told the tests are failing. It runs them, finds a wrong formula in orbit.py, fixes one line and shows all three tests passing" width="100%">
</p>
<p align="center"><i>Not sped up. Failing tests to a proven fix in 17 seconds, with Qwen4-35B on one Tesla V100.</i></p>

## Install

**Linux and macOS**

```sh
curl -fsSL https://raw.githubusercontent.com/buttaball/autogod/main/install/install.sh | sh
```

**Windows (PowerShell)**

```powershell
irm https://raw.githubusercontent.com/buttaball/autogod/main/install/install.ps1 | iex
```

Then open a project folder and type `autogod`. It needs Python 3.11 or newer and git; if either is missing, the installer
gives you the one line that adds it.

**Already running a model?** Ollama, llama-server and LM Studio on this machine are found by themselves.
**No model yet?** AUTOGOD walks you through it: install [Ollama](https://ollama.com), then one click downloads a model that
fits your card and connects to it.

The first launch shows the rules and asks you to type your name to agree. That stays on your machine
(`~/.autogod/launch_agreement.json`), and you see it again only if the rules change.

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

| | |
|---|---|
| **Works in your project** | Reads, searches, writes, edits and runs. It keeps a live plan, looks at images on vision models, and opens charts and small tools it made in your browser. |
| **Hands work off** | Subagents each get their own git worktree and branch, and the main brain merges the result. `/agents` shows them; `/agent N` lets you watch one or talk to it. |
| **Takes it back** | `/undo` puts back the files the last turn changed. `/rewind` cuts the chat back so you can say it differently. |
| **Asks when it matters** | Ordinary work just runs. It stops for a reason, and says which: deleting, pushing to a remote you don't own, writing outside the project, reaching for secrets, sending or spending. |
| **Remembers in plain files** | `SOUL.md`, `MEMORY.md` and `CODING.md` are the system prompt, read fresh every turn. Projects can carry their own `AUTOGOD.md`, `AGENTS.md` or `CLAUDE.md`. |
| **Learns your setup** | It writes itself short guides when it figures something out. `/guides` shows every one with its history, so you can undo it. |
| **Swaps brains mid-chat** | Every server you list is a seat, and Shift+Tab switches. If you pay for Claude or ChatGPT, their official CLIs plug in as seats too. |
| **Finishes long jobs** | In auto mode, when a rule stops a command, the agent carries on without that step instead of sitting there waiting for you. |
| **Takes your tools** | Any MCP server connects through `config.yaml`. |

## Talk to it

<p align="center">
  <img src="art/voice.gif" alt="The voice screen: a glowing orb made of text characters, the word listening, then thinking, then speaking, and live captions underneath" width="100%">
</p>
<p align="center"><i>The voice screen, with a sample exchange.</i></p>

Type `/voice` and talk. Cut in while it's answering, or keep talking while it works. The speech engines run on your
machine too.

On Linux with GNOME it can also **work your screen**: "open my downloads", "star the email from Maya", "ask the other
Claude session what it's stuck on". It does it in your own apps and your own browser, while you watch.

```
autogod setup            # what is here, what is missing, and how to get it (changes nothing)
autogod setup voice      # the speech engines, on this machine
autogod setup desktop    # lets it work your screen (Linux, GNOME on Wayland)
autogod setup browser    # optional: reads and presses web pages much faster
```

> [!WARNING]
> Screen control presses real buttons in your real accounts, and it's the newest part, so expect it to get things wrong
> sometimes. Read the details below before you turn it on.

<details>
<summary><b>What voice and screen control need, and the safety rules</b></summary>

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

</details>

## Make it yours

<p align="center">
  <img src="art/themes.png" alt="Four themes: ice blue with smoke, amber ember with fire, deep red, and pink" width="100%">
</p>

## Connect a model

The first run writes `~/.autogod/config.yaml`. Each model server is a seat. Until you set one up yourself, AUTOGOD looks
for llama-server (port 8080), Ollama (11434) and LM Studio (1234) on this machine and connects to the first that has a model. `/model` lists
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

Any OpenAI-compatible `/v1` endpoint works: llama.cpp (`llama-server`), Ollama, vLLM, LM Studio, SGLang, and hosted APIs.

**The seat addresses are the only network traffic AUTOGOD makes.** Web search is off until you turn it on.

<details>
<summary><b>Which models do well, context size, Ollama's small window, and remote servers</b></summary>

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

</details>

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

<details>
<summary><b>Updating</b></summary>

Type `/update`. On Linux and macOS it runs the install line again for you, into the same folders, and offers a
restart. On Windows, close AUTOGOD and run the PowerShell line again. To make `/update` run something else, set
`update_command` in `config.yaml`.

</details>

<details>
<summary><b>Building from source</b></summary>

```
git clone https://github.com/buttaball/autogod
cd autogod
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m pytest
autogod
```

Python 3.11 or newer. Linux, macOS and Windows.

</details>

## Contributing

Found a bug, or a model it trips over? [Open an issue](https://github.com/buttaball/autogod/issues/new/choose).
[CONTRIBUTING.md](CONTRIBUTING.md) has how to run it from source and what makes a good report.

<p align="center">
  <img src="art/runner.gif" alt="The AUTOGOD ghost, running" width="190"><br>
  <b>Made by <a href="https://github.com/buttaball">Jack Davison Powell</a></b><br>
  <a href="LICENSE">MIT license</a>
</p>
