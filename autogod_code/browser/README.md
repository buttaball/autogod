# opera-mcp

Lets an AI agent on your own computer read and drive the Opera you already use, tabs, logins and all. Works in Opera GX,
and should work in any Chromium browser that loads an unpacked add-on (only Opera GX on Linux has been tried).

A page comes back as text, not as a picture. Reading one takes a few hundredths of a second, so small local models can use it.

- **No picture needed.** Every button, link and box is a numbered line, in the format Chrome DevTools MCP uses.
- **No "being debugged" bar** for normal use. It only shows for the few things a browser wants a real click for, such as full screen.
- **Nothing leaves your computer.** The add-on only talks to 127.0.0.1, and only to a program that proves it holds the same key.
- **Password boxes are never read.** They say "filled, hidden", also after "show password".

## Set up

    git clone <this repo> && cd opera-mcp
    python3 -m opera_mcp.install          # makes your key and prints where the add-on's folder is

Then in Opera: `opera://extensions`, turn on **Developer mode**, **Load unpacked**, pick that folder.

    {"mcpServers": {"opera-browser": {"command": "python3", "args": ["-m", "opera_mcp.server"], "cwd": "/path/to/opera-mcp"}}}

Python 3.11 or newer, nothing to install besides.

## What it can do

`list_pages` `new_page` `select_page` `close_page` `navigate_page` `take_snapshot` `find` `read_page` `click` `fill`
`press_key` `scroll` `media` `wait_for`

## What to know before you use it

An agent with this can do what you can do in your browser, on every site you are signed in to. A web page can also contain
text written to fool an agent. Use it with an agent that asks before it spends money or sends something, and turn the
add-on off when you don't need it. Anything that runs as you on this computer can read the key.
