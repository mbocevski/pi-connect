import asyncio
import json
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from pi_connect import cli, fleet, node
from pi_connect.daemon import Daemon

from .helpers import FakePi, eventually


class Admin:
    """A streaming admin-socket client; answers a shown code with `answer`."""

    def __init__(self, path: Path, request: dict[str, Any], answer: bool | None = None) -> None:
        self.path, self.request, self.answer = path, request, answer
        self.lines: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self.seen: list[dict[str, Any]] = []
        self.task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        reader, writer = await asyncio.open_unix_connection(str(self.path))
        writer.write(json.dumps(self.request).encode() + b"\n")
        while line := await asyncio.wait_for(reader.readline(), 60):
            msg = json.loads(line)
            self.seen.append(msg)
            await self.lines.put(msg)
            if msg.get("step") == "code" and self.answer is not None:
                writer.write(json.dumps({"answer": self.answer}).encode() + b"\n")
        await self.lines.put(None)
        writer.close()

    async def until(self, step: str) -> dict[str, Any]:
        while (msg := await asyncio.wait_for(self.lines.get(), 60)) is not None:
            if msg.get("step") == step:
                return msg
        raise AssertionError(f"no {step}: {self.seen}")

    async def done(self) -> list[dict[str, Any]]:
        await asyncio.wait_for(self.task, 60)
        return self.seen


async def admin(rt: Path, request: dict[str, Any]) -> list[dict[str, Any]]:
    return await Admin(rt / "admin.sock", request).done()


@pytest.fixture
async def daemons(relay: str, short_tmp: Path) -> AsyncIterator[dict[str, Daemon]]:
    made = {}
    for name in ("laptop", "devbox"):
        rt, st = short_tmp / name / "rt", short_tmp / name / "st"
        rt.mkdir(parents=True)
        d = Daemon(rt, st, machine_name=name, flush_secs=0.2)
        await d.start()
        made[name] = d
    yield made
    for d in made.values():
        await d.close()


def rt(d: Daemon) -> Path:
    return d.admin.path.parent


async def run_cli(capsys: pytest.CaptureFixture[str], d: Daemon, *args: str) -> str:
    await asyncio.to_thread(cli.main, ["--runtime-dir", str(rt(d)), *args])
    return capsys.readouterr().out


async def test_set_up_pair_and_drive_through_the_admin_socket(daemons, relay, capsys):
    laptop, devbox = daemons["laptop"], daemons["devbox"]
    [not_yet] = await admin(rt(laptop), {"op": "pair"})
    assert not_yet["ok"] is False
    assert "setup" in not_yet["fix"]
    out = await run_cli(capsys, laptop, "status")
    assert "not connected" in out

    [no_relay] = await admin(rt(devbox), {"op": "setup"})  # there is no default relay
    assert no_relay["ok"] is False
    assert "--relay" in no_relay["fix"]
    await run_cli(capsys, laptop, "setup", "--relay", relay, "--device")
    [ok] = await admin(rt(devbox), {"op": "setup", "relay": relay})
    assert ok == {"ok": True, "machine": "devbox", "device": False}

    offer = Admin(rt(laptop) / "admin.sock", {"op": "pair"}, answer=True)
    link = (await offer.until("link"))["url"]
    joined = await Admin(
        rt(devbox) / "admin.sock", {"op": "pair", "link": link}, answer=True
    ).done()
    offered = await offer.done()
    assert joined[-1]["step"] == "done"
    assert offered[-1]["step"] == "done"

    pi = FakePi()
    devbox.registry.register(
        pi, {"t": "register", "session": "s1", "name": "refactor", "cwd": "/w"}
    )
    await eventually(lambda: laptop.machine and laptop.machine.device.sessions())
    out = await run_cli(capsys, laptop, "sessions")
    assert "devbox" in out
    assert "refactor" in out
    await run_cli(capsys, laptop, "prompt", "devbox", "refactor", "run the tests")
    await eventually(lambda: pi.sent)
    assert pi.sent[-1] == {"t": "prompt", "text": "run the tests", "from": "laptop"}
    out = await run_cli(capsys, devbox, "status")
    assert "fleet   laptop" in out


