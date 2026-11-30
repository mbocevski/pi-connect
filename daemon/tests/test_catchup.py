"""What a device asks a host for after a gap, and what the host sends back."""

from types import SimpleNamespace
from typing import Any

from pi_connect.fleet import Machine
from pi_connect.link import HostSide
from pi_connect.registry import Registry
from pi_connect.state import State


class FakeNode:
    """Only what these tests reach: nothing goes anywhere."""


NODE: Any = FakeNode()
LINK: Any = SimpleNamespace(send=lambda _m: None)


async def nothing(_msgs: list[dict[str, Any]]) -> None:
    return None


def machine(tmp_path) -> tuple[Machine, list[tuple[str, dict[str, Any]]]]:
    m = Machine(State(relay="ws://x", machine="laptop"), tmp_path, Registry(), node=NODE)
    sent: list[tuple[str, dict[str, Any]]] = []

    async def send(group: str, msg: dict[str, Any]) -> None:
        sent.append((group, msg))

    m.send_to_host = send  # type: ignore[method-assign]
    return m, sent


async def test_the_next_page_starts_where_the_last_page_ended(tmp_path):
    m, sent = machine(tmp_path)
    m.device.add_host("g", "devbox-id", "devbox")
    m.device.apply("g", {"t": "entries", "session": "s", "entries": [{"seq": 501}]})  # live
    page = {"t": "history", "session": "s", "entries": [{"seq": n} for n in range(1, 101)]}
    await m._next_page("g", page | {"more": True})
    assert sent == [("g", {"t": "catchup", "session": "s", "after_seq": 100})]


async def test_a_catch_up_says_what_the_device_holds(tmp_path):
    m, sent = machine(tmp_path)
    m.device.add_host("g", "devbox-id", "devbox")
    m.device.apply("g", {"t": "entries", "session": "s", "entries": [{"seq": 1}, {"seq": 7}]})
    await m._catch_up("g")
    assert sent[0][1]["have"] == {"s": 7}


async def test_a_host_answers_a_catch_up_with_only_what_is_new(tmp_path):
    reg = Registry()
    m = Machine(State(relay="ws://x", machine="devbox", host_group="h"), tmp_path, reg, node=NODE)
    host: Any = HostSide(reg, nothing)
    m._host = host
    for sid in ("old", "busy"):
        reg.register(
            LINK,
            {"t": "register", "session": sid, "name": sid, "cwd": "/w"},
        )
        reg.apply(sid, {"t": "entry", "entry": {"key": "a", "kind": "user", "text": "hi"}})
    reg.apply("busy", {"t": "entry", "entry": {"key": "b", "kind": "assistant", "text": "yo"}})
    answers: list[dict[str, Any]] = []
    host.enqueue = answers.append
    msg: Any = SimpleNamespace(sender=SimpleNamespace(identity="laptop-id", display_name="laptop"))
    await m._from_device(
        msg, [{"t": "catchup", "session": "*", "after_seq": 0, "have": {"old": 1, "busy": 1}}]
    )
    assert [a["t"] for a in answers] == ["sessions", "history"]
    assert answers[1]["session"] == "busy"
    assert [e["seq"] for e in answers[1]["entries"]] == [2]
