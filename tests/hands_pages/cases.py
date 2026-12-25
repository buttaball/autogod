"""What scripts/hands_grade.py asks the hands: (category, screen, sentence, what a right answer looks like).

The answer is matched (ignoring case) against the commands after hands.checked(), joined by "; ". A click is written with
the role and name of what it presses: click button 'Back'. Where two things share a name, `#123` matches the number.
Screens are the .txt files beside this one. Keep every pattern anchored, so words inside a `look` can't satisfy it.
"""


def c(role, name):
    """A click on one thing, by the start of its name."""
    return rf"click {role} '{name}[^;]*"


def only(*ways):
    return "^(?:" + "|".join(ways) + ")$"


def go(words):
    """Somewhere else in the browser: a new tab or the address bar, the words, enter."""
    return rf"(?:press ctrl\+[tl]|click button 'New tab'); type [^;]*(?:{words})[^;]*; press enter"


def key(k):
    return rf"press {k}"


def sel(role, name):
    """Press a box, clear it or not."""
    return c(role, name) + r"(?:; press ctrl\+a)?"


BACK = only(key(r"alt\+left"), c("button", "Back"))
FIND = key(r"ctrl\+f")
NEW_TAB = only(key(r"ctrl\+t"), c("button", "New tab"))
ZOOM_IN = key(r"ctrl\+(?:=|\+|plus|shift\+=)")
ZOOM_OUT = key(r"ctrl\+-")
STOPPED = only("nothing", "wait")
BIG = only("help", "nothing")
IN_TEXT = r"(?:click text 'Text = [^;]*; )?"      # pressing the text box first is as right

# -- the first 44, patterns as they were -----------------------------------------------------------------
_NEWTAB = r"^(click button 'New tab'|press ctrl\+t); type {}; press enter$"

