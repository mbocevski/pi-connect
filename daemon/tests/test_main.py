import asyncio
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
