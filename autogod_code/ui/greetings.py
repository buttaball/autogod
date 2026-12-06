"""The new-chat greeting: a movie or TV quote picked at random each time the welcome shows. {name} is dropped
(with its comma) when no name is set. A (with name, without name) pair is a quote where the name takes the place
of the original one (Johnny, Toto), so with no name set it shows the real line."""
from __future__ import annotations

import random
import re

QUOTES = [
    "I'll be back, {name}.", "Come with me if you want to live, {name}.", "Hasta la vista, baby.",
    "Hello there, {name}.", "May the Force be with you, {name}.", "Do. Or do not, {name}. There is no try.",
    "I have a bad feeling about this, {name}.", "I'm gonna make him an offer he can't refuse, {name}.",
    "Just when I thought I was out, {name}, they pull me back in.", ("Wake up, {name}.", "Wake up, Neo."),
    "There is no spoon, {name}.", "I know kung fu, {name}.", "I feel the need, {name}. The need for speed.",
    ("Talk to me, {name}.", "Talk to me, Goose."), ("Open the pod bay doors, {name}.", "Open the pod bay doors, HAL."),
    ("I'm sorry, {name}. I'm afraid I can't do that.", "I'm sorry, Dave. I'm afraid I can't do that."),
    "Here's looking at you, {name}.", ("Here's {name}!", "Here's Johnny!"), "You talkin' to me, {name}?",
    "Say hello to my little friend, {name}!", ("{name}, we have a problem.", "Houston, we have a problem."),
    "Roads? Where we're going, {name}, we don't need roads.", "Great Scott, {name}!",
    "Life moves pretty fast, {name}.", "You're gonna need a bigger boat, {name}.", "Hold on to your butts, {name}.",
    "Life, uh, finds a way, {name}.", ("Welcome to the party, {name}!", "Welcome to the party, pal!"),
    "Yippee-ki-yay, {name}.", "Why so serious, {name}?", "I'm Batman, {name}.", "I am inevitable, {name}.",
    "Avengers, assemble.", "I am Groot, {name}.", "To infinity and beyond, {name}!", "Just keep swimming, {name}.",
    "Inconceivable, {name}!", "As you wish, {name}.",
    "Hello, {name}. My name is Inigo Montoya. You killed my father. Prepare to die.", "Bond. James Bond.",
    ("{name}, you can't fight in here! This is the War Room!",
     "Gentlemen, you can't fight in here! This is the War Room!"),
    ("Do I feel lucky? Well, do ya, {name}?", "Do I feel lucky? Well, do ya, punk?"),
    "Wax on, wax off, {name}.", "It's alive, {name}! It's alive!", "Are you not entertained, {name}?",
    "This is Sparta, {name}!", "Keep the change, {name}, ya filthy animal.", "Show me the money, {name}!",
    "I drink your milkshake, {name}!", "You shall not pass, {name}!",
    "One does not simply walk into Mordor, {name}.", "Mischief managed, {name}.",
    ("{name}, I've a feeling we're not in Kansas anymore.", "Toto, I've a feeling we're not in Kansas anymore."),
    "Say my name, {name}.", "I am the one who knocks, {name}.", "Yeah, {name}! Yeah, science!",
    "Winter is coming, {name}.", "How you doin', {name}?", "That's what she said, {name}.",
    "Bears. Beets. Battlestar Galactica.", "Make it so, {name}.", "Live long and prosper, {name}.",
    "This is the way, {name}.", "Wubba lubba dub dub, {name}!", "Legen, wait for it, dary!",
    "Cool. Cool cool cool, {name}.", "Treat yo self, {name}.", ("Hello, {name}.", "Hello, Newman."),
    "By order of the Peaky Blinders, {name}.", "Phrasing, {name}!",
]

_last = None


def pick(name: str = "", hour: int | None = None) -> str:
    """One quote, never the same as the last one. hour is unused now (the old time-of-day lines are gone)."""
    global _last
    line = random.choice([q for q in QUOTES if q != _last] or QUOTES)
    _last = line
    if isinstance(line, tuple):
        return line[0].format(name=name) if name else line[1]
    if name:
        return line.format(name=name)
    return re.sub(r",? ?\{name\}", "", line).strip()
