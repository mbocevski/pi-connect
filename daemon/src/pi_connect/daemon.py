"""The daemon: the session socket, the admin socket and the machine in its fleet."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import socket
from pathlib import Path
from typing import Any

from agentconnect_sdk import SchemaTooOldError

from . import __version__
from .admin import AdminError, AdminServer, Reply
from .fleet import Machine
from .local import SessionServer, read_object
from .pairing import Pairing
from .registry import Registry
from .spawn import Launcher
from .state import State
from .store import JournalStore

log = logging.getLogger(__name__)

#: How often a device renews a watch while someone looks (hosts lapse it after 90 s).
RENEW_SECS = 60.0
#: How often the follow stream repeats the list when nothing happened.
FOLLOW_SECS = 30.0
#: How long a device waits for a host to say it started a session.
SPAWN_WAIT_SECS = 20.0


def not_set_up() -> AdminError:
    return AdminError(
        "this machine isn't connected yet", "Run /connect in Pi, or pi-connect setup --relay <url>."
    )


class Daemon:
    def __init__(
        self,
        runtime_dir: Path,
        state_dir: Path,
        *,
        registry: Registry | None = None,
        machine_name: str | None = None,
        flush_secs: float | None = None,
    ) -> None:
        self.state_dir = state_dir
        self.state = State.load(state_dir)
        if not self.state.machine:
            self.state.machine = machine_name or socket.gethostname().split(".")[0]
        self.registry = registry or Registry()
        self.registry.launcher = Launcher.parse(self.state.launcher)
        self.store = JournalStore(state_dir / "journals.db")
        self.store.attach(self.registry)
        self.registry.listen(self._on_registry)
        self.sessions = SessionServer(
            self.registry, runtime_dir / "session.sock", machine=self.state.machine
        )
        self.admin = AdminServer(
            runtime_dir / "admin.sock",
            {
                "status": self._status,
                "setup": self._setup,
                "pair": self._pair,
                "sessions": self._sessions,
                "entries": self._entries,
                "send": self._send,
                "watch": self._watch,
                "follow": self._follow,
                "hosts": self._hosts,
                "models": self._models,
                "new_session": self._new_session,
                "resume": self._resume,
                "remove": self._remove,
                "leave": self._leave,
            },
        )
        self.machine: Machine | None = None
        self._flush_secs = flush_secs
        self._pairing: Pairing | None = None
        self._pair_task: asyncio.Future[None] | None = None
        self.renew_secs = RENEW_SECS
        #: How often follow sends the list unprompted: offline marks change with time.
        self.follow_secs = FOLLOW_SECS

    async def start(self) -> None:
        await self.sessions.start()
        await self.admin.start()
        if self.state.relay:
            await self._start_machine()

    async def close(self) -> None:
        if self._pair_task is not None:
            self._pair_task.cancel()
        await self.admin.close()
        await self.sessions.close()
        if self.machine is not None:
            await self.machine.close()
        self.store.close()

    async def _start_machine(self) -> None:
        kwargs: dict[str, Any] = {}
        if self._flush_secs is not None:
            kwargs["flush_secs"] = self._flush_secs
        machine = Machine(self.state, self.state_dir, self.registry, **kwargs)
        try:
            await machine.start()
        except SchemaTooOldError:
            self._set_aside(machine.node.data_dir)
            machine = Machine(self.state, self.state_dir, self.registry, **kwargs)
            await machine.start()
        self.machine = machine
        log.info("connected as %s on %s", self.state.machine, self.state.relay)

    def _set_aside(self, data_dir: Path) -> None:
        """AgentConnect 0.2 can't read what 0.1 kept, and its groups can't be carried
        over: keep the old directory under another name and start outside any fleet."""
        kept = data_dir.with_name(f"{data_dir.name}-0.1")
        n = 1
        while kept.exists():
            n += 1
            kept = data_dir.with_name(f"{data_dir.name}-0.1.{n}")
        # The state first: stopped in between, the next start finds the old directory again.
        self.state = self.state.without_fleet()
        self.state.save(self.state_dir)
        data_dir.rename(kept)
        log.warning(
            "AgentConnect was upgraded and can't read this machine's old data (kept in %s). "
            "Pair this machine again: /connect in Pi, or pi-connect pair.",
            kept,
        )

    def _on_registry(self, event: tuple[str, Any, Any]) -> None:
        kind, _sid, data = event
        if kind == "launcher" and isinstance(data, Launcher):
            self.state.launcher = data.public()
            self.state.save(self.state_dir)

    def _need_machine(self) -> Machine:
        if self.machine is None:
            raise not_set_up()
        return self.machine

    # -- admin operations ----------------------------------------------------

    async def _status(self, _req: dict[str, Any], _reply: Reply, _r: Any) -> dict[str, Any]:
        out: dict[str, Any] = {
            "version": __version__,
            "machine": self.state.machine,
            "device": self.state.device,
            "relay": self.state.relay,
            "in_fleet": self.state.fleet is not None,
            "pair_again": self.state.pair_again,
            "sessions": len([s for s in self.registry.summaries() if not s["ended"]]),
        }
        if self.machine is not None:
            status = await self.machine.node.ac.status()
            out["connected"] = bool(status.get("relay", {}).get("connected"))
            out["hosts"] = sorted(h["name"] for h in self.state.hosts.values())
            out["members"] = sorted(self.state.names.values())
        return out

    async def _setup(self, req: dict[str, Any], _reply: Reply, _r: Any) -> dict[str, Any]:
        relay, name, device = req.get("relay"), req.get("name"), req.get("device")
        if not relay and not self.state.relay:
            raise AdminError(
                "this machine has no relay yet",
                "Name one: pi-connect setup --relay wss://… (the same on every machine).",
            )
        if self.machine is not None and relay and relay != self.state.relay:
            raise AdminError(
                "changing the relay of a connected machine isn't supported yet",
                "Remove this machine from its fleet first.",
            )
        if isinstance(name, str) and name.strip():
            self.state.machine = " ".join(name.split())[:64]
        if isinstance(device, bool):
            self.state.device = device
        if isinstance(relay, str) and relay:
            self.state.relay = relay
        self.state.save(self.state_dir)
        if self.machine is None and self.state.relay:
            await self._start_machine()
        return {"machine": self.state.machine, "device": self.state.device}

    async def _pair(
        self, req: dict[str, Any], reply: Reply, reader: asyncio.StreamReader
    ) -> dict[str, Any] | None:
        machine = self._need_machine()
        if self._pairing is not None:
            raise AdminError("a pairing is already under way", "Finish or cancel it first.")
        pairing = Pairing(machine, reply)
        self._pairing = pairing
        link = req.get("link")
        run = pairing.join(link) if isinstance(link, str) and link else pairing.offer()
        task = self._pair_task = asyncio.ensure_future(run)
        answers = asyncio.ensure_future(self._answers(reader, pairing))
        try:
            # The person going away (Ctrl-C, Pi closed) ends the pairing at once,
            # instead of holding the next one off until the link expires.
            await asyncio.wait({task, answers}, return_when=asyncio.FIRST_COMPLETED)
            if not task.done():
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        finally:
            answers.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await answers
            self._pairing = self._pair_task = None
        return None

    @staticmethod
    async def _answers(reader: asyncio.StreamReader, pairing: Pairing) -> None:
        while (msg := await read_object(reader)) is not None:
            if isinstance(msg.get("answer"), bool):
                pairing.answer(msg["answer"])

    async def _sessions(self, _req: dict[str, Any], _reply: Reply, _r: Any) -> dict[str, Any]:
        remote = self.machine.device.sessions() if self.machine is not None else []
        return {"local": self.registry.summaries(), "remote": remote}

    async def _entries(self, req: dict[str, Any], _reply: Reply, _r: Any) -> dict[str, Any]:
        machine = self._need_machine()
        view = machine.device.hosts.get(str(req.get("group")))
        if view is None:
            raise AdminError("no such machine", "pi-connect sessions lists them.")
        sid = str(req.get("session"))
        return {
            "entries": view.entries.get(sid, []),
            "asks": list(view.asks.get(sid, {}).values()),
        }

    async def _send(self, req: dict[str, Any], _reply: Reply, _r: Any) -> dict[str, Any]:
        machine = self._need_machine()
        group, msg = req.get("group"), req.get("msg")
        if not isinstance(group, str) or group not in machine.device.hosts:
            raise AdminError("no such machine", "pi-connect sessions lists them.")
        if not isinstance(msg, dict) or not isinstance(msg.get("session"), str):
            raise AdminError("send: msg needs a session")
        await machine.send_to_host(group, msg)
        return {}

    async def _watch(
        self, req: dict[str, Any], reply: Reply, reader: asyncio.StreamReader
    ) -> dict[str, Any] | None:
        """Stream one session of another machine while the client stays connected:
        its state first, then every change, live drafts included."""
        machine = self._need_machine()
        group, sid = str(req.get("group")), str(req.get("session"))
        view = machine.device.hosts.get(group)
        if view is None:
            raise AdminError("no such machine", "pi-connect sessions lists them.")
        summary = next((s for s in view.sessions if s.get("session") == sid), None)
        if summary is not None:
            reply({"t": "session", **summary})
        reply(
            {
                "t": "state",
                "entries": view.entries.get(sid, []),
                "asks": list(view.asks.get(sid, {}).values()),
                "draft": view.drafts.get(sid),
                "tools": list(view.tools.get(sid, {}).values()),
            }
        )

        def changed(g: str, msg: dict[str, Any]) -> None:
            if g != group:
                return
            if msg.get("session") == sid:
                reply(msg)
            elif msg.get("t") == "sessions":
                # The list isn't about one session: pass on this one's line, so the
                # client sees it go from idle to working and back.
                mine = [s for s in msg.get("sessions", []) if s.get("session") == sid]
                if mine:
                    reply({"t": "session", **mine[0]})

        unlisten = machine.device.listen(changed)
        machine.watching.add((group, sid))
        closed = asyncio.ensure_future(_until_closed(reader))
        try:
            while not closed.done():
                await machine.watch(group, sid)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(asyncio.shield(closed), self.renew_secs)
        finally:
            unlisten()
            machine.watching.discard((group, sid))
            closed.cancel()
            with contextlib.suppress(Exception):
                await machine.watch(group, sid, on=False)
        return None

    async def _hosts(self, _req: dict[str, Any], _reply: Reply, _r: Any) -> dict[str, Any]:
        machine = self._need_machine()
        hosts = [
            {"group": v.group, "name": v.name, "dirs": v.dirs}
            for v in machine.device.hosts.values()
        ]
        return {"hosts": sorted(hosts, key=lambda h: h["name"])}

    async def _models(self, req: dict[str, Any], _reply: Reply, _r: Any) -> dict[str, Any]:
        machine = self._need_machine()
        view = machine.device.hosts.get(str(req.get("group")))
        if view is None:
            raise AdminError("no such machine", "pi-connect sessions lists them.")
        return {"models": view.models}

    async def _new_session(self, req: dict[str, Any], _reply: Reply, _r: Any) -> dict[str, Any]:
        """Ask a host to start Pi in a directory; answer once it says how that went."""
        msg = {"t": "new_session", "cwd": req.get("cwd")}
        for key in ("name", "prompt"):
            if isinstance(req.get(key), str) and req[key]:
                msg[key] = req[key]
        return await self._ask_host(str(req.get("group")), msg)

    async def _resume(self, req: dict[str, Any], _reply: Reply, _r: Any) -> dict[str, Any]:
        """Ask a host to reopen one of its ended sessions."""
        msg = {"t": "resume", "session": str(req.get("session"))}
        return await self._ask_host(str(req.get("group")), msg)

    async def _ask_host(self, group: str, msg: dict[str, Any]) -> dict[str, Any]:
        """Send a request that a host answers with `spawned`, and wait for it."""
        machine = self._need_machine()
        if group not in machine.device.hosts:
            raise AdminError("no such machine", "pi-connect sessions lists them.")
        request_id = secrets.token_hex(8)
        answer: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()

        def heard(g: str, msg: dict[str, Any]) -> None:
            ours = g == group and msg.get("t") == "spawned" and msg.get("id") == request_id
            if ours and not answer.done():
                answer.set_result(msg)

        unlisten = machine.device.listen(heard)
        try:
            await machine.send_to_host(group, {**msg, "id": request_id})
            try:
                result = await asyncio.wait_for(answer, SPAWN_WAIT_SECS)
            except TimeoutError:
                raise AdminError(
                    "the machine didn't answer", "It may be offline; try again when it's back."
                ) from None
        finally:
            unlisten()
        if not result.get("ok"):
            raise AdminError(str(result.get("error") or "it couldn't start Pi"))
        return {"cwd": result.get("cwd")}

    async def _remove(self, req: dict[str, Any], _reply: Reply, _r: Any) -> dict[str, Any]:
        machine = self._need_machine()
        name = str(req.get("name", ""))
        identity = machine.find(name)
        if identity is None:
            raise AdminError(
                f"no one machine named {name!r} in the fleet", "pi-connect status lists them."
            )
        if await machine.owned_by(identity):
            if not req.get("move"):
                raise AdminError(
                    f"{name} owns your fleet's groups, and nobody can remove a group's owner",
                    "Remove it with move: every other machine moves to new groups without "
                    f"it (pi-connect remove --move {name}).",
                )
            try:
                await machine.migrate(identity)
            except PermissionError as e:
                raise AdminError(str(e)) from None
            return {"removed": name, "moved": True}
        try:
            groups = await machine.remove(identity)
        except PermissionError as e:
            raise AdminError(str(e)) from None
        return {"removed": name, "groups": len(groups)}

    async def _leave(self, _req: dict[str, Any], _reply: Reply, _r: Any) -> dict[str, Any]:
        machine = self._need_machine()
        if not self.state.fleet:
            raise AdminError("this machine isn't in a fleet")
        await machine.leave_fleet()
        return {}

    async def _follow(
        self, _req: dict[str, Any], reply: Reply, reader: asyncio.StreamReader
    ) -> dict[str, Any] | None:
        """Stream every machine's sessions while the client stays: the list now, then
        again whenever a host's changes, and every so often for the offline marks."""
        machine = self._need_machine()
        changed = asyncio.Event()

        def heard(_g: str, msg: dict[str, Any]) -> None:
            if msg.get("t") in ("sessions", "ask", "asked", "attention"):
                changed.set()

        unlisten = machine.device.listen(heard)
        closed = asyncio.ensure_future(_until_closed(reader))
        try:
            while not closed.done():
                reply({"t": "sessions", "remote": machine.device.sessions()})
                changed.clear()
                wake = asyncio.ensure_future(changed.wait())
                await asyncio.wait(
                    {wake, closed}, timeout=self.follow_secs, return_when=asyncio.FIRST_COMPLETED
                )
                wake.cancel()
        finally:
            unlisten()
            closed.cancel()
        return None


async def _until_closed(reader: asyncio.StreamReader) -> None:
    while await reader.read(4096):
        pass
