"""The admin socket: the person's operations (ADR-001 "Human operations").

`admin.sock` next to the session socket, 0600, same-user peers only. One request per
connection, as a JSON line `{"op": ..., ...}`. Most answer one line, `{"ok": true, ...}`
or `{"ok": false, "error": ..., "fix": ...}`. A pairing streams `{"step": ...}` lines
(docs/protocol.md "Local: admin socket"), and takes `{"answer": true|false}` from the
client once it has shown the code.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from .local import MAX_LINE, MAX_SOCKET_PATH, SocketPathTooLongError, encode, read_object
from .peercred import same_user
from .registry import ProtocolError

log = logging.getLogger(__name__)

Reply = Callable[[dict[str, Any]], None]
Handler = Callable[[dict[str, Any], Reply, asyncio.StreamReader], Awaitable[dict[str, Any] | None]]


class AdminError(Exception):
    def __init__(self, error: str, fix: str = "") -> None:
        super().__init__(error)
        self.fix = fix


class AdminServer:
    def __init__(self, path: Path, handlers: dict[str, Handler]) -> None:
        self.path = path
        self.handlers = handlers
        self._server: asyncio.Server | None = None

    async def start(self) -> None:
        if len(os.fsencode(self.path)) > MAX_SOCKET_PATH:
            raise SocketPathTooLongError(f"{self.path} is too long for a Unix socket")
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()
        old = os.umask(0o177)
        try:
            self._server = await asyncio.start_unix_server(
                self._handle, path=str(self.path), limit=MAX_LINE
            )
        finally:
            os.umask(old)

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
            writer.close()
            return

        def reply(msg: dict[str, Any]) -> None:
            if not writer.is_closing():
                writer.write(encode(msg))

        request: dict[str, Any] | None = None
        try:
            request = await read_object(reader)
            if request is None:
                return
            handler = self.handlers.get(str(request.get("op")))
            if handler is None:
                reply({"ok": False, "error": f"unknown op {request.get('op')!r}"})
                return
            result = await handler(request, reply, reader)
            if result is not None:
                reply({"ok": True, **result})
        except AdminError as e:
            reply({"ok": False, "error": str(e), "fix": e.fix})
        except ProtocolError as e:
            reply({"ok": False, "error": str(e)})
        except Exception as e:
            log.exception("admin: %s failed", request.get("op") if request else "request")
            reply({"ok": False, "error": f"{type(e).__name__}: {e}"})
        finally:
            with contextlib.suppress(ConnectionError):
                await writer.drain()
            writer.close()
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()
