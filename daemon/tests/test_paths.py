import os
import sys
from pathlib import Path

import pytest

from pi_connect import paths
from pi_connect.paths import ensure_private_dir, runtime_dir


def test_the_override_wins(monkeypatch):
    monkeypatch.setenv("PI_CONNECT_RUNTIME_DIR", "/run/elsewhere")
    assert runtime_dir() == Path("/run/elsewhere")


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS uses Application Support")
def test_xdg_runtime_dir_then_the_users_run_dir_then_tmp(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("PI_CONNECT_RUNTIME_DIR", raising=False)
    xdg = tmp_path / "xdg"
    xdg.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(xdg))
    assert runtime_dir() == xdg / "pi-connect"
    monkeypatch.setattr(paths, "USER_RUN", str(tmp_path))
    # su without -: another user's XDG_RUNTIME_DIR (root's /) doesn't count.
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/")
    assert runtime_dir() == Path(f"/tmp/pi-connect-{os.getuid()}")  # noqa: S108
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    # A shell from su or sudo: systemd's directory for this user, as the service sees it.
    (tmp_path / str(os.getuid())).mkdir()
    assert runtime_dir() == tmp_path / str(os.getuid()) / "pi-connect"
    # No systemd: nothing there.
    (tmp_path / str(os.getuid())).rmdir()
    assert runtime_dir() == Path(f"/tmp/pi-connect-{os.getuid()}")  # noqa: S108


def test_macos_uses_application_support(monkeypatch):
    monkeypatch.delenv("PI_CONNECT_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert runtime_dir() == Path.home() / "Library" / "Application Support" / "pi-connect"


def test_a_private_dir_is_created_and_tightened(tmp_path: Path):
    target = tmp_path / "a" / "b"
    ensure_private_dir(target)
    assert target.stat().st_mode & 0o777 == 0o700
    target.chmod(0o755)
    ensure_private_dir(target)
    assert target.stat().st_mode & 0o777 == 0o700


def test_a_dir_owned_by_someone_else_is_refused(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(os, "getuid", lambda: os.stat(tmp_path).st_uid + 1)
    with pytest.raises(PermissionError):
        ensure_private_dir(tmp_path)