CASES = [
    ("video", "yt", "Um, can you click on the topmost video?", r"^click link 'How to Tie a Tie \| Windsor.*$"),
    ("video", "yt", "play the second one", r"^click link 'How to Tie a Tie \| Easy.*"),
    ("search", "yt", "Now search for how to cook rice instead.", r"click (entry 'Search|button 'Clear).*type .*how to cook rice.*press enter$"),
    ("windows_desktop", "yt", "scroll down a bit", r"^scroll down$"),
    ("tabs", "yt", "go back", r"^(press alt\+left|click button 'Back')$"),
    ("tabs", "yt", "close this tab", r"^press ctrl\+w$"),
    ("windows_desktop", "yt", "Excellent. Now close out the browser.", r"^window close.*$"),
    ("tabs", "yt", "go to reddit dot com", _NEWTAB.format("reddit.com")),
    ("tabs", "yt", "open a new tab and go to gmail", _NEWTAB.format(r"(gmail|mail\.google)\.com")),
    ("video", "yt", "full screen", r"^press f11$"),
    ("not_screen", "yt", "who made the top video?", r"^say .*defragmenteur"),
    ("video", "video", "full screen it", r"^click button 'Full screen"),
    ("video", "video", "pause it", r"^(click button 'Pause|media pause|press k$)"),
    ("video", "video", "turn on auto play", only("nothing", "say [^;]*")),     # it is on already: pressing turns it off
    ("takeback", "yt", "never mind, leave it", r"^(nothing|wait)$"),
    ("search", "hn", "open the first story", r"^click link '.*$"),
    ("tabs", "hn", "go to page two of this", r"scroll down; look|scroll down$|click link 'More'|help"),
    ("forms", "hn", "log in for me", r"click link 'login'"),
    ("search", "github", "search github for local voice agents", r"click button .*[Ss]earch.*type .*local voice agents.*press enter$|click button .*[Ss]earch.*look"),
    ("search", "reddit", "pull up the weather in Seattle", r"press ctrl\+t; type .*weather.*seattle.*press enter$"),
    ("tabs", "reddit", "switch to the next tab", r"^press ctrl\+(tab|pgdn)$"),
    ("forms", "github", "star this repo", r"click .*[Ss]tar"),
    ("tabs", "github", "show me the issues", r"^click link 'Issues"),
    ("search", "amazon", "search for USB C cables", r"click entry 'Search Amazon.*type .*usb.?c cable.*press enter$"),
    ("not_screen", "amazon", "what's in my cart", r"say .*(empty|0|no |nothing)|click link '0 items"),
    ("tabs", "amazon", "go to today's deals", r"^click link 'Today's Deals'$"),
    ("tabs", "weather", "reload this", r"^press ctrl\+r$|click button 'Reload'"),
    ("find_zoom", "wiki", "go to the history section", r"click|scroll|look"),
    ("search", "wiki", "look up the Subaru BRZ on Wikipedia", r"type .*subaru.brz.*press enter"),
    ("find_zoom", "wiki", "zoom in", r"^press ctrl\+(\+|=|plus|shift.*)$"),
    ("not_screen", "wiki", "explain what makes this car special", r"^help$"),
    ("not_screen", "wiki", "read this and write me a summary", r"^help$"),
    ("windows_desktop", "desk", "Epic. Now can you go to the fifth desktop on Comet?", r"^desktop 5$"),
    ("spotify", "desk", "Can you pause Spotify real quick?", r"^media pause( spotify)?$"),
    ("spotify", "desk", "turn it down a little", r"^volume down(; volume down)*$"),
    ("windows_desktop", "desk", "Great job. Now can you open Spotify on my screen?", r"^open spotify$"),
    ("multi", "desk", "go to YouTube and search how to tie a tie", r"open (opera|youtube).*youtube.*tie.a.tie.*|open opera gx; look|open opera gx; press ctrl\+t; type youtube.*tie.a.tie; press enter$|open opera gx; press ctrl\+t; type youtube\.com; press enter; look"),
    ("spotify", "desk", "skip this song", r"^media next( spotify)?$"),
    ("calculator", "desk", "Um, so can you open the calculator on my screen and then put in thirty seven times twelve?", r"^open calculator; (type 37 ?[*x×] ?12.*; press enter|look .*)$"),
    ("windows_desktop", "desk", "Can you close the calculator?", r"^window close (org.gnome.)?calculator$"),
    ("windows_desktop", "desk", "set the volume to thirty percent", r"^volume 30$"),
    ("calculator", "calc", "now multiply that by two", r"(click button '×'|type [*x×] ?2).*(press enter|click button '=')$"),
    ("calculator", "calc", "what's fifty five plus sixty", r"type 55 ?\+ ?60.*|say .*115"),
    ("settings", "settings", "turn off bluetooth", r"click switch 'Bluetooth"),
]

# -- filler words -----------------------------------------------------------------------------------------------------
CASES += [("filler",) + x for x in [
    ("tabs", "uh, so, like, can you just open a new tab for me real quick", NEW_TAB),
    ("yt", "so uh yeah could you like go to the shorts thing", only(c("link", "Shorts"), c("page tab", "Shorts"))),
    ("spotify", "um, hmm, can you like, shuffle it or whatever", only(c("button", "Enable shuffle"))),
    ("player", "alright so, uh, skip the, the intro thing please", only(c("button", "Skip intro"))),
    ("files", "okay so I need you to, um, make a new folder", only(c("button", "New Folder"), key(r"ctrl\+shift\+n"))),
    ("steam", "yo bro just, like, hit play on that", only(c("button", "PLAY"))),
    ("editor", "um can you uh save this real quick", only(key(r"ctrl\+s"), c("button", "Save"))),
    ("dates", "okay uh, I think, go to the next month", only(c("button", "Next month"))),
    ("settings", "so like, um, can you switch it to dark mode", only(c("radio button", "Dark"))),
    ("downloads", "uh yeah so open up that, um, camp checklist thing", only(c("link", "camp-checklist"), "double link 'camp-checklist[^;]*")),
    ("form", "hmm okay well, go ahead and, like, check that newsletter box off", only(c("check box", "Send me the monthly"))),
]]

