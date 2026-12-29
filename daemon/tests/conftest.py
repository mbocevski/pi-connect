"""Every test runs on directories of its own, never the person's real pi-connect."""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def private_dirs(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that forgets to choose directories gets throwaway ones: the defaults are
    the installed daemon's (~/.local/state/pi-connect, $XDG_RUNTIME_DIR/pi-connect)."""
    base = Path(tmp_path_factory.mktemp("pc"))
    monkeypatch.setenv("PI_CONNECT_STATE_DIR", str(base / "state"))
    monkeypatch.setenv("PI_CONNECT_RUNTIME_DIR", str(base / "rt"))
    # Inside tmux, $TMUX wins over $TMUX_TMPDIR: a test would reach the person's server.
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.delenv("TMUX_PANE", raising=False)


@pytest.fixture
def own_tmux(private_dirs: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A tmux server of the test's own, never the person's. It is stopped by its socket's
    path (-S), which no environment variable can point at another server."""
    with tempfile.TemporaryDirectory(prefix="tm-") as d:  # short: a socket path has a limit
        monkeypatch.setenv("TMUX_TMPDIR", d)
        yield Path(d)
        sock = Path(d).resolve() / f"tmux-{os.getuid()}" / "default"
        subprocess.run(  # noqa: S603
            ["tmux", "-S", str(sock), "kill-server"],  # noqa: S607
            check=False,
            capture_output=True,
        )
