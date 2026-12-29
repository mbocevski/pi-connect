"""A device joining a host's group while that host is removed from the fleet."""

import asyncio
from types import SimpleNamespace
from typing import Any

from pi_connect import fleet
from pi_connect.fleet import Machine
from pi_connect.registry import Registry
from pi_connect.state import State
from pi_connect.wire import part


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


def message(sender: str, msg: dict[str, Any]) -> Any:
    return SimpleNamespace(sender=SimpleNamespace(identity=sender), parts=[part(msg)])


def group(gid: str) -> Any:
    return SimpleNamespace(id=gid)


async def test_a_pairing_hears_what_was_said_before_its_joined_event(tmp_path):
    m = device(tmp_path, Node([]))
    heard: list[Any] = []

    async def pairing(sender: str | None, parts: list[dict[str, Any]]) -> None:
        heard.append((sender, parts[0]["t"]))

    joined: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    m.pair_join = (joined, pairing)
    await m._on_message(message("peer", {"t": "pair_hello"}), group("pair"))
    await m._on_message(message("box-id", {"t": "sessions"}), group("box-group"))
    await m._on_message(message("x", {"t": "sessions"}), group("a-group-left-before"))
    assert heard == []
    await m._on_joined("pair")
    assert joined.result() == "pair"
    assert heard == [("peer", "pair_hello")]
    assert list(m._early) == ["box-group"]  # still being joined
    await m._on_message(message("x", {"t": "sessions"}), group("a-group-left-before"))
    assert list(m._early) == ["box-group"]


async def test_a_hosts_news_before_its_joined_event_is_kept(tmp_path):
    m = device(tmp_path, Node(["box-id"]))
    news = {"t": "sessions", "sessions": [{"session": "s1", "name": "fix"}]}
    await m._on_message(message("box-id", news), group("box-group"))
    await m._on_joined("box-group")
    assert [s["session"] for s in m.device.hosts["box-group"].sessions] == ["s1"]
    for task in m._tasks:
        task.cancel()


async def test_a_fleets_messages_wait_until_this_machine_is_in_it(tmp_path, monkeypatch):
    m = device(tmp_path, Node(["laptop-id"]))
    m.state.fleet = None
    m._entering.add("fleet")
    await m._on_message(message("laptop-id", {"t": "member", "name": "laptop"}), group("fleet"))
    await m._on_joined("fleet")
    assert m.state.names == {}
    m.state.fleet = "fleet"
    await m.deliver_early("fleet")
    assert m.state.names == {"laptop-id": "laptop"}
    assert not m._early


async def test_news_that_comes_while_a_host_is_checked_is_kept(tmp_path):
    news = {"t": "sessions", "sessions": [{"session": "s1", "name": "fix"}]}

    class SlowNode(Node):
        async def group(self, gid: str) -> dict[str, Any]:
            await m._on_message(message("box-id", news), group("box-group"))
            return await super().group(gid)

    m = device(tmp_path, SlowNode(["box-id"]))
    await m._on_joined("box-group")
    assert [s["session"] for s in m.device.hosts["box-group"].sessions] == ["s1"]
    assert not m._joining
    for task in m._tasks:
        task.cancel()


async def test_a_held_message_that_fails_is_tried_again_and_loses_no_other(tmp_path, monkeypatch):
    monkeypatch.setattr(fleet, "EARLY_RETRY_SECS", (0.0, 0.0))
    accepted: list[str] = []

    class Flaky(Node):
        async def group(self, gid: str) -> dict[str, Any]:
            return {"members": [{"identity": "laptop-id", "role": "owner", "self": False}]}

        async def accept(self, link: str) -> None:
            accepted.append(link)
            if len(accepted) == 1:
                raise RuntimeError("relay hiccup")

    m = device(tmp_path, Flaky([]))
    m.identity = "phone-id"
    m.state.fleet = None
    m._entering.add("fleet")
    invite = {"t": "invite", "group": "g", "for": "phone-id", "link": "l", "host": "h"}
    await m._on_message(message("laptop-id", invite), group("fleet"))
    await m._on_message(message("laptop-id", {"t": "member", "name": "laptop"}), group("fleet"))
    m.state.fleet = "fleet"
    await m.deliver_early("fleet")  # doesn't raise: a pairing that awaits it goes on
    assert m.state.names == {"laptop-id": "laptop"}
    await asyncio.gather(*m._tasks)
    assert accepted == ["l", "l"]
