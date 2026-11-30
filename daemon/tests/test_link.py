import asyncio
from typing import Any

import pytest

from pi_connect.link import MESSAGE_BUDGET, Attention, DeviceSide, HostSide, HostView, Streamer
from pi_connect.registry import Registry
from pi_connect.wire import MEDIA_TYPE


class FakeLink:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send(self, msg: dict[str, Any]) -> None:
        self.sent.append(msg)


@pytest.fixture
def reg() -> Registry:
    return Registry()


def register(reg: Registry, sid: str = "s1") -> FakeLink:
    link = FakeLink()
    reg.register(link, {"t": "register", "session": sid, "name": "fix", "cwd": "/w"})
    return link


def entry(key: str, text: str = "hi") -> dict[str, Any]:
    return {"key": key, "kind": "user", "text": text, "at": 1}


async def noop(_parts: list[dict[str, Any]]) -> None:
    return None


async def test_one_message_carries_the_list_entries_and_questions(reg):
    host = HostSide(reg, noop)
    register(reg)
    reg.apply("s1", {"t": "snapshot", "entries": [entry("a"), entry("b")]})
    reg.apply("s1", {"t": "ask", "id": "q", "kind": "confirm", "title": "Run?"})
    parts = host.pending()
    assert [p["t"] for p in parts] == ["sessions", "ask", "entries"]
    assert parts[0]["sessions"][0]["session"] == "s1"
    assert [e["seq"] for e in parts[2]["entries"]] == [1, 2]
    assert host.pending() == []


