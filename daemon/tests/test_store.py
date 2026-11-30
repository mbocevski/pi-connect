from pathlib import Path
from typing import Any

from pi_connect.registry import ENDED_RETENTION_SECS, Registry
from pi_connect.store import JournalStore


class FakeLink:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send(self, msg: dict[str, Any]) -> None:
        self.sent.append(msg)


def entry(key: str) -> dict[str, Any]:
    return {"key": key, "kind": "user", "text": key, "at": 1}


def test_journals_survive_a_restart_and_running_sessions_load_as_ended(tmp_path: Path):
    path = tmp_path / "st" / "journals.db"
    reg = Registry(clock=lambda: 100.0)
    store = JournalStore(path)
    store.attach(reg)
    link = FakeLink()
    reg.register(link, {"t": "register", "session": "s1", "name": "fix", "cwd": "/w"})
    reg.apply("s1", {"t": "snapshot", "entries": [entry("a"), entry("b")]})
    reg.apply("s1", {"t": "info", "name": "refactor", "model": "m/x"})
    other = FakeLink()
    reg.register(other, {"t": "register", "session": "s2", "name": "done", "cwd": "/v"})
    reg.detach("s2", other)
    store.close()
    assert path.stat().st_mode & 0o777 == 0o600

    again = Registry(clock=lambda: 200.0)
    JournalStore(path).attach(again, now=150.0)
    s1 = again.sessions["s1"]
    assert (s1.name, s1.cwd, s1.model) == ("refactor", "/w", "m/x")
    assert [(e.key, e.seq) for e in s1.entries] == [("a", 1), ("b", 2)]
    assert s1.ended_at == 150.0  # it was running: ended until its Pi registers again
    assert again.sessions["s2"].ended_at == 100.0

    # The Pi comes back: same journal, nothing renumbered.
    again.register(FakeLink(), {"t": "register", "session": "s1", "name": "refactor", "cwd": "/w"})
    again.apply("s1", {"t": "snapshot", "entries": [entry("a"), entry("b"), entry("c")]})
    assert [e.seq for e in again.sessions["s1"].entries] == [1, 2, 3]


def test_pruned_sessions_leave_the_store(tmp_path: Path):
    path = tmp_path / "journals.db"
    now = [1000.0]
    reg = Registry(clock=lambda: now[0])
    store = JournalStore(path)
    store.attach(reg)
    link = FakeLink()
    reg.register(link, {"t": "register", "session": "s1", "name": "x", "cwd": "/w"})
    reg.apply("s1", {"t": "entry", "entry": entry("a")})
    reg.detach("s1", link)
    now[0] += ENDED_RETENTION_SECS + 1
    assert reg.prune() == ["s1"]
    assert store.db.execute("SELECT count(*) FROM entries").fetchone() == (0,)
    store.close()
    fresh = Registry()
    JournalStore(path).attach(fresh)
    assert fresh.sessions == {}
