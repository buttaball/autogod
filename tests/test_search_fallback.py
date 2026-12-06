"""Web search never fails quietly (Jack, 2026-11-11; the 2026-11-07 bench spent 40 minutes writing scrapers after a
quiet "No results"): own SearXNG first, its fallback engines by name, DuckDuckGo direct, then a loud line."""
import asyncio

import httpx

from autogod_code import search


def _run(monkeypatch, searx, ddg, url="http://s"):
    monkeypatch.setattr(search, "_searx", searx)
    monkeypatch.setattr(search, "_ddg", ddg)
    return asyncio.run(search.web("q", 3, url))


async def _ddg_bot(c, q):
    return [], "duckduckgo: bot check"


async def _ddg_hit(c, q):
    return [("ddg", "https://d", "s")], ""


async def _ddg_empty(c, q):
    return [], ""


def test_default_engines_then_fallback_engines_by_name(monkeypatch):
    calls = []

    async def searx(c, url, q, engines=""):
        calls.append(engines)
        return ([], ["google: access denied"]) if not engines else ([("t", "https://x", "s")], [])
    assert "https://x" in _run(monkeypatch, searx, _ddg_bot)
    assert calls == ["", search.FALLBACK_ENGINES]


def test_duckduckgo_direct_is_the_last_try(monkeypatch):
    async def searx(c, url, q, engines=""):
        return [], ["google: access denied"]
    assert "https://d" in _run(monkeypatch, searx, _ddg_hit)

    async def dead(c, url, q, engines=""):
        raise httpx.ConnectError("no route")
    assert "https://d" in _run(monkeypatch, dead, _ddg_hit)


def test_everything_down_says_so_loudly(monkeypatch):
    async def searx(c, url, q, engines=""):
        return [], ["google: access denied"]
    r = _run(monkeypatch, searx, _ddg_bot)
    assert r.startswith("WEB SEARCH IS DOWN") and "google: access denied" in r and "bot check" in r and "scraper" in r
    assert "No results" not in r

    async def dead(c, url, q, engines=""):
        raise httpx.ConnectError("no route")

    async def ddg_dead(c, q):
        raise httpx.ReadTimeout("slow")
    r = _run(monkeypatch, dead, ddg_dead)
    assert r.startswith("WEB SEARCH IS DOWN") and "own search server: ConnectError" in r and "duckduckgo: ReadTimeout" in r


def test_a_working_search_with_nothing_found_is_not_called_down(monkeypatch):
    async def searx(c, url, q, engines=""):
        return [], []
    r = _run(monkeypatch, searx, _ddg_empty)
    assert r.startswith("No results") and "DOWN" not in r


def test_without_a_searxng_it_is_duckduckgo_only(monkeypatch):
    async def searx(c, url, q, engines=""):
        raise AssertionError("no server configured, must not be asked")
    assert "https://d" in _run(monkeypatch, searx, _ddg_hit, url="")
    assert _run(monkeypatch, searx, _ddg_bot, url="").startswith("WEB SEARCH IS DOWN")


def test_real_wire_shapes(monkeypatch):
    """Through httpx itself: unresponsive_engines is read, ads are dropped from the DuckDuckGo page."""
    page = ('<a class="result__a" href="//duckduckgo.com/y.js?ad_domain=x.com">ad</a>'
            '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Freal.example%2Fp">Real <b>one</b></a>'
            '<a class="result__snippet" href="#">the snippet</a>')

    def handler(req):
        if req.url.host == "s":
            return httpx.Response(200, json={"results": [{"title": "junk", "url": "http:///go/v1/abc", "content": ""}],
                                             "unresponsive_engines": [["google", "access denied"]]})
        return httpx.Response(200, text=page)
    orig = httpx.AsyncClient
    monkeypatch.setattr(search.httpx, "AsyncClient", lambda **kw: orig(transport=httpx.MockTransport(handler), **kw))
    r = asyncio.run(search.web("q", 3, "http://s"))
    assert "https://real.example/p" in r and "Real one" in r and "ad_domain" not in r and "/go/v1" not in r