async def test_entries_over_the_budget_wait_for_the_next_message(reg):
    host = HostSide(reg, noop)
    register(reg)
    big = "x" * (MESSAGE_BUDGET // 3)
    reg.apply("s1", {"t": "snapshot", "entries": [entry(k, big) for k in "abcd"]})
    first = host.pending()
    second = host.pending()
    sent = [e["seq"] for p in first + second if p["t"] == "entries" for e in p["entries"]]
    assert sent == [1, 2, 3, 4]
    assert len(next(p for p in first if p["t"] == "entries")["entries"]) < 4


async def test_the_run_loop_batches_changes_into_one_message_per_interval(reg):
    sent: list[list[dict[str, Any]]] = []

    async def send(parts: list[dict[str, Any]]) -> None:
        sent.append(parts)

    host = HostSide(reg, send, flush_secs=0.2)
    task = asyncio.create_task(host.run())
    await asyncio.sleep(0.05)
    register(reg)
    for k in "abc":
        reg.apply("s1", {"t": "entry", "entry": entry(k)})
    await asyncio.sleep(0.5)
    task.cancel()
    assert all(p["mediaType"] == MEDIA_TYPE for parts in sent for p in parts)
    kinds = [[p["data"]["t"] for p in parts] for parts in sent]
    assert kinds[0] == ["sessions"]
    assert kinds[1] == ["sessions", "entries"]
    assert len(sent) == 2


async def test_device_commands_reach_pi_with_who_sent_them(reg):
    host = HostSide(reg, noop)
    link = register(reg)
    assert host.handle({"t": "prompt", "session": "s1", "text": "go"}, "laptop") is None
    assert link.sent[-1] == {"t": "prompt", "text": "go", "from": "laptop"}
    assert host.handle({"t": "shell", "session": "s1"}, "laptop") is None
    assert host.handle({"t": "prompt"}, "laptop") is None


async def test_catchup_pages_the_history(reg):
    host = HostSide(reg, noop)
    register(reg)
    reg.apply("s1", {"t": "snapshot", "entries": [entry(k, "y" * 60_000) for k in "abcd"]})
    page = host.handle({"t": "catchup", "session": "s1", "after_seq": 1}, "laptop")
    assert page is not None
    assert page["from_seq"] == 1
    assert [e["seq"] for e in page["entries"]] == [2, 3]
    assert page["more"] is True


def test_a_device_keeps_each_hosts_sessions_and_journals():
    device = DeviceSide()
    changes: list[str] = []
    device.listen(lambda g, m: changes.append(m["t"]))
    device.add_host("g1", "devbox-id", "devbox")
    device.apply("g1", {"t": "sessions", "sessions": [{"session": "s1", "name": "fix"}]})
    device.apply("g1", {"t": "entries", "session": "s1", "entries": [{"seq": 2}, {"seq": 1}]})
    device.apply("g1", {"t": "history", "session": "s1", "entries": [{"seq": 1}, {"seq": 3}]})
    device.apply("g1", {"t": "ask", "session": "s1", "id": "q"})
    device.apply("g1", {"t": "asked", "session": "s1", "id": "q"})
    device.apply("nope", {"t": "sessions", "sessions": []})
    view = device.hosts["g1"]
    assert [e["seq"] for e in view.entries["s1"]] == [1, 2, 3]
    assert view.last_seq("s1") == 3
    assert view.asks["s1"] == {}
    heard = device.hosts["g1"].heard_at
    assert heard is not None
    assert device.sessions(now=heard + 10) == [
        {"session": "s1", "name": "fix", "machine": "devbox", "group": "g1", "online": True}
        | {"heard_at": heard}
    ]
    assert changes == ["sessions", "entries", "history", "ask", "asked"]


def test_a_host_view_ignores_what_it_does_not_know():
    view = HostView("g", "id", "devbox")
    assert not view.apply({"t": "entries"})
    assert not view.apply({"t": "dirs", "session": "s"})
    assert view.last_seq("s") == 0


async def test_a_watched_session_streams_drafts_and_progress_at_a_bounded_rate(reg):
    updates: list[tuple[str, Any]] = []

    async def stream(watch, parts):
        updates.append((watch.name, parts))

    link = register(reg)
    streamer = Streamer(reg, stream, tick=0.1, lapse=60)
    task = asyncio.create_task(streamer.run())
    streamer.watch("s1", "id-laptop", "laptop", request="msg", on=True)
    assert link.sent[-1] == {"t": "watch", "on": True, "devices": ["laptop"]}
    for i in range(20):
        reg.apply("s1", {"t": "draft", "text": f"word {i}"})
    reg.apply("s1", {"t": "tool", "id": "c1", "name": "bash", "progress": "ok"})
    await asyncio.sleep(0.35)
    assert 1 <= len(updates) <= 4
    first = updates[0][1]
    assert first[0] == {"t": "draft", "session": "s1", "text": "word 19"}
    assert first[1]["t"] == "tool"
    reg.apply("s1", {"t": "entry", "entry": entry("done")})
    reg.apply("s1", {"t": "draft", "text": "unwatched soon"})
    streamer.watch("s1", "id-laptop", "laptop", request="msg", on=False)
    await asyncio.sleep(0.25)
    task.cancel()
    assert updates[-1] == ("laptop", None)  # the task ends
    assert link.sent[-1] == {"t": "watch", "on": False, "devices": []}
    streamer.close()


async def test_a_watch_lapses_without_renewal(reg):
    ended: list[Any] = []

    async def stream(watch, parts):
        if parts is None:
            ended.append(watch.device)

    register(reg)
    streamer = Streamer(reg, stream, tick=0.05, lapse=0.2)
    task = asyncio.create_task(streamer.run())
    streamer.watch("s1", "a", "laptop", request=None, on=True)
    streamer.watch("s1", "b", "laptop", request=None, on=True)  # two of one name
    streamer.watch("s1", "zzz", "nobody", request=None, on=False)
    await asyncio.sleep(0.5)
    task.cancel()
    assert sorted(ended) == ["a", "b"]
    assert reg.sessions["s1"].watchers == set()


def test_a_device_keeps_the_live_draft_until_the_message_is_done():
    view = HostView("g", "id", "devbox")
    assert view.apply({"t": "draft", "session": "s", "text": "wri"})
    assert view.apply({"t": "tool", "session": "s", "id": "c", "progress": "1"})
    assert not view.apply({"t": "tool", "session": "s"})
    assert not view.apply({"t": "ask", "session": "s"})
    assert view.drafts["s"]["text"] == "wri"
    view.apply({"t": "entries", "session": "s", "entries": [{"seq": 1}]})
    assert view.drafts == {}
    assert view.tools == {}


def test_attention_for_questions_failures_and_device_work_once_each(reg):
    now = [1000.0]
    said: list[dict[str, Any]] = []
    attention = Attention(reg, said.append, clock=lambda: now[0], quiet=120)
    register(reg)
    reg.apply("s1", {"t": "ask", "id": "q1", "kind": "confirm", "title": "Run it?"})
    reg.apply("s1", {"t": "asked", "id": "q1", "answer": True})
    reg.apply("s1", {"t": "ask", "id": "q1", "kind": "confirm", "title": "Run it?"})  # same one
    failed = {"key": "a1", "kind": "assistant", "text": "", "error": "429 rate limited"}
    reg.apply("s1", {"t": "entry", "entry": failed})
    attention.prompted("s1")
    reg.apply("s1", {"t": "state", "state": "idle"})  # not started yet: not done
    reg.apply("s1", {"t": "state", "state": "working"})
    reg.apply("s1", {"t": "state", "state": "idle"})
    assert [(a["why"], a["title"]) for a in said] == [
        ("question", "Run it?"),
        ("failed", "429 rate limited"),
        ("done", ""),
    ]
    assert said[0]["name"] == "fix"

    # Someone typing on this machine: nothing for two minutes.
    reg.apply("s1", {"t": "typing"})
    reg.apply("s1", {"t": "ask", "id": "q2", "kind": "confirm"})
    now[0] += 121
    reg.apply("s1", {"t": "ask", "id": "q3", "kind": "confirm"})
    assert [a["title"] for a in said[3:]] == ["a question"]
    attention.prompted("gone")
    reg.apply("s1", {"t": "state", "state": "working"})
    attention.close()


async def test_a_watcher_gets_the_prompt_at_once_not_after_the_reply(reg):
    updates: list[list[dict[str, Any]]] = []

    async def stream(_watch, parts):
        if parts is not None:
            updates.append(parts)

    register(reg)
    streamer = Streamer(reg, stream, tick=0.05, lapse=60)
    task = asyncio.create_task(streamer.run())
    reg.apply("s1", {"t": "entry", "entry": entry("before")})  # nobody watching yet
    streamer.watch("s1", "id", "laptop", request=None, on=True)
    reg.apply("s1", {"t": "entry", "entry": entry("u1", "run the tests")})
    reg.apply("s1", {"t": "draft", "text": "Running"})
    await asyncio.sleep(0.15)
    task.cancel()
    first = updates[0]
    assert first[0]["t"] == "entries"
    assert [e["text"] for e in first[0]["entries"]] == ["run the tests"]
    assert first[1] == {"t": "draft", "session": "s1", "text": "Running"}
    streamer.close()


def test_hosts_tell_devices_their_models(reg):
    host = HostSide(reg, noop)
    reg.models = [{"id": "local/qwen", "name": "Qwen", "reasoning": False}]
    msg = host.sessions_message()
    view = HostView("g", "id", "devbox")
    view.apply(msg)
    assert view.models == [{"id": "local/qwen", "name": "Qwen", "reasoning": False}]


def test_a_host_unheard_for_five_minutes_is_offline_and_listed_last():
    device = DeviceSide()
    device.add_host("g1", "a", "devbox")
    device.add_host("g2", "b", "box")
    device.add_host("g3", "c", "never")
    device.apply("g1", {"t": "sessions", "sessions": [{"session": "o"}]}, now=1000)
    device.apply("g2", {"t": "sessions", "sessions": [{"session": "b"}]}, now=1290)
    listed = device.sessions(now=1310)
    assert [(s["session"], s["online"]) for s in listed] == [("b", True), ("o", False)]
    assert not device.hosts["g3"].online(1310)


async def test_a_host_repeats_its_list_when_nothing_changes(reg):
    sent: list[list[dict[str, Any]]] = []

    async def send(parts):
        sent.append(parts)

    host = HostSide(reg, send, flush_secs=0.01, heartbeat=0.05)
    task = asyncio.create_task(host.run())
    await asyncio.sleep(0.3)
    task.cancel()
    assert len(sent) >= 3
    assert all(p[0]["data"]["t"] == "sessions" for p in sent)


def test_entries_already_held_leave_the_live_draft_alone():
    """The host's batch repeats entries the live stream already sent: no flicker."""
    view = HostView("g", "id", "devbox")
    view.apply({"t": "entries", "session": "s", "entries": [{"seq": 1}]})
    view.apply({"t": "tool", "session": "s", "id": "c", "progress": "building"})
    view.apply({"t": "entries", "session": "s", "entries": [{"seq": 1}]})
    assert "c" in view.tools["s"]
