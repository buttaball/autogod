"""The lookup tools: web_search (the open web), web_fetch (one page as readable text) and vault_search (the notes folder).

All read-only. The web is the only traffic this program makes beyond the seats, so it is OFF until the
config says `web_search: true` (DuckDuckGo's plain HTML page) or gives a `searxng_url` of your own (tried first, with
DuckDuckGo as the last fallback). web_fetch rides the same switch.
The vault search is local: keyword scoring over the .md files, nothing leaves the machine.
"""
from __future__ import annotations

import asyncio
import codecs
import html
import ipaddress
import os
import socket
import re
import threading
import time
import urllib.parse
from html.parser import HTMLParser
from pathlib import Path

import httpx

from .site import VAULT_PRIVATE_DIRS

DDG = "https://html.duckduckgo.com/html/"
UA = "Mozilla/5.0 (X11; Linux x86_64; rv:130.0) Gecko/20100101 Firefox/130.0"
TIMEOUT = 8.0
SNIPPET = 160
VAULT_SKIP_DIRS = {".obsidian", ".git", ".trash", "node_modules",
                   ".stversions"} | set(VAULT_PRIVATE_DIRS)   # .stversions: Syncthing's old copies, only noise
MAX_NOTE_BYTES = 400_000
VAULT_SECS = 15.0         # the scan gives back what it has after this long (a big or cold vault was slow)

CACHE_CHARS = 400_000_000      # lowercased note text kept between searches; past this a note is just read again
_cache: dict[Path, tuple[float, str, dict]] = {}   # note path -> (mtime, lowercased text, {gate: allowed})
_cache_size = [0]