async def paired(daemons: dict[str, Daemon], relay: str) -> tuple[Daemon, Daemon]:
    laptop, devbox = daemons["laptop"], daemons["devbox"]
    await admin(rt(laptop), {"op": "setup", "relay": relay, "device": True})
    await admin(rt(devbox), {"op": "setup", "relay": relay})
    offer = Admin(rt(laptop) / "admin.sock", {"op": "pair"}, answer=True)
    link = (await offer.until("link"))["url"]
    await Admin(rt(devbox) / "admin.sock", {"op": "pair", "link": link}, answer=True).done()
    assert (await offer.done())[-1]["step"] == "done"
    return laptop, devbox


async def test_watching_a_session_streams_its_draft_live(daemons, relay):
    laptop, devbox = await paired(daemons, relay)
    pi = FakePi()
    devbox.registry.register(
        pi, {"t": "register", "session": "s1", "name": "refactor", "cwd": "/w"}
    )
    assert laptop.machine is not None
    await eventually(laptop.machine.device.sessions)
    group = laptop.machine.device.sessions()[0]["group"]

    reader, writer = await asyncio.open_unix_connection(str(rt(laptop) / "admin.sock"))
    request = {"op": "watch", "group": group, "session": "s1"}
    writer.write(json.dumps(request).encode() + b"\n")
    first = json.loads(await asyncio.wait_for(reader.readline(), 10))
    assert first["t"] == "session"  # its line of the host's list
    assert first["state"] == "idle"
    state = json.loads(await asyncio.wait_for(reader.readline(), 10))
    assert state["t"] == "state"

    # devbox's Pi is told someone watches, and its draft reaches the laptop live.
    await eventually(lambda: {"t": "watch", "on": True, "devices": ["laptop"]} in pi.sent)
    devbox.registry.apply("s1", {"t": "draft", "text": "Refactoring the"})
    seen = []
    while not seen or seen[-1]["t"] != "draft":
        seen.append(json.loads(await asyncio.wait_for(reader.readline(), 10)))
    assert seen[-1] == {"t": "draft", "session": "s1", "text": "Refactoring the"}

    writer.close()
    await eventually(lambda: pi.sent[-1] == {"t": "watch", "on": False, "devices": []})


async def test_a_device_starts_pi_on_another_machine(daemons, relay, tmp_path, monkeypatch):
    laptop, devbox = await paired(daemons, relay)
    record = tmp_path / "ran"
    script = tmp_path / "fake-pi.sh"
    script.write_text(f'#!/bin/sh\nprintf "%s\\n" "$PWD" "$@" > {record}\nsleep 30\n')
    script.chmod(0o755)
    work = tmp_path / "project"
    work.mkdir()
    launcher = {"argv": [str(script)], "path": "/usr/bin:/bin"}
    devbox.registry.register(
        FakePi(),
        {"t": "register", "session": "s1", "name": "x", "cwd": str(work), "launcher": launcher},
    )
    machine = laptop.machine
    assert machine is not None
    await eventually(lambda: [h for h in machine.device.hosts.values() if h.dirs])
    [hosts] = await admin(rt(laptop), {"op": "hosts"})
    assert hosts["hosts"][0]["name"] == "devbox"
    assert hosts["hosts"][0]["dirs"] == [str(work)]
    group = hosts["hosts"][0]["group"]

    with tempfile.TemporaryDirectory(prefix="tm-") as d:
        monkeypatch.setenv("TMUX_TMPDIR", d)
        try:
            [started] = await admin(
                rt(laptop),
                {"op": "new_session", "group": group, "cwd": str(work), "prompt": "fix it"},
            )
            assert started == {"ok": True, "cwd": str(work)}
            await eventually(lambda: record.exists() and "fix it" in record.read_text())
            assert record.read_text().splitlines() == [str(work), "--", "fix it"]
            [missing] = await admin(
                rt(laptop), {"op": "new_session", "group": group, "cwd": "/nowhere/at/all"}
            )
            assert missing["ok"] is False
            assert "isn't a directory" in missing["error"]
        finally:
            kill = await asyncio.create_subprocess_exec("tmux", "kill-server")
            await kill.wait()


