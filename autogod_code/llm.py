"""Talking to llama.cpp seats over the OpenAI-compatible API.

One keep-alive httpx client for the whole run; proxies from the environment are ignored
(trust_env=False) so traffic goes straight to the seat address and nowhere else.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from contextlib import aclosing, asynccontextmanager
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

from . import catalog
from .config import Seat, expand
from .site import POOL_CARDS
from .starter import STARTER, StartFailed

if TYPE_CHECKING:
    import httpx


@dataclass
class SeatState:
    status: str = "?"        # UP, DOWN, ASLEEP, REFUSED, ?
    model: str = ""
    n_ctx: int = 0
    note: str = ""
    checked: float = 0.0
    asleep: bool = False     # server answers but no model loaded (a chat request would load one)
    card_down: str = ""      # the pool answered 503 card_down: the plain sentence for it (see card_down_text)
    listed: tuple = ()       # every model id a server that is not llama.cpp lists (Ollama, vLLM, LM Studio): /model picks among them

    @property
    def up(self) -> bool:
        return self.status == "UP"


class SeatDown(RuntimeError):
    pass


class CardDown(SeatDown):
    """A pinned pool seat whose card is off or down (HTTP 503 {"error": {"type": "card_down"}}). The text is plain words."""


class Preempted(RuntimeError):
    """The pool kicked this request off its card for a human's turn (SSE error "preempted", or a 503 with
    X-Autogod-Preempted). Only an agent-class request is ever retried on it."""


log = logging.getLogger("autogod.llm")
PREEMPT_WAITS = (2.0, 4.0, 8.0)      # seconds before retry 1, 2, 3 of a preempted agent request


def is_embedding(model_id: str, capabilities=None) -> bool:
    """An embedding-only model: it can only fail a chat. Ollama's /api/show says so in `capabilities` (no "completion");
    without that, the name does ("nomic-embed-text", "mxbai-embed-large", "qwen3-embedding")."""
    if capabilities:
        return "completion" not in capabilities
    return "embed" in str(model_id).lower()


def first_chat_model(listed: list) -> dict:
    """The model a seat with no `model:` asks for: the server's first one that is not an embedding model. Ollama lists
    every model it holds, newest first, and an embedding model there can only fail a chat (first-run test)."""
    for d in listed:
        if isinstance(d, dict) and not is_embedding(d.get("id", "")):
            return d
    return listed[0] if listed else {}


@dataclass
class ServerModel:
    """One model a server lists, for the /model picker. Sizes and windows only where the server says them."""
    id: str
    size: int = 0          # bytes on disk (Ollama /api/tags); 0 = not said
    params: str = ""       # "4.0B" (Ollama details.parameter_size)
    ctx_max: int = 0       # the model's own longest window (Ollama /api/show model_info, vLLM max_model_len)
    window: int = 0        # the window the server runs it with, when known: loaded (/api/ps) or num_ctx in its Modelfile
    embedding: bool = False


def _num_ctx(parameters) -> int:
    """num_ctx out of Ollama's /api/show `parameters` text ("num_ctx 32768", one parameter a line); 0 when it has none."""
    m = re.search(r"^\s*num_ctx\s+(\d+)", str(parameters or ""), re.M)
    return int(m.group(1)) if m else 0


SMALL_WINDOW = 16384     # below this the instructions and tools (~6,500 tokens) leave almost no room for the work


def small_window_note(label: str, model: str, n_ctx: int) -> str:
    """The warning for a seat whose server runs the model in a window too small for AUTOGOD ("" when it is fine)."""
    if not n_ctx or n_ctx >= SMALL_WINDOW:
        return ""
    return (f"{label} runs {model or 'its model'} with a {n_ctx:,}-token context window. AUTOGOD's instructions and "
            f"tools alone are about 6,500 tokens, and a server cuts what does not fit without saying so, so the model "
            f"loses its instructions. Give it 32K or more: for Ollama, start it with OLLAMA_CONTEXT_LENGTH=32768 "
            f"(or set num_ctx in a Modelfile); for llama-server, -c 32768.")


def ctx_label(n: int) -> str:
    if not n:
        return "unknown"
    return f"{n / 1000:.1f}k" if n < 100_000 else f"{n // 1000}k"


CARDS = POOL_CARDS


