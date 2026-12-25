---
description: Set up Obsidian and your calendar: install Obsidian, open your AUTOGOD vault in it, add the Full Calendar Remastered plugin, and connect your calendars
---
# Obsidian and your calendar

AUTOGOD keeps its notes in a vault: a plain folder of Markdown files (config.yaml `vault_dir`, `~/AUTOGOD` on a
fresh install). Obsidian is a free app that shows that folder as notes, links and a calendar. AUTOGOD works without
it; Obsidian is how you see and change the same files yourself, and its calendar plugin is where AUTOGOD's CALENDAR
page and the DUE · 7 DAYS list on HOME come from.

## 1. Install Obsidian

- Download it from obsidian.md (Windows, Mac and Linux). It is free for personal use.
- On Windows you can also install it from a terminal: `winget install Obsidian.Obsidian`.

## 2. Open your vault in it

- Start Obsidian and pick "Open folder as vault".
- Choose your vault folder: the AUTOGOD app's MEMORY page shows which one it is, in YOUR VAULT.
- After that, YOUR VAULT on MEMORY says "Obsidian: this vault is open in it".

## 3. Add the calendar plugin

- In Obsidian: Settings, Community plugins, turn community plugins on, then Browse.
- Search for **Full Calendar Remastered**, install it, then enable it.

## 4. Add your calendars

Open the plugin's settings and add calendars:

- **A local calendar** (a folder of event notes). Add at least one: it is the calendar AUTOGOD writes into when you
  add an event or a job from the CALENDAR page (the first local calendar in the plugin's list).
- **Google, Outlook and the rest** can be connected in the same settings. They show in Obsidian, but AUTOGOD can't
  read them: they use the plugin's own sign-in. The CALENDAR page says which ones it left out.
- **An .ics file** saved inside the vault (a class schedule, a team calendar you exported) is read by both Obsidian
  and AUTOGOD.

## 5. Check it in AUTOGOD

- The AUTOGOD app's CALENDAR: the week should show the same events Obsidian does.
- HOME, DUE · 7 DAYS: the next 7 days' one-off items.
- To have AUTOGOD do something on a schedule, add a job on CALENDAR (+ JOB): it is an event with a task. SCHEDULED lists every scheduled task (the calendar's jobs too) and keeps each run as a chat.