async def test_removing_and_leaving_through_the_admin_socket(daemons, relay):
    laptop, devbox = await paired(daemons, relay)
    machine = laptop.machine
    assert machine is not None
    await eventually(lambda: "devbox" in machine.state.names.values())
    [unknown] = await admin(rt(laptop), {"op": "remove", "name": "nobody"})
    assert unknown["ok"] is False
    [host_only] = await admin(rt(devbox), {"op": "remove", "name": "laptop"})
    assert host_only["ok"] is False
    [removed] = await admin(rt(laptop), {"op": "remove", "name": "devbox"})
    assert removed["ok"] is True
    await eventually(lambda: devbox.state.fleet is None)
    [not_in] = await admin(rt(devbox), {"op": "leave"})
    assert not_in["ok"] is False
    [left] = await admin(rt(laptop), {"op": "leave"})
    assert left == {"ok": True}


async def test_journals_survive_restarts_on_both_sides(daemons, relay):
    laptop, devbox = await paired(daemons, relay)
    pi = FakePi()
    devbox.registry.register(pi, {"t": "register", "session": "s1", "name": "fix", "cwd": "/w"})
    devbox.registry.apply("s1", {"t": "entry", "entry": {"key": "a", "kind": "user", "text": "hi"}})
    assert laptop.machine is not None
    await eventually(
        lambda: laptop.machine and any(h.entries for h in laptop.machine.device.hosts.values())
    )

    restarted = {}
    for name, d in (("laptop", laptop), ("devbox", devbox)):
        await d.close()
        again = Daemon(rt(d), d.state_dir, machine_name=name, flush_secs=0.2)
        await again.start()
        restarted[name] = again
        daemons[name] = again  # the fixture closes these
    devbox2, laptop2 = restarted["devbox"], restarted["laptop"]
    assert devbox2.registry.sessions["s1"].entries[0].key == "a"
    assert devbox2.registry.sessions["s1"].ended_at is not None
    machine = laptop2.machine
    assert machine is not None
    await eventually(
        lambda: [e for h in machine.device.hosts.values() for e in h.entries.get("s1", [])]
    )


async def test_a_question_on_devbox_shows_in_the_laptops_pi(daemons, relay):
    laptop, devbox = await paired(daemons, relay)
    here = FakePi()  # a Pi open on the laptop
    laptop.registry.register(here, {"t": "register", "session": "l1", "name": "x", "cwd": "/w"})
    there = FakePi()
    devbox.registry.register(there, {"t": "register", "session": "s1", "name": "fix", "cwd": "/w"})
    machine = laptop.machine
    assert machine is not None
    await eventually(machine.device.sessions)
    devbox.registry.apply("s1", {"t": "ask", "id": "q1", "kind": "confirm", "title": "Run it?"})
    await eventually(lambda: [m for m in here.sent if m["t"] == "notify"])
    [notice] = [m for m in here.sent if m["t"] == "notify"]
    assert notice == {
        "t": "notify",
        "text": "pi-connect: devbox · fix needs you: Run it?",
        "level": "warning",
    }