def card_down_text(body) -> str:
    """The pool's 503 card_down answer (JSON text or a dict) in plain words, e.g. "GPU2 is off (optional card, the
    pool never wakes it): turn it on in SETTINGS > POOL, or pick gpu1/gpu3." (the others = site.POOL_CARDS) "" when it is not a card_down answer."""
    if isinstance(body, (bytes, str)):
        try:
            body = json.loads(body)
        except ValueError:
            return ""
    err = body.get("error") if isinstance(body, dict) else None
    if not isinstance(err, dict) or err.get("type") != "card_down":
        return ""
    msg = str(err.get("message") or "")
    card = str(err.get("card") or "")
    m = re.match(r"\s*card (\S+) is (\w+)(?: \((.*)\))?", msg)
    if m:
        card = card or m.group(1)
    state = m.group(2) if m else "down"
    why = f" ({m.group(3)})" if m and m.group(3) else ""
    name = card.upper() if card else "The card"
    others = "/".join(c for c in CARDS if c != card.lower())
    todo = "turn it on in SETTINGS > POOL" if "optional" in why else "wait for it"
    if not m:
        return f"{name} is down{': ' + msg if msg else ''}. Pick another seat{f' ({others})' if others else ''}."
    return f"{name} is {state}{why}: {todo}, or pick {others or 'another seat'}."


def _why(e: Exception) -> str:
    """A few plain words for why a request to a seat failed (shown in the seat list and the status line)."""
    import httpx
    if isinstance(e, httpx.HTTPStatusError):
        c = e.response.status_code
        if c == 503 and (t := card_down_text(e.response.content)):
            return t
        return "wrong key" if c in (401, 403) else f"not an OpenAI server (HTTP {c})"
    if isinstance(e, httpx.TimeoutException):
        return "timed out"
    if isinstance(e, httpx.ConnectError):
        m = str(e).lower()
        if "refused" in m or "10061" in m:
            return "connection refused"
        if "getaddrinfo" in m or "name or service" in m or "resolve" in m or "11001" in m:
            return "unknown host"
    if type(e) is RuntimeError and str(e):      # probe()'s own plain-words reasons (no such model...)
        return str(e)
    return "unreachable"


