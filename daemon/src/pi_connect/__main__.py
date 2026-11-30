"""`pi-connectd`: run the daemon in the foreground (the user service runs this)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import sys

from . import __version__
from .daemon import Daemon
from .local import SocketPathTooLongError
from .paths import ensure_private_dir, runtime_dir
from .state import state_dir

log = logging.getLogger("pi_connect")

PRUNE_EVERY_SECS = 3600


async def run(stop: asyncio.Event | None = None) -> None:
    """Serve until SIGINT or SIGTERM, or until `stop` is set."""
    directory = runtime_dir()
    ensure_private_dir(directory)
    states = state_dir()
    ensure_private_dir(states)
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
        asyncio.run(run())
    except (SocketPathTooLongError, PermissionError) as e:
        log.error("%s", e)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
