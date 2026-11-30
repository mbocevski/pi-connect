"""The machine's AgentConnect node: the embedded runtime, and the human's API.

pi-connectd embeds the AgentConnect runtime as a library (ADR-001). Agent-scope
operations go through the SDK in-process. The human-only ones (approving joins,
the emoji check, roles, ownership, removal) exist only as local API routes that
take the human token (AgentConnect ADR-005), so the node calls its own runtime's
socket with it. pi-connectd is the human's tool here: it makes those calls only
when the person asked for them through the admin socket (pairing, removal).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
from agentconnect.sockets import local_async_transport
from agentconnect.tokens import HUMAN_TOKEN_FILE
from agentconnect_sdk import AgentConnect, AgentConnectError, Event, Group, Message

log = logging.getLogger(__name__)

MessageHandler = Callable[[Message, Group], Awaitable[None]]
EventHandler = Callable[[Event, Group | None], Awaitable[None]]
#: How long the runtime lets a handler run before it cancels it and delivers the
#: message again (AgentConnect's own default).
HANDLER_TIMEOUT_SECS = 120


class HumanApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.status, self.code, self.message = status, code, message


class Node:
    """One identity: this machine's member id in every group it is in.

    The keys live in 0600 files in ``data_dir`` (``keystore = "file"``), not the
    OS keyring: a user service can start before the keyring is unlocked, and
    AgentConnect's ``auto`` would then pick files on one boot and the keyring on
    the next, losing the identity.
    """

    def __init__(self, data_dir: Path, relay: str, name: str) -> None:
        self.data_dir = data_dir
        self.name = name
        data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        config = data_dir / "pi-connect.toml"
        config.write_text(
            '[daemon]\nkeystore = "file"\n\n'
            f"[sdk]\nhandler_timeout_secs = {HANDLER_TIMEOUT_SECS}\n",
            encoding="utf-8",
        )
        self.ac = AgentConnect.embedded(
            data_dir=data_dir, relay=relay, display_name=name, config=config
        )
        self._human: httpx.AsyncClient | None = None

    async def start(self) -> None:
        await self.ac.start()
        host = self.ac._host
        if host is None:  # pragma: no cover - embedded() always has a host
            raise RuntimeError("not an embedded node")
        token = (self.data_dir / HUMAN_TOKEN_FILE).read_text(encoding="ascii").strip()
        self._human = httpx.AsyncClient(
            transport=local_async_transport(host.config.socket_path, self.data_dir),
            base_url="http://agentconnectd",
            headers={"authorization": f"Bearer {token}"},
            timeout=30,
        )

    async def close(self) -> None:
        if self._human is not None:
            await self._human.aclose()
            self._human = None
        await self.ac.aclose()

    def on_message(self, handler: MessageHandler) -> None:
        self.ac.on_message(handler)

    def on_task(self, handler: MessageHandler) -> None:
        self.ac.on_task(handler)

    def on_event(self, handler: EventHandler) -> None:
        self.ac.on_event(handler)

    async def serve(self) -> None:
        await self.ac.serve()

    async def identity(self) -> str:
        status = await self.ac.status()
        return str(status["identity"])

    # -- the human's routes ------------------------------------------------

    async def human(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        if self._human is None:
            raise RuntimeError("the node isn't started")
        resp = await self._human.request(method, path, json=body)
        data = resp.json()
        if resp.status_code != httpx.codes.OK:
            raise HumanApiError(
                resp.status_code, data.get("code", "error"), data.get("message", "")
            )
        return data

    async def create_group(self, name: str, policy: dict[str, Any]) -> str:
        reply = await self.human("POST", "/v0/groups", {"name": name, "policy": policy})
        return str(reply["group_id"])

    async def invite(self, group_id: str, *, ttl_secs: int, max_uses: int = 1) -> str:
        reply = await self.human(
            "POST", f"/v0/groups/{group_id}/invites", {"ttl_secs": ttl_secs, "max_uses": max_uses}
        )
        return str(reply["url"])

    async def accept(self, url: str) -> dict[str, Any]:
        return await self.human(
            "POST", "/v0/invites/accept", {"url": url, "display_name": self.name}
        )

    async def join_requests(self, group_id: str) -> list[dict[str, Any]]:
        reply = await self.human("GET", "/v0/approvals")
        return [
            a
            for a in reply["approvals"]
            if a.get("kind") == "join" and a.get("group_id") == group_id
        ]

    async def approve(self, request_id: str) -> None:
        await self.human("POST", f"/v0/approvals/{request_id}/approve", {})

    async def reject(self, request_id: str) -> None:
        await self.human("POST", f"/v0/approvals/{request_id}/reject")

    async def group(self, group_id: str) -> dict[str, Any]:
        return await self.human("GET", f"/v0/groups/{group_id}")

    async def set_role(self, group_id: str, identity: str, role: str) -> None:
        await self.human("POST", f"/v0/groups/{group_id}/members/{identity}/role", {"role": role})

    async def transfer(self, group_id: str, identity: str) -> None:
        await self.human("POST", f"/v0/groups/{group_id}/owner", {"identity": identity})

    async def remove(self, group_id: str, identity: str) -> None:
        await self.human("POST", f"/v0/groups/{group_id}/members/{identity}/remove", {})

    async def leave(self, group_id: str) -> str:
        reply = await self.human("POST", f"/v0/groups/{group_id}/leave")
        return str(reply["status"])

    async def send(  # noqa: PLR0913
        self,
        group_id: str,
        body: dict[str, Any],
        *,
        kind: str = "a2a.message",
        to: list[str] | None = None,
        reply_to: list[str] | None = None,
        addressee: list[str] | None = None,
    ) -> str:
        """Send as the human (hop 0): what a device sends on its person's behalf."""
        msg: dict[str, Any] = {"body": body, "kind": kind, "to": to or ["*"]}
        if reply_to:
            msg["reply_to"] = reply_to
        if addressee:
            msg["addressee"] = addressee
        reply = await self.human("POST", f"/v0/groups/{group_id}/messages", msg)
        return str(reply["msg_id"])

    # -- the emoji check (SPEC 11) -----------------------------------------

    async def sas_start(self, group_id: str, identity: str) -> dict[str, Any]:
        return await self.human("POST", f"/v0/groups/{group_id}/members/{identity}/sas", {})

    async def sas_run(self, group_id: str, run: str) -> dict[str, Any]:
        return await self.human("GET", f"/v0/groups/{group_id}/sas/runs/{run}")

    async def sas_same(self, group_id: str, identity: str, run: str) -> None:
        await self.human(
            "POST",
            f"/v0/groups/{group_id}/members/{identity}/verify",
            {"verified": True, "run": run},
        )

    async def sas_differ(self, group_id: str, run: str) -> None:
        await self.human("POST", f"/v0/groups/{group_id}/sas/mismatch", {"run": run})

    async def sas_cancel(self, group_id: str, run: str) -> None:
        await self.human("POST", f"/v0/groups/{group_id}/sas/runs/{run}/cancel")


__all__ = ["AgentConnectError", "HumanApiError", "Node"]
