"""An AgentConnect data directory of 0.1, which 0.2 refuses to open."""

from pathlib import Path

import pytest
from agentconnect_sdk import SchemaTooOldError

from pi_connect.daemon import Daemon
from pi_connect.node import Node
from pi_connect.state import State


async def test_old_data_is_set_aside_and_the_machine_starts_outside_a_fleet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    start = Node.start

    async def refuses_old_data(self: Node) -> None:
        if (self.data_dir / "old").exists():
            raise SchemaTooOldError("written by 0.1")
        await start(self)

    monkeypatch.setattr(Node, "start", refuses_old_data)
    data = tmp_path / "agentconnect"
    data.mkdir()
    (data / "old").write_text("keys")
    (tmp_path / "agentconnect-0.1").mkdir()  # set aside before: never overwritten
    state = State(relay="ws://127.0.0.1:9", machine="devbox", device=True, fleet="f")
    state.host_group, state.hosts = "h", {"g": {"identity": "i", "name": "box"}}
    state.save(tmp_path)

    rt = tmp_path / "rt"
    rt.mkdir()
    daemon = Daemon(rt, tmp_path)
    await daemon.start()
    try:
        assert daemon.machine is not None
        assert daemon.machine.state is daemon.state
        assert (tmp_path / "agentconnect-0.1.2" / "old").read_text() == "keys"
        fresh = State(relay="ws://127.0.0.1:9", machine="devbox", device=True, pair_again=True)
        assert State.load(tmp_path) == fresh
        assert daemon.registry.status["pair_again"] is True

        await daemon.machine.create_fleet()  # paired again: nothing left to say
        assert State.load(tmp_path).pair_again is False
        assert daemon.registry.status["pair_again"] is False
    finally:
        await daemon.close()
