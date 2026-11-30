"""The session socket: one connection per Pi session (docs/protocol.md)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path
from typing import Any

from . import PROTO, __version__
from .peercred import same_user
from .registry import ProtocolError, Registry

log = logging.getLogger(__name__)

#: Longest line either side may send (docs/protocol.md).
MAX_LINE = 1024 * 1024
#: Time a new connection has to say hello and register.
HANDSHAKE_SECS = 10.0
#: Output buffered for a Pi that doesn't read; past it the connection is dropped.
MAX_PENDING_OUT = 8 * 1024 * 1024
#: sun_path holds 108 bytes on Linux and 104 on macOS, the terminating NUL included.
MAX_SOCKET_PATH = 103


class SocketPathTooLongError(OSError):
    """The runtime directory makes the socket path too long to bind."""


class StreamLink:
    """Writes JSON lines to one Pi process."""

    def __init__(self, writer: asyncio.StreamWriter) -> None:
        self._writer = writer

    def send(self, msg: dict[str, Any]) -> None:
        if self._writer.is_closing():
            return
        transport = self._writer.transport
        if transport.get_write_buffer_size() > MAX_PENDING_OUT:
            log.warning("session socket: peer not reading, closing")
            self._writer.close()
            return
        self._writer.write(encode(msg))


def encode(msg: dict[str, Any]) -> bytes:
    return json.dumps(msg, separators=(",", ":"), ensure_ascii=False).encode() + b"\n"


async def read_object(reader: asyncio.StreamReader) -> dict[str, Any] | None:
    """One JSON object, or None at end of stream. Raises ProtocolError on a bad line."""
    try:
        line = await reader.readuntil(b"\n")
    except asyncio.IncompleteReadError as e:
        if e.partial.strip():
            raise ProtocolError("truncated line") from None
        return None
    except asyncio.LimitOverrunError:
        raise ProtocolError("line too long") from None
    try:
        msg = json.loads(line)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ProtocolError("not JSON") from None
    if not isinstance(msg, dict):
        raise ProtocolError("expected an object")
    return msg


async def _read(reader: asyncio.StreamReader) -> dict[str, Any] | None:
    """One message, or None at end of stream. Raises ProtocolError on a bad line."""
    msg = await read_object(reader)
    if msg is not None and not isinstance(msg.get("t"), str):
        raise ProtocolError("expected an object with a string 't'")
    return msg


class SessionServer:
    def __init__(self, registry: Registry, path: Path, machine: str) -> None:
        self.registry = registry
        self.path = path
        self.machine = machine
        self._server: asyncio.Server | None = None

    async def start(self) -> None:
        if len(os.fsencode(self.path)) > MAX_SOCKET_PATH:
            raise SocketPathTooLongError(
                f"{self.path} is longer than a Unix socket path may be "
                f"({MAX_SOCKET_PATH} bytes); set PI_CONNECT_RUNTIME_DIR to a shorter directory"
            )
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()
        old_umask = os.umask(0o177)
        try:
            self._server = await asyncio.start_unix_server(
                self._handle, path=str(self.path), limit=MAX_LINE
            )
        finally:
            os.umask(old_umask)

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            # Connections stay open as long as Pi runs (or a pairing waits): end them,
            # or wait_closed() would wait for them.
            self._server.close_clients()
            await self._server.wait_closed()
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        sock = writer.get_extra_info("socket")
        if sock is None or not same_user(sock):
            log.warning("session socket: refused a connection from another user")
            writer.close()
            return
        link = StreamLink(writer)
        sid: str | None = None
        try:
            async with asyncio.timeout(HANDSHAKE_SECS):
                sid = await self._handshake(reader, link)
            if sid is None:
                return
            while (msg := await _read(reader)) is not None:
                self.registry.apply(sid, msg)
        except ProtocolError as e:
            log.warning("session socket: %s", e)
            link.send({"t": "error", "error": str(e)})
        except TimeoutError:
            log.warning("session socket: no hello and register within %ss", HANDSHAKE_SECS)
        except ConnectionError:
            pass
        finally:
            if sid is not None:
                self.registry.detach(sid, link)
            writer.close()
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()

    async def _handshake(self, reader: asyncio.StreamReader, link: StreamLink) -> str | None:
        hello = await _read(reader)
        if hello is None:
            return None
        if hello.get("t") != "hello":
            raise ProtocolError("expected hello")
        proto = hello.get("proto")
        if not isinstance(proto, int) or proto < 1:
            raise ProtocolError("hello: bad proto")
        link.send(
            {
                "t": "welcome",
                "proto": min(proto, PROTO),
                "daemon": __version__,
                "machine": self.machine,
                "update": proto > PROTO,
            }
        )
        register = await _read(reader)
        if register is None:
            return None
        if register.get("t") != "register":
            raise ProtocolError("expected register")
        return self.registry.register(link, register).id
