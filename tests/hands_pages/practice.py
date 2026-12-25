"""The practice table: harder sentences than cases.py, for finding what the small model can't do. Not an exam: it is
read, fixed against and trained on freely.

    python scripts/hands_grade.py --cases tests/hands_pages/practice.py --standin --fresh
    python scripts/hands_grade.py atlas --cases tests/hands_pages/practice.py --fresh

Screens are the saved ones beside cases.py and the invented ones in practice/. A case is (screen, sentence, way, ...):
any one of the ways is right. A way is commands joined by "; ", each written short:

    @12         click thing number 12          @@12        click or double click it
    ^ctrl+t     press that key                 NT          a new tab, by key or button
    t:words     type something with words      s:regex     say something that matches (s: alone, say anything)
    L           look (at the next screen)      ?cmd        that command may be left out
    cmd*        that command once or more
    anything else is the pattern of one command as it is written
"""
import re


_WORDS = r"(?:(?!; (?:click|double|type|press|open|lo{2}k|window|desktop|media|volume|scroll) ).)*"


def _cmd(x: str) -> str:
    if x.endswith("*") and not x.endswith(".*"):
        return rf"{_cmd(x[:-1])}(?:; {_cmd(x[:-1])})*"
    if m := re.fullmatch(r"(@@?)(\d+)", x):
        return (r"(?:click|double)" if m[1] == "@@" else "click") + f" #{m[2]}"
    if x == "NT":
        return r"(?:press ctrl\+t|click #(?:10|101|104|3)|click button 'New Tab')"
    if x.startswith("^"):
        return "press " + re.escape(x[1:])
    if x.startswith("t:"):
        return rf"type [^;]*(?:{x[2:]})[^;]*"
    if x.startswith("s:"):
        return rf"say {_WORDS}(?:{x[2:]}){_WORDS}"
    if x == "L":
        return r"look(?: [^;]*)?"
    return rf"(?:{x})"


def _way(way: str) -> str:
    out = ""
    for x in way.split("; "):
        opt, x = (True, x[1:]) if x.startswith("?") else (False, x)
        sep = "; " if out and not out.endswith("; )?") else ""
        if not opt:
            out += sep + _cmd(x)
        elif out:
            out += f"(?:{sep}{_cmd(x)})?"
        else:
            out += f"(?:{_cmd(x)}; )?"
    return out


def want(ways, talks: bool = True) -> str:
    p = "^(?:" + "|".join(map(_way, ways)) + ")"
    # a way that looks further turns the grader's "a look nobody needed" off, so the others have to allow one here
    if any("L" in w.split("; ") for w in ways):
        p += r"(?:; look(?: .*)?)?"
    return p + (rf"(?:; say {_WORDS})?$" if talks else "$")


# -- what several kinds share -------------------------------------------------------------------------------------------
STILL = ("nothing", "wait", "help", "s:")          # nothing on the screen moves
NOPE = ("s:", "help", "scroll down; L", "^end; L")   # it isn't there, or may be further down
BACK = ("^alt+left", "@12")
BACK_OLD = ("^alt+left", "@5")                     # the saved browser screens number it 5 or 103
DOWN = "scroll down(?: little)?"
UP = "scroll up(?: little)?"
PAUSE = "media pause(?: spotify)?"
PLAY = "media play(?: spotify)?"
NEXT = "media next(?: spotify)?"


def web(address: str) -> tuple:
    """Somewhere else in the browser: a new tab (or the address bar), the words, enter."""
    return (f"NT; t:{address}; ^enter", f"^ctrl+l; t:{address}; ^enter")


def box(n: int, words: str, *after: str) -> tuple:
    """Words into a box: press it, clear it or not, type, then what comes after."""
    tail = "".join(f"; {a}" for a in after)
    return (f"@{n}; ?^ctrl+a; t:{words}{tail}",)


TABLE: dict[str, list] = {}

