"""A device joining a host's group while that host is removed from the fleet."""

from typing import Any

from pi_connect.fleet import Machine
from pi_connect.registry import Registry
from pi_connect.state import State


class Node:
    """The fleet's members, and the groups this machine left."""

    def __init__(self, fleet_members: list[str]) -> None:
        self.members = fleet_members
        self.left: list[str] = []

    async def group(self, gid: str) -> dict[str, Any]:
        assert gid == "fleet"
        return {"members": [{"identity": i, "role": "member", "self": False} for i in self.members]}

    async def leave(self, gid: str) -> None:
        self.left.append(gid)


def device(tmp_path, node: Any) -> Machine:
    state = State(relay="ws://x", machine="phone", device=True, fleet="fleet")
    m = Machine(state, tmp_path, Registry(), node=node)
    m._joining["box-group"] = ("box-id", "box")
    return m


async def test_a_host_removed_while_joining_its_group_is_left_not_kept(tmp_path):
    node = Node(["laptop-id"])  # box was removed before this device got in
    m = device(tmp_path, node)
    await m._on_joined("box-group")
    assert m.state.hosts == {}
    assert "box-group" not in m.device.hosts
    assert node.left == ["box-group"]


async def test_a_host_still_in_the_fleet_is_kept(tmp_path):
    node = Node(["laptop-id", "box-id"])
    m = device(tmp_path, node)
    await m._on_joined("box-group")
    assert m.state.hosts == {"box-group": {"identity": "box-id", "name": "box"}}
    assert node.left == []
    for task in m._tasks:
        task.cancel()
