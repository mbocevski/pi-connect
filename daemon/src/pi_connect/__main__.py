"""`pi-connectd`: run the daemon in the foreground (the user service runs this)."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import logging
import os
import signal
import sys
from pathlib import Path

from . import __version__
from .daemon import Daemon
from .local import SocketPathTooLongError
from .paths import ensure_private_dir, runtime_dir
from .state import state_dir

log = logging.getLogger("pi_connect")

PRUNE_EVERY_SECS = 3600
#: In the state directory, which every copy for the user shares (the MLS store, the
#: state): held locked while the daemon runs, with its pid. One daemon per user, and
#: the extension stops this one by it where no service manager does (no systemd).
PID_FILE = "pi-connectd.pid"


def hold_pid_file(directory: Path) -> int | None:
    """Lock `directory/pi-connectd.pid` and write this pid in it; None if another
    pi-connectd holds it. The lock ends with the process, however it ends."""
    fd = os.open(directory / PID_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    os.ftruncate(fd, 0)
    os.write(fd, f"{os.getpid()}\n".encode())
    return fd


async def run(stop: asyncio.Event | None = None) -> bool:
    """Serve until SIGINT or SIGTERM, or until `stop` is set. False, at once, when
    another pi-connectd of this user runs."""
    directory = runtime_dir()
    ensure_private_dir(directory)
    states = state_dir()
    ensure_private_dir(states)
    held = hold_pid_file(states)
    if held is None:
        # Two Pis starting it at once, or a service and a hand-started copy: the
        # second must not take over the first's sockets, or share its store.
        log.warning("pi-connectd is already running (%s)", states / PID_FILE)
        return False
    try:
        await _serve(directory, states, stop)
        return True
    finally:
        # The file stays: deleting it would let one daemon lock the deleted file while
        # another locks a new one. Its pid counts only while a daemon answers.
        os.close(held)


async def _serve(directory: Path, states: Path, stop: asyncio.Event | None) -> None:
    daemon = Daemon(directory, states)
    await daemon.start()
    log.info("pi-connectd %s listening in %s", __version__, directory)

    if stop is None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
    try:
        while not stop.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), PRUNE_EVERY_SECS)
            daemon.registry.prune()
    finally:
        await daemon.close()
        log.info("pi-connectd stopped")


def main() -> None:
    """`pi-connectd` runs the daemon; `pi-connectd cli ...` is `pi-connect ...`, so the
    single-file build (one binary) carries both."""
    if len(sys.argv) > 1 and sys.argv[1] == "cli":
        from .cli import main as cli_main  # noqa: PLC0415 - the daemon never needs it

        cli_main(sys.argv[2:])
        return
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # The node calls its own runtime's API for every human operation: not news.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        ran = asyncio.run(run())
    except (SocketPathTooLongError, PermissionError) as e:
        log.error("%s", e)
        raise SystemExit(1) from None
    if not ran:
        # A failure, so that systemd tries the service again once the other copy is gone.
        raise SystemExit(1)


if __name__ == "__main__":
    main()