def _clean(s: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", s)).split())


# SearXNG engines that still answered from the server on when its defaults did not (google: access denied,
# duckduckgo: CAPTCHA, google cse: small daily quota). Asked for by name when the default set comes back empty.
FALLBACK_ENGINES = "startpage,mojeek,presearch,bing,yahoo,brave,duckduckgo"
SEARX_TIMEOUT = 12.0
DOWN = ("WEB SEARCH IS DOWN right now: no search engine answered{why}. Do not write your own scraper or curl a "
        "search engine, it will not work either. Instead web_fetch a page you already know (the maker's site, a wiki, "
        "a forum), or tell the user search is down and carry on without it.")
_BAD = (httpx.HTTPError, ValueError, AttributeError, TypeError)    # a dead server, or JSON that isn't the shape we expect


async def _searx(c: httpx.AsyncClient, url: str, query: str, engines: str = "") -> tuple[list, list]:
    """(rows, ["engine: reason"] for engines that failed) from a SearXNG JSON search."""
    params = {"q": query, "format": "json"}
    if engines:
        params["engines"] = engines
    r = await c.get(url.rstrip("/") + "/search", params=params, timeout=SEARX_TIMEOUT)
    r.raise_for_status()
    d = r.json()
    rows = [(x.get("title", ""), x.get("url", ""), x.get("content", "")) for x in d.get("results", [])]
    down = [f"{e[0]}: {e[1]}" for e in d.get("unresponsive_engines") or [] if isinstance(e, (list, tuple)) and len(e) > 1]
    # a row needs a real address: one engine hands back tracking links with no host (`http:///go/v1/...`)
    return [x for x in rows if x[1] and urllib.parse.urlparse(str(x[1])).netloc], down


async def _ddg(c: httpx.AsyncClient, query: str) -> tuple[list, str]:
    """(rows, "" or why it failed) from DuckDuckGo's plain HTML page."""
    for attempt in (0, 1):        # DuckDuckGo sometimes answers a rapid second search with an empty page
        r = await c.post(DDG, data={"q": query})
        r.raise_for_status()
        if r.status_code == 202 or "anomaly" in r.text[:20000].lower():   # a bot check page, not results
            return [], "duckduckgo: bot check"
        if 'class="result__a"' in r.text:
            break
        if attempt == 0:
            await asyncio.sleep(0.8)
    rows = []
    for blk in r.text.split('class="result__a"')[1:]:
        a = re.search(r'[^>]*href="([^"]+)"[^>]*>(.*?)</a>', blk, re.S)
        if not a:
            continue
        url = html.unescape(a.group(1))
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        url = q.get("uddg", [url])[0]
        if "duckduckgo.com/y.js" in url or "ad_domain=" in url:      # an ad, not a result
            continue
        sn = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', blk, re.S)
        rows.append((_clean(a.group(2)), url, _clean(sn.group(1)) if sn else ""))
    return [x for x in rows if x[1]], ""


async def web(query: str, n: int = 4, searxng_url: str = "") -> str:
    """Top results as 'title - url - snippet' lines, or a plain reason it failed. With a SearXNG: its default engines,
    then the fallback engines by name, then DuckDuckGo straight from this machine (another address), so one blocked
    engine never empties a search. When every one fails the result says so loudly (the  bench: a quiet
    "No results" made the model spend 40 minutes writing scrapers). A search that worked and found nothing still
    says "No results", so the two can't be mixed up."""
    n = max(1, min(int(n or 4), 8))
    rows, down, errs = [], [], []
    async with httpx.AsyncClient(trust_env=False, timeout=TIMEOUT, headers={"User-Agent": UA},
                                 follow_redirects=True) as c:
        if searxng_url:
            for engines in ("", FALLBACK_ENGINES):
                try:
                    rows, d = await _searx(c, searxng_url, query, engines)
                    down += [x for x in d if x not in down]
                except _BAD as e:
                    errs.append(f"own search server: {type(e).__name__}")
                    break
                if rows:
                    break
        if not rows:
            try:
                rows, why = await _ddg(c, query)
                if why:
                    down.append(why)
            except _BAD as e:
                errs.append(f"duckduckgo: {type(e).__name__}")
    rows = rows[:n]
    if not rows:
        failed = errs + down
        if not failed:
            return "No results for that. Try other words (fewer, plainer ones)."
        return DOWN.format(why=" (" + "; ".join(failed[:6]) + ")")
    return "\n".join(f"{i}. {t[:120]} - {u}\n   {s[:SNIPPET]}" for i, (t, u, s) in enumerate(rows, 1))


FETCH_TIMEOUT = 20.0
FETCH_CHARS = 12_000        # one page of a fetch; start= reads on
FETCH_MAX_BYTES = 5_000_000
FETCH_LINKS = 60            # links listed under the text, so a page can be followed
# not "form": some sites (ASP.NET) put the whole page inside one, and the fetch came back empty
_SKIP = {"script", "style", "noscript", "svg", "template", "iframe", "head", "nav", "footer", "button", "select"}
_HEAD_TAGS = {"head", "title", "meta", "link", "style", "script", "base", "noscript", "template"}
_HIDE_ROLES = {"navigation", "banner", "contentinfo", "search"}   # menus and footers marked by role, not tag
_CONTAINERS = {"div", "section", "aside", "header", "ul", "ol", "table", "span", "p"}
_BLOCK = {"p", "div", "section", "article", "main", "header", "aside", "table", "tr", "ul", "ol", "dl", "dd", "dt",
          "blockquote", "figure", "figcaption", "details", "summary", "br", "hr"}


class _Text(HTMLParser):
    """HTML to plain reading text: headings as #, list items as -, code blocks fenced, links numbered [n] with the
    list kept for the end. Scripts, styles, menus and footers dropped."""

    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base, self.out, self.links = base, [], []
        self.skip = 0
        self.in_head = False
        self.hide: list | None = None     # [tag, depth] of a role=navigation (etc.) element being left out
        self.pre = 0
        self.href = ""
        self.title = ""
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True
        if tag == "head":
            self.in_head = True
        elif self.in_head and tag not in _HEAD_TAGS:
            self.in_head = False
            self.skip = max(0, self.skip - 1)
        if self.hide:
            if tag == self.hide[0]:
                self.hide[1] += 1
            return
        if tag in _SKIP:
            self.skip += 1
            return
        if self.skip:
            return
        if tag in _CONTAINERS and (dict(attrs).get("role") or "") in _HIDE_ROLES:
            self.hide = [tag, 1]
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.out.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag == "pre":
            self.pre += 1
            self.out.append("\n```\n")
        elif tag in ("td", "th"):
            self.out.append(" | ")
        elif tag in _BLOCK:
            self.out.append("\n")
        elif tag == "a":
            h = dict(attrs).get("href") or ""
            if h and not h.startswith(("#", "javascript:", "mailto:")):
                self.href = urllib.parse.urljoin(self.base, h)

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if tag == "head":
            if self.in_head:
                self.in_head = False
                self.skip = max(0, self.skip - 1)
            return
        if self.hide:
            if tag == self.hide[0]:
                self.hide[1] -= 1
                if not self.hide[1]:
                    self.hide = None
            return
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag == "pre":
            self.pre = max(0, self.pre - 1)
            self.out.append("\n```\n")
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6", "p") or tag in _BLOCK:
            self.out.append("\n")
        elif tag == "a" and self.href:
            if self.href not in self.links:
                self.links.append(self.href)
            self.out.append(f" [{self.links.index(self.href) + 1}]")
            self.href = ""

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        if self.skip or self.hide:
            return
        self.out.append(data if self.pre else re.sub(r"\s+", " ", data))

    def text(self) -> str:
        # a code block (<pre>) sits between two fence lines. Outside them, the spaces a page indents its text
        # with go; inside, they are the code: stripped there too, every fetched Python sample came back flat.
        parts = "".join(self.out).split("\n```\n")
        for i in range(0, len(parts), 2):
            p = re.sub(r"[ \t]+\n", "\n", parts[i])
            p = re.sub(r"\n[ \t]+(?=[^`])", "\n", p)
            parts[i] = re.sub(r"^(#+) +", r"\1 ", p, flags=re.M)
        for i in range(1, len(parts), 2):
            parts[i] = re.sub(r"[ \t]+\n", "\n", parts[i])
        return re.sub(r"\n{3,}", "\n\n", "\n```\n".join(parts)).strip()


# The cloud's instance-metadata address (169.254.169.254 and the rest of link-local, and AWS's IPv6 one): on a
# cloud machine it hands out the machine's own access keys to any GET, so a page that says "now fetch this" would put
# them in the chat. Refused by address, after the name is looked up, on every redirect too. localhost and the LAN stay
# open (their dev servers and boxes).
_METADATA_NAMES = {"metadata.google.internal", "metadata", "instance-data", "instance-data.ec2.internal"}
_METADATA_IPS = {ipaddress.ip_address("fd00:ec2::254")}


class BlockedAddress(httpx.RequestError):
    pass


def _metadata_ip(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_link_local or a in _METADATA_IPS


async def _lookup(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(i[4][0]) for i in infos]


async def _guard(request: httpx.Request) -> None:
    """httpx request hook: refuse the metadata service, by name or by where the name points."""
    host = (request.url.host or "").strip("[]").lower().rstrip(".")
    if host in _METADATA_NAMES or _metadata_ip(host):
        raise BlockedAddress(f"{host} is the cloud metadata service", request=request)
    try:
        ips = await _lookup(host, request.url.port or 443)
    except OSError:
        return                                   # httpx reports the failed lookup itself
    if any(_metadata_ip(ip) for ip in ips):
        raise BlockedAddress(f"{host} points at the cloud metadata service", request=request)


def answered(code: int) -> str:
    """What an HTTP error from a page means, and what to do instead. Starts "The page answered" (t_web_fetch reads
    that as a failure). 403 was "may be gone or need a login" for every code; most 403s are a site refusing bots
    (the gripe audit: 21 failed fetches, the model retried the same address)."""
    if code == 401:
        why = "it needs a login, and web_fetch cannot log in. Use another source"
    elif code == 403:
        why = ("the site refused this fetch (many sites block automated readers; some need a login). Do not retry "
               "this address: use another source for the same facts")
    elif code in (404, 410):
        why = "there is no page at this address (moved or gone). Check the address, or search for where it moved"
    elif code == 429:
        why = "too many requests: the site is rate limiting. Do not retry it right away"
    elif code >= 500:
        why = "the site's server had trouble. It may work later; use another source for now"
    else:
        why = "it may be gone or need a login"
    return f"The page answered {code}: {why}."


_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_.:-]+)""", re.I)


def _charset(content_type: str, body: bytes) -> str:
    """The charset a page names for itself in its first bytes (<meta charset=...>), when the HTTP header names
    none: such a page was read as UTF-8 and every accent became a replacement mark. "" = the header has one, or
    the page names none (or one Python does not know)."""
    if "charset=" in content_type.lower():
        return ""
    m = _META_CHARSET.search(body[:4096])
    if not m:
        return ""
    name = m.group(1).decode("ascii", "replace")
    try:
        codecs.lookup(name)
    except LookupError:
        return ""
    return name


async def fetch(url: str, start: int = 0, focus: str = "", part: int = 0, cap: int = 0) -> tuple[str, str]:
    """One web page as readable text, FETCH_CHARS at a time from start. (text, summary). HTML is turned into plain
    text with its links numbered; plain text and JSON come back as they are; anything else is described, not read.
    With a focus (what the reader is looking for) or a cap (a subagent's page size), the page is trimmed instead: see
    trim(). Without either, the answer is exactly what it always was."""
    url = (url or "").strip()
    if not re.match(r"https?://", url):
        return "Only http and https addresses can be fetched.", "bad address"
    start = max(0, int(start or 0))
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=FETCH_TIMEOUT, headers={"User-Agent": UA},
                                     follow_redirects=True, event_hooks={"request": [_guard]}) as c:
            async with c.stream("GET", url) as r:
                kind = r.headers.get("content-type", "").split(";")[0].strip().lower()
                if r.status_code >= 400:
                    return answered(r.status_code), f"HTTP {r.status_code}"
                if not (kind.startswith("text/") or kind in ("application/json", "application/xhtml+xml",
                                                             "application/xml", "")):
                    size = r.headers.get("content-length")
                    return (f"Not a text page: {kind or 'unknown type'}"
                            + (f", {int(size):,} bytes" if size and size.isdigit() else "")
                            + ". Download it with bash if you need it.", kind or "not text")
                body = b""
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > FETCH_MAX_BYTES:
                        break
                final = str(r.url)
                raw = body.decode(_charset(r.headers.get("content-type", ""), body) or r.encoding or "utf-8",
                                  errors="replace")
    except BlockedAddress as e:
        return f"Fetch failed: refused, {e}. It can hand out this machine's keys. Do not try again.", "refused"
    except httpx.HTTPError as e:
        why = " ".join(str(e).split())[:200]          # the class name alone did not say what went wrong
        return f"Fetch failed: {type(e).__name__}" + (f" ({why})" if why else "") + ". Say you could not open it.", "failed"
    title, links = "", []
    if "html" in kind or (not kind and "<html" in raw[:2000].lower()):
        p = _Text(final)
        p.feed(raw)
        p.close()
        text, title, links = p.text(), " ".join(p.title.split()), p.links[:FETCH_LINKS]
    else:
        text = raw
    total = len(text)
    empty = "(no readable text on this page: one that builds its text with JavaScript reads empty here)"
    if cap or focus.strip():
        body, note = trim(text, focus, part, cap or FETCH_CHARS)
        return (f"{title}\n" if title else "") + f"{final}\n\n" + (body or empty) + note, \
            f"{total:,} chars, trimmed" if note else f"{total:,} chars"
    part = text[start:start + FETCH_CHARS]
    head = (f"{title}\n" if title else "") + f"{final}\n" + (f"(characters {start:,} to {start + len(part):,} of {total:,})\n"
                                                         if total > FETCH_CHARS else "") + "\n"
    tail = ""
    if start + FETCH_CHARS < total:
        tail += f"\n\n[... {total - start - FETCH_CHARS:,} more characters: call web_fetch again with start={start + FETCH_CHARS}]"
    if links and start == 0:
        tail += "\n\nLinks:\n" + "\n".join(f"[{i}] {u}" for i, u in enumerate(links, 1))
    pages = -(-total // FETCH_CHARS) if total else 0
    if not part and start:
        part = f"Nothing past character {start:,}: the page is {total:,} characters."
    return head + (part or empty) + tail, f"{total:,} chars" + (f", {pages} pages" if pages > 1 else "")


def trim(text: str, focus: str, part: int, cap: int) -> tuple[str, str]:
    """A page cut down to about `cap` characters: its paragraphs ranked by how many of the focus words they hold
    (a plain keyword count; no focus = page order), filled up to the cap best-first, and shown in page order.
    `part` 1 is the best set, 2 the next, and so on. (the text, the closing line); no closing line when the whole
    page fits."""
    pieces: list[str] = []
    for para in re.split(r"\n{2,}", text):
        para = para.strip()
        while len(para) > 1200:                      # a wall of text or a long list: cut it at a line or a space
            cut = max(para.rfind("\n", 0, 1200), para.rfind(" ", 0, 1200), 600)
            pieces.append(para[:cut].strip())
            para = para[cut:].strip()
        if para:
            pieces.append(para)
    terms = set(_terms(focus))

    def score(p: str) -> int:
        low = p.lower()
        return sum(10 + min(low.count(t), 5) for t in terms if t in low)

    ranked = sorted(range(len(pieces)), key=lambda i: (-score(pieces[i]), i))
    if ranked and score(pieces[ranked[0]]):
        ranked = [i for i in ranked if score(pieces[i])]      # only what matches; the rest is a different focus away
    groups: list[list[int]] = [[]]
    used = 0
    for i in ranked:
        n = len(pieces[i]) + 2
        if used + n > cap and groups[-1]:
            groups.append([])
            used = 0
        groups[-1].append(i)
        used += n
    total = len(text)
    k = max(1, int(part or 1))
    if k > len(groups):
        return "", f"There is no part {k}: this page has {len(groups)}."
    body = "\n\n".join(pieces[i] for i in sorted(groups[k - 1]))
    if len(groups) == 1 and len(ranked) == len(pieces):
        return body, ""
    left = f"call web_fetch again with part={k + 1}, or with a different focus" if k < len(groups) else \
        "call web_fetch again with a different focus, or with no focus to read the page from the top"
    return body, (f"\n\n[Trimmed from {total:,} to {len(body):,} characters"
                  + (f", the parts that best match {focus.strip()[:80]!r}" if terms else "")
                  + f" (part {k} of {len(groups)}). For more, {left}.]")


async def brain(query: str, url: str, notes: Path, n: int = 6) -> str:
    """Best brain notes from brain-embed (hybrid: meaning + keywords, on the server) as 'path - description'
    lines, paths under the local brain copy so `read` can open them. '' when it finds nothing. Raises RuntimeError
    "brain search is down: why" when it does not answer, so the caller can say so above the vault results."""
    n = max(1, min(int(n or 6), 20))
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=TIMEOUT) as c:
            r = await c.post(url.rstrip("/") + "/search", json={"q": query, "k": n * 3})
            if r.status_code != 200:
                raise RuntimeError(f"brain search is down: {url} answered {r.status_code}")
            hits = r.json().get("hits", [])
        out, seen = [], set()
        for h in hits:                                   # one note can come back as several chunks: keep its best
            rel = str(h.get("path") or "")
            if not rel.endswith(".md") or rel in seen:
                continue
            seen.add(rel)
            text = str(h.get("text") or "")
            m = re.search(r'''^description:\s*["']?(.+?)["']?\s*$''', text[:1500], re.M)
            snip = m.group(1)[:200] if m else text.split("\n---", 1)[-1][:170]
            out.append(f"{(notes / rel).as_posix()}\n   ...{' '.join(snip.split())}...")
            if len(out) >= n:
                break
        return "\n".join(out)
    except (httpx.HTTPError, ValueError, AttributeError, TypeError) as e:
        raise RuntimeError(f"brain search is down: {str(e) or type(e).__name__}") from e


def _terms(query: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9][a-z0-9'_-]*", query.lower()) if len(t) > 2]


def _skip_dir(name: str, parent: str) -> bool:
    """A folder the vault scan never enters: the fixed list, and the agent worktrees (.claude/worktrees/agent-*),
    which hold whole copies of the notes."""
    n = name.lower()
    return n in VAULT_SKIP_DIRS or (n.startswith("agent-") and parent.lower() == "worktrees")


def _md_files(root: Path):
    """Every .md under root as (path, DirEntry), not walking into the skipped folders at all (rglob went into .git and
    node_modules). The entry's stat comes free with the directory listing on Windows."""
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = list(it)
        except OSError:
            continue
        subs = []
        for e in entries:
            try:
                if e.is_dir():
                    if not _skip_dir(e.name, d.name):
                        subs.append(Path(e.path))
                elif e.name.endswith(".md"):
                    yield Path(e.path), e
            except OSError:
                continue
        stack.extend(reversed(subs))        # a folder's notes, then its subfolders in order (same order os.walk gave)


def _keep(p: Path, hit: tuple) -> None:
    old = _cache.pop(p, None)
    if old:
        _cache_size[0] -= len(old[1])
    if _cache_size[0] + len(hit[1]) <= CACHE_CHARS:
        _cache[p] = hit
        _cache_size[0] += len(hit[1])


_vault_lock = threading.Lock()


def vault(query: str, root: Path, n: int = 6, blocked=lambda p: False, secs: float = VAULT_SECS, gate=None) -> str:
    """One search at a time: each runs in its own thread and they share one note cache, so two vault_search calls
    in the same round could change it under each other (a RuntimeError out of the tool). See _vault."""
    with _vault_lock:
        return _vault(query, root, n, blocked, secs, gate)


def _vault(query: str, root: Path, n: int = 6, blocked=lambda p: False, secs: float = VAULT_SECS, gate=None) -> str:
    """Best-matching notes as 'path - snippet'. `blocked(path)` is the policy's private-folder/secret check. `gate` is
    any hashable that changes when that check would answer differently (the policy's rules): the answer is kept per
    note until the note changes, because asking it costs several path lookups per file."""
    terms = _terms(query)
    if not terms:
        return "Give a few keywords to search for."
    if not root.is_dir():
        return "The vault folder is not on this machine."
    n = max(1, min(int(n or 6), 20))
    scored: list[tuple[float, Path, str]] = []
    stop, cut = time.monotonic() + secs, False
    seen: set[Path] = set()
    files = _md_files(root)
    for p, e in files:
        if time.monotonic() > stop:
            cut = True
            break
        seen.add(p)
        try:
            st = e.stat()
            if st.st_size > MAX_NOTE_BYTES:
                continue
            hit = _cache.get(p)
            if not hit or hit[0] != st.st_mtime:
                hit = (st.st_mtime, p.read_text(encoding="utf-8", errors="ignore").lower(), {})
                _keep(p, hit)
        except OSError:
            continue
        text, name = hit[1], p.stem.lower()
        ok = hit[2].get(gate) if gate is not None else None
        if ok is None:
            try:
                resolved = p.resolve()
            except OSError:
                continue
            ok = not (blocked(p) or blocked(resolved))
            if gate is not None:
                hit[2][gate] = ok
        if not ok:
            continue
        score = 0.0
        for t in terms:
            c = text.count(t)
            if t in name:
                score += 6
            if c:
                score += 1 + min(c, 8) * 0.4
            else:
                score -= 0.5          # a note missing a term ranks under one that has it
        if score > 1:
            scored.append((score, p, ""))
    if not cut:
        for k in [k for k in _cache if k not in seen]:      # notes that were deleted or moved
            _cache_size[0] -= len(_cache.pop(k)[1])
    scored.sort(key=lambda x: -x[0])
    top = []
    for score, p, _ in scored[:n]:        # only the winners are read again, for their description or a snippet
        try:
            orig = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        text = orig.lower()
        desc = ""
        if orig.startswith("---"):               # the note's own one-line summary says more than a random snippet
            m = re.search(r'^description:\s*"?(.+?)"?\s*$', orig[:1500], re.M)
            desc = m.group(1)[:200] if m else ""
        if orig.startswith("---") and (e := orig.find("\n---", 3)) > 0:    # skip the frontmatter in the snippet
            orig, text = orig[e + 4:], text[e + 4:]
        i = max(0, min((text.find(t) for t in terms if t in text), default=0))
        top.append((score, p, desc or orig[max(0, i - 40):i + 130]))
    scored = top
    note = ""
    if cut:           # say how far it got: the rest of the folder walk is only counted (no reading), for a few seconds
        done, more, end = len(seen), 1, time.monotonic() + 3      # 1: the note the loop stopped on
        for _ in files:
            more += 1
            if not more % 500 and time.monotonic() > end:
                break
        total = f"{done + more:,}" if time.monotonic() <= end else f"over {done + more:,}"
        note = (f"\n(INCOMPLETE: stopped after {secs:.0f} s with {done:,} of {total} notes searched, so the best match "
                "may be in the part that was not. Use more specific keywords.)")
    if not scored:
        return "No notes matched." + note
    scored.sort(key=lambda x: -x[0])
    out = []
    for _, p, snip in scored[:n]:
        out.append(f"{p.relative_to(root).as_posix()}\n   ...{' '.join(snip.split())}...")
    return "\n".join(out) + note
