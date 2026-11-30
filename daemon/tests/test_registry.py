from typing import Any

import pytest

from pi_connect.registry import (
    ENDED_RETENTION_SECS,
    TOOL_OUTPUT_TAIL,
    ProtocolError,
    Registry,
)


class FakeLink:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send(self, msg: dict[str, Any]) -> None:
        self.sent.append(msg)


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def reg(clock: Clock) -> Registry:
    return Registry(clock=clock)


@pytest.fixture
def events(reg: Registry) -> list[tuple[str, Any, Any]]:
    seen: list[tuple[str, Any, Any]] = []
    reg.listen(seen.append)
    return seen


def register(reg: Registry, link: FakeLink, sid: str = "s1", **kw: Any) -> None:
    reg.register(link, {"t": "register", "session": sid, "name": "fix", "cwd": "/w", **kw})


def entry(key: str, text: str = "hi", kind: str = "user") -> dict[str, Any]:
    return {"key": key, "kind": kind, "text": text, "at": 1}


def test_entries_get_sequence_numbers_and_duplicates_are_ignored(reg, events):
    link = FakeLink()
    register(reg, link)
    reg.apply("s1", {"t": "entry", "entry": entry("a")})
    reg.apply("s1", {"t": "snapshot", "entries": [entry("a"), entry("b"), entry("c")]})
    assert [e.seq for e in reg.sessions["s1"].entries] == [1, 2, 3]
    batches = [data for kind, _, data in events if kind == "entries"]
    assert [[e.key for e in b] for b in batches] == [["a"], ["b", "c"]]


def test_reconnect_keeps_the_journal_and_does_not_renumber(reg):
    first = FakeLink()
    register(reg, first)
    reg.apply("s1", {"t": "snapshot", "entries": [entry("a"), entry("b")]})
    reg.detach("s1", first)
    assert reg.sessions["s1"].ended
    second = FakeLink()
    register(reg, second)
    reg.apply("s1", {"t": "snapshot", "entries": [entry("a"), entry("b"), entry("c")]})
    session = reg.sessions["s1"]
    assert not session.ended
    assert [(e.key, e.seq) for e in session.entries] == [("a", 1), ("b", 2), ("c", 3)]


def test_a_second_live_connection_for_one_session_is_refused(reg):
    register(reg, FakeLink())
    with pytest.raises(ProtocolError):
        register(reg, FakeLink())


def test_detach_from_a_stale_link_is_ignored(reg):
    first, second = FakeLink(), FakeLink()
    register(reg, first)
    reg.detach("s1", first)
    register(reg, second)
    reg.detach("s1", first)
    assert not reg.sessions["s1"].ended


def test_tool_output_keeps_only_the_tail(reg):
    register(reg, FakeLink())
    output = "x" * TOOL_OUTPUT_TAIL + "END"
    reg.apply(
        "s1",
        {
            "t": "entry",
            "entry": {"key": "t1", "kind": "tool", "name": "bash", "title": "ls", "output": output},
        },
    )
    kept = reg.sessions["s1"].entries[0].data["output"]
    assert len(kept) == TOOL_OUTPUT_TAIL
    assert kept.endswith("END")


@pytest.mark.parametrize(
    "bad",
    [
        {"t": "entry", "entry": {"kind": "user", "text": "no key"}},
        {"t": "entry", "entry": {"key": "k", "kind": "shell"}},
        {"t": "state", "state": "sleeping"},
        {"t": "ask", "id": "", "kind": "confirm"},
    ],
)
def test_bad_messages_are_protocol_errors(reg, bad):
    register(reg, FakeLink())
    with pytest.raises(ProtocolError):
        reg.apply("s1", bad)


