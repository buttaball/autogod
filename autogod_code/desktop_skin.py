"""AUTOGOD's look for Windows-MCP, the desktop tools (Jack, 2026-11-30: "AI is controlling your desktop" >
"AUTOGOD IS CONTROLLING YOUR PC"). Runs inside windows-mcp's own environment, not AUTOGOD's:

    uv run --no-project --python 3.14 --with windows-mcp==0.9.0 python <this file> serve

It swaps the takeover artwork (screen edges, the notice, the cursor tag, the "about to take control" prompt) for white
monotone, sharp, italic caps, then starts the normal server. The art lives in windows-mcp's private modules, so the
version is pinned and anything else refuses to start rather than draw the stock blue and amber.

    python desktop_skin.py --preview DIR      writes the pieces as PNGs to look at, without taking the screen
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

VERSION = "0.9.0"
TITLE = "AUTOGOD IS CONTROLLING YOUR PC"
ASKING = "AUTOGOD IS ABOUT TO TAKE CONTROL OF YOUR PC"
TAG = "AUTOGOD"
WHITE = (255, 255, 255)
GREY = (150, 150, 150)          # the edges while the prompt asks: the prompt says why, not the colour
SOFT = (205, 205, 205)
CURSOR = 168                    # the cursor layer, wide enough for the tag beside the hotspot
FONTS = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
EXIT = {"allow": 10, "deny": 11, "timeout": 12}   # windows-mcp's control_consent codes


def font(name: str, size: int):
    from PIL import ImageFont
    path = FONTS / name
    if not path.is_file():
        raise FileNotFoundError(f"desktop skin: font {path} is missing")
    return ImageFont.truetype(str(path), size)


def notice_bitmap(screen_width: int):
    """The banner on the controlled screen: black, a white frame, the title in black italic caps, the two ways back."""
    from PIL import Image, ImageDraw
    from windows_mcp.desktop import control_overlay_art as art
    from windows_mcp.desktop.overlay_bitmap import premultiplied_bgra

    if screen_width - 32 < 200:
        return None
    pad = 36 if screen_width >= 640 else 20
    measure = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    mouse = art._NOTICE_MOUSE_HINT
    before, _, after = art._NOTICE_HINT.partition(art._NOTICE_SHORTCUT)
    for size in range(22, 7, -1):
        title_f, hint_f, key_f = font("seguibli.ttf", size + 14), font("segoeuii.ttf", size), font("segoeuiz.ttf", size)
        tb = measure.textbbox((0, 0), TITLE, font=title_f)
        mb = measure.textbbox((0, 0), mouse, font=hint_f)
        hb = measure.textbbox((0, 0), art._NOTICE_HINT, font=hint_f)
        w_before, w_key, w_after = (measure.textlength(before, font=hint_f), measure.textlength(art._NOTICE_SHORTCUT,
                                    font=key_f) + 16, measure.textlength(after, font=hint_f))
        hint_w = int(w_before + w_key + w_after) + 1
        width = max(tb[2] - tb[0], mb[2] - mb[0], hint_w) + 2 * pad
        if width <= screen_width - 32:
            break
    else:
        return None
    th, mh, hh = tb[3] - tb[1], mb[3] - mb[1], hb[3] - hb[1]
    height = 24 + th + 18 + mh + 12 + hh + 10 + 24
    img = Image.new("RGBA", (width, height), (0, 0, 0, 230))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, width - 1, height - 1), outline=(*WHITE, 255), width=2)
    y = 24
    d.text(((width - (tb[2] - tb[0])) // 2 - tb[0], y - tb[1]), TITLE, font=title_f, fill=(*WHITE, 255))
    y += th + 18
    d.text(((width - (mb[2] - mb[0])) // 2 - mb[0], y - mb[1]), mouse, font=hint_f, fill=(*SOFT, 255))
    y += mh + 12
    x = (width - hint_w) // 2
    d.text((x, y - hb[1]), before, font=hint_f, fill=(*SOFT, 255))
    kx = x + int(w_before)
    d.rectangle((kx, y - 5, kx + int(w_key) - 4, y + hh + 7), fill=(*WHITE, 255))   # the keys, inverted
    d.text((kx + 6, y - hb[1]), art._NOTICE_SHORTCUT, font=key_f, fill=(0, 0, 0, 255))
    d.text((kx + int(w_key), y - hb[1]), after, font=hint_f, fill=(*SOFT, 255))
    return width, height, premultiplied_bgra(img, 1.0)


def shape_mask(width: int, height: int, radius: int = 0):
    """The banner's outline for its glow: square, like the banner."""
    from PIL import Image
    return Image.new("L", (width, height), 255)


