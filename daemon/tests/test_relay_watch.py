import asyncio
from types import SimpleNamespace
from typing import Any, cast

from pi_connect.fleet import Machine
from pi_connect.registry import Registry


class FakeLink:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send(self, msg: dict[str, Any]) -> None:
        self.sent.append(msg)


async def test_pi_says_offline_only_after_the_grace_and_only_in_a_fleet():
    reg = Registry()
    link = FakeLink()
    reg.register(link, {"t": "register", "session": "s1", "name": "x", "cwd": "/w"})
    up = [False]
    caught_up: list[None] = []

    async def relay_up() -> bool:
        if up[0] is None:
            raise RuntimeError("stopping")
        return up[0]

    fake = SimpleNamespace(
        relay_up=relay_up,
        registry=reg,
        state=SimpleNamespace(fleet=None, relay="wss://r", hosts={"g": {}}),
        _spawn=lambda coro: caught_up.append(coro.close()),
        _catch_up=lambda group: asyncio.sleep(0, group),
    )
    task = asyncio.create_task(Machine._watch_relay(cast("Machine", fake), check=0.01, grace=0.05))
    await asyncio.sleep(0.03)  # inside the grace: nothing said
    assert len(link.sent) == 1  # the status at registration only
    await asyncio.sleep(0.07)
    assert len(link.sent) == 1  # down, but not in a fleet: nobody to reach
    fake.state.fleet = "f"  # down since the first check: past the grace already
    await asyncio.sleep(0.05)
    assert link.sent[-1]["relay"] == "down"
    assert "wss://r" in link.sent[-1]["fix"]
    up[0] = None  # a failed check counts as up: no false alarm
    await asyncio.sleep(0.05)
    up[0] = True
    await asyncio.sleep(0.05)
    task.cancel()
    assert link.sent[-1] == {
        "t": "status",
        "relay": "up",
        "fix": None,
        "since": None,
        "fleet": False,
    }
    assert len(caught_up) == 1  # back after the outage: the device catches up once