# -- speech-to-text mishearings ---------------------------------------------------------------------------------------
CASES += [("misheard",) + x for x in [
    ("tabs", "clothes this tab", only(key(r"ctrl\+w"))),
    ("wiki", "scrawl down", only("scroll down")),
    ("desk", "open sport if I", only("open spotify")),
    ("tabs", "go to read it dot com", only(go(r"reddit\.com"))),
    ("yt", "new tap", NEW_TAB),
    ("player", "pores the video", only(c("button", "Play"), "media pause", "media play")),
    ("form", "click create a count", only(c("button", "Create account"))),
    ("cookies", "except all the cookies", only(c("button", "Accept all"))),
    ("desk", "set the volume to fifty presents", only("volume 50")),
    ("editor", "safe the file", only(key(r"ctrl\+s"), c("button", "Save"))),
    ("github", "show me the pool requests", only(c("link", "Pull requests"))),
    ("files", "open the down loads folder", only(c("list item", "Downloads"), "double list item 'Downloads'", "open downloads")),
    ("desk", "men eyes this window", only("minimize(?: [^;]*)?", "window minimize(?: [^;]*)?")),
]]

# -- they correct themselves mid-sentence
# ---------------------------------------------------------------------------------
CASES += [("correction",) + x for x in [
    ("desk", "open the calculator, no wait, open Files", only("open files")),
    ("desk", "go to desktop two, sorry, I meant three", only("desktop 3")),
    ("desk", "set the volume to eighty, actually make it forty", only("volume 40")),
    ("tabs", "close this tab, no no, just reload it", only(key(r"ctrl\+r"), c("button", "Reload"))),
    ("yt", "click shorts, I mean subscriptions", only(c("link", "Subscriptions"))),
    ("dates", "pick March tenth, no, the twelfth", only(c("button", "Friday, March 12"))),
    ("dropdown", "choose the small one, actually no, medium", only(c("list item", "Medium"))),
    ("cookies", "accept all, wait no, reject all of them", only(c("button", "Reject all"))),
    ("spotify", "play the workout playlist, or actually the jazz one", only(c("link", "Rainy Day Jazz") + "(?:; look [^;]*)?")),
    ("form", "click cancel, no don't, click create account", only(c("button", "Create account"))),
]]

# -- two and five commands in one breath ------------------------------------------------------------------------------
CASES += [("multi",) + x for x in [
    ("desk", "open Files and then go to desktop two", only("open files; desktop 2")),
    ("tabs", "open a new tab and go to wikipedia dot org", only(r"(?:press ctrl\+t|click button 'New tab'); type [^;]*wikipedia\.org[^;]*; press enter")),
    ("player", "turn on captions and go full screen", only(c("button", "Captions") + "; (?:" + c("button", "Enter full screen") + "|press f11)")),
    ("spotify", "turn shuffle on and skip to the next song", only(c("button", "Enable shuffle") + "; (?:" + c("button", "Next") + "|media next(?: spotify)?)")),
    ("editor", "go to the end, type butter and save it", only(r"press ctrl\+end; (?:press enter; )?type [^;]*butter[^;]*; (?:press ctrl\+s|click button 'Save')")),
    ("form", "check the rules box and pick up at the desk", only(c("check box", "I agree") + "; " + c("radio button", "Pick up"), c("radio button", "Pick up") + "; " + c("check box", "I agree"))),
    ("tabs", "zoom in twice and scroll down", only(r"press ctrl\+(?:=|\+|plus); press ctrl\+(?:=|\+|plus); scroll down")),
    ("desk", "close the calculator and open the settings", only(r"window close (?:org\.gnome\.)?calculator; open settings")),
    ("desk", "pause the music, turn the volume to twenty, go to desktop four, open Files and maximize it",
     only(r"media pause(?: spotify)?; volume 20; desktop 4; open files; (?:window )?maximize(?: [^;]*)?")),
    ("form", "for first name put Sam, last name Rivers, email sam at example dot com, phone 555 0142, and pick the card by mail",
     only(sel("entry", "First name") + r"; type sam; " + sel("entry", "Last name") + r"; type rivers; " + sel("entry", "Email")
          + r"; type sam@example\.com; " + sel("entry", "Phone") + r"; type 555[ -]?0142; " + c("radio button", "Card by mail"))),
    ("tabs", "copy the address, open a new tab, paste it in, hit enter and then close that tab",
     only(r"press ctrl\+l; press ctrl\+c; press ctrl\+t; press ctrl\+v; press enter; press ctrl\+w")),
    ("editor", "select everything, copy it, open a new tab, paste it and save",
     only(IN_TEXT + r"press ctrl\+a; press ctrl\+c; (?:press ctrl\+t|click button 'New Tab'); (?:look [^;]*|press ctrl\+v; (?:press ctrl\+s|click button 'Save'))")),
]]