def test_drafts_and_tool_progress_flow_only_while_watched(reg, events):
    link = FakeLink()
    register(reg, link)
    reg.apply("s1", {"t": "draft", "text": "unwatched"})
    assert not [e for e in events if e[0] == "draft"]

    reg.watch("s1", "phone", on=True)
    assert link.sent[-1] == {"t": "watch", "on": True, "devices": ["phone"]}
    reg.apply("s1", {"t": "draft", "text": "watched"})
    reg.apply("s1", {"t": "tool", "id": "1", "name": "bash", "progress": "p" * 10_000})
    drafts = [d for k, _, d in events if k == "draft"]
    tools = [d for k, _, d in events if k == "tool"]
    assert drafts == [{"text": "watched"}]
    assert len(tools[0]["progress"]) == 4096

    sent = len(link.sent)
    reg.watch("s1", "phone", on=True)  # a renewal changes nothing
    assert len(link.sent) == sent
    reg.watch("s1", "phone", on=False)
    assert link.sent[-1] == {"t": "watch", "on": False, "devices": []}


def test_watchers_are_told_again_after_a_reconnect(reg):
    first = FakeLink()
    register(reg, first)
    reg.watch("s1", "phone", on=True)
    reg.detach("s1", first)
    second = FakeLink()
    register(reg, second)
    assert second.sent[0] == {"t": "watch", "on": True, "devices": ["phone"]}


def test_questions_open_and_close_and_end_with_the_session(reg, events):
    link = FakeLink()
    register(reg, link)
    reg.apply("s1", {"t": "ask", "id": "q1", "kind": "confirm", "title": "Run it?"})
    assert reg.summaries()[0]["waiting"] == 1
    reg.apply("s1", {"t": "asked", "id": "q1", "answer": True, "by": "terminal"})
    assert reg.summaries()[0]["waiting"] == 0
    reg.apply("s1", {"t": "ask", "id": "q2", "kind": "select", "options": ["a", "b"]})
    reg.detach("s1", link)
    closed = [d for k, _, d in events if k == "asked"]
    assert closed[-1] == {"id": "q2", "answer": None, "by": "ended"}


def test_commands_reach_only_running_sessions(reg):
    link = FakeLink()
    register(reg, link)
    assert reg.command("s1", {"t": "abort", "from": "phone"})
    assert link.sent[-1] == {"t": "abort", "from": "phone"}
    reg.detach("s1", link)
    assert not reg.command("s1", {"t": "abort"})
    assert not reg.command("nope", {"t": "abort"})


def test_catchup_returns_entries_after_a_sequence_number(reg):
    register(reg, FakeLink())
    reg.apply("s1", {"t": "snapshot", "entries": [entry(k) for k in "abcd"]})
    assert [e.seq for e in reg.catchup("s1", 2)] == [3, 4]
    assert [e.seq for e in reg.catchup("s1", 0)] == [1, 2, 3, 4]
    assert reg.catchup("s1", 9) == []


def test_summaries_put_what_needs_you_first(reg, clock):
    for sid in ("idle", "working", "waiting"):
        clock.now += 1
        register(reg, FakeLink(), sid=sid)
    reg.apply("working", {"t": "state", "state": "working"})
    reg.apply("waiting", {"t": "ask", "id": "q", "kind": "confirm"})
    reg.apply("waiting", {"t": "state", "state": "waiting"})
    assert [s["session"] for s in reg.summaries()] == ["waiting", "working", "idle"]


def test_ended_sessions_are_pruned_after_the_retention(reg, clock):
    link = FakeLink()
    register(reg, link)
    reg.detach("s1", link)
    clock.now += ENDED_RETENTION_SECS - 1
    assert reg.prune() == []
    clock.now += 2
    assert reg.prune() == ["s1"]
    assert reg.sessions == {}


def test_unknown_message_types_are_ignored(reg, events):
    register(reg, FakeLink())
    before = len(events)
    reg.apply("s1", {"t": "from_the_future", "x": 1})
    assert len(events) == before


