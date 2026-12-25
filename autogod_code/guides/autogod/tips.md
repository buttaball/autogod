# Working well with AUTOGOD

- Say what you want and where. For a big change AUTOGOD gives a short plan first; reply "go" or change the plan.
- Type while it works. Your message is read between steps; esc stops it if you want to start over.
- shift+tab switches to the next favourite brain (mark them with [★] in /model): a big model for big jobs, a small fast one for reading lots of files.
- Changed something you do not like: /diff to see it, /undo to put it back. In a git repo this covers files commands changed too.
- The context meter near full: /compact, or /new for a clean start. A short chat is a fast chat.
- Brain down or slow: /model and pick another.
- Things it should always know go in MEMORY.md (/memory). How it writes code goes in CODING.md (/memory). Who it is goes in SOUL.md (/memory too). A project's own rules load by themselves: the nearest AUTOGOD.md, else AGENTS.md, else CLAUDE.md, from the working folder up to the repo root (never the home folder's: that one is the brain). A file past 8000 characters is cut at a heading and the brain is told the names of the sections it did not get, so it can read them when they matter.
- Unfold a tool card and read its `for:` line when you wonder why it ran something. ctrl+o opens every folded line at once.
- Walking away is fine: there is no step limit, so a long job keeps going until it is done. A Telegram ping on your phone says when it finishes, fails, or needs you (if Telegram is set up).
- Lost an old chat: /resume followed by a word or two finds it. /export saves one as markdown.
- Wondering how the app works: ask AUTOGOD. It reads this guide.
