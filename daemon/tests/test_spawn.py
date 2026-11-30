import asyncio
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from pi_connect.spawn import (
    Launcher,
    SpawnError,
    command,
    directory,
    recent_dirs,
    spawn,
)


@pytest.fixture
def own_tmux(monkeypatch) -> Iterator[Path]:
    """A tmux server of the test's own, never the person's."""
    import tempfile  # noqa: PLC0415

    with tempfile.TemporaryDirectory(prefix="tm-") as d:
        monkeypatch.setenv("TMUX_TMPDIR", d)
        monkeypatch.delenv("TMUX", raising=False)
        yield Path(d)
        subprocess.run(["tmux", "kill-server"], check=False, capture_output=True)  # noqa: S607


def test_a_launcher_is_checked():
    good = {"argv": ["/usr/bin/node", "/opt/pi/cli.js"], "path": "/usr/bin"}
    launcher = Launcher.parse(good)
    assert launcher == Launcher(("/usr/bin/node", "/opt/pi/cli.js"), "/usr/bin")
    assert launcher.public() == good
    for bad in (None, {"argv": [], "path": ""}, {"argv": ["node"], "path": ""}, {"argv": ["/n"]}):
        assert Launcher.parse(bad) is None


def test_the_command_passes_the_name_and_prompt_as_arguments():
    launcher = Launcher(("/n", "/pi.js"), "")
    assert command(launcher, None, None) == ["/n", "/pi.js"]
    assert command(launcher, "fix", "-rf; echo") == [
        "/n",
        "/pi.js",
        "--name",
        "fix",
        "--",
        "-rf; echo",
    ]


def test_only_existing_absolute_directories(tmp_path: Path):
    assert directory(str(tmp_path)) == tmp_path.resolve()
    for bad in (None, " ", "relative/dir", str(tmp_path / "missing")):
        with pytest.raises(SpawnError):
            directory(bad)


def test_recent_dirs_are_existing_unique_and_newest_first(tmp_path: Path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    sessions = [
        {"cwd": str(a), "last_at": 1},
        {"cwd": str(b), "last_at": 3},
        {"cwd": str(a), "last_at": 2},
        {"cwd": str(tmp_path / "gone"), "last_at": 4},
    ]
    assert recent_dirs(sessions) == [str(b), str(a)]


async def test_spawn_needs_a_launcher(tmp_path: Path):
    with pytest.raises(SpawnError, match="start it once"):
        await spawn(None, str(tmp_path))


async def test_spawn_runs_pi_in_a_tmux_window_with_its_path(own_tmux: Path, tmp_path: Path):
    record = tmp_path / "ran"
    script = tmp_path / "fake-pi.sh"
    script.write_text(f'#!/bin/sh\nprintf "%s\\n" "$PWD" "$PATH" "$@" > {record}\nsleep 30\n')
    script.chmod(0o755)
    work = tmp_path / "project"
    work.mkdir()
    launcher = Launcher((str(script),), "/opt/tools/bin:/usr/bin:/bin")
    await spawn(launcher, str(work), name="fix  it", prompt="go; rm -rf /", tmux_session="pc-test")
    await spawn(launcher, str(work), tmux_session="pc-test")  # a second window, same session
    for _ in range(50):
        if record.exists() and record.read_text().count("\n") >= 2:
            break
        await asyncio.sleep(0.1)
    lines = record.read_text().splitlines()
    assert lines[0] == str(work.resolve())
    assert lines[1] == "/opt/tools/bin:/usr/bin:/bin"
    windows = subprocess.run(  # noqa: ASYNC221
        ["tmux", "list-windows", "-t", "=pc-test", "-F", "#{window_name}"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
        env=os.environ,
    ).stdout.splitlines()
    assert windows[0] == "fix it"
    assert len(windows) == 2


async def test_spawn_reports_a_missing_tmux(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(SpawnError, match="tmux isn't installed"):
        await spawn(Launcher(("/bin/true",), ""), str(tmp_path))
