"""Every test runs on directories of its own, never the person's real pi-connect."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def private_dirs(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that forgets to choose directories gets throwaway ones: the defaults are
    the installed daemon's (~/.local/state/pi-connect, $XDG_RUNTIME_DIR/pi-connect)."""
    base = Path(tmp_path_factory.mktemp("pc"))
    monkeypatch.setenv("PI_CONNECT_STATE_DIR", str(base / "state"))
    monkeypatch.setenv("PI_CONNECT_RUNTIME_DIR", str(base / "rt"))
