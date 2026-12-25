"""A WebSocket server for one kind of caller: a browser add-on on this computer. Standard library only."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import struct

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MOST = 32 << 20                  # bytes in one message


class Closed(Exception):
    pass


class Socket:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, origin: str):
        self.reader, self.writer, self.origin = reader, writer, origin

    async def _frame(self) -> tuple[bool, int, bytes]:
        a, b = await self.reader.readexactly(2)
        n = b & 127
        if n == 126:
            n = struct.unpack(">H", await self.reader.readexactly(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", await self.reader.readexactly(8))[0]
        if n > MOST or not b & 128:                   # a browser always masks what it sends
            raise Closed("not a browser's message")
        mask = await self.reader.readexactly(4)
        data = await self.reader.readexactly(n)
        if n:
            long = (mask * (n // 4 + 1))[:n]
            data = (int.from_bytes(data, "big") ^ int.from_bytes(long, "big")).to_bytes(n, "big")
        return bool(a & 128), a & 15, data

    async def receive(self) -> str:
        """The next message. Raises Closed when the other side is gone."""
        parts, size = [], 0
        try:
            while True:
                last, kind, data = await self._frame()
                if kind == 8:
                    raise Closed("closed")
                if kind == 9:
                    self._send(10, data)
                    continue
                if kind == 10:
                    continue
                parts.append(data)
                size += len(data)
                if size > MOST:
                    raise Closed("too long")
                if last:
                    return b"".join(parts).decode("utf-8")
        except (asyncio.IncompleteReadError, ConnectionError, UnicodeDecodeError) as e:
            raise Closed(type(e).__name__) from None

    def _send(self, kind: int, data: bytes) -> None:
        n = len(data)
        head = bytes([128 | kind]) + (bytes([n]) if n < 126 else b"\x7e" + struct.pack(">H", n) if n < 65536 else b"\x7f" + struct.pack(">Q", n))
        self.writer.write(head + data)

    async def send(self, text: str) -> None:
        try:
            self._send(1, text.encode("utf-8"))
            await self.writer.drain()
        except (ConnectionError, RuntimeError) as e:
            raise Closed(type(e).__name__) from None

    def close(self) -> None:
        try:
            self._send(8, b"")
            self.writer.close()
        except (ConnectionError, RuntimeError):
            pass


async def serve(handler, port: int, allow) -> asyncio.Server:
    """Listen on this computer only. allow(origin) says who may connect: a web page always sends its own address there."""
    async def one(reader, writer):
        try:
            head = (await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)).decode("latin-1").split("\r\n")
            said = {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in head[1:]) if k}
            origin, key = said.get("origin", ""), said.get("sec-websocket-key", "")
            if not key or said.get("upgrade", "").lower() != "websocket" or not allow(origin) or not said.get("host", "").startswith("127.0.0.1:"):
                writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                await writer.drain()
                return
            answer = base64.b64encode(hashlib.sha1((key + _GUID).encode()).digest()).decode()
            writer.write(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {answer}\r\n\r\n".encode())
            await writer.drain()
            await handler(Socket(reader, writer, origin))
        except (Closed, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            pass
        finally:
            writer.close()
    return await asyncio.start_server(one, "127.0.0.1", port, limit=1 << 20, reuse_address=os.name == "posix")
