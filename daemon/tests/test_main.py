import asyncio
import os
from pathlib import Path

import pytest

from pi_connect import __main__ as daemon


async def test_run_serves_the_session_socket_until_stopped(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PI_CONNECT_RUNTIME_DIR", str(tmp_path / "rt"))
    stop = asyncio.Event()
    task = asyncio.create_task(daemon.run(stop))
    sock = tmp_path / "rt" / "session.sock"
    async with asyncio.timeout(2):
        while not sock.exists():  # noqa: ASYNC110 (the server binds on its own task)
            await asyncio.sleep(0.01)
    assert (tmp_path / "rt").stat().st_mode & 0o777 == 0o700
    stop.set()
    await asyncio.wait_for(task, 2)
    assert not sock.exists()


def test_main_exits_with_the_fix_when_the_socket_path_is_too_long(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PI_CONNECT_RUNTIME_DIR", str(tmp_path / ("d" * 120)))
    with pytest.raises(SystemExit) as exc:
        daemon.main()
    assert exc.value.code == 1


def test_the_daemon_binary_also_runs_the_cli(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["pi-connectd", "cli", "--help"])
    with pytest.raises(SystemExit):
        daemon.main()
    assert "pi-connect" in capsys.readouterr().out


async def test_a_second_daemon_leaves_the_first_alone(tmp_path: Path, monkeypatch):
    """Without a service manager two Pis may start it at once: one runs, and the other
    exits without touching its sockets."""
    monkeypatch.setenv("PI_CONNECT_RUNTIME_DIR", str(tmp_path / "rt"))
    stop = asyncio.Event()
    first = asyncio.create_task(daemon.run(stop))
    states = Path(os.environ["PI_CONNECT_STATE_DIR"])  # the lock is with the store
    sock = tmp_path / "rt" / "session.sock"
    async with asyncio.timeout(2):
        while not sock.exists():  # noqa: ASYNC110 (the server binds on its own task)
            await asyncio.sleep(0.01)
    pid = (states / daemon.PID_FILE).read_text().strip()
    assert pid == str(os.getpid())
    inode = sock.stat().st_ino
    assert await asyncio.wait_for(daemon.run(asyncio.Event()), 2) is False  # at once
    assert sock.stat().st_ino == inode
    stop.set()
    await asyncio.wait_for(first, 2)
    # The lock went with the first: a new daemon may run.
    again = asyncio.Event()
    third = asyncio.create_task(daemon.run(again))
    async with asyncio.timeout(2):
        while not sock.exists():  # noqa: ASYNC110
            await asyncio.sleep(0.01)
    again.set()
    await asyncio.wait_for(third, 2)


def test_main_fails_when_another_daemon_runs(monkeypatch):
    """A failure, so systemd tries the service again once the other copy is gone."""

    async def busy() -> bool:
        return False

    monkeypatch.setattr(daemon, "run", busy)
    monkeypatch.setattr(daemon.sys, "argv", ["pi-connectd"])
    with pytest.raises(SystemExit) as exc:
        daemon.main()
    assert exc.value.code == 1
