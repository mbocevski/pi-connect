import json
import socket
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from pi_connect import cli

Script = Callable[[dict[str, Any], Callable[[], dict[str, Any] | None]], list[dict[str, Any]]]


@pytest.fixture
def fake_admin(tmp_path: Path) -> Iterator[Callable[[Script], list[dict[str, Any]]]]:
    """A fake admin socket; each test gives it a script: request -> lines to send."""
    received: list[dict[str, Any]] = []
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(tmp_path / "admin.sock"))
    server.listen()
    scripts: list[Script] = []

    def serve() -> None:
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn, conn.makefile("rw") as f:
                request = json.loads(f.readline())
                received.append(request)

                def read() -> dict[str, Any] | None:
                    line = f.readline()
                    if not line:
                        return None
                    msg = json.loads(line)
                    received.append(msg)
                    return msg

                for line in scripts[0](request, read):
                    f.write(json.dumps(line) + "\n")
                    f.flush()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    def use(script: Script) -> list[dict[str, Any]]:
        scripts[:] = [script]
        return received

    cli.Admin.directory = tmp_path
    yield use
    server.close()
    cli.Admin.directory = None


def run(tmp_path: Path, *args: str) -> None:
    cli.main(["--runtime-dir", str(tmp_path), *args])


def test_status_of_a_machine_not_set_up(fake_admin, tmp_path, capsys):
    fake_admin(lambda r, _: [{"ok": True, "machine": "devbox", "device": False, "relay": None}])
    run(tmp_path, "status")
    assert "not connected" in capsys.readouterr().out


def test_status_and_setup(fake_admin, tmp_path, capsys):
    status: dict[str, Any] = {"ok": True, "machine": "laptop", "device": True, "relay": "wss://r"}
    status |= {"connected": True, "members": ["devbox"], "sessions": 2}
    setup = {"ok": True, "machine": "lap", "device": False}
    seen = fake_admin(lambda r, _: [status if r["op"] == "status" else setup])
    run(tmp_path, "status")
    out = capsys.readouterr().out
    assert "laptop (device)" in out
    assert "fleet   devbox" in out
    run(tmp_path, "setup", "--relay", "wss://r", "--name", "lap", "--host")
    assert seen[-1] == {"op": "setup", "relay": "wss://r", "name": "lap", "device": False}


def test_status_says_to_pair_again_after_an_upgrade(fake_admin, tmp_path, capsys):
    status = {"ok": True, "machine": "laptop", "device": True, "relay": "wss://r"}
    fake_admin(lambda r, _: [status | {"connected": True, "sessions": 0, "pair_again": True}])
    run(tmp_path, "status")
    assert "run pi-connect pair" in capsys.readouterr().out


def test_an_error_shows_its_fix_and_exits_1(fake_admin, tmp_path, capsys):
    fake_admin(lambda r, _: [{"ok": False, "error": "not set up", "fix": "Run /connect."}])
    with pytest.raises(SystemExit) as e:
        run(tmp_path, "sessions")
    assert e.value.code == 1
    assert capsys.readouterr().err == "not set up\nRun /connect.\n"


def test_without_a_daemon_it_says_how_to_start_one(tmp_path, capsys):
    with pytest.raises(SystemExit):
        run(tmp_path, "status")
    assert "isn't running" in capsys.readouterr().err


def pairing(answer_seen: list[Any]) -> Script:
    def script(_request: dict[str, Any], read: Callable[[], dict[str, Any] | None]) -> Any:
        yield {"step": "link", "url": "https://r/i/x"}
        yield {"step": "joined", "peer": "devbox"}
        code = {"step": "code", "emoji": "🐶 🐱", "words": "Dog, Cat", "decimal": "1"}
        yield code | {"names": ["laptop", "devbox"]}
        answer_seen.append(read())
        yield {"step": "confirmed"}
        yield {"step": "done", "peer": "devbox"}

    return script


def test_pairing_shows_the_code_and_sends_the_answer(fake_admin, tmp_path, capsys, monkeypatch):
    answers: list[Any] = []
    fake_admin(pairing(answers))
    monkeypatch.setattr("builtins.input", lambda _prompt: "y")
    run(tmp_path, "pair")
    out = capsys.readouterr().out
    assert "pi-connect pair https://r/i/x" in out
    assert "🐶 🐱" in out
    assert "laptop · devbox" in out
    assert "Paired with devbox." in out
    assert answers == [{"answer": True}]


def test_a_failed_pairing_says_why(fake_admin, tmp_path, capsys):
    def script(request: dict[str, Any], _read: Any) -> list[dict[str, Any]]:
        assert request == {"op": "pair", "link": "https://r/i/x"}
        return [{"step": "waiting"}, {"step": "failed", "error": "timed out", "fix": "Again."}]

    fake_admin(script)
    with pytest.raises(SystemExit):
        run(tmp_path, "pair", "https://r/i/x")
    assert "Pairing failed: timed out\nAgain." in capsys.readouterr().err


def test_sessions_and_prompt(fake_admin, tmp_path, capsys):
    remote = {"session": "s1", "name": "fix", "state": "idle", "machine": "devbox", "group": "g"}
    local = {"session": "s9", "name": "here", "state": "working"}
    seen = fake_admin(
        lambda r, _: (
            [{"ok": True, "local": [local], "remote": [remote]}]
            if r["op"] == "sessions"
            else [{"ok": True}]
        )
    )
    run(tmp_path, "sessions")
    out = capsys.readouterr().out
    assert "devbox" in out
    assert "here" in out
    run(tmp_path, "prompt", "devbox", "fix", "go")
    assert seen[-1] == {
        "op": "send",
        "group": "g",
        "msg": {"t": "prompt", "session": "s1", "text": "go"},
    }
    with pytest.raises(SystemExit):
        run(tmp_path, "prompt", "devbox", "nope", "go")


def test_no_sessions(fake_admin, tmp_path, capsys):
    fake_admin(lambda r, _: [{"ok": True, "local": [], "remote": []}])
    run(tmp_path, "sessions")
    assert capsys.readouterr().out == "No sessions.\n"


def test_remove_and_leave(fake_admin, tmp_path, capsys):
    seen = fake_admin(lambda r, _: [{"ok": True, "removed": r.get("name", "")}])
    run(tmp_path, "remove", "phone")
    assert seen[-1] == {"op": "remove", "name": "phone"}
    run(tmp_path, "leave")
    assert seen[-1] == {"op": "leave"}
    out = capsys.readouterr().out
    assert "Removed phone" in out
    assert "left its fleet" in out


def test_setup_without_a_relay_leaves_it_to_the_daemon(fake_admin, tmp_path):
    seen = fake_admin(lambda r, _: [{"ok": True, "machine": "devbox", "device": False}])
    run(tmp_path, "setup")
    assert seen[-1] == {"op": "setup"}  # the daemon refuses a new machine without a relay


def test_remove_with_move(fake_admin, tmp_path, capsys):
    seen = fake_admin(lambda r, _: [{"ok": True, "removed": "laptop", "moved": True}])
    run(tmp_path, "remove", "--move", "laptop")
    assert seen[-1] == {"op": "remove", "name": "laptop", "move": True}
    assert "Moving your fleet to new groups without laptop" in capsys.readouterr().out
