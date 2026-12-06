"""The side-request prompts: title, tl;dr + guess, recap, memory suggestions and the compact summary. Words only;
agent.py re-exports them, so old imports keep working."""

TITLE_PROMPT = ("Reply with only a 3 to 4 word title for this task, no punctuation, nothing else. "
                "Do not think it over: a line of thought at most, then the title.")
# After a final reply: one quick request. Thinking stays on (turning it off changes the first line of the prompt and the
# card re-reads the whole chat, agent.SIDE_THINK), so each of these asks for short thinking in words instead.
# No example sentences in it, or the model copies them.
PREDICT_PROMPT = (
    "Do not answer or continue the work. Write exactly one line and nothing else. "
    "It starts with NEXT: and is the message the user is most likely to type next, written as the user, "
    "at most 20 words.")
# After a quiet spell (config recap_after): a short note on where the user left off. Instructions only, no example
# sentences (the model copies them). Parsed by sessions.parse_recap.
RECAP_PROMPT = (
    "Do not answer or continue the work. Think for a line or two at most. The user stepped away. Write two or three short plain lines and nothing "
    "else: no title, no labels, no bullets, no markdown. Line one says what we were doing. Line two says where it "
    "stands: done, not tested, or blocked. Line three, only if there is one, says the next step. "
    "Each line at most 12 words, in the first person plural.")
# After a conversation with real work in it: lasting facts for MEMORY.md, or nothing. Instructions only, no example
# sentences (the model copies them). Parsed by sessions.parse_memory; nothing is saved without the user's yes.
MEMORY_PROMPT = (
    "Do not answer or continue the work. Think for a line or two at most. Decide if this conversation showed anything worth keeping in your memory "
    "notes for good: a lasting fact about the user, his machines or setup, or how he likes to work. Never keep "
    "details of this one task, and never what your memory notes already say. Most of the time there is nothing, "
    "and then reply with only the word NONE. Otherwise write one to three lines and nothing else, each starting "
    "with KEEP: and then one short plain sentence, at most 20 words, with no markdown.")

COMPACT_PROMPT = (
    "Write the notes you will carry on from. You are the same assistant continuing the same job and you will have "
    "no other memory of this conversation, only these notes and the last few turns. Plain text, no preamble, no "
    "markdown headers, written as your reply and not as a tool call: each section is one word or phrase and a colon, "
    "then short lines. Sections, in this order:\n"
    "Goal: what the user wants, in one or two lines.\n"
    "Done so far: what works, and how it was verified.\n"
    "Decisions and why: choices made and the reason for each.\n"
    "Open problems: what is still broken, with the exact error text.\n"
    "Next step: one concrete action.\n"
    "Facts to keep word for word: paths, numbers, names, URLs, settings, exactly as written.\n"
    "A tool ledger (every file changed or read, the commands run, the last errors) and the git diff of what changed are "
    "added under your notes by the program and are authoritative for paths, commands and edits, so do not list files, "
    "commands or diffs and do not copy an earlier ledger; spend the words on the reasons, the state and the next step."
)


def fix_prompt(error: str, version: str, machine: str, system: str, seat: str, provider: str, home: str, config: str,
               code: str) -> str:
    """The first message of a fix chat (the FIX mark on an error). Facts first, then the rules. Jack, 2026-11-30: "we need
    to build a self-fix tool, whenever there is an error, there is a button to press to have the model fix that exact
    error, or at least try" ... "these arent really master-code fixes, they are machine specific sometimes depending on
    how you have autogod configured". So it may change THIS machine's setup, never AUTOGOD's code (tools.py refuses
    that on a local seat; an engine seat has only these words). No silent fallbacks (Jack, 2026-11-16)."""
    return (
        "Fix this error that AUTOGOD just showed me. This is a fix chat.\n\n"
        f"The error, exactly as shown:\n{error}\n\n"
        f"AUTOGOD version: {version}\n"
        f"Machine: {machine} ({system})\n"
        f"Seat in use: {seat} (provider: {provider})\n"
        f"AUTOGOD's home folder: {home}\n"
        f"AUTOGOD's config file: {config}\n"
        f"AUTOGOD's own code: {code}\n\n"
        "Rules:\n"
        "1. Find the cause on this machine and fix it in this machine's setup: the config, the seats, paths, missing "
        "installs.\n"
        "2. Back up any file before you change it, and say where the backup is.\n"
        f"3. Never change AUTOGOD's own code at {code}. If the real cause is a bug in that code, explain it and "
        + ("file it with the gripe tool instead.\n" if provider == "local" else
           # an engine seat's CLI has no gripe tool (its MCP config is empty): the line is for whoever reads the chat
           "end your answer with one line starting \"CODE BUG:\" that says what to change and where, so it can be filed.\n")
        + "4. If this is not something this machine can fix (another computer is off, a service is down elsewhere), say "
        "so plainly and change nothing.\n"
        "5. No quiet workarounds: do not skip, hide or route around the error. Fix it, or say you could not.\n"
        "6. At the end, say exactly what you changed and how to undo each change."
    )
