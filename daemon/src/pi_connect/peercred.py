"""Who is on the other end of a Unix socket."""

from __future__ import annotations

import os
import socket
import struct
import sys

_UCRED = struct.Struct("3i")  # pid, uid, gid


def peer_uid(sock: socket.socket) -> int | None:
    """The peer's uid, or None where the platform doesn't say.

    Linux: SO_PEERCRED. Elsewhere (macOS) Python exposes no getpeereid; the socket's
    0700 directory is the guard there (ADR-001).
    """
    if sys.platform.startswith("linux"):
        raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _UCRED.size)
        _pid, uid, _gid = _UCRED.unpack(raw)
        return uid
    return None


def same_user(sock: socket.socket) -> bool:
    uid = peer_uid(sock)
    return uid is None or uid == os.getuid()
