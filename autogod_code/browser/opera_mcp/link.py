"""The program's side of the link to the browser add-on. Runs in a thread of its own; call() can be used from anywhere."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
from pathlib import Path

from . import ws

PORTS = range(11571, 11577)          # the add-on looks on these: one for each program that is up
PING = 20.0                          # seconds. The browser puts an add-on to sleep that hears nothing for 30


def key_file() -> Path:
    return Path(os.environ.get("OPERA_MCP_HOME") or Path.home() / ".opera-mcp") / "key"


def read_key() -> str:
    try:
        return key_file().read_text().strip()
    except OSError:
        return ""


def proof(key: str, who: str, nonce: str) -> str:
    return hmac.new(key.encode(), f"{who}:{nonce}".encode(), hashlib.sha256).hexdigest()


class NoBrowser(RuntimeError):
    pass


class Link:
    def __init__(self, key: str = "", ports=PORTS):
        self.key, self.ports, self.port = key or read_key(), ports, 0
        self.sock: ws.Socket | None = None
        self.browser = ""
        self.up = threading.Event()
        self._asked: dict[int, asyncio.Future] = {}
        self._n = 0
        self._ready = threading.Event()
        self.loop = asyncio.new_event_loop()
        if len(self.key) >= 32:                       # no key, no link: nothing listens
            threading.Thread(target=self._main, daemon=True, name="opera-link").start()
            self._ready.wait(5)

    @property
    def connected(self) -> bool:
        return self.up.is_set()

    def _main(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._listen())
        self._ready.set()
        if self.port:
            self.loop.run_forever()

    async def _listen(self) -> None:
        for p in self.ports:
            try:
                self.server = await ws.serve(self._one, p, lambda origin: origin.startswith("chrome-extension://"))
                self.port = p
                return
            except OSError:
                continue                              # another program of their has that one
        print("opera-mcp: every port is taken", file=sys.stderr)

    async def _one(self, sock: ws.Socket) -> None:
        hello = json.loads(await asyncio.wait_for(sock.receive(), 5))
        nonce = secrets.token_hex(24)
        await sock.send(json.dumps({"proof": proof(self.key, f"program:{self.port}", str(hello.get("nonce"))), "nonce": nonce}))
        said = json.loads(await asyncio.wait_for(sock.receive(), 5))
        if not hmac.compare_digest(str(said.get("proof")), proof(self.key, f"addon:{self.port}", nonce)):
            sock.close()
            return
        old, self.sock = self.sock, sock
        if old is not None:
            old.close()
        self.browser = str(hello.get("browser") or "")
        self.up.set()
        ping = asyncio.ensure_future(self._ping(sock))
        try:
            while True:
                m = json.loads(await sock.receive())
                f = self._asked.pop(m.get("id"), None)
                if f is not None and not f.done():
                    f.set_result(m)
        except ValueError:
            pass
        finally:
            ping.cancel()
            if self.sock is sock:
                self.sock = None
                self.up.clear()
                for f in self._asked.values():
                    if not f.done():
                        f.set_exception(NoBrowser("the browser went away"))
                self._asked.clear()

    async def _ping(self, sock: ws.Socket) -> None:
        while True:
            await asyncio.sleep(PING)
            await sock.send('{"ping":1}')

    async def _call(self, do: str, args: dict, most: float):
        sock = self.sock
        if sock is None:
            raise NoBrowser("no browser is connected")
        self._n += 1
        n, f = self._n, self.loop.create_future()
        self._asked[n] = f
        try:
            await sock.send(json.dumps({"id": n, "do": do, "with": args}))
            m = await asyncio.wait_for(f, most)
        except asyncio.TimeoutError:
            raise RuntimeError(f"the browser took longer than {most:g} s") from None
        except ws.Closed:
            raise NoBrowser("the browser went away") from None
        finally:
            self._asked.pop(n, None)
        if "err" in m:
            raise RuntimeError(str(m["err"])[:400])
        return m.get("ok")

    def call(self, do: str, most: float = 20.0, wait: float = 0.0, **args):
        """What the add-on answers. wait: seconds to give a browser that isn't connected yet."""
        if wait and not self.up.is_set():
            self.up.wait(wait)
        if not self.up.is_set():
            raise NoBrowser("no browser is connected")
        t = time.monotonic()
        try:
            return asyncio.run_coroutine_threadsafe(self._call(do, args, most), self.loop).result(most + 2)
        except TimeoutError:
            raise RuntimeError(f"the browser took longer than {time.monotonic() - t:.0f} s") from None