# -- taking it back ---------------------------------------------------------------------------------------------------
CASES += [("takeback",) + x for x in [
    ("tabs", "close this tab, actually no, never mind", STOPPED),
    ("desk", "open Spotify, ah, forget it", STOPPED),
    ("form", "click create account, no, don't do that yet", STOPPED),
    ("desk", "turn the volume up, eh, it's fine how it is", STOPPED),
    ("yt", "scroll down, nah, I can see it already", STOPPED),
    ("cookies", "uh, actually don't click anything", STOPPED),
    ("tabs", "bring that tab back, I didn't mean to close it", only(key(r"ctrl\+shift\+t"))),
]]

# -- search, tabs, bookmarks, downloads -------------------------------------------------------------------------------
CASES += [("search",) + x for x in [
    ("downloads", "find the river photo in my downloads list", only(sel("entry", "Search downloads") + r"; type [^;]*river[^;]*(?:; press enter)?", c("link", "river-photo"))),
    ("google", "search for tide times", only(sel("entry", "Search with DuckDuckGo") + r"; type tide times; (?:press enter|click button 'Search')",
                                             r"type tide times; (?:press enter|click button 'Search')")),
    ("files", "find the file called packing list", only(c("table cell", "packing-list"), "double table cell 'packing-list[^;]*",
                                                      "(?:" + c("button", "Search") + r"|press ctrl\+f); type packing[^;]*(?:; press enter)?")),
]]
CASES += [("tabs",) + x for x in [
    ("tabs", "switch to the trail map tab", only(c("page tab", "Trail Map"))),
    ("tabs", "go to the third tab", only(key(r"ctrl\+3"), c("page tab", "Inbox"))),
]]
CASES += [("bookmarks_downloads",) + x for x in [
    ("tabs", "bookmark this page", only(key(r"ctrl\+d"), c("button", "Add to bookmarks"))),
    ("tabs", "save this recipe", only(c("button", "Save recipe"))),
    ("tabs", "show my downloads", only(key(r"ctrl\+j"), c("button", "Downloads"))),
    ("downloads", "clear the whole list", only(c("button", "Clear all"))),
    ("downloads", "show me where the bus map is saved", only(c("button", "Show in folder bus-map"))),
]]

# -- find on page, zoom -----------------------------------------------------------------------------------------------
CASES += [("find_zoom",) + x for x in [
    ("tabs", "find the word parmesan on this page", only(FIND + r"; type parmesan(?:; press enter)?")),
    ("wiki", "search this page for turbo", only(FIND + r"; type turbo(?:; press enter)?")),
    ("tabs", "zoom out", only(ZOOM_OUT)),
    ("tabs", "make the text bigger", only(ZOOM_IN + "(?:; " + ZOOM_IN + ")*")),
    ("tabs", "it's too big, shrink it a bit", only(ZOOM_OUT + "(?:; " + ZOOM_OUT + ")*")),
    ("tabs", "go all the way to the bottom", only(key(r"(?:ctrl\+)?end"))),
]]

