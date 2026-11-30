"""Integration tests: real pi-connect nodes on a real AgentConnect relay.

They need the relay binary: `PI_CONNECT_RELAY_BIN`, which `just test-daemon` sets
from `scripts/fetch-relay.sh` (the pinned release, checksum checked). Without it
they are skipped. `PI_CONNECT_RELAY_URL` runs them against a deployed relay
instead (they leave a few small groups there, which the relay purges when idle).
"""

from __future__ import annotations

import os
import socket
import subprocess
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path

import pytest

from pi_connect.fleet import Machine
from pi_connect.node import Node
from pi_connect.registry import Registry
from pi_connect.state import State

READY_LINE = "relay listening"


def relay_binary() -> Path | None:
    override = os.environ.get("PI_CONNECT_RELAY_BIN")
    return Path(override) if override else None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="session")
def relay(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A local relay, or `PI_CONNECT_RELAY_URL` to test against a running one."""
    url = os.environ.get("PI_CONNECT_RELAY_URL")
    if url:
        yield url
        return
    binary = relay_binary()
    if binary is None:
        pytest.skip("no relay: run the tests with just test-daemon (PI_CONNECT_RELAY_BIN)")
    port = _free_port()
    tmp = tmp_path_factory.mktemp("relay")
    env = {
        **os.environ,
        "AC_RELAY_ADDR": f"127.0.0.1:{port}",
        "AC_RELAY_HOST": f"127.0.0.1:{port}",
        "AC_RELAY_DB": str(tmp / "relay.db"),
        "AC_RELAY_METRICS_ADDR": "127.0.0.1:0",
        "AC_RELAY_REST_PER_ADDRESS_PER_MIN": "100000",
        "AC_RELAY_INVITES_PER_ADDRESS": "100000",
        "AC_RELAY_GROUPS_PER_ADDRESS": "100000",
        "RUST_LOG": "info",
        "NO_COLOR": "1",
    }
    proc = subprocess.Popen(  # noqa: S603
        [str(binary)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        if READY_LINE in line:
            break
    else:
        pytest.fail("relay did not start")
    threading.Thread(target=proc.stdout.read, daemon=True).start()
    try:
        yield f"ws://127.0.0.1:{port}"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture
def short_tmp() -> Iterator[Path]:
    """A short directory: the runtime's socket path must fit in sun_path."""
    import tempfile  # noqa: PLC0415

    with tempfile.TemporaryDirectory(prefix="pc-") as d:
        yield Path(d)


@pytest.fixture
async def nodes(relay: str, short_tmp: Path) -> AsyncIterator[Callable[[str], Awaitable[Node]]]:
    made: dict[str, Node] = {}

    async def make(name: str) -> Node:
        node = Node(short_tmp / name, relay, name)
        await node.start()
        made[name] = node
        return node

    yield make
    for node in made.values():
        await node.close()


@pytest.fixture
async def machines(relay: str, short_tmp: Path) -> AsyncIterator[Callable[..., Awaitable[Machine]]]:
    made: list[Machine] = []

    async def make(name: str, *, device: bool = False) -> Machine:
        state = State(relay=relay, machine=name, device=device)
        m = Machine(state, short_tmp / name, Registry(), flush_secs=0.2)
        await m.start()
        made.append(m)
        return m

    yield make
    for m in made:
        await m.close()


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Real machines on a real relay take seconds per pairing: more than the unit tests'
    10 s, which a fleet of four can pass on a busy machine."""
    for item in items:
        if "integration" in item.nodeid:
            item.add_marker(pytest.mark.timeout(60))