def test_info_updates_the_session_and_its_summary(reg, events):
    register(reg, FakeLink())
    reg.apply("s1", {"t": "info", "name": "refactor", "model": "anthropic/x", "thinking": None})
    summary = reg.summaries()[0]
    assert (summary["name"], summary["model"]) == ("refactor", "anthropic/x")
    assert events[-1][0] == "sessions"
    with pytest.raises(ProtocolError):
        reg.apply("s1", {"t": "info", "model": 3})


def test_a_snapshot_can_carry_the_state(reg):
    register(reg, FakeLink())
    reg.apply("s1", {"t": "snapshot", "entries": [], "state": "working"})
    assert reg.sessions["s1"].state == "working"
    with pytest.raises(ProtocolError):
        reg.apply("s1", {"t": "snapshot", "entries": "nope"})


def test_entries_keep_their_sender_and_go_out_with_seq_not_key(reg):
    register(reg, FakeLink())
    reg.apply("s1", {"t": "entry", "entry": {**entry("a"), "from": "phone"}})
    wire = reg.sessions["s1"].entries[0].wire()
    assert wire == {"seq": 1, "kind": "user", "text": "hi", "at": 1, "from": "phone"}


@pytest.mark.parametrize(
    "bad",
    [
        {"t": "entry", "entry": "text"},
        {"t": "entry", "entry": {"key": "k", "kind": "user", "text": 5}},
    ],
)
def test_malformed_entries_are_protocol_errors(reg, bad):
    register(reg, FakeLink())
    with pytest.raises(ProtocolError):
        reg.apply("s1", bad)


def test_register_needs_a_session_id(reg):
    with pytest.raises(ProtocolError):
        reg.register(FakeLink(), {"t": "register", "session": ""})


def test_an_answer_to_a_closed_question_is_ignored(reg, events):
    register(reg, FakeLink())
    reg.apply("s1", {"t": "asked", "id": "never", "answer": 1})
    assert not [e for e in events if e[0] == "asked"]
    with pytest.raises(ProtocolError):
        reg.apply("s1", {"t": "ask", "id": "q", "kind": "telepathy"})


def test_drafts_carry_thinking_and_typing_is_passed_on(reg, events):
    register(reg, FakeLink())
    reg.watch("s1", "phone", on=True)
    reg.apply("s1", {"t": "draft", "text": "a", "thinking": "b"})
    reg.apply("s1", {"t": "typing"})
    assert [(k, d) for k, _, d in events if k in ("draft", "typing")] == [
        ("draft", {"text": "a", "thinking": "b"}),
        ("typing", None),
    ]


def test_watch_and_catchup_of_an_unknown_session(reg):
    assert not reg.watch("nope", "phone", on=True)
    assert reg.catchup("nope", 0) == []


def test_the_relay_status_reaches_every_running_pi_once(reg):
    first, second = FakeLink(), FakeLink()
    register(reg, first)
    register(reg, second, sid="s2")
    up = {"t": "status", "relay": "up", "fix": None, "fleet": False}
    assert first.sent == [up]  # told at registration
    down = {"relay": "down", "since": 5, "fix": "keeps trying"}
    reg.set_status(down)
    reg.set_status(down)
    assert first.sent == [up, {**up, **down}]
    assert second.sent == [up, {**up, **down}]
    late = FakeLink()
    register(reg, late, sid="s3")
    assert late.sent == [{**up, **down}]
    reg.set_status({"fleet": True})
    assert first.sent[-1]["fleet"] is True
    assert first.sent[-1]["relay"] == "down"


def test_the_models_pi_can_use_are_kept_from_the_last_registration(reg, events):
    models = [{"id": "anthropic/opus", "name": "Opus", "reasoning": True}, {"bad": 1}, "x"]
    register(reg, FakeLink(), models=models, thinking="high")
    assert reg.models == [{"id": "anthropic/opus", "name": "Opus", "reasoning": True}]
    assert reg.summaries()[0]["thinking"] == "high"
    register(reg, FakeLink(), sid="s2")  # no list: the last one stays
    assert len(reg.models) == 1