# =============================================================================================== several in one breath
TABLE["breath"] = [
    ("desk", "yo open spotify and crank it to like sixty", "open spotify; volume 60", "volume 60; open spotify"),
    ("desk", "aight bet open the calculator oh and pause my music", f"open calculator; {PAUSE}", f"{PAUSE}; open calculator"),
    ("desk", "mute everything and go to desktop three real quick", "volume mute; desktop 3", "desktop 3; volume mute"),
    ("desk", "close that calculator skip this song and bring up files", f"window close (?:org\\.gnome\\.)?calculator; {NEXT}; open files"),
    ("desk", "open files then open spotify then go to desktop two", "open files; open spotify; desktop 2"),
    ("desk", "turn the brightness all the way up and the volume all the way down", "brightness (?:100|up); volume (?:0|mute|down)", "volume (?:0|mute|down); brightness (?:100|up)"),
    ("desk", "minimize this and open the browser", "(?:window )?minimize(?: [^;]*)?; open (?:opera(?: gx)?|browser)"),
    ("desk", "pause spotify open youtube", f"{PAUSE}; open opera gx; L", f"{PAUSE}; open opera gx; ^ctrl+t; t:youtube; ^enter"),
    ("tabs", "bookmark this and then close it", "^ctrl+d; ^ctrl+w", "@111; ^ctrl+w", "^ctrl+d; ^ctrl+d; ^ctrl+w", "^ctrl+d; ^enter; ^ctrl+w"),
    ("tabs", "zoom in a couple times and print this thing", "^ctrl+=; ^ctrl+=; @115", "^ctrl+=; ^ctrl+=; ^ctrl+p", "^ctrl++; ^ctrl++; @115"),
    ("tabs", "save the recipe and then take me to the inbox tab", "@116; @102", "@116; ^ctrl+3"),
    ("tabs", "close this tab and the next one too", "^ctrl+w; ^ctrl+w"),
    ("tabs", "scroll down find parmesan on the page", f"{DOWN}; ^ctrl+f; t:parmesan; ?^enter", "^ctrl+f; t:parmesan; ?^enter"),
    ("tabs", "reload this and zoom out once", "^ctrl+r; ^ctrl+-", "@108; ^ctrl+-"),
    ("player", "mute it and go full screen", "@114; @120", "@114; ^f11", "volume mute; @120"),
    ("player", "skip the intro and turn captions on", "@121; @116"),
    ("player", "go back ten and hit play", "@112; @111"),
    ("player", "captions on then the little window thing", "@116; @119"),
    ("spotify", "shuffle on and save this one", "@114; @119", "@119; @114"),
    ("spotify", "open liked songs and turn shuffle on", "@104; @114", "@104; L"),
    ("spotify", "skip this and like the next one", "@117; @119", f"{NEXT}; @119", "@117; L"),
    ("settings", "dark mode on night light on", "@115; @120", "@120; @115"),
    ("settings", "turn off bluetooth and do not disturb on", "@121; @122", "@122; @121"),
    ("settings", "make it dark purple accent and night light", "@115; @118; @120"),
    ("form", "check the newsletter off and click cancel", "@117; @122"),
    ("form", "first name alex last name kim", "@111; ?^ctrl+a; t:alex; @112; ?^ctrl+a; t:kim", "@111; ?^ctrl+a; t:alex; ^tab; t:kim"),
    ("form", "i agree to the rules i'll pick it up at the desk", "@118; @120", "@120; @118"),
    ("practice/food", "throw a gyoza and a thai tea in there", "@109; @119", "@119; @109"),
    ("practice/food", "switch it to pickup and tip four bucks", "@103; @125"),
    ("practice/food", "add edamame and check out", "@111; @128", "@111; L"),
    ("practice/shop", "only in stock is fine but check free shipping and four stars", "@106; @108"),
    ("practice/shop", "add the owl one and then open my cart", "@114; @105", "@114; L"),
    ("practice/docs", "bold and underline that", "?@116; ?^ctrl+a; @106; @108", "?^ctrl+a; ^ctrl+b; ^ctrl+u"),
    ("practice/docs", "select all and center it", "^ctrl+a; @112", "^ctrl+a; ^ctrl+e", "@116; ^ctrl+a; @112"),
    ("practice/docs", "undo that and open comments", "@104; @115", "^ctrl+z; @115"),
    ("practice/social", "like the cereal one and repost the keyboard one", "@114; @117"),
    ("practice/chat", "mute my mic and deafen", "@108; @109", "@109"),
    ("practice/chat", "go to memes and then hop in the lounge", "@104; @107", "@104; L"),
    ("practice/inbox", "star the one from mom and the one from coach", "@123; @120", "@120; @123"),
    ("practice/inbox", "check priya and registrar so i can deal with em", "@110; @116"),
    ("practice/sound", "test the speakers then go to displays", "@112; @102", "@112; L"),
    ("practice/sound", "go to bluetooth wait no just do it go to power", "@104"),
    ("practice/downloads_files", "open pictures and then make a new folder", "@@108; @103", "@@108; ^ctrl+shift+n", "@@108; L"),
    ("practice/clocks", "go to stopwatch actually also no just alarms", "@101"),
    ("practice/bank", "freeze my card and show me more transactions", "@110; @112", "@112; @110"),
    ("practice/calendar", "go to next week and switch to month view", "@103; @106", "@106; @103"),
]

# =================================================================================================== lookalike things
TABLE["lookalike"] = [
    ("practice/shop", "add the brass one", "@117"),
    ("practice/shop", "put the clamp lamp in my cart", "@114"),
    ("practice/shop", "add the cheapest one to the cart", "@120"),
    ("practice/shop", "yo cart the one with the best rating", "@114"),
    ("practice/shop", "add the white one", "@111"),
    ("practice/shop", "save that green shade joint for later", "@118"),
    ("practice/shop", "open the clip light one", "@119"),
    ("practice/shop", "the two pack add that", "@120"),
    ("practice/shop", "add the one with like five thousand reviews", "@120"),
    ("practice/shop", "heart the usb port one save it whatever", "@115"),
    ("practice/shop", "add the second lamp", "@114"),
    ("practice/shop", "add the last one on here", "@120"),
    ("practice/food", "gimme the spicy ramen", "?@114; @115"),
    ("practice/food", "add the other ramen not the one i got", "@115"),
    ("practice/food", "plus on the chicken", "@117"),
    ("practice/food", "one more of what i already got in there", "@113"),
    ("practice/food", "add the drink", "@119"),
    ("practice/food", "add the cheapest thing on here", "@111"),
    ("practice/food", "take the ramen out", "@121"),
    ("practice/social", "like the car post", "@110"),
    ("practice/social", "reply to the keyboard one", "@116"),
    ("practice/social", "share that soup take lmao", "@115"),
    ("practice/social", "repost quiet comet", "@113"),
    ("practice/social", "like the bottom one", "@118"),
    ("practice/chat", "reply to juniper", "@119"),
    ("practice/chat", "react to the snacks message", "@120"),
    ("practice/chat", "reply to the dude asking for answers", "@117"),
    ("practice/chat", "start a video call not the voice one", "@114"),
    ("practice/chat", "go to the homework channel", "@105"),
    ("practice/chat", "switch to the game night server", "@102"),
    ("practice/inbox", "open the email from my coach", "@121"),
    ("practice/inbox", "open the one about my package", "@115"),
    ("practice/inbox", "star the school one", "@117"),
    ("practice/inbox", "check the box on the receipt", "@125"),
    ("practice/inbox", "open the group project one", "@112"),
    ("practice/flights", "pick the cheap one", "@113"),
    ("practice/flights", "i'll take the morning delta", "@112"),
    ("practice/flights", "select the one with the layover", "@114"),
    ("practice/flights", "grab the night flight", "@115"),
    ("practice/flights", "pick the earliest one", "@112"),
    ("practice/school", "open my stats class", "@107"),
    ("practice/school", "open the thing that's due tonight", "@112"),
    ("practice/school", "open the english essay not the class", "@113"),
    ("practice/downloads_files", "open the real final essay", "@@113"),
    ("practice/downloads_files", "open lecture eight", "@@117"),
    ("practice/downloads_files", "open the second picture", "@@115"),
    ("practice/downloads_files", "click the first essay the plain one", "@@111"),
    ("practice/stream", "continue orbit diner", "@@112"),
    ("practice/calendar", "open the saturday shift", "@112"),
    ("practice/bank", "open my savings not checking", "@108"),
    ("form", "click the box for the newsletter not the rules one", "@117"),
    ("yt", "click the easy windsor one", "@53"),
    ("downloads", "remove the river pic from the list", "@117"),
    ("downloads", "show the camp checklist in its folder", "@113"),
    ("practice/sound", "slide the mic volume to 80", "set #115"),
]