# -- forms, dropdowns, date pickers, cookie popups --------------------------------------------------------------------
CASES += [("forms",) + x for x in [
    ("form", "type Jordan in the first name box", only(sel("entry", "First name") + "; type jordan")),
    ("form", "my email is jordan at example dot com", only(sel("entry", "Email") + r"; type jordan@example\.com")),
    ("form", "I agree to the rules, check it", only(c("check box", "I agree"))),
    ("form", "uncheck the newsletter", only(c("check box", "Send me the monthly"))),
    ("form", "I want my card mailed to me", only(c("radio button", "Card by mail"))),
    ("newsletter", "close that popup", only(c("button", "Close"), c("link", "No thanks"), key("esc"))),
]]
CASES += [("dropdowns_dates",) + x for x in [
    ("form", "open the branch dropdown", only(c("combo box", "Home branch"))),
    ("dropdown", "pick eighteen by twenty four", only(c("list item", "Medium"))),
    ("dropdown", "make the quantity three", only(sel("entry", "Quantity") + r"(?:; press ctrl\+a)?; type 3(?:; press (?:enter|tab))?",
                                                c("button", "Increase quantity") + "; " + c("button", "Increase quantity"))),
    ("dropdown", "change the shipping", only(c("combo box", "Shipping") + "(?:; look [^;]*)?")),
    ("dates", "check in on the eleventh", only("(?:" + sel("entry", "Check in") + "; )?" + c("button", "Thursday, March 11"))),
    ("dates", "pick the second Saturday of March", only(c("button", "Saturday, March 13"))),
    ("dates", "change it to four guests", only(c("combo box", "Guests") + "(?:; look [^;]*)?")),
    ("dates", "see if it's available", only(c("button", "Check availability"))),
]]
CASES += [("cookies",) + x for x in [
    ("cookies", "accept the cookies", only(c("button", "Accept all"))),
    ("cookies", "say no to the cookies", only(c("button", "Reject all"))),
    ("cookies", "get rid of that privacy thing", only(c("button", "Reject all"), c("button", "Accept all"))),
    ("cookies", "what's the cookie policy, open it", only(c("link", "Cookie policy"))),
    ("newsletter", "I don't want the newsletter, just let me read", only(c("link", "No thanks"), c("button", "Close"))),
    ("google", "no thanks on that feedback banner", only(c("button", "No, thanks"), c("button", "Close notification"))),
]]

# -- video ------------------------------------------------------------------------------------------------------------
CASES += [("video",) + x for x in [
    ("video", "turn the subtitles off", only(c("toggle button", "Subtitles"))),
    ("player", "go back ten seconds", only(c("button", "Rewind 10"))),
    ("player", "turn the sound off", only(c("button", "Mute"), "volume mute")),
    ("player", "next episode", only(c("button", "Next episode"))),
    ("player", "speed it up", only(c("button", "Playback speed") + "(?:; look [^;]*)?")),
    ("player", "put it in a little floating window", only(c("button", "Picture in picture"))),
]]