def cursor_bitmap(color):
    """The stock soft aura round the pointer, with a square AUTOGOD tag in place of the rounded "AI" pill."""
    import math
    from PIL import Image, ImageDraw
    from windows_mcp.desktop.overlay_bitmap import premultiplied_bgra

    half = (CURSOR - 1) / 2
    px = []
    for y in range(CURSOR):
        for x in range(CURSOR):
            r = math.hypot(x - half, y - half)
            clear = 1 - math.exp(-0.5 * (max(0.0, r - 1) / 5) ** 2)
            glow = math.exp(-0.5 * (r / 20) ** 2)
            px.append((*color, round(230 * clear * glow * min(1.0, max(0.0, (half - r) / 8)))))
    img = Image.new("RGBA", (CURSOR, CURSOR))
    img.putdata(px)
    d = ImageDraw.Draw(img)
    f = font("seguibli.ttf", 13)
    b = d.textbbox((0, 0), TAG, font=f)
    w, h = b[2] - b[0] + 20, b[3] - b[1] + 8
    left, bottom = CURSOR // 2 + 10, CURSOR // 2 - 10
    d.rectangle((left, bottom - h, left + w, bottom), fill=(*color, 255), outline=(0, 0, 0, 255))
    d.text((left + 7 - b[0], bottom - h + 4 - b[1]), TAG, font=f, fill=(0, 0, 0, 255))
    return premultiplied_bgra(img, 1.0)


# -- the prompt before a takeover: its own process, like windows-mcp's (Tk wants a thread of its own) ------------------
_lock = threading.Lock()
_proc: subprocess.Popen | None = None