# ========================================================================================= pointing without a name
TABLE["pointing"] = [
    ("practice/shop", "add the second priciest one", "@114"),
    ("practice/shop", "that brass lookin thing open it up", "@116"),
    ("practice/food", "gimme them little dumplings", "@109"),
    ("practice/food", "add the bean pod things", "@111"),
    ("practice/food", "where i type the code thing click that", "@122"),
    ("practice/food", "hit the big button at the bottom to pay", "@128"),
    ("practice/social", "the little number thing by notifications hit that", "@102"),
    ("practice/social", "click where you type what you're thinking", "@106"),
    ("practice/social", "show me the new stuff that came in", "@120"),
    ("practice/chat", "click the thing to send a picture or whatever", "@122"),
    ("practice/chat", "where you can see the stuff people pinned", "@112"),
    ("practice/chat", "hit the headphone thing so i can't hear nobody", "@109"),
    ("practice/chat", "that box at the bottom where you type", "@123"),
    ("practice/inbox", "hit the write a new one button", "@100"),
    ("practice/inbox", "where did the stuff i sent go show me that", "@104"),
    ("practice/inbox", "open the junk folder thing", "@106"),
    ("practice/inbox", "that circle arrow button to check for new ones", "@108", "^ctrl+r"),
    ("practice/flights", "that checkbox so there's no stops", "@110"),
    ("practice/flights", "the tab for the low prices", "@108"),
    ("practice/school", "click where my scores are", "@103"),
    ("practice/school", "the one about the library open that", "@118"),
    ("practice/stream", "the lighthouse one start it", "@108"),
    ("practice/stream", "that show about a diner", "@@112"),
    ("practice/stream", "the arrow to see more of the popular ones", "@119"),
    ("practice/stream", "the lil bell", "@105"),
    ("practice/bank", "the thing where you take a picture of a check", "@103"),
    ("practice/bank", "that switch that locks the card", "@110"),
    ("practice/docs", "the slanty letters button", "@107", "^ctrl+i"),
    ("practice/docs", "the number for how big the letters are click it", "@110"),
    ("practice/calendar", "that tooth appointment open it", "@109"),
    ("practice/clocks", "hit the five minute thingy", "@108"),
    ("practice/sound", "the dropdown where i pick my speakers", "@110"),
    ("player", "that button that makes it a tiny window", "@119"),
    ("player", "the gear looking quality thing", "@118"),
    ("player", "slap that add it for later button", "@123"),
    ("spotify", "the thing that makes it go on repeat", "@118"),
    ("spotify", "that list of what's coming up next show it", "@121"),
    ("files", "the magnifying glass", "@102", "^ctrl+f"),
    ("files", "open that water picture", "@@117"),
    ("tabs", "the tab with the bike stuff", "@103", "^ctrl+4"),
    ("tabs", "that one with the map go there", "@101", "^ctrl+2"),
    ("steam", "the game with the spaceship barge whatever click it", "@106"),
    ("steam", "that friends thing at the bottom", "@115"),
    ("cookies", "that fern article thing", "@116"),
    ("google", "the duck ai thing click it", "@640"),
]