async def test_a_device_resumes_an_ended_session(daemons, relay, tmp_path, monkeypatch):
    laptop, devbox = await paired(daemons, relay)
    record = tmp_path / "ran"
    script = tmp_path / "fake-pi.sh"
    script.write_text(f'#!/bin/sh\nprintf "%s\\n" "$PWD" "$@" > {record}\nsleep 30\n')
    script.chmod(0o755)
    work = tmp_path / "project"
    work.mkdir()
    launcher = {"argv": [str(script)], "path": "/usr/bin:/bin"}
    running, ended = FakePi(), FakePi()
    devbox.registry.register(
        running,
        {"t": "register", "session": "s1", "name": "live", "cwd": str(work), "launcher": launcher},
    )
    devbox.registry.register(
        ended, {"t": "register", "session": "s2", "name": "old", "cwd": str(work)}
    )
    devbox.registry.detach("s2", ended)
    machine = laptop.machine
    assert machine is not None
    await eventually(lambda: len(machine.device.sessions()) == 2)
    group = machine.device.sessions()[0]["group"]

    with tempfile.TemporaryDirectory(prefix="tm-") as d:
        monkeypatch.setenv("TMUX_TMPDIR", d)
        try:
            [still] = await admin(rt(laptop), {"op": "resume", "group": group, "session": "s1"})
            assert "still running" in still["error"]
            [nope] = await admin(rt(laptop), {"op": "resume", "group": group, "session": "zz"})
            assert "no such session" in nope["error"]
            [ok] = await admin(rt(laptop), {"op": "resume", "group": group, "session": "s2"})
            assert ok == {"ok": True, "cwd": str(work)}
            await eventually(lambda: record.exists() and "s2" in record.read_text())
            assert record.read_text().splitlines() == [
                str(work),
                "--session",
                "s2",
                "--name",
                "old",
            ]
        finally:
            kill = await asyncio.create_subprocess_exec("tmux", "kill-server")
            await kill.wait()


async def test_following_every_session_streams_the_list_as_it_changes(daemons, relay):
    laptop, devbox = await paired(daemons, relay)
    reader, writer = await asyncio.open_unix_connection(str(rt(laptop) / "admin.sock"))
    writer.write(json.dumps({"op": "follow"}).encode() + b"\n")
    first = json.loads(await asyncio.wait_for(reader.readline(), 10))
    assert first["t"] == "sessions"
    devbox.registry.register(
        FakePi(), {"t": "register", "session": "s7", "name": "new", "cwd": "/w"}
    )
    names: list[str] = []
    while "new" not in names:
        msg = json.loads(await asyncio.wait_for(reader.readline(), 20))
        names = [s["name"] for s in msg["remote"]]
    assert msg["remote"][0]["machine"] == "devbox"
    assert msg["remote"][0]["online"] is True
    writer.close()


async def test_a_slow_start_runs_once_when_the_handler_times_out(relay, short_tmp, monkeypatch):
    """A start that outlives the runtime's handler timeout is delivered again; Pi must
    still start once for its request id."""
    monkeypatch.setattr(node, "HANDLER_TIMEOUT_SECS", 1)
    starts: list[Any] = []

    async def slow_spawn(_launcher: Any, cwd: Any, **_kw: Any) -> None:
        starts.append(cwd)
        await asyncio.sleep(2.5)  # tmux held up past the handler timeout

    monkeypatch.setattr(fleet, "spawn", slow_spawn)
    made = {}
    for name in ("laptop", "devbox"):
        r, s = short_tmp / name / "rt", short_tmp / name / "st"
        r.mkdir(parents=True)
        made[name] = d = Daemon(r, s, machine_name=name, flush_secs=0.2)
        await d.start()
    try:
        laptop, devbox = await paired(made, relay)
        devbox.registry.register(
            FakePi(), {"t": "register", "session": "s1", "name": "x", "cwd": "/w"}
        )
        machine = laptop.machine
        assert machine is not None
        await eventually(lambda: machine.device.hosts)
        [group] = machine.device.hosts
        [started] = await admin(rt(laptop), {"op": "new_session", "group": group, "cwd": "/w"})
        await asyncio.sleep(4)  # room for any redelivery to start Pi again
        assert starts == ["/w"]
        assert started == {"ok": True, "cwd": "/w"}
    finally:
        for d in made.values():
            await d.close()