def ask(seconds: int) -> str:
    """windows_mcp.desktop.control_consent.ask, showing this file's prompt."""
    global _proc
    with _lock:
        if _proc is not None and _proc.poll() is None:
            _proc.kill()
        p = _proc = subprocess.Popen([sys.executable, "-I", __file__, "--consent", str(seconds)],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        code = p.wait(timeout=seconds + 15)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        return "error"
    return next((a for a, v in EXIT.items() if v == code), "error")


def show_prompt(seconds: int) -> str:
    import ctypes
    import tkinter as tk

    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    answer = "timeout"
    root = tk.Tk()

    def finish(v: str) -> None:
        nonlocal answer
        answer = v
        root.destroy()

    bg, fg = "#000000", "#ffffff"
    root.title("AUTOGOD")
    root.attributes("-topmost", True)
    root.resizable(False, False)
    root.configure(padx=32, pady=26, bg=bg, highlightthickness=2, highlightbackground=fg, highlightcolor=fg)
    root.protocol("WM_DELETE_WINDOW", lambda: finish("deny"))
    tk.Label(root, text=ASKING, font=("Segoe UI Black", 16, "italic"), bg=bg, fg=fg).pack()
    count = tk.Label(root, font=("Segoe UI", 12, "bold italic"), bg=bg, fg=fg)
    count.pack(pady=(10, 2))
    tk.Label(root, text="Keep using the PC without answering and you stay in control.",
             font=("Segoe UI", 10, "italic"), bg=bg, fg="#cdcdcd").pack(pady=(0, 16))
    row = tk.Frame(root, bg=bg)
    row.pack()
    # takefocus=0: answered by click only, so no key is still held when control begins (as windows-mcp does)
    for text, v, b, f in (("ALLOW NOW", "allow", fg, bg), ("DENY", "deny", bg, fg)):
        tk.Button(row, text=text, width=12, takefocus=0, font=("Segoe UI", 11, "bold italic"), bg=b, fg=f,
                  activebackground=f, activeforeground=b, relief="flat", bd=0, highlightthickness=2,
                  highlightbackground=fg, command=lambda v=v: finish(v)).pack(side="left", padx=8, ipady=4)

    def tick(left: int) -> None:
        if left <= 0:
            finish("timeout")
            return
        count.configure(text=f"STARTING IN {left} S")
        root.after(1000, tick, left - 1)

    tick(seconds)
    root.update_idletasks()
    root.geometry(f"+{(root.winfo_screenwidth() - root.winfo_reqwidth()) // 2}"
                  f"+{(root.winfo_screenheight() - root.winfo_reqheight()) // 3}")
    root.mainloop()
    return answer


def apply() -> None:
    """Swap the artwork into windows-mcp. Its overlay copied the art functions by name, so both modules are patched."""
    from importlib.metadata import version
    have = version("windows-mcp")
    if have != VERSION:
        raise SystemExit(f"desktop skin: made for windows-mcp {VERSION}, this is {have}; pin {VERSION} or redo the skin")
    from windows_mcp.desktop import control_consent, control_overlay as ov, control_overlay_art as art
    for mod, names in ((ov, ("_BLUE", "_AMBER", "_CURSOR_SIZE", "_notice_bitmap", "_cursor_bitmap")),
                       (art, ("_NOTICE_TITLE", "_notice_shape_mask")), (control_consent, ("ask",))):
        if missing := [n for n in names if not hasattr(mod, n)]:
            raise SystemExit(f"desktop skin: {mod.__name__} has no {', '.join(missing)} any more")
    ov._BLUE, ov._AMBER, ov._CURSOR_SIZE = WHITE, GREY, CURSOR
    ov._notice_bitmap = art._notice_bitmap = notice_bitmap
    ov._cursor_bitmap = art._cursor_bitmap = cursor_bitmap
    art._NOTICE_TITLE, art._CURSOR_SIZE, art._notice_shape_mask = TITLE, CURSOR, shape_mask
    control_consent.ask = ask


def preview(out: Path) -> None:
    from PIL import Image
    from windows_mcp.desktop import control_overlay as ov

    def png(w: int, h: int, bgra: bytes, name: str) -> None:
        b, g, r, a = Image.frombuffer("RGBA", (w, h), bgra, "raw", "RGBA", 0, 1).split()
        Image.merge("RGBA", (r, g, b, a)).save(out / name)
    out.mkdir(parents=True, exist_ok=True)
    w, h, bits = ov._notice_bitmap(2560)
    png(w, h, bits, "notice.png")
    png(w + 64, h + 64, ov._notice_glow_bitmap(w, h, ov._BLUE, 32), "notice-glow.png")
    png(CURSOR, CURSOR, ov._cursor_bitmap(ov._BLUE), "cursor.png")
    png(800, 120, ov._edge_bitmap(800, 120, "top", ov._BLUE), "edge-active.png")
    png(800, 120, ov._edge_bitmap(800, 120, "top", ov._AMBER), "edge-asking.png")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--consent"]:
        sys.exit(EXIT[show_prompt(int(sys.argv[2]))])
    apply()
    if sys.argv[1:2] == ["--preview"]:
        preview(Path(sys.argv[2]))
        sys.exit(0)
    from windows_mcp.__main__ import main
    sys.argv = ["windows-mcp", *sys.argv[1:]]
    main()
