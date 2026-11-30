"""pi-connectd: Pi sessions on every device you own, over AgentConnect."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("pi-connectd")
except PackageNotFoundError:  # pragma: no cover - run from a bare source tree
    __version__ = "0.0.0"

#: Version of the local session-socket protocol (docs/protocol.md).
PROTO = 1