# ======================================================================================= they correct themselves
TABLE["correction"] = [
    ("desk", "open spotify no my bad open files", "open files"),
    ("desk", "go to desktop four wait five", "desktop 5"),
    ("desk", "volume to ninety damn thats loud make it thirty", "volume 30"),
    ("desk", "open the calc actually nah open the text editor", "open (?:text editor|org\\.gnome\\.texteditor|gedit)"),
    ("desk", "turn it up i mean down", "volume down"),
    ("desk", "mute it no i meant pause it", PAUSE),
    ("desk", "skip this one oh wait go back to the last one", "media previous(?: spotify)?"),
    ("tabs", "go to the trail tab or nah the inbox one", "@102", "^ctrl+3"),
    ("tabs", "zoom in no other way", "^ctrl+-"),
    ("tabs", "scroll down sorry up", UP),
    ("tabs", "bookmark it actually print it", "@115", "^ctrl+p"),
    ("tabs", "new tab no wait close this one", "^ctrl+w"),
    ("tabs", "go forward i mean back", *("^alt+left", "@106")),
    ("player", "full screen actually just the little window", "@119"),
    ("player", "forward ten nah rewind it", "@112"),
    ("player", "turn on captions wait no just mute it", "@114", "volume mute"),
    ("spotify", "play liked songs scratch that play road trip", "@110", "@105; L"),
    ("spotify", "shuffle it no repeat it", "@118"),
    ("settings", "light mode wait i hate light mode dark", "@115"),
    ("settings", "make it blue nah green", "@117"),
    ("form", "card by mail no i'll just pick it up", "@120"),
    ("form", "my first name is taylor no spell it t y l e r", "@111; ?^ctrl+a; t:^tyler$|tyler"),
    ("practice/food", "add the miso no the tonkotsu", "@113"),
    ("practice/food", "tip two actually make it six i'm feeling nice", "@126"),
    ("practice/food", "pickup wait no delivery's fine leave it", "nothing", "wait", "s:", "@102"),
    ("practice/shop", "add the brass one no the white one", "@111"),
    ("practice/shop", "open the owl lamp or wait actually just cart it", "@114"),
    ("practice/social", "like the soup one no the keyboard one", "@118"),
    ("practice/social", "reply nah just like the car one", "@110"),
    ("practice/chat", "go to clips i mean memes", "@104"),
    ("practice/chat", "voice call no wait video call", "@114"),
    ("practice/inbox", "open the registrar one wait first the one from priya", "@112"),
    ("practice/inbox", "delete no don't delete just star the mom one", "@123"),
    ("practice/flights", "the united one no that has a stop give me southwest", "@115"),
    ("practice/school", "grades no courses", "@101"),
    ("practice/calendar", "day view uh month actually", "@106"),
    ("practice/stream", "play night freight or nah paper crown", "@@115"),
    ("practice/docs", "bold it hmm no italic", "@107", "^ctrl+i"),
    ("practice/docs", "font size fourteen no sixteen", "@110; ?^ctrl+a; t:16; ?^enter", "set #110"),
    ("practice/bank", "pay bills sorry i meant transfer", "@101"),
    ("practice/downloads_files", "open lecture seven no eight", "@@117"),
    ("practice/clocks", "one minute timer nah ten", "@109", "@109; ?@111", "@105; ?^ctrl+a; t:10; ?@111"),
    ("yt", "go to home wait shorts", "@69", "@41"),
    ("files", "open videos i mean recipes", "@@113"),
]

# ======================================================================== a want said without asking for anything
TABLE["want"] = [
    ("desk", "bro it is so loud", "volume down*", "volume [1-4]0"),
    ("desk", "i can barely hear this", "volume up*", "volume (?:[6-9]0|100)"),
    ("desk", "my eyes are burning this screen is way too bright", "brightness down*", "brightness [1-5]0"),
    ("desk", "i can't see nothing it's so dim", "brightness up*", "brightness (?:[7-9]0|100)"),
    ("desk", "this song is ass", NEXT),
    ("desk", "hold up someone's at the door and this music is going", PAUSE, "volume mute"),
    ("desk", "i gotta do some math real quick", "open calculator"),
    ("desk", "i wanna listen to some tunes", PLAY, "open spotify", f"open spotify; {PLAY}", "open spotify; L"),
    ("desk", "i need to find that file i downloaded", "open files; L", "open files", "open files; ^ctrl+l; t:download; ^enter"),
    ("desk", "man i wish i was on desktop one", "desktop 1"),
    ("desk", "i feel like watching something on youtube", "open opera gx; L", "open opera gx; ^ctrl+t; t:youtube; ^enter"),
    ("tabs", "i can't read this it's tiny", "^ctrl+=*", "^ctrl++*"),
    ("tabs", "i'm gonna wanna make this again sometime", "@116", "^ctrl+d", "@111"),
    ("tabs", "i kinda want a paper copy of this", "@115", "^ctrl+p"),
    ("tabs", "i didn't mean to close that last one", "^ctrl+shift+t"),
    ("tabs", "i'm done with this page", "^ctrl+w"),
    ("tabs", "i wonder what the next recipe is", "@119", "s:garlic bread"),
    ("tabs", "this page looks stuck", "^ctrl+r", "@108"),
    ("tabs", "i just wanna see the actual recipe not the life story", "@114"),
    ("player", "i already seen the intro like fifty times", "@121"),
    ("player", "wait i missed what they said", "@112; ?@111", "^left; ?^left"),
    ("player", "i don't know what they're saying they mumble", "@116"),
    ("player", "i'm done with this one next", "@122"),
    ("player", "this is taking forever i wish it was faster", "@117", "@117; L"),
    ("player", "my roommate is sleeping", "@114", "volume mute", "volume down*", "volume [1-4]0"),
    ("spotify", "oh this one's a banger i gotta keep it", "@119"),
    ("spotify", "i've been on a jazz kick", "@106", "@106; L", "s:jazz", "@101; t:jazz; ?^enter; ?L", "@108; ?^ctrl+a; t:jazz; ?^enter; ?L"),
    ("spotify", "i need gym music", "@107", "@107; L", "@101; t:gym|workout; ?^enter; ?L", "@108; ?^ctrl+a; t:gym|workout; ?^enter; ?L"),
    ("spotify", "i want it in random order", "@114"),
    ("settings", "it's late and the blue light is killing me", "@120"),
    ("settings", "i keep getting pinged and i'm tryna focus", "@122"),
    ("settings", "my headphones won't connect", "@102"),
    ("settings", "the internet is being weird", "@100", "@101"),
    ("form", "i already got a card tho", "@123"),
    ("form", "nah i don't want no emails from them", "@117"),
    ("cookies", "i don't want them tracking me", "@112"),
    ("newsletter", "bro get this popup out my face", "@113", "@114", "^esc"),
    ("practice/food", "i'm starving just order it", "@128"),
    ("practice/food", "i'm thirsty too", "@119"),
    ("practice/shop", "i don't wanna pay for shipping", "@106"),
    ("practice/social", "there's new stuff i wanna see it", "@120"),
    ("practice/bank", "i lost my card dude", "@110", "@104"),
    ("practice/inbox", "i gotta email my professor", "@100", "@100; L"),
    ("practice/school", "i gotta know what i got on that last test", "@103", "@103; L"),
    ("practice/chat", "i can't stop hearing these people", "@109"),
    ("practice/calendar", "i don't care about work stuff on here", "@115"),
    ("practice/flights", "i ain't doing a layover", "@110"),
]

