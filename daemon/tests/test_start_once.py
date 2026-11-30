"""A device's start or resume request runs Pi at most once, however often it arrives."""

import asyncio
from types import SimpleNamespace
from typing import Any

from pi_connect import fleet
from pi_connect.fleet import RESTARTED, Machine
from pi_connect.registry import Registry
from pi_connect.state import State

NODE: Any = object()


def host(tmp_path) -> tuple[Machine, list[dict[str, Any]]]:
    m = Machine(
        State(relay="ws://x", machine="devbox", host_group="h"), tmp_path, Registry(), node=NODE
    )
    sent: list[dict[str, Any]] = []
    side: Any = SimpleNamespace(enqueue=sent.append)
    m._host = side
    return m, sent


async def test_a_repeat_while_tmux_runs_starts_nothing_and_both_get_one_answer(
    tmp_path, monkeypatch
):
    m, sent = host(tmp_path)
    go = asyncio.Event()
    starts: list[Any] = []

    async def spawn(_launcher: Any, cwd: Any, **_kw: Any) -> None:
        starts.append(cwd)
        await go.wait()

    monkeypatch.setattr(fleet, "spawn", spawn)
    request = {"t": "new_session", "id": "r1", "cwd": "/w"}
    assert m._once(request) is None
    await asyncio.sleep(0)
    assert m._once(request) is None  # delivered again while tmux runs
    assert State.load(tmp_path).spawned == {"r1": {}}  # claimed before tmux ran
    go.set()
    await asyncio.gather(*m._tasks)
    assert starts == ["/w"]
    assert sent == [{"t": "spawned", "id": "r1", "cwd": "/w", "ok": True}]
    assert m._once(request) == sent[0]  # after it: the same answer, nothing started
    assert starts == ["/w"]


async def test_a_request_claimed_before_a_restart_is_not_started_again(tmp_path, monkeypatch):
    State(relay="ws://x", machine="devbox", host_group="h", spawned={"r1": {}}).save(tmp_path)
    m, _sent = host(tmp_path)
    m.state = State.load(tmp_path)
    starts: list[Any] = []

    async def spawn(_launcher: Any, cwd: Any, **_kw: Any) -> None:
        starts.append(cwd)

    monkeypatch.setattr(fleet, "spawn", spawn)
    answer = m._once({"t": "new_session", "id": "r1", "cwd": "/w"})
    await asyncio.gather(*m._tasks)
    assert starts == []
    assert answer == {"t": "spawned", "id": "r1", "ok": False, "error": RESTARTED}
    assert State.load(tmp_path).spawned["r1"] == answer
