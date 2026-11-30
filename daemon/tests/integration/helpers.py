"""Helpers for the integration tests: machines, a fake Pi, pairing two machines."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from pi_connect.fleet import Machine
from pi_connect.pairing import Pairing


class FakePi:
    """A Pi's end of the session socket: commands in `sent`, footer statuses apart."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.statuses: list[dict[str, Any]] = []

    def send(self, msg: dict[str, Any]) -> None:
        (self.statuses if msg.get("t") == "status" else self.sent).append(msg)


async def eventually(check: Callable[[], Any], secs: float = 30.0) -> Any:
    async with asyncio.timeout(secs):
        while True:
            result = check()
            if asyncio.iscoroutine(result):
                result = await result
            if result:
                return result
            await asyncio.sleep(0.1)


async def _is(value: Awaitable[Any], expected: Any) -> bool:
    return await value == expected


MakeMachine = Callable[..., Awaitable[Machine]]


async def pair(offerer: Machine, joiner: Machine, *, same: bool = True) -> tuple[list, list]:
    seen: tuple[list[dict[str, Any]], list[dict[str, Any]]] = ([], [])
    link: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    def on_offer(e: dict[str, Any]) -> None:
        seen[0].append(e)
        if e["step"] == "link":
            link.set_result(e["url"])
        if e["step"] == "code":
            a.answer(same)

    def on_join(e: dict[str, Any]) -> None:
        seen[1].append(e)
        if e["step"] == "code":
            b.answer(same)

    a, b = Pairing(offerer, on_offer), Pairing(joiner, on_join)
    offering = asyncio.create_task(a.offer())
    url = await link
    await asyncio.wait_for(asyncio.gather(offering, b.join(url)), 60)
    return seen