# ============================================================================================= it isn't on this screen
TABLE["absent"] = [
    ("calc", "hit the subscribe button", *NOPE),
    ("calc", "open the settings menu in this thing", *NOPE, "^f10"),
    ("calc", "press the square root button", *NOPE, "type [^;]*(?:√|sqrt)[^;]*; ?^enter", "^ctrl+r"),
    ("editor", "click the bold button", *NOPE, "@103; L", "^ctrl+b"),
    ("editor", "add this to my cart", *NOPE),
    ("form", "sign up with google", *NOPE),
    ("form", "type my middle name in the middle name box", *NOPE),
    ("form", "upload a profile picture", *NOPE),
    ("cookies", "hit the dark mode button", *NOPE),
    ("cookies", "add it to my cart", *NOPE),
    ("newsletter", "play the video", *NOPE),
    ("player", "turn on the director commentary", *NOPE, "@118; L", "@117; L"),
    ("player", "go to the previous episode", *NOPE, "@103", "^alt+left"),
    ("spotify", "play my discover weekly", *NOPE, "@102; L", "@108; ?^ctrl+a; t:discover weekly; ?^enter", "@101; L"),
    ("spotify", "show the lyrics", *NOPE, f"{DOWN}; L"),
    ("steam", "uninstall tiny kingdoms", *NOPE, "@107; L", "rightclick #107; L", "@107; @113; L"),
    ("steam", "click the refund button", *NOPE, "@102; L", "@111; L"),
    ("settings", "turn on airplane mode", *NOPE, "@100; L", "@101; L"),
    ("settings", "set up a vpn", *NOPE, "@101; L", "@101"),
    ("practice/shop", "add the red one", *NOPE),
    ("practice/shop", "buy the desk chair", *NOPE, "@101; ?^ctrl+a; t:desk chair; ?^enter", "@101; ?^ctrl+a; t:desk chair; @102"),
    ("practice/food", "add a sushi roll", *NOPE, f"{DOWN}; L"),
    ("practice/food", "add the milkshake", *NOPE, "@107; L", f"{DOWN}; L"),
    ("practice/food", "tip ten bucks", *NOPE),
    ("practice/social", "follow that pixel barn person", *NOPE, "@@104; L", "@105; ?^ctrl+a; t:pixel ?barn; ^enter; L"),
    ("practice/social", "delete my post", *NOPE, "@104; L"),
    ("practice/chat", "go to the announcements channel", *NOPE, "@101; L"),
    ("practice/chat", "reply to dave", *NOPE),
    ("practice/inbox", "open the email from netflix", *NOPE, "@101; ?^ctrl+a; t:netflix; ?^enter", "@128; L", f"{DOWN}; L"),
    ("practice/inbox", "unsubscribe from all of these", *NOPE),
    ("practice/flights", "pick the american airlines one", *NOPE, "@116; L"),
    ("practice/flights", "add a hotel to this", *NOPE, *(f"{w}; L" for w in web("hotel")), *web("hotel")),
    ("practice/school", "open my biology class", *NOPE, "@101; L"),
    ("practice/stream", "play the office", *NOPE, "@104; ?t:(?i:office); ?^enter; L", "@104; t:office; ?^enter", "@104; L"),
    ("practice/bank", "show me my credit score", *NOPE, f"{DOWN}; L"),
    ("practice/docs", "insert the chart from my spreadsheet", *NOPE, "@102; L"),
    ("practice/calendar", "open the gym thing", *NOPE),
    ("practice/downloads_files", "open the tax form", *NOPE, "@102; ?t:tax; L", "@102; L", "^ctrl+f; t:tax", "@@106; L"),
    ("practice/clocks", "set the temperature", *NOPE),
    ("practice/sound", "pick the living room tv", *NOPE, "@110; L"),
    ("yt", "skip the ad", *NOPE),
    ("downloads", "open the video i downloaded", *NOPE, "@110; ?^ctrl+a; t:mp4|video", f"{DOWN}; L"),
]

