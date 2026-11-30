"""`pi-connect/v1` messages inside AgentConnect (docs/protocol.md "Wire").

Each message is an A2A data part with the media type below. A2A messages may
carry other parts; only ours are read, and only objects with a string `t`.
"""

from __future__ import annotations

import secrets
from typing import Any

MEDIA_TYPE = "application/vnd.pi-connect.v1+json"


def part(msg: dict[str, Any]) -> dict[str, Any]:
    return {"data": msg, "mediaType": MEDIA_TYPE}


def human_body(group_id: str, msg: dict[str, Any]) -> dict[str, Any]:
    """An A2A message from the person (a device's commands, sent with the human token)."""
    return {
        "messageId": secrets.token_hex(16),
        "contextId": group_id,
        "role": "ROLE_USER",
        "parts": [part(msg)],
    }


def decode(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Our messages in a message's parts."""
    out = []
    for p in parts:
        data = p.get("data")
        if (
            p.get("mediaType") == MEDIA_TYPE
            and isinstance(data, dict)
            and isinstance(data.get("t"), str)
        ):
            out.append(data)
    return out
