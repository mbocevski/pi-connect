import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from pi_connect import PROTO, __version__
from pi_connect.local import MAX_LINE, SessionServer, SocketPathTooLongError
from pi_connect.registry import Registry


@pytest.fixture
async def server(tmp_path: Path):
    srv = SessionServer(Registry(), tmp_path / "session.sock", machine="devbox")
    await srv.start()
    yield srv
    await srv.close()


class Client:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader, self.writer = reader, writer

    @classmethod
    async def open(cls, server: SessionServer) -> "Client":
        reader, writer = await asyncio.open_unix_connection(str(server.path), limit=2 * MAX_LINE)
        return cls(reader, writer)

    async def send(self, msg: dict[str, Any]) -> None:
        self.writer.write(json.dumps(msg).encode() + b"\n")
        await self.writer.drain()

    async def recv(self) -> dict[str, Any]:
        line = await asyncio.wait_for(self.reader.readline(), 2)
        if not line:
            raise EOFError
        return json.loads(line)

    async def at_eof(self) -> bool:
        return await asyncio.wait_for(self.reader.readline(), 2) == b""

    async def close(self) -> None:
        self.writer.close()
        await self.writer.wait_closed()


async def connect(server: SessionServer, sid: str = "s1") -> Client:
    client = await Client.open(server)
    await client.send({"t": "hello", "proto": PROTO, "ext": "0.0.1", "pi": "1.5.1"})
    welcome = await client.recv()
    assert welcome == {
        "t": "welcome",
        "proto": PROTO,
        "daemon": __version__,
        "machine": "devbox",
        "update": False,
    }
    await client.send({"t": "register", "session": sid, "name": "fix", "cwd": "/w"})
    status = await client.recv()  # every Pi learns the footer's status at once
    assert status == {"t": "status", "relay": "up", "fix": None, "fleet": False}
    return client


async def until(predicate) -> None:
    """Poll a condition the server reaches on its own task."""
    async with asyncio.timeout(2):
        while not predicate():  # noqa: ASYNC110 (nothing to wait on from outside)
            await asyncio.sleep(0.01)


async def test_a_session_registers_streams_and_ends_when_the_socket_closes(server):
    client = await connect(server)
    await client.send({"t": "entry", "entry": {"key": "a", "kind": "user", "text": "hi"}})
    await until(lambda: "s1" in server.registry.sessions and server.registry.sessions["s1"].entries)
    session = server.registry.sessions["s1"]
    assert session.name == "fix"
    assert not session.ended
    await client.close()
    await until(lambda: session.ended)


async def test_commands_reach_the_extension(server):
    client = await connect(server)
    await until(lambda: "s1" in server.registry.sessions)
    assert server.registry.command("s1", {"t": "prompt", "text": "go", "from": "phone"})
    assert await client.recv() == {"t": "prompt", "text": "go", "from": "phone"}
    await client.close()


async def test_the_socket_is_private(server):
    assert server.path.stat().st_mode & 0o777 == 0o600


async def test_a_newer_extension_is_told_to_update(server):
    client = await Client.open(server)
    await client.send({"t": "hello", "proto": PROTO + 1})
    welcome = await client.recv()
    assert welcome["update"] is True
    assert welcome["proto"] == PROTO
    await client.close()


@pytest.mark.parametrize(
    "first",
    [
        {"t": "register", "session": "s1"},
        {"t": "hello", "proto": "one"},
    ],
)
async def test_a_bad_handshake_closes_the_connection(server, first):
    client = await Client.open(server)
    await client.send(first)
    reply = await client.recv()
    assert reply["t"] == "error"
    assert await client.at_eof()
    assert server.registry.sessions == {}


async def test_garbage_after_register_ends_the_session(server):
    client = await connect(server)
    await until(lambda: "s1" in server.registry.sessions)
    client.writer.write(b"not json\n")
    await client.writer.drain()
    assert (await client.recv())["t"] == "error"
    await until(lambda: server.registry.sessions["s1"].ended)


async def test_an_oversized_line_closes_the_connection(server):
    client = await connect(server)
    await until(lambda: "s1" in server.registry.sessions)
    client.writer.write(b"x" * (MAX_LINE + 10) + b"\n")
    await client.writer.drain()
    assert (await client.recv())["t"] == "error"
    await until(lambda: server.registry.sessions["s1"].ended)


async def test_a_socket_path_too_long_fails_with_its_fix(tmp_path: Path):
    srv = SessionServer(Registry(), tmp_path / ("d" * 120) / "session.sock", machine="devbox")
    with pytest.raises(SocketPathTooLongError, match="PI_CONNECT_RUNTIME_DIR"):
        await srv.start()


async def test_closing_ends_connected_sessions(tmp_path: Path):
    srv = SessionServer(Registry(), tmp_path / "session.sock", machine="devbox")
    await srv.start()
    client = await connect(srv)
    await until(lambda: "s1" in srv.registry.sessions)
    await asyncio.wait_for(srv.close(), 2)
    assert await client.at_eof()