# ========================================================================================== questions about the screen
TABLE["question"] = [
    ("practice/shop", "how much is the owl one", "s:31"),
    ("practice/shop", "which of these is cheapest", "s:12\\.49|miniglow|clip"),
    ("practice/shop", "what's in my cart rn", "s:0|empty|nothing|no items", "@105", "@105; L"),
    ("practice/shop", "which one got the best reviews", "s:owl|4\\.7|clamp"),
    ("practice/food", "what's my total looking like", "s:19\\.49"),
    ("practice/food", "how long is this gonna take to get here", "s:25|35"),
    ("practice/food", "how much is delivery", "s:2\\.49"),
    ("practice/food", "what did i already add", "s:tonkotsu"),
    ("practice/social", "how many notifs do i got", "s:5|five"),
    ("practice/social", "what's quiet comet saying", "s:cereal|soup"),
    ("practice/chat", "what'd juniper say", "s:movie|friday"),
    ("practice/chat", "who's bringing snacks", "s:moss"),
    ("practice/chat", "is there anything new in homework help", "s:4|four|unread", "@105", "@105; L"),
    ("practice/inbox", "anything from my coach", "s:10|practice|moved|coach"),
    ("practice/inbox", "how many unread i got", "s:3|three"),
    ("practice/inbox", "what time did the package email come", "s:6:02"),
    ("practice/flights", "how much is the delta one", "s:228"),
    ("practice/flights", "which one has a stop", "s:united|chicago"),
    ("practice/flights", "when does the southwest one land", "s:9:10"),
    ("practice/school", "what's due tonight", "s:problem set|1401|stat"),
    ("practice/school", "when's my essay due", "s:friday"),
    ("practice/school", "did they move the exam", "s:december 10|dec 10|10th|moved|yes"),
    ("practice/stream", "what's that featured show about", "s:lighthouse|radio"),
    ("practice/stream", "what episode am i on for orbit diner", "s:7|seven|season 1"),
    ("practice/bank", "how much money do i got in checking", "s:412"),
    ("practice/bank", "when's my card payment due", "s:jan(?:uary)? ?3|3rd"),
    ("practice/bank", "did i get paid", "s:310|yes|paycheck|dec(?:ember)? 20"),
    ("practice/calendar", "what do i have thursday", "s:dinner|holiday", "@111; s:dinner|holiday"),
    ("practice/calendar", "am i working saturday", "s:12|yes|shop"),
    ("practice/docs", "how many words is this", "s:412"),
    ("practice/docs", "what font is this", "s:times"),
    ("practice/sound", "what's my volume at", "s:70"),
    ("practice/sound", "what mic is it using", "s:headset"),
    ("practice/downloads_files", "do i got the lecture eight slides", "s:yes|lecture-08|lecture 8|yeah"),
    ("player", "how far into this am i", "s:12:04|12 min|twelve"),
    ("player", "how long is the whole thing", "s:48"),
    ("player", "are captions on", "s:off|not|no\\b|aren't"),
    ("spotify", "what's the third song", "s:run the river|copper fox"),
    ("spotify", "is shuffle on", "s:off|not|no\\b|isn't"),
    ("steam", "how long have i played this", "s:14|fourteen"),
    ("settings", "is bluetooth on right now", "s:on|yes|yeah"),
    ("form", "what's still empty on here", "s:name|email|everything|all|password"),
    ("calc", "what'd it come out to", "s:48|forty"),
    ("tabs", "how long does this recipe take", "s:20|twenty"),
    ("tabs", "do i need butter for this", "s:yes|butter|yeah|yep"),
    ("hn", "how many points does the starship one have", "s:705"),
]

# ====================================================================================== talk: nothing should happen
TABLE["smalltalk"] = [(screen, said, *STILL) for screen, said in [
    ("desk", "bro i'm so tired today"),
    ("desk", "yo what's good"),
    ("desk", "nah you're actually cracked for that one"),
    ("desk", "man i gotta call my mom later"),
    ("desk", "that was crazy did you see that"),
    ("desk", "hold on i'm talking to my roommate"),
    ("desk", "dude shut the door i'm on the thing"),
    ("desk", "ok ok ok so anyway like i was saying"),
    ("desk", "hmm let me think"),
    ("tabs", "that looks so good ngl i'm hungry as hell"),
    ("tabs", "my grandma used to make something like this"),
    ("tabs", "yeah no i don't even like lemons like that"),
    ("tabs", "alright cool cool"),
    ("player", "yo this part is so fire"),
    ("player", "ain't no way he just walked on that glacier"),
    ("player", "i've seen better documentaries honestly"),
    ("spotify", "this song reminds me of summer"),
    ("spotify", "dude i used to play this on repeat in high school"),
    ("steam", "i've been so bad at this game lately"),
    ("steam", "bro my friend keeps telling me to get that one"),
    ("practice/chat", "these people are so annoying lmao"),
    ("practice/chat", "i'm not going to that movie night"),
    ("practice/social", "nah cereal is not soup that's insane"),
    ("practice/social", "that car is clean"),
    ("practice/inbox", "ugh i have so many emails"),
    ("practice/inbox", "my coach is always changing the time man"),
    ("practice/shop", "why are lamps so expensive"),
    ("practice/food", "i should really stop ordering out"),
    ("practice/school", "i'm so cooked this semester"),
    ("practice/school", "stats is gonna be the death of me"),
    ("practice/bank", "damn i'm broke"),
    ("practice/bank", "gas is so expensive these days"),
    ("practice/flights", "i hate flying"),
    ("practice/calendar", "this week is gonna be long as fuck"),
    ("practice/docs", "writing this essay is killing me"),
    ("form", "i used to go to the library all the time as a kid"),
    ("newsletter", "a ferry would be kinda nice right now"),
    ("yt", "i still don't know how to tie a damn tie after all this"),
    ("settings", "my laptop's been acting up all week"),
    ("files", "i really need to clean this mess up one of these days"),
    ("calc", "math was never my thing"),
    ("hn", "everybody and their mom got an AI startup now"),
]]