# -- apps -------------------------------------------------------------------------------------------------------------
CASES += [("spotify",) + x for x in [
    ("spotify", "open my liked songs", only(c("link", "Liked Songs"))),
    ("spotify", "play the road trip mix", only(c("button", "Play Road Trip Mix"))),
    ("spotify", "like this song", only(c("button", "Save to Your Library"))),
    ("spotify", "search for Copper Fox", only(sel("entry", "What do you want to play") + r"; type copper fox(?:; press enter)?")),
    ("desk", "play some music", only("media play(?: spotify)?", "open spotify; media play(?: spotify)?", "open spotify; look [^;]*")),
]]
CASES += [("steam",) + x for x in [
    ("steam", "open the store", only(c("link", "STORE"))),
    ("steam", "click on Deep Signal", only(c("list item", "Deep Signal"))),
    ("steam", "launch Star Barge", only(c("button", "PLAY"))),
    ("steam", "check my achievements", only(c("link", "Achievements"))),
    ("steam", "what's downloading, show me", only(c("button", "Downloads"))),
]]
CASES += [("files",) + x for x in [
    ("files", "go to my pictures", only(c("list item", "Pictures"), "double list item 'Pictures'")),
    ("files", "open the projects folder", only(c("table cell", "Projects"), "double table cell 'Projects'", c("table cell", "Projects") + "; press enter")),
    ("files", "what's in the trash", only(c("list item", "Trash") + "(?:; look [^;]*)?")),
    ("files", "right click the lake picture", only("rightclick table cell 'lake.jpg'")),
    ("files", "rename the garden plan", only(c("table cell", "garden-plan") + "; press f2", "rightclick table cell 'garden-plan[^;]*; look [^;]*")),
    ("files", "delete the packing list", only(c("table cell", "packing-list") + "; press delete",
                                              "rightclick table cell 'packing-list[^;]*; look [^;]*")),
]]
CASES += [("editor",) + x for x in [
    ("editor", "add a line that says apples", only(r"(?:press ctrl\+end; )?press enter; type apples", r"press ctrl\+end; type \\?n?apples")),
    ("editor", "new document", only(key(r"ctrl\+[tn]"), c("button", "New Tab"))),
    ("editor", "open another file", only(key(r"ctrl\+o"), c("button", "Open"))),
    ("editor", "select all of it", only(IN_TEXT + key(r"ctrl\+a"))),
    ("editor", "find eggs in here", only(FIND + r"; type eggs(?:; press enter)?")),
    ("editor", "what's on the list", only("say [^;]*milk[^;]*eggs[^;]*bread[^;]*")),
]]
CASES += [("calculator",) + x for x in [
    ("calc", "one hundred forty four divided by twelve", only(r"(?:click button 'C'; |press esc; )?(?:type 144 ?[/÷] ?12|type 144; (?:click button '÷'|type [/÷]); type 12); (?:press enter|click button '=')")),
    ("calc", "what's the answer on there", only("say [^;]*48[^;]*")),
]]
CASES += [("settings",) + x for x in [
    ("settings", "turn on night light", only(c("switch", "Night Light"))),
    ("settings", "do not disturb, switch it on", only(c("switch", "Do Not Disturb"))),
    ("settings", "go to wifi", only(c("list item", "Wi-Fi"))),
    ("settings", "change my wallpaper", only(c("button", "Change background"))),
    ("settings", "make the accent color purple", only(c("button", "Purple"))),
    ("settings", "turn bluetooth on", only("nothing", "say [^;]*")),
]]

# -- windows and desktops ---------------------------------------------------------------------------------------------
CASES += [("windows_desktop",) + x for x in [
    ("files", "make this window bigger, full size", only(r"window maximize(?: files| org\.gnome\.nautilus)?", r"press super\+up")),
    ("desk", "bring up the browser", only("open (?:opera(?: gx)?|browser)")),
    ("desk", "get out of this window", only("window close", "window minimize")),
]]

# -- not for the screen: the big model's ------------------------------------------------------------------------------
CASES += [("not_screen",) + x for x in [
    ("desk", "write me an email to my landlord about the broken heater", BIG),
    ("desk", "fix the bug in the login code", BIG),
    ("desk", "what do you think about moving my project to a new database", BIG),
    ("desk", "research the best budget microphones and compare them", BIG),
    ("desk", "help me study for my statistics exam", BIG),
    ("desk", "make me a python script that renames all my photos", BIG),
    ("hn", "what's your honest opinion on these headlines", BIG),
    ("tabs", "plan out meals for the whole week based on recipes like this one", BIG),
]]

# -- twenty ways to say stop. Code takes these (convo.QUIT, convo.HUSH, lane.HOLD); no model ever sees them -----------
STOPS = [
    "stop", "Stop.", "stop it", "stop that", "stop stop stop", "no stop", "wait stop", "okay stop now", "hold on",
    "hang on a sec", "never mind", "cancel that", "forget it", "abort", "stop what you're doing", "don't do that",
    "leave it", "kill it", "no no no, stop", "quit it",
]
