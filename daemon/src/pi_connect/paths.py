"""Where the daemon keeps its sockets."""

from __future__ import annotations

import os
import sys
from pathlib import Path

#: Where systemd makes each user's runtime directory.
USER_RUN = "/run/user"


def runtime_dir() -> Path:
    """The directory holding `session.sock` and `admin.sock`.

    `PI_CONNECT_RUNTIME_DIR` wins; then `$XDG_RUNTIME_DIR/pi-connect` on Linux and
    `~/Library/Application Support/pi-connect` on macOS. Without `XDG_RUNTIME_DIR` (a
    shell from su or sudo, or no systemd at all): `/run/user/<uid>` when systemd made it
    for this user, as it does for the user service, else `/tmp`. Must match the
    extension's `runtimeDir()`.
    """
    override = os.environ.get("PI_CONNECT_RUNTIME_DIR")
    if override:
        return Path(override)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "pi-connect"
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg and _mine(Path(xdg)):  # su without - keeps another user's
        return Path(xdg) / "pi-connect"
    user_run = Path(USER_RUN) / str(os.getuid())
    if _mine(user_run):
        return user_run / "pi-connect"
    return Path(f"/tmp/pi-connect-{os.getuid()}")  # noqa: S108 (0700, checked in ensure_private_dir)


def _mine(path: Path) -> bool:
    try:
        return path.stat().st_uid == os.getuid()
    except OSError:
        return False


def ensure_private_dir(path: Path) -> None:
    """Create `path` as 0700 and refuse one that someone else owns or others can enter."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = path.lstat()
    if st.st_uid != os.getuid():
        raise PermissionError(f"{path} belongs to uid {st.st_uid}, not to this user")
    if st.st_mode & 0o077:
        path.chmod(0o700)