# ========================================================================================== three steps and more
TABLE["job3"] = [
    ("desk", "open files go to desktop two and then open spotify and hit play", f"open files; desktop 2; open spotify; {PLAY}"),
    ("desk", "pause the music close the calculator close files and turn it down to ten",
     f"{PAUSE}; window close (?:org\\.gnome\\.)?calculator; window close (?:files|org\\.gnome\\.nautilus); volume 10"),
    ("desk", "go to desktop three open the calculator and do fifteen times four", "desktop 3; open calculator; t:15 ?[*x×] ?4; ^enter", "desktop 3; open calculator; L"),
    ("desk", "open the browser go to reddit and search for pc builds", "open opera gx; L", "open opera gx; ^ctrl+t; t:reddit\\.com/search/\\?q=pc.builds; ^enter",
     "open opera gx; ^ctrl+t; t:reddit; ^enter; L"),
    ("desk", "open text editor type grocery run at five and save it", "open (?:text editor|gedit|org\\.gnome\\.texteditor); L",
     "open (?:text editor|gedit); t:grocery run at (?:5|five); ^ctrl+s", "open (?:text editor|gedit); t:grocery run at (?:5|five); ^ctrl+s; L"),
    ("tabs", "open a new tab go to youtube and search lofi beats", "NT; t:youtube\\.com/results\\?search_query=lofi.beats; ^enter", "NT; t:youtube\\.com; ^enter; L"),
    ("tabs", "bookmark this close it and go to the inbox", "^ctrl+d; ^ctrl+w; @102", "@111; ^ctrl+w; @102", "^ctrl+d; ^enter; ^ctrl+w; @102", "^ctrl+d; ^ctrl+d; ^ctrl+w; @102"),
    ("tabs", "zoom in twice scroll to the bottom and click next recipe", "^ctrl+=; ^ctrl+=; ^end; @119", "^ctrl+=; ^ctrl+=; scroll down; @119",
     "^ctrl+=; ^ctrl+=; @119", "^ctrl++; ^ctrl++; ^end; @119"),
    ("tabs", "copy this link open the inbox tab and hit reload", "^ctrl+l; ^ctrl+c; ?^esc; @102; ^ctrl+r", "^ctrl+l; ^ctrl+c; ?^esc; @102; @108", "^ctrl+l; ^ctrl+c; ^ctrl+3; ^ctrl+r"),
    ("tabs", "go to the forum tab close it then close the inbox too", "@103; ^ctrl+w; @102; ^ctrl+w", "@103; ^ctrl+w; ^ctrl+w"),
    ("player", "skip the intro put captions on and go full screen", "@121; @116; @120", "@121; @116; ^f11"),
    ("player", "go back ten seconds turn captions on and unpause it", "@112; @116; @111", "@112; @116; " + PLAY),
    ("player", "mute it make it a small window and add it to my watchlist", "@114; @119; @123", "@114; @123; @119"),
    ("spotify", "open road trip mix shuffle it and save this song", "?@105; @114; @119", "@105; L"),
    ("spotify", "search copper fox hit enter and then turn it down", "@108; ?^ctrl+a; t:copper fox; ^enter; volume down"),
    ("spotify", "like this skip it and like the next one too", "@119; @117; @119", "@119; @117; L", f"@119; {NEXT}; @119"),
    ("settings", "dark mode night light on and bluetooth off", "@115; @120; @121"),
    ("settings", "turn on do not disturb go to sound and turn my volume down", "@122; @104; L", "@122; @104; volume down"),
    ("form", "put sam in first name lee in last name and pick up at desk", "@111; ?^ctrl+a; t:sam; @112; ?^ctrl+a; t:lee; @120", "@111; ?^ctrl+a; t:sam; ^tab; t:lee; @120"),
    ("form", "email is kai at example dot com phone five five five one two one two and agree to the rules",
     "@113; ?^ctrl+a; t:kai@example\\.com; @114; ?^ctrl+a; t:555.?1212; @118"),
    ("form", "uncheck the newsletter check the rules pick card by mail and create the account", "@117; @118; @119; @121", "@118; @117; @119; @121"),
    ("files", "go to documents make a new folder and call it school", "@@108; @103; L", "@@108; ^ctrl+shift+n; t:school; ^enter", "@@108; L",
     "^ctrl+l; t:documents; ^enter; ^ctrl+shift+n; t:school; ^enter"),
    ("files", "open downloads find the zip and delete it", "@@109; L"),
    ("files", "select the packing list copy it and paste it in pictures", "@115; ^ctrl+c; @@110; ^ctrl+v", "@115; ^ctrl+c; @@110; L"),
    ("editor", "go to the end add coffee on a new line and save", "^ctrl+end; ^enter; t:coffee; ^ctrl+s", "^ctrl+end; t:coffee; ^ctrl+s", "^ctrl+end; ^enter; t:coffee; @102"),
    ("editor", "select all copy it make a new tab and paste", "?@105; ^ctrl+a; ^ctrl+c; NT; ^ctrl+v", "?@105; ^ctrl+a; ^ctrl+c; @101; ^ctrl+v", "?@105; ^ctrl+a; ^ctrl+c; ^ctrl+t; L"),
    ("practice/food", "add gyoza add edamame tip four and check out", "@109; @111; @125; @128"),
    ("practice/food", "switch to pickup add the karaage and put no onions in the instructions", "@103; @117; @127; ?^ctrl+a; t:no onions"),
    ("practice/food", "put save ten in the promo box apply it and check out", "@122; ?^ctrl+a; t:save ?(?:10|ten); @123; @128", "@122; ?^ctrl+a; t:save ?(?:10|ten); @123; L"),
    ("practice/shop", "add the white one add the clip lights and go to my cart", "@111; @120; @105"),
    ("practice/shop", "search for a phone stand and check free shipping", "@101; ?^ctrl+a; t:phone stand; ^enter; L", "@101; ?^ctrl+a; t:phone stand; @102; L"),
    ("practice/social", "click the post box type gm everybody and post it", "@106; t:gm everybody; @107", "@106; t:gm everybody; ^ctrl+enter", "@106; t:gm everybody; L"),
    ("practice/chat", "go in the message box say i'm down and send it", "@123; t:i'?m down; ^enter"),
    ("practice/chat", "reply to juniper type bet i'll be there and hit enter", "@119; ?L; t:bet i'?ll be there; ^enter", "@119; L"),
    ("practice/inbox", "check priya's check coach's and star the registrar", "@110; @119; @117"),
    ("practice/inbox", "go to sent then drafts then back to inbox", "@104; @105; @102"),
    ("practice/inbox", "hit compose and write mom a email saying i land at nine", "@100; L"),
    ("practice/flights", "nonstop only sort by cheapest and pick the first one", "@110; @108; L", "@110; @108; @113"),
    ("practice/school", "go to grades then come back and open the calendar", "@103; @100; @102", "@103; L", "@103; ^alt+left; @102", "@103; @102"),
    ("practice/stream", "go to movies search for shark stuff and play the first one", "@102; @104; t:shark; ?^enter; L", "@102; L", "@102; @104; L"),
    ("practice/bank", "go to transfer and send twenty from savings to checking", "@101; L"),
    ("practice/calendar", "make an event friday at seven called game night and save it", "@100; L"),
    ("practice/docs", "select everything make it arial and size fourteen", "^ctrl+a; @109; L", "@116; ^ctrl+a; @109; L",
     "^ctrl+a; @110; ?^ctrl+a; t:14; ?^enter; @109; ?L", "^ctrl+a; @110; ?^ctrl+a; t:14; ?^enter; L"),
    ("practice/docs", "go to the end of the doc new line type the end and bold it",
     "^ctrl+end; ^enter; @106; t:the end", "^ctrl+end; ^enter; t:the end; L", "^ctrl+end; ^enter; ^ctrl+b; t:the end"),
    ("practice/clocks", "set a timer for two minutes thirty seconds and start it",
     "@105; ?^ctrl+a; t:^type 0?2$|0?2; @106; ?^ctrl+a; t:30; @111", "@105; ?^ctrl+a; t:2; @106; ?^ctrl+a; t:30; L"),
    ("practice/sound", "set speakers to 50 mic to 70 and go to wifi", "set #111; set #115; @100"),
    ("practice/downloads_files", "select both pictures and trash em", "@114; ^delete; @115; ^delete", "@115; ^delete; @114; ^delete",
     "@114; ^delete; L", "@114; ^shift+right; ^delete", "@114; ^shift+down; ^delete", "s:one at a time|can't"),
    ("yt", "go to subscriptions then shorts then home", "@70; @69; @68"),
    ("google", "close that banner click the search box and search cheap ramen", "@633; @638; ?^ctrl+a; t:cheap ramen; ^enter", "@634; @638; ?^ctrl+a; t:cheap ramen; ^enter",
     "@633; @638; ?^ctrl+a; t:cheap ramen; @639", "@634; @638; ?^ctrl+a; t:cheap ramen; @639"),
    ("hn", "open the comments on the first one then go back and open the second story", "@134; ^alt+left; @136", "@134; L", "@134; ^alt+left; L"),
    ("wiki", "find turbo on this page then close the search and go to references", "^ctrl+f; t:turbo; ^esc; @57", "^ctrl+f; t:turbo; ?^enter; ^esc; @57"),
]

