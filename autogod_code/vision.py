"""Images for the model: load, downscale, turn into an OpenAI image_url part.

The session file only ever holds a small reference ({"path", "bytes", "w", "h"}) in a message's "images" list,
never the pixels. wire() turns those references into image_url parts at the moment a request is built, so the
bytes go to the seat and nowhere else. Whether a path may be opened is policy.image_refusal's call, made again
here at send time, so a reference in an old session cannot reach a file that is blocked now.

Pictures a tool hands back (an MCP server's screenshot) never become files: they are held in memory under a
`mem:` reference for this run only, so no other tool can open or copy them, and an old session just says it's gone.

Seen once: an older picture a tool returned (a screenshot,
a look) becomes a fixed one-line note, so old screenshots never pile up for good. Pictures the user attached themselves
are always sent.

When the swap happens: only at a compact or trim (mark_seen), never when the next picture arrives. The
chat is append-only and that swap is the one thing here that rewrites an earlier message. A plain transformer re-reads
from the changed message only, but saturn's hybrid model can only resume from a snapshot saved before the change, so
every screenshot in a long desktop chat cost a full re-read (153K tokens, 93 s each, prefix.log first_change=<tool>
imgs=1->0). A compact makes the server read the chat from the top anyway, so the swap is free there. New references
carry "hold": they stay pixels until then, and the compact marks every tool picture but the newest "seen". References
from before this change (no "hold") keep the old rule among themselves (SWAP_CHARS), so a resumed chat renders as it did.

A picture file is sent as it was when it was shown: the reference records the file's time and size, and the pixels
are held for the run. A screenshot overwritten later (same name, new picture) never swaps the old one in history; if
the old pixels are gone (a restart), that message gets a fixed note instead.
"""
from __future__ import annotations

import base64
import io
import itertools
import json
from collections import OrderedDict
from pathlib import Path

from .policy import Policy, resolve

MAX_SIDE = 1568            # long side after downscaling
MAX_BYTES = 25_000_000     # bigger files are refused unread
_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
_CACHE_MAX = 50
_cache: OrderedDict[tuple, str] = OrderedDict()   # (path, mtime, size) -> data URL, bounded LRU
SWAP_CHARS = 24_000        # an older tool picture becomes a note only if no more than this much chat follows it
                           # before the next one (about 6K tokens: a few seconds of re-reading)
SEEN = "[image {name} was shown once and is not kept; take or look at it again if you need it]"


def _cache_get(key: tuple) -> str | None:
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    return None


def _cache_put(key: tuple, val: str) -> None:
    _cache[key] = val
    _cache.move_to_end(key)
    while len(_cache) > _CACHE_MAX:
        _cache.popitem(last=False)


class ImageError(Exception):
    pass


def _load(p: Path) -> tuple[str, int, int]:
    """(data URL, width, height of what is sent). Pillow does the decoding and the downscale."""
    return _prepare(p.read_bytes(), p.name, _MIME.get(p.suffix.lower()))


def _prepare(raw: bytes, name: str, mime: str | None) -> tuple[str, int, int]:
    try:
        from PIL import Image
    except ImportError as e:
        raise ImageError("Pillow is not installed, so images can't be prepared.") from e
    try:
        im: Image.Image = Image.open(io.BytesIO(raw))
        im.load()
    except Exception as e:
        raise ImageError(f"{name} is not an image Pillow can read ({type(e).__name__}).") from e
    w, h = im.size
    if max(w, h) <= MAX_SIDE and mime and im.format in ("PNG", "JPEG", "WEBP"):
        data = raw                                       # small and already a normal format: send as is
    else:
        if max(w, h) > MAX_SIDE:
            k = MAX_SIDE / max(w, h)
            im = im.resize((max(1, round(w * k)), max(1, round(h * k))), Image.Resampling.LANCZOS)
        if im.mode not in ("RGB", "RGBA", "L", "LA"):
            im = im.convert("RGBA" if "A" in im.getbands() or im.mode == "P" else "RGB")
        buf = io.BytesIO()
        im.save(buf, "PNG")
        data, mime = buf.getvalue(), "image/png"          # gif (first frame), bmp and resized images go as png
    return f"data:{mime};base64," + base64.b64encode(data).decode(), im.size[0], im.size[1]


def check(policy: Policy, path: str, root: Path) -> tuple[Path | None, str, bool]:
    """(resolved path, "", False) if the look tool may open it, else (None, plain reason, True if policy blocked it)."""
    p = resolve(path, root)
    why = policy.image_refusal(p)
    if why:
        return None, why, True
    if not p.is_file():
        return None, f"{p} is not a file." + (" It is a folder; use list." if p.is_dir() else ""), False
    if p.stat().st_size > MAX_BYTES:
        return None, f"{p.name} is over {MAX_BYTES // 1_000_000} MB.", False
    return p, "", False


_MEM: OrderedDict[str, str] = OrderedDict()   # "mem:N" -> data URL, this run only, bounded
_MEM_MAX = 100         # pictures now stay pixels until the next compact: one dropped here would rewrite its message
# Every picture gets a number of its own. The key used to be len(_MEM) + 1 plus a few digits of id(): once 30 were
# held, len stayed 30, so a new screenshot could land on an older one's key and quietly swap the picture in an earlier
# message (a different prompt from there on, so a full re-read).
_mem_n = itertools.count(1)