class Client:
    def __init__(self) -> None:
        self._http: httpx.AsyncClient | None = None
        self.state: dict[str, SeatState] = {}
        self.no_slots: set[str] = set()    # seats whose server has no /slots (not llama.cpp): never asked again
        self.aborted: dict[str, float] = {}  # seat id -> when one of OUR streams was last cut off (cancelled, timed out)
        self.no_metrics: set[str] = set()  # seats with no Strata-style JSON /metrics: never asked again
        self.strata: set[str] = set()      # seats whose /metrics answered with an "engine" block (a Strata engine)
        self._metrics: dict[str, tuple[float, dict]] = {}   # seat id -> (monotonic when, the JSON): a 2 s cache
        self.skipped_lines = 0                    # stream lines that were not data chunks and were skipped
        self.no_gate: set[str] = set()            # seat addresses with no /gate/where (no gate in front)
        self.read_timeout = 600.0                 # a running request this long without a byte has hung
        self.line_poll = 5.0                      # waiting for the first byte: how often the gate is asked if we still wait in line
        # per gate session: the pool's own count of seconds that session has run on a card (header X-Autogod-Working-S,
        # -1 until a seat sends it) and, until it does, the wall time of its requests once the seat answered
        self.working: dict[str, list[float]] = {}
        # per gate session: the card that answered its last request (header X-Autogod-Card). "" = the seat sent no
        # card (no pool in front of it); absent = nothing asked yet.
        self.cards: dict[str, str] = {}
        # per gate session: where its request is now, for the job tool. "since" = monotonic when it began waiting in
        # line (0 = not waiting), "line_s" = seconds spent in line before that, "req" = a request is open.
        self.lines: dict[str, dict] = {}
        # a seat that starts its own server (start_command) says so in the chat here; the agent sets it to its notice
        self.notice = None

    def _ln(self, session: str) -> dict:
        return self.lines.setdefault(session, {"since": 0.0, "line_s": 0.0, "req": False, "place": 0, "eta": 0.0,
                                               "card": "", "seat": ""})

    def _line_note(self, session: str, w: dict | None, t_req: float, seat: Seat) -> None:
        """One /gate/where answer for a request that still waits for its first byte."""
        d = self._ln(session)
        d["seat"] = seat.label if hasattr(seat, "label") else seat.id
        if w is not None and w.get("state") == "waiting":
            if not d["since"]:
                d["since"] = t_req
            d["place"], d["eta"], d["card"] = int(w.get("ahead") or 0), float(w.get("eta_s") or 0), str(w.get("card") or "")
        else:
            self._line_close(session)

    def _line_close(self, session: str) -> None:
        d = self.lines.get(session)
        if d and d["since"]:
            d["line_s"] += max(0.0, time.monotonic() - d["since"])
            d["since"] = 0.0

    def line_info(self, session: str) -> dict | None:
        """{"state": "waiting" | "writing" | "tool", "place", "eta_s", "now_s" (this wait so far), "line_s" (all time in
        line), "card", "seat"} for a gate session, or None when it never asked the pool."""
        d = self.lines.get(session)
        if d is None:
            return None
        now = time.monotonic()
        cur = now - d["since"] if d["since"] else 0.0
        return {"state": "waiting" if d["since"] else ("writing" if d["req"] else "tool"), "place": d["place"],
                "eta_s": d["eta"], "now_s": cur, "line_s": d["line_s"] + cur, "card": d["card"], "seat": d["seat"]}

    def card_of(self, session: str) -> str | None:
        """Name of the card that answered this session's last request; "" when no card was named; None before any."""
        return self.cards.get(session)

    def working_secs(self, session: str) -> float:
        """Seconds a gate session has actually been worked on: the seat's own figure when it sends one, else the
        summed wall time of its model requests (not tool time, not time spent waiting for a slot)."""
        w = self.working.get(session)
        return 0.0 if not w else (w[0] if w[0] >= 0 else w[1])

    async def gate_where(self, seat: Seat, session: str) -> dict | None:
        """Where this session's turn is at the gate in front of the seat: {"state": "waiting", "ahead": n,
        "eta_s": s} / {"state": "running", "phase": "loading" | "answering" | "saving"} / {"state": "none"}.
        None when the seat has no gate (its address answers 404 there: remembered per address, so a seat on its
        address answers again once it has a gate) or does not answer within a second."""
        if seat.url in self.no_gate:
            return None
        import httpx
        try:
            r = await self.http().get(seat.root + "/gate/where", params={"session": session[:120]},
                                      headers=self._headers(seat), timeout=1.0)
        except httpx.TimeoutException:               # a busy card: only its place in the line isn't known this time
            log.debug("gate/where: no answer within a second")
            return None
        except Exception as e:
            log.warning("gate/where failed: %s", _why(e))
            return None
        if r.status_code != 200:
            if r.status_code in (404, 405, 501):
                self.no_gate.add(seat.url)
            return None
        try:
            d = r.json()
        except ValueError:
            return None
        return d if isinstance(d, dict) and d.get("state") else None

    async def gate_forget(self, seat: Seat, session: str) -> None:
        """An incognito chat closed: tell the pool to drop it. Best effort, 2 s, any failure is ignored."""
        if seat.url in self.no_gate:
            return
        try:
            await self.http().post(seat.root + "/pool/forget", json={"session": session[:120]},
                                   headers=self._headers(seat), timeout=2.0)
        except Exception as e:
            log.warning("pool/forget failed: %s", _why(e))

    async def pool_priority(self, seat: Seat, session: str, priority: str) -> None:
        """A subagent's priority changed: the pool re-ranks its request waiting in line now (the next one carries the
        new X-Autogod-Priority anyway). A server that is not the pool ignores it; any failure is ignored."""
        try:
            await self.http().post(seat.root + "/pool/priority", json={"priority": priority},
                                   headers={**self._headers(seat), "X-Autogod-Session": session[:120]}, timeout=2.0)
        except Exception as e:
            log.warning("pool/priority failed: %s", _why(e))

    async def card_up(self, seat: Seat, card: str) -> bool | None:
        """Is this pool card up right now (GET /pool/status on the pool's own host, 3 s)? None = cannot tell (not the
        pool, no answer): the caller goes ahead and lets the first request say."""
        from urllib.parse import urlparse
        u = urlparse(seat.url)
        try:
            r = await self.http().get(f"{u.scheme}://{u.netloc}/pool/status", headers=self._headers(seat), timeout=3.0)
            if r.status_code != 200:
                log.warning("pool/status answered %s", r.status_code)
                return None
            cards = [c for c in r.json().get("cards") or [] if isinstance(c, dict)]
            for c in cards:
                if str(c.get("name")) == card:
                    return bool(c.get("up"))
            group = [c for c in cards if str(c.get("box")) == card]   # a card group's name (/card/saturn/) is its box, not a card
            if group:
                return any(bool(c.get("up")) for c in group)
        except Exception as e:
            log.warning("pool/status failed: %s", _why(e))
        return None

    async def pool_release(self, seat: Seat, session: str) -> None:
        """Tell the pool this agent's tool is slow: the card it holds for the agent's next step goes to whoever waits.
        Only for a session a pool card answered (X-Autogod-Card); anything else, or no answer, is ignored."""
        if not self.cards.get(session):
            return
        try:
            await self.http().post(seat.root + "/pool/release", headers={**self._headers(seat), "X-Autogod-Session": session[:120]},
                                   timeout=2.0)
        except Exception as e:
            log.warning("pool/release failed: %s", _why(e))

    @staticmethod
    def _gate_headers(payload: dict) -> tuple[dict, dict]:
        """payload without its private "_gate" note, and that note as headers for the gate: whose session this is
        and what kind of request (turn, agent, side). A server that is not the gate ignores them."""
        g = payload.get("_gate")
        if not isinstance(g, dict):
            return payload, {}
        body = {k: v for k, v in payload.items() if k != "_gate"}
        h = {}
        if g.get("session"):
            h["X-Autogod-Session"] = str(g["session"])[:120]
        if g.get("class"):
            h["X-Autogod-Class"] = str(g["class"])
        if g.get("incognito"):   # the pool keeps this session in RAM only: no saved copy, nothing in its state file
            h["X-Autogod-Incognito"] = "1"
        if g.get("class") == "agent":
            h["X-Autogod-Releases"] = "1"      # a slow tool sends POST /pool/release (Agent._release_if_slow)
            h["X-Autogod-Priority"] = str(g.get("priority") or "normal")   # high / normal / low among agents
        return body, h

    def http(self) -> httpx.AsyncClient:
        if self._http is None:
            import httpx
            self._http = httpx.AsyncClient(
                trust_env=False,
                timeout=httpx.Timeout(connect=4.0, read=600.0, write=30.0, pool=10.0),
                limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=300),
                headers={"User-Agent": "autogod-code"},
            )
        return self._http

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    def _headers(self, seat: Seat, key: str | None = None) -> dict:
        if key:   # a key typed in /settings that isn't saved yet
            return {"Authorization": "Bearer " + key.strip()}
        if seat.api_key_file:
            p = expand(seat.api_key_file)
            try:
                return {"Authorization": "Bearer " + p.read_text().strip()}
            except (OSError, ValueError) as e:
                raise RuntimeError(f"seat {seat.id}: can't read its key file {p}: {e}") from e
        return {}

    async def probe(self, seat: Seat, key: str | None = None) -> SeatState:
        """GET /v1/models and /props. Never sends anything that could load a model."""
        if seat.error:
            st = SeatState("REFUSED", note=seat.error, checked=time.time())
            self.state[seat.id] = st
            return st
        if seat.provider != "local":
            return await self._probe_engine(seat)
        st = SeatState(checked=time.time())
        try:
            h = self._headers(seat, key)
            r = await self.http().get(seat.url + "/models", headers=h, timeout=3.0)
            r.raise_for_status()
            listed = r.json().get("data") or [{}]
            ids = tuple(str(d.get("id")) for d in listed if isinstance(d, dict) and d.get("id"))
            data = first_chat_model(listed)
            if seat.model:              # config names one of several (Ollama, LM Studio): ask for that one
                data = next((d for d in listed if d.get("id") in (seat.model, seat.model + ":latest")), None)
                if data is None:
                    raise RuntimeError(f"the server has no model named {seat.model} (seats.{seat.id}.model)")
            st.model = data.get("id", "")
            if not st.model:
                raise RuntimeError("the server's model list has no model id")
            st.n_ctx = int((data.get("meta") or {}).get("n_ctx") or (data.get("meta") or {}).get("n_ctx_train") or 0)
            status_info = data.get("status")
            loaded = status_info.get("value") if isinstance(status_info, dict) else None
            got_props = False
            no_props = False             # the server said it has no /props at all (404): not llama.cpp
            sleeping = False
            try:
                p = await self.http().get(seat.root + "/props", headers=h, timeout=3.0)
                if p.status_code == 200:
                    got_props = True
                    pj = p.json()
                    st.n_ctx = int((pj.get("default_generation_settings") or {}).get("n_ctx") or st.n_ctx)
                    sleeping = bool(pj.get("is_sleeping"))
                elif p.status_code == 404:     # not llama.cpp (Ollama, vLLM...): nothing to warn about
                    no_props = True
                else:
                    log.warning("%s/props answered %s", seat.root, p.status_code)
            except Exception as e:
                log.warning("%s/props failed: %s", seat.root, _why(e))
            # Not llama.cpp (Ollama, vLLM, LM Studio...): /props is a 404, no load status, no meta, so nothing says it
            # is asleep. Such a server loads on demand by its own design; calling it DOWN made every one unusable.
            # A /props that failed any other way (timeout, 500) still means "can't tell", which stays DOWN.
            other_server = no_props and loaded is None and "meta" not in data
            if other_server:
                st.listed = ids
            if other_server and not st.n_ctx:
                st.n_ctx = await self._ollama_window(seat, h, st.model)
            st.n_ctx = st.n_ctx or seat.context
            if other_server:
                st.status = "UP"
            elif loaded != "loaded" and (loaded is not None or not got_props or sleeping):
                st.asleep = True
                # A seat that may not be woken is simply DOWN: a request would load a model on that GPU.
                st.status = "ASLEEP" if seat.may_wake else "DOWN"
                st.note = "model not loaded" + ("; the first message wakes it" if seat.may_wake else "; won't wake it")
            elif sleeping:
                st.asleep = True
                st.status = "ASLEEP" if seat.may_wake else "DOWN"
                st.note = "model not loaded" + ("; the first message wakes it" if seat.may_wake else "; won't wake it")
            else:
                st.status = "UP"
        except Exception as e:
            st.status = "DOWN"
            st.note = _why(e)
            if seat.start_command:       # off is its normal state: the first message starts it (starter.py)
                st.status, st.asleep = "ASLEEP", True
                st.note = "starting" if STARTER.ours(seat.id) else "not running; the first message starts it"
            resp = getattr(e, "response", None)
            if resp is not None and resp.status_code == 503 and card_down_text(resp.content):
                st.card_down = st.note
        self.state[seat.id] = st
        return st

    async def _ollama_window(self, seat: Seat, h: dict, model: str) -> int:
        """Ollama's /api/ps: the window it really loaded the model with (its OpenAI side never says). 0 when this is
        not Ollama, or the model is not loaded yet. Read-only: it never loads anything."""
        try:
            r = await self.http().get(seat.root + "/api/ps", headers=h, timeout=2.0)
            if r.status_code != 200:
                return 0
            for m in r.json().get("models") or []:
                if model and model in (m.get("name"), m.get("model")):
                    return int(m.get("context_length") or 0)
        except Exception:       # noqa: BLE001 - not Ollama, or no answer: the window stays unknown
            pass
        return 0

    async def _ollama_json(self, seat: Seat, path: str, body: dict | None = None, timeout: float = 3.0) -> dict | None:
        """GET (or POST body to) one of Ollama's own /api routes; None when it is not Ollama or does not answer."""
        try:
            h = self._headers(seat)
            if body is None:
                r = await self.http().get(seat.root + path, headers=h, timeout=timeout)
            else:
                r = await self.http().post(seat.root + path, headers=h, json=body, timeout=timeout)
            j = r.json() if r.status_code == 200 else None
            return j if isinstance(j, dict) else None
        except Exception:       # noqa: BLE001 - not Ollama, or no answer
            return None

    async def server_models(self, seat: Seat) -> list[ServerModel]:
        """Every model the seat's server lists (GET /v1/models), for /model. On Ollama also its size (/api/tags), its
        longest window, whether it is embedding-only (/api/show), and the window it runs with now (/api/ps, or num_ctx
        in its Modelfile). All read-only: nothing here loads a model. [] when the server does not answer."""
        try:
            r = await self.http().get(seat.url + "/models", headers=self._headers(seat), timeout=3.0)
            r.raise_for_status()
            data = [d for d in (r.json().get("data") or []) if isinstance(d, dict) and d.get("id")]
        except Exception:       # noqa: BLE001 - the picker shows the seat's own state line instead
            return []
        out = []
        for d in data:
            meta = d.get("meta") if isinstance(d.get("meta"), dict) else {}
            mx = d.get("max_model_len") or d.get("context_length") or d.get("max_context_length") or meta.get("n_ctx_train")
            out.append(ServerModel(str(d["id"]), ctx_max=int(mx) if str(mx or "").isdigit() else 0,
                                   embedding=is_embedding(d["id"])))
        tags = await self._ollama_json(seat, "/api/tags")
        if tags is None:            # not Ollama: the OpenAI list is all there is
            return out
        by = {m.get("name") or m.get("model"): m for m in tags.get("models") or [] if isinstance(m, dict)}
        ps = await self._ollama_json(seat, "/api/ps") or {}
        loaded = {m.get("name") or m.get("model"): int(m.get("context_length") or 0)
                  for m in ps.get("models") or [] if isinstance(m, dict)}

        async def detail(m: ServerModel) -> None:
            t = by.get(m.id) or by.get(m.id + ":latest") or {}
            m.size = int(t.get("size") or 0)
            m.params = str((t.get("details") or {}).get("parameter_size") or "")
            show = await self._ollama_json(seat, "/api/show", {"model": m.id})
            if show:
                info = show.get("model_info") or {}
                m.ctx_max = next((int(v) for k, v in info.items() if k.endswith(".context_length")
                                  and str(v).isdigit()), m.ctx_max)
                m.embedding = is_embedding(m.id, show.get("capabilities"))
                m.window = _num_ctx(show.get("parameters"))
            m.window = loaded.get(m.id) or loaded.get(m.id + ":latest") or m.window

        await asyncio.gather(*(detail(m) for m in out))
        return out

    async def window_ahead(self, seat: Seat, model: str) -> int:
        """The window an Ollama seat will run `model` with, found BEFORE the first chat request, so a too-small one is
        said up front (the first-run test lost half its prompt to a stock 4,096 window, and the warning came one request
        late). In order: the loaded model's window (/api/ps); num_ctx from its Modelfile (/api/show); else load it now
        with Ollama's documented empty /api/generate (no prompt, no tokens made) and read /api/ps again. The first message
        would load it anyway, so this only moves that wait earlier. 0 when it is not Ollama or nothing answers."""
        ps = await self._ollama_json(seat, "/api/ps")
        if ps is None or not model:
            return 0                # not Ollama (llama.cpp, Strata, vLLM...): never sent anything that loads
        if n := await self._ollama_window(seat, self._headers(seat), model):
            return n
        show = await self._ollama_json(seat, "/api/show", {"model": model})
        if show and (n := _num_ctx(show.get("parameters"))):
            return n
        if await self._ollama_json(seat, "/api/generate", {"model": model, "stream": False}, timeout=180.0) is None:
            return 0
        return await self._ollama_window(seat, self._headers(seat), model)

    async def test(self, seat: Seat, key: str | None = None) -> tuple[str, str]:
        """The /settings Test button: ("ok" | "asleep" | "bad", one plain sentence saying exactly what happened).
        Same read-only GETs as probe, so testing a server never loads a model on it."""
        import httpx
        from urllib.parse import urlparse

        def fail(note: str, text: str, status: str = "DOWN") -> tuple[str, str]:
            self.state[seat.id] = SeatState(status, note=note, checked=time.time())   # the row shows why too
            return "bad", text

        if seat.error:
            return fail("refused", "Refused. This isn't a local or Tailscale address. "
                                   "Turn on 'Allow internet addresses' to use it.", "REFUSED")
        u = urlparse(seat.url)
        where = f"{u.hostname}:{u.port}" if u.port else str(u.hostname)
        try:
            r = await self.http().get(seat.url + "/models", headers=self._headers(seat, key), timeout=4.0)
        except httpx.HTTPError as e:
            why = _why(e)
            return fail(why, {
                "timed out": f"Can't reach it. {where} didn't answer within 4 seconds (wrong address, or the machine is off).",
                "connection refused": f"Can't reach it. Connection refused at {where}: nothing is listening on that port.",
                "unknown host": f"Can't find a machine called {u.hostname}. Check the spelling, or that Tailscale is on.",
            }.get(why, f"Can't reach it ({type(e).__name__}). Is that an http server?"))
        if r.status_code == 503 and (down := card_down_text(r.content)):
            return fail("card down", down)
        if r.status_code in (401, 403):
            return fail("wrong key", f"Wrong key. The server answered {r.status_code}: it wants an API key, "
                                     "or the one you gave isn't right.")
        try:
            body = r.json() if r.status_code == 200 else None
            data = body.get("data") if isinstance(body, dict) else None
        except ValueError:
            data = None
        if not isinstance(data, list):
            return fail("not an OpenAI server", f"Reached something at {where}, but it isn't an OpenAI-compatible "
                        f"server (HTTP {r.status_code} for /v1/models). Check the port, and that the address ends in /v1.")
        st = await self.probe(seat, key)
        if st.asleep:
            if seat.may_wake:
                return "asleep", "Asleep. No model is loaded; your first message will load one."
            return "asleep", "Asleep. No model is loaded, and 'May wake a sleeping server' is off, so it won't be woken."
        if not st.up:
            return "bad", f"Can't reach it. {st.note or 'unreachable'}."
        return "ok", f"UP · {st.model or 'unknown model'} · {ctx_label(st.n_ctx)} context"

    async def busy(self, seat: Seat) -> bool:
        """True when every slot of a llama.cpp seat is already working (another client got there first), so a request
        sent now waits its turn. Asked right before sending: afterwards the slot would be our own. False when it can't
        tell (no /slots, or no answer within 1.5 s). Also False for 30 s after we cut off a request of our own (the
        tl;dr / guess / title when they send or types): llama.cpp keeps the slot until that request finishes its prompt,
        which looked like somebody else using the seat."""
        if seat.id in self.no_slots or time.monotonic() - self.aborted.get(seat.id, -1e9) < 30:
            return False
        try:
            r = await self.http().get(seat.root + "/slots", headers=self._headers(seat), timeout=1.5)
            if r.status_code in (404, 501):
                self.no_slots.add(seat.id)
                return False
            slots = r.json() if r.status_code == 200 else []
            return bool(slots) and isinstance(slots, list) and all(isinstance(x, dict) and x.get("is_processing")
                                                                     for x in slots)
        except Exception:
            return False

    async def metrics(self, seat: Seat) -> dict | None:
        """Strata's GET /metrics (at the root, not /v1): {"engine": {...}, "live": {"state": ...}, "requests": [newest
        first, each with prompt_tokens, output_tokens, time]}. None when the seat has no such thing (llama.cpp answers
        404/501 or Prometheus text): the seat is remembered and never asked again, like no_slots. None on a slow or
        failed answer too, without remembering. Kept 2 s, so the side requests that fire together after a reply ask
        once."""
        if seat.id in self.no_metrics:
            return None
        hit = self._metrics.get(seat.id)
        if hit and time.monotonic() - hit[0] < 2.0:
            return hit[1]
        try:
            r = await self.http().get(seat.root + "/metrics", headers=self._headers(seat), timeout=1.5)
        except Exception as e:
            log.warning("metrics failed: %s", _why(e))
            return None
        try:
            m = r.json() if r.status_code == 200 else None
        except ValueError:
            m = None
        if not isinstance(m, dict) or not isinstance(m.get("live"), dict) or not isinstance(m.get("requests"), list):
            if r.status_code < 500 or r.status_code == 501:
                self.no_metrics.add(seat.id)      # answered, but not with Strata's JSON: it never will
            return None
        if isinstance(m.get("engine"), dict):
            self.strata.add(seat.id)
        self._metrics[seat.id] = (time.monotonic(), m)
        return m

    async def _probe_engine(self, seat: Seat) -> SeatState:
        """A Claude, Codex or Gemini model: no server to ask. Is its CLI installed and logged in (catalog.detect, in a
        thread, cached)? The note reads "<word>. <how to fix it>"."""
        det = await asyncio.to_thread(catalog.detect_cached, seat.provider)
        st = SeatState("UP", model=seat.model, checked=time.time()) if det.state == "ready"             else SeatState("DOWN", note=det.note, checked=time.time())
        self.state[seat.id] = st
        return st

    def usable(self, seat: Seat, st: SeatState, wake_ok: bool = False) -> bool:
        return st.up or (st.asleep and (seat.may_wake or wake_ok))

    async def stream(self, seat: Seat, payload: dict) -> AsyncIterator[dict]:
        """_stream, after starting the seat's own server if it has a start_command and nothing answers (starter.py)."""
        if seat.start_command and seat.provider == "local":
            try:
                await STARTER.ensure(seat, self.probe, self.notice)
            except StartFailed as e:
                raise SeatDown(str(e)) from e
            STARTER.begin(seat.id)
            try:
                async with aclosing(self._stream(seat, payload)) as s:
                    async for ch in s:
                        yield ch
            finally:
                STARTER.end(seat.id)
            return
        async with aclosing(self._stream(seat, payload)) as s:
            async for ch in s:
                yield ch

    async def _stream(self, seat: Seat, payload: dict) -> AsyncIterator[dict]:
        """Yield parsed SSE chunks from /chat/completions. An agent-class request the pool kicked off its card for a
        human is sent again (3 times, after 2 s, 4 s, 8 s); its chunks are held until one try finishes, so a kicked
        try's half answer never reaches the caller. Turns and side requests are never retried."""
        if seat.provider != "local":
            # the CLI runners (engines/) take over here; until they are wired in, say so instead of calling url ""
            raise SeatDown(f"{seat.label} runs through the {seat.provider} CLI, and its runner is not connected to chat turns "
                           "yet. Switch back to a local brain (shift+tab).")
        g = payload.get("_gate")
        if not (isinstance(g, dict) and g.get("class") == "agent"):
            async with aclosing(self._stream_seat(seat, payload)) as stream:
                async for ch in stream:
                    yield ch
            return
        for n in range(len(PREEMPT_WAITS) + 1):
            try:
                held = [ch async for ch in self._stream_seat(seat, payload)]
            except Preempted as e:
                if n == len(PREEMPT_WAITS):
                    raise
                log.warning("agent request %s kicked for a human turn (%s); retry %d of %d in %.0f s",
                            g.get("session", ""), e, n + 1, len(PREEMPT_WAITS), PREEMPT_WAITS[n])
                await asyncio.sleep(PREEMPT_WAITS[n])
                continue
            for ch in held:
                yield ch
            return

    async def _stream_seat(self, seat: Seat, payload: dict) -> AsyncIterator[dict]:
        payload, gh = self._gate_headers(payload)
        h = {"Content-Type": "application/json", **self._headers(seat), **gh}
        finished = False
        try:
            async with aclosing(self._stream_once(seat, payload, h)) as stream:
                async for ch in stream:
                    yield ch
            finished = True
        except RuntimeError:
            finished = True                                # the server answered with an error: not cut off by us
            raise
        finally:
            if not finished:
                self.aborted[seat.id] = time.monotonic()

    @asynccontextmanager
    async def _open(self, seat: Seat, sid: str, h: dict, payload: dict):
        """The streaming POST to the seat. httpx's read timeout is off for it: a pool says nothing while the request
        waits in line (can be many minutes), so the hang clock is ours and does not run while the gate says we
        are waiting. A request that is running on a card (or a seat with no gate) and sends nothing for
        read_timeout fails as a read timeout."""
        import httpx
        ctx = self.http().stream("POST", seat.url + "/chat/completions", headers=h,
                                 content=json.dumps(payload, ensure_ascii=False),
                                 timeout=httpx.Timeout(connect=4.0, read=None, write=30.0, pool=10.0))
        task = asyncio.ensure_future(ctx.__aenter__())
        quiet = t_req = time.monotonic()               # last time the request was heard from or was waiting in line
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=min(self.line_poll, self.read_timeout))
                if task.done():
                    break
                w = await self.gate_where(seat, sid)
                self._line_note(sid, w, t_req, seat)
                if w is not None and w.get("state") == "waiting":
                    quiet = time.monotonic()
                elif time.monotonic() - quiet >= self.read_timeout:
                    raise httpx.ReadTimeout(f"no answer from a running request for {self.read_timeout:.0f} s")
            r = task.result()
        except BaseException:
            task.cancel()
            self._line_close(sid)
            raise
        self._line_close(sid)
        try:
            yield r
        finally:
            await ctx.__aexit__(None, None, None)

    async def _stream_once(self, seat: Seat, payload: dict, h: dict) -> AsyncIterator[dict]:
        """One POST to seat.url; yields parsed SSE chunks. Errors or an unfinished stream: RuntimeError."""
        # the fallback clock: the whole request, send to last chunk. A seat that can park us in line says how long we
        # really ran (X-Autogod-Working-S), and that figure wins; one without a line has no wait to leave out.
        t0, w = time.monotonic(), self.working.setdefault(h.get("X-Autogod-Session", ""), [-1.0, 0.0])
        sid = h.get("X-Autogod-Session", "")
        self._ln(sid)["req"] = True
        try:
            async for ch in self._stream_open(seat, payload, h, sid, t0, w):
                yield ch
        finally:
            self._line_close(sid)
            self._ln(sid)["req"] = False

    async def _stream_open(self, seat: Seat, payload: dict, h: dict, sid: str, t0: float, w: list) -> AsyncIterator[dict]:
        import httpx
        async with self._open(seat, sid, h, payload) as r:
            try:
                w[0] = float(int(r.headers["x-autogod-working-s"]))
            except (KeyError, ValueError):
                pass
            self.cards[h.get("X-Autogod-Session", "")] = r.headers.get("x-autogod-card", "").strip()
            try:
                if r.status_code != 200:
                    body = (await r.aread()).decode("utf-8", "replace")[:500]
                    if r.status_code == 503 and r.headers.get("x-autogod-preempted"):
                        raise Preempted(f"HTTP 503: {body}")
                    if r.status_code == 503 and (down := card_down_text(body)):
                        raise CardDown(down)
                    raise RuntimeError(f"HTTP {r.status_code}: {body}")
                finished = False
                lines = r.aiter_lines()
                while True:
                    try:
                        line = await asyncio.wait_for(lines.__anext__(), self.read_timeout)
                    except StopAsyncIteration:
                        break
                    except asyncio.TimeoutError:
                        raise httpx.ReadTimeout(f"no bytes from a running request for {self.read_timeout:.0f} s") from None
                    if not line.startswith("data:"):
                        continue
                    d = line[5:].strip()
                    if d == "[DONE]":
                        return
                    try:
                        ch = json.loads(d)
                    except json.JSONDecodeError as e:
                        if not d.startswith("{"):
                            self.skipped_lines += 1       # keep-alive chatter, not a data chunk
                            log.warning("stream line skipped (not JSON): %r", d[:60])
                            continue
                        raise RuntimeError(f"Stream error: a data chunk could not be read ({e}): {d[:80]!r}") from e
                    err = ch.get("error") if isinstance(ch, dict) else None
                    if isinstance(err, dict) and err.get("type") == "preempted":
                        raise Preempted("preempted mid-answer")
                    if err is not None:
                        raise RuntimeError(f"Stream error: {err}")
                    if any(c.get("finish_reason") for c in ch.get("choices") or []):
                        finished = True
                    yield ch
                if not finished:
                    raise RuntimeError("Incomplete stream: ended without a finish reason or [DONE].")
            finally:
                w[1] += time.monotonic() - t0

    async def complete(self, seat: Seat, payload: dict) -> tuple[str, dict]:
        """Non-interactive helper (used by /compact): stream and collect the answer text."""
        text, last, fin = [], {}, ""
        async for ch in self.stream(seat, payload):
            for c in ch.get("choices") or []:
                t = (c.get("delta") or {}).get("content")
                if t:
                    text.append(t)
                fin = c.get("finish_reason") or fin
            if ch.get("timings") or ch.get("usage"):
                last = ch
        return "".join(text), {**last, "finish_reason": fin}      # "length" = the reply budget ran out (thinking counts)