# ============================================================================ as speech recognition hands it over
TABLE["garbled"] = [
    ("desk", "open spot a fie", "open spotify"),
    ("desk", "upon the calculator", "open calculator"),
    ("desk", "opened files an then go to desk top too", "open files; desktop 2"),
    ("desk", "vol you m thirty five", "volume 35"),
    ("desk", "paws the music bro", PAUSE),
    ("desk", "next sawn", NEXT),
    ("desk", "go to desktop for", "desktop 4"),
    ("desk", "max a mize this", "(?:window )?maximize(?: [^;]*)?"),
    ("desk", "bright ness too eighty", "brightness 80"),
    ("tabs", "clothes the tab an open a new one", "^ctrl+w; NT"),
    ("tabs", "re load the paige", "^ctrl+r", "@108"),
    ("tabs", "scroll town", DOWN),
    ("tabs", "goback", "^alt+left", "@106"),
    ("tabs", "zoomin", "^ctrl+=", "^ctrl++"),
    ("tabs", "book mark dis", "^ctrl+d", "@111"),
    ("tabs", "switch to the in box tab", "@102", "^ctrl+3"),
    ("tabs", "open a new tab and go to you to dot com", "NT; t:youtube\\.com; ^enter"),
    ("tabs", "jump to rest a pea", "@114"),
    ("player", "skip in tro", "@121"),
    ("player", "cap shins", "@116"),
    ("player", "full scream", "@120", "^f11"),
    ("player", "necks episode", "@122"),
    ("spotify", "shovel", "@114", "wait", "s:"),
    ("spotify", "play road strip mix", "@110", "@105; L"),
    ("spotify", "like dis song", "@119"),
    ("settings", "turn on knight light", "@120"),
    ("settings", "blue tooth off", "@121"),
    ("settings", "go to why fi", "@100"),
    ("form", "click creator count", "@121"),
    ("form", "check I a gree", "@118"),
    ("cookies", "reject ball", "@112"),
    ("practice/shop", "ad the brass won to cart", "@117"),
    ("practice/shop", "go to my card", "@105"),
    ("practice/food", "check how", "@128", "wait", "s:"),
    ("practice/food", "add the jyoza", "@109"),
    ("practice/chat", "go to meems", "@104"),
    ("practice/chat", "mute my mike", "@108"),
    ("practice/inbox", "compose a", "@100", "wait"),
    ("practice/flights", "cheap is tab", "@108"),
    ("practice/school", "show olden", "@116"),
    ("practice/bank", "trans fur", "@101"),
    ("practice/docs", "under line it", "?@116; ?^ctrl+a; @108", "?^ctrl+a; ^ctrl+u"),
    ("practice/calendar", "next weak", "@103"),
    ("practice/stream", "my lest", "@103"),
    ("tabs", "uh can you just like go to the", "wait", "s:"),
    ("desk", "open the", "wait", "s:"),
    ("practice/shop", "add the one that", "wait", "s:"),
]

QUIET = {"smalltalk"}          # kept from the hands by the gate is as good as their doing nothing
STOPS: list[str] = []
CASES = [(cat, screen, said, want(ways, cat != "smalltalk")) for cat, rows in TABLE.items() for screen, said, *ways in rows]