def mem_ref(raw: bytes, mime: str, label: str = "screenshot") -> dict:
    """A picture a tool returned, held in memory (never written to disk). Its reference goes in the session."""
    url, w, h = _prepare(raw, label, mime if mime in _MIME.values() else None)
    from PIL import Image
    ow, oh = Image.open(io.BytesIO(raw)).size      # header only: the size the tool sent, before any downscale
    key = f"mem:{label}-{next(_mem_n)}"
    _MEM[key] = url
    while len(_MEM) > _MEM_MAX:
        _MEM.popitem(last=False)
    return {"path": key, "bytes": len(raw), "w": w, "h": h, "ow": ow, "oh": oh, "hold": True}


def make_ref(p: Path, root: Path) -> dict:
    """The small record kept in the session. Reads the file once to get the size that will be sent."""
    url, w, h = _load(p)
    _cache_put((str(p), p.stat().st_mtime_ns, p.stat().st_size), url)     # held as shown, see wire()
    try:
        shown = str(p.relative_to(Path(root).resolve()))
    except ValueError:
        shown = str(p)
    st = p.stat()
    return {"path": shown, "bytes": st.st_size, "w": w, "h": h, "mtime": st.st_mtime_ns, "hold": True}


def _held(m: dict) -> bool:
    return any(isinstance(r, dict) and r.get("hold") for r in m.get("images") or [])


def _seen_once(messages: list[dict]) -> set[int]:
    """Indexes of messages whose tool pictures go out as the fixed note by the OLD rule: a tool picture with a newer
    one after it and little chat in between. Only pairs of old references (no "hold") count, so a new picture never
    swaps an earlier one mid-chat (see the module note). User messages are never in it."""
    idx = [i for i, m in enumerate(messages) if m.get("images") and m.get("role") != "user"]
    out = set()
    for a, b in zip(idx, idx[1:]):
        if _held(messages[a]) or _held(messages[b]):
            continue
        between = sum(len(json.dumps(m, ensure_ascii=False, default=str)) for m in messages[a + 1:b])
        if between <= SWAP_CHARS:
            out.add(a)
    return out


def mark_seen(messages: list[dict]) -> tuple[list[dict], int]:
    """For a compact or trim, when the chat is read from the top anyway: every tool picture but the newest becomes the
    fixed note from now on (its references marked "seen"). (new list, how many messages changed). Stored dicts are
    copied, never changed in place; user messages are left alone."""
    idx = [i for i, m in enumerate(messages) if m.get("images") and m.get("role") != "user"]
    out, n = list(messages), 0
    for i in idx[:-1]:
        refs = messages[i]["images"]
        if all(isinstance(r, dict) and r.get("seen") for r in refs):
            continue
        out[i] = {**messages[i], "images": [{**{k: v for k, v in r.items() if k != "hold"}, "seen": True}
                                            if isinstance(r, dict) else r for r in refs]}
        n += 1
    return out, n


def wire(messages: list[dict], policy: Policy, root: Path, vision: bool) -> list[dict]:
    """Messages as the server should see them: any "images" references become image_url parts after the text
    (or, if the seat can't see or the file is gone or blocked now, one plain line saying so). Messages with no
    images come back untouched. The stored messages are never changed. Older tool pictures are notes only (seen
    once, see the module note)."""
    seen = _seen_once(messages)
    out = []
    for i, m in enumerate(messages):
        refs = m.get("images")
        if not refs:
            out.append(m)
            continue
        parts, notes = [], []
        for ref in refs:
            name = str(ref.get("path", "?"))
            if i in seen or ref.get("seen"):    # first, so the note is the same whichever seat the chat is on
                notes.append(SEEN.format(name=name))
                continue
            if not vision:
                notes.append(f"[image {name} not shown: this server can't see images]")
                continue
            if name.startswith("mem:"):
                url = _MEM.get(name)
                if url is None:
                    notes.append(f"[image {name} not shown: it was only kept in memory, and that run is over]")
                else:
                    parts.append({"type": "image_url", "image_url": {"url": url}})
                continue
            p, why, _ = check(policy, name, root)
            if p is None:
                notes.append(f"[image {name} not shown: {why}]")
                continue
            try:
                st = p.stat()
                now = (st.st_mtime_ns, st.st_size)
                # the picture as it was shown: an older reference has no time, so it means the file as it is now
                was = (ref["mtime"], ref.get("bytes", st.st_size)) if ref.get("mtime") else now
                key = (str(p), *was)
                url = _cache_get(key)
                if url is None:
                    if was != now:
                        notes.append(f"[image {name} not shown: the file was changed after it was shown]")
                        continue
                    url = _load(p)[0]
                    _cache_put(key, url)
                parts.append({"type": "image_url", "image_url": {"url": url}})
            except (OSError, ImageError) as e:
                notes.append(f"[image {name} not shown: {e}]")
        text = "\n".join([str(m.get("content") or ""), *notes]).strip()
        body = {k: v for k, v in m.items() if k != "images"}
        body["content"] = [{"type": "text", "text": text}, *parts] if parts else text
        out.append(body)
    return out
