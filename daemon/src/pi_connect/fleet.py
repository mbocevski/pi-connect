"""The machine in its fleet: groups, invitations, roles (ADR-002, ADR-003).

`Machine` owns the AgentConnect node and routes what arrives:

- in this machine's `pi@<machine>` group, device commands go to the host side;
- in other hosts' groups, session news goes to the device side;
- in `fleet`, invitations and device introductions;
- in a pair group, the pairing that runs there.

Trust, as ADR-003 sets it: only admins (devices) add members, so in this machine's
own host group every other identity is a device. Hosts' news is taken only from
the identity that invited this device to that host's group.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from agentconnect_sdk import Event, Group, Message

from .link import FLUSH_SECS, Attention, DeviceSide, HostSide, Streamer, Watch
from .node import HumanApiError, Node
from .registry import Registry
from .spawn import SpawnError, spawn
from .state import State
from .wire import decode, human_body, part

log = logging.getLogger(__name__)

#: Policy of every group pi-connect makes (ADR-002 "Groups").
GROUP_POLICY = {"invite": "admins", "remove": "admins", "floor": "free"}
#: How long an invitation into a fleet group stays valid.
INVITE_TTL_SECS = 24 * 3600
ADMIN_ROLES = frozenset({"owner", "admin"})
#: How often the relay link is checked, and how long it may be down before Pi says so.
RELAY_CHECK_SECS = 5.0
RELAY_GRACE_SECS = 20.0
#: How long a move's invitations stay valid, and how long the old fleet is kept after
#: a move: the relay keeps messages for 7 days (ADR-005).
MOVE_TTL_SECS = 7 * 24 * 3600
MOVE_KEEP_SECS = 7 * 24 * 3600
#: Start and resume request ids remembered, so a repeat delivery starts nothing.
SPAWN_IDS_KEPT = 256
#: The answer to a start claimed before a restart, whose outcome is unknown.
RESTARTED = (
    "pi-connectd restarted while starting Pi, so it may be running; "
    "check this machine's sessions before trying again"
)
#: Messages held per group until this machine knows what the group is.
EARLY_KEPT = 256
#: The waits before a held message that failed is tried again.
EARLY_RETRY_SECS = (1.0, 5.0, 15.0, 60.0, 300.0)
#: Longest member name kept.
MAX_NAME = 64

#: A pairing's handler: the sender's identity (None for the runtime's own events) and
#: the pi-connect parts, or `{"t": "_member_joined"}` / `{"t": "_joined"}` for events.
PairHandler = Callable[[str | None, list[dict[str, Any]]], Awaitable[None]]


class Machine:
    def __init__(
        self,
        state: State,
        state_dir: Path,
        registry: Registry,
        *,
        flush_secs: float = FLUSH_SECS,
        node: Node | None = None,
    ) -> None:
        if state.relay is None:
            raise ValueError("no relay configured")
        self.state = state
        self.state_dir = state_dir
        self.registry = registry
        self.node = node or Node(state_dir / "agentconnect", state.relay, state.machine)
        self.device = DeviceSide()
        self.identity = ""
        self._flush_secs = flush_secs
        self._host: HostSide | None = None
        self.streamer: Streamer | None = None
        self.attention: Attention | None = None
        #: Sessions this device is watching now: no notification for those (ux.md).
        self.watching: set[tuple[str, str]] = set()
        self._tasks: list[asyncio.Task[Any]] = []
        # Kept in the state, so a restart in the middle of a move or a pairing goes on:
        #: join requests to approve, by group: identity -> until when;
        self._expect: dict[str, dict[str, float]] = state.expect
        #: who to hand a group to once they are an admin in it, by group;
        self._handover: dict[str, list[Any]] = state.handover
        #: devices introduced in `fleet` by an admin, not yet promoted.
        self._introduced: set[str] = set(state.introduced)
        #: A move is being finished now (`state.moving`).
        self._finishing = False
        #: Start and resume requests whose tmux is running now, by request id.
        self._starting: set[str] = set()
        #: Groups this machine wants to leave once it may (the owner leaves last).
        self._leaving: set[str] = set()
        #: Pairings in progress, by pair group.
        self.pairings: dict[str, PairHandler] = {}
        #: Fleet invitations this machine accepted, waiting to be in: group -> host.
        self._joining: dict[str, tuple[str, str]] = {}
        self._joined: dict[str, asyncio.Event] = {}
        #: Fleets among them, until `state.fleet` names them.
        self._entering: set[str] = set()
        #: Messages of a group being joined that came before it was registered: the
        #: runtime hands over messages and events (`joined`) in no set order.
        self._early: dict[str, list[tuple[Message, Group]]] = {}
        #: A pairing joining by link: the next group joined that nobody expects is its,
        #: with the handler to register for that group before anything arrives there.
        self.pair_join: tuple[asyncio.Future[str], PairHandler] | None = None

    # -- life --------------------------------------------------------------

    async def start(self) -> None:
        self.node.on_message(self._on_message)
        self.node.on_task(self._on_task)
        self.node.on_event(self._on_event)
        await self.node.start()
        self.identity = await self.node.identity()
        for group, host in self.state.hosts.items():
            self.device.add_host(group, host["identity"], host["name"])
        self.device.listen(self._on_news)
        self._spawn(self.node.serve())
        self.registry.set_status({"fleet": self.state.fleet is not None})
        if self.state.pair_again:
            self.registry.set_status({"pair_again": True})
        self._spawn(self._watch_relay())
        # A device keeps other machines' journals in memory: ask again after a restart.
        for group in self.state.hosts:
            self._spawn(self._catch_up(group))
        if self.state.host_group:
            self._start_host()
        if self.state.fleet:
            self._spawn(self.announce())
        # What was under way when the daemon stopped.
        for group in list(self._expect):
            self._spawn(self._approve_expected(group))
        for group in list(self._handover):
            self._spawn(self._owner_duties(group))
        if self.state.moving:
            self._spawn(self._finish_move())

    async def relay_up(self) -> bool:
        status = await self.node.ac.status()
        return bool(status.get("relay", {}).get("connected"))

    async def _watch_relay(
        self, check: float = RELAY_CHECK_SECS, grace: float = RELAY_GRACE_SECS
    ) -> None:
        """Every Pi here shows `⇄ offline` while the relay has been unreachable for
        `grace` seconds, and only for a machine in a fleet (nobody to reach otherwise)."""
        loop = asyncio.get_running_loop()
        down_since: float | None = None
        down_wall = 0
        while True:
            try:
                up = await self.relay_up()
            except Exception:  # the runtime is stopping, or a hiccup: ask again
                up = True
            now = loop.time()
            if up:
                if down_since is not None:  # back after an outage: what did we miss?
                    for group in list(self.state.hosts):
                        self._spawn(self._catch_up(group))
                down_since = None
                self.registry.set_status({"relay": "up", "fix": None, "since": None})
            else:
                if down_since is None:
                    down_since, down_wall = now, int(time.time())
                if now - down_since >= grace and self.state.fleet:
                    self.registry.set_status(
                        {
                            "relay": "down",
                            "since": down_wall,
                            "fix": f"{self.state.relay} can't be reached; pi-connect keeps trying.",
                        }
                    )
            with contextlib.suppress(Exception):
                await self._housekeeping()
            await asyncio.sleep(check)

    async def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        # Twice is fine: a closed side is dropped.
        for side in (self._host, self.streamer, self.attention):
            if side is not None:
                side.close()
        self._host = self.streamer = self.attention = None
        await self.node.close()

    def _spawn(self, coro: Awaitable[Any]) -> None:
        self._tasks.append(asyncio.ensure_future(coro))

    def save(self) -> None:
        if self.state.fleet and self.state.pair_again:
            self.state.pair_again = False
            self.registry.set_status({"pair_again": False})
        self.state.introduced = sorted(self._introduced)
        self.state.save(self.state_dir)

    def _start_host(self) -> None:
        if self._host is not None or not self.state.host_group:
            return
        group = self.state.host_group

        async def send(parts: list[dict[str, Any]]) -> None:
            await self.node.ac.group(group).send(parts)

        async def stream(watch: Watch, parts: list[dict[str, Any]] | None) -> None:
            g = self.node.ac.group(group)
            if parts is None:
                await g.reply_status(watch.request, "completed")
            else:
                await g.reply_artifact(
                    watch.request,
                    [part(p) for p in parts],
                    artifact_id="live",
                    append=True,
                    last_chunk=False,
                )

        self._host = HostSide(self.registry, send, flush_secs=self._flush_secs)
        self.streamer = Streamer(self.registry, stream)
        self.attention = Attention(self.registry, self._host.enqueue)
        self._spawn(self._host.run())
        self._spawn(self.streamer.run())

    # -- groups --------------------------------------------------------------

    async def create_fleet(self) -> str:
        gid = await self.node.create_group("fleet", GROUP_POLICY)
        self.state.fleet = gid
        self.registry.set_status({"fleet": True})
        self.save()
        return gid

    async def create_host_group(self) -> str:
        gid = await self.node.create_group(f"pi@{self.state.machine}", GROUP_POLICY)
        self.state.host_group = gid
        self.save()
        self._start_host()
        return gid

    async def members(self, group: str) -> list[dict[str, Any]]:
        info = await self.node.group(group)
        return [m for m in info["members"] if not m["self"]]

    async def role(self, group: str, identity: str | None = None) -> str | None:
        """A member's role (this machine's by default); None outside the group."""
        try:
            info = await self.node.group(group)
        except HumanApiError as e:
            if e.code == "not_found":
                return None
            raise
        for m in info["members"]:
            if (identity is None and m["self"]) or m["identity"] == identity:
                return str(m["role"])
        return None

    async def devices(self) -> list[dict[str, Any]]:
        """The fleet's devices other than this machine: its admins and owner."""
        if not self.state.fleet:
            return []
        return [
            m
            for m in await self.members(self.state.fleet)
            if m["role"] in ADMIN_ROLES or m["identity"] in self._introduced
        ]

    def expect(self, group: str, identity: str, ttl: float = INVITE_TTL_SECS) -> None:
        """Approve a join request from `identity` into `group` when it comes, for as long
        as its invitation lasts."""
        self._expect.setdefault(group, {})[identity] = time.time() + ttl
        self.save()
        self._spawn(self._approve_expected(group))

    async def _approve_expected(self, group: str) -> None:
        wanted = self._expect.get(group, {})
        if not wanted:
            return
        for req in await self.node.join_requests(group):
            if req["identity"] in wanted:
                await self.node.approve(req["request_id"])
                wanted.pop(req["identity"], None)
        if not wanted:
            self._expect.pop(group, None)
        self.save()

    async def invite_to(
        self, group: str, identity: str, host: str, host_name: str, *, via: str | None = None
    ) -> None:
        """Invite a fleet member into `group` through `fleet` (ADR-002 step 5), or through
        `via`: during a move, the old fleet, which every member still reads."""
        through = via or self.state.fleet
        if not through:
            raise RuntimeError("not in a fleet")
        # A move waits a week for machines that are away; so do its invitations.
        ttl = MOVE_TTL_SECS if via else INVITE_TTL_SECS
        url = await self.node.invite(group, ttl_secs=ttl)
        self.expect(group, identity, ttl)
        msg = {"t": "invite", "group": group, "for": identity, "link": url}
        msg |= {"host": host, "host_name": host_name}
        await self.node.ac.group(through).send([part(msg)])

    def hand_over(self, group: str, to: str, *, keep_admin: bool) -> None:
        """Once `to` is an admin in `group`, make it the owner."""
        self._handover[group] = [to, keep_admin]
        self.save()
        self._spawn(self._owner_duties(group))

    async def wait_joined(self, group: str) -> None:
        """Until this machine is in `group`; the caller bounds the wait."""
        event = self._joined.setdefault(group, asyncio.Event())
        if await self._in_group(group):
            return
        await event.wait()

    async def _in_group(self, group: str) -> bool:
        groups = await self.node.ac.groups()
        return any(g["group_id"] == group and g.get("status") == "active" for g in groups)

    async def accept_into(self, group: str, link: str, host: str, host_name: str) -> None:
        self._joining[group] = (host, host_name)
        if not host:
            self._entering.add(group)
        self._joined.setdefault(group, asyncio.Event())
        await self.node.accept(link)

    def name_of(self, identity: str, fallback: str | None = None) -> str:
        """A member's name: as it announced itself in `fleet`, else what AgentConnect knows."""
        return self.state.names.get(identity) or fallback or identity[-8:]

    async def announce(self) -> None:
        """Tell the fleet this machine's name and role (ADR-002 "Names")."""
        if self.state.fleet:
            msg = {"t": "member", "name": self.state.machine, "device": self.state.device}
            await self.node.ac.group(self.state.fleet).send([part(msg)])

    # -- the owner's duties (ADR-002) ------------------------------------------

    async def _owner_duties(self, group: str) -> None:
        """In a group this machine owns: make the fleet's devices admins, then hand
        the group over if a hand-over is waiting."""
        try:
            info = await self.node.group(group)
        except HumanApiError:
            return
        me = next((m for m in info["members"] if m["self"]), None)
        if me is None or me["role"] != "owner":
            return
        devices = {d["identity"] for d in await self.devices()}
        if group == self.state.fleet:
            devices = self._introduced
        for m in info["members"]:
            if not m["self"] and m["identity"] in devices and m["role"] == "member":
                await self.node.set_role(group, m["identity"], "admin")
        handover = self._handover.get(group)
        if handover is None:
            return
        to, keep_admin = handover
        target = next((m for m in info["members"] if m["identity"] == to), None)
        if target is None:
            return
        if target["role"] == "member":
            await self.node.set_role(group, to, "admin")
            return  # the role_changed event brings us back
        await self.node.human(
            "POST", f"/v0/groups/{group}/owner", {"identity": to, "keep_admin": keep_admin}
        )
        self._handover.pop(group, None)
        self.save()

    # -- what arrives --------------------------------------------------------------

    async def _on_event(self, event: Event, group: Group | None) -> None:
        gid = group.id if group is not None else None
        if gid is None:
            return
        if event.type == "pending_approval" and gid in self._expect:
            await self._approve_expected(gid)
        elif event.type in ("member_joined", "role_changed"):
            await self._owner_duties(gid)
            if event.type == "member_joined" and gid == self.state.fleet:
                await self.announce()
        elif event.type == "joined":
            await self._on_joined(gid)
        elif event.type in ("member_removed", "member_left"):
            gone = event.data.get("identity")
            if gid == self.state.fleet and isinstance(gone, str):
                await self.forget(gone)
            if gid in self._leaving:
                await self._abandon(gid)
        elif event.type in ("removed", "left") and gid not in self.pairings:
            await self._removed_from(gid)
        handler = self.pairings.get(gid)
        if handler is not None and event.type in ("member_joined", "joined"):
            await handler(None, [{"t": f"_{event.type}"}])

    # -- moving the fleet without a lost owner (ADR-005) ----------------------------

    async def migrate(self, lost: str) -> str:
        """Move the fleet to new groups without `lost`, which owns groups nobody can
        remove it from (SPEC §9.2). Every other member is invited through the old fleet;
        each makes a new host group and hands it to this device. Returns the new fleet."""
        old = self.state.fleet
        if not old or not self.state.device:
            raise PermissionError("only a device in a fleet can move it")
        everyone = await self.members(old)
        others = [m["identity"] for m in everyone if m["identity"] != lost]
        devices = [
            m["identity"]
            for m in everyone
            if m["identity"] != lost
            and (m["role"] in ADMIN_ROLES or m["identity"] in self._introduced)
        ]
        new = await self.node.create_group("fleet", GROUP_POLICY)
        self._introduced.update(devices)
        for identity in others:
            link = await self.node.invite(new, ttl_secs=MOVE_TTL_SECS)
            self.expect(new, identity, MOVE_TTL_SECS)
            msg = {"t": "move", "fleet": new, "link": link, "for": identity}
            msg |= {"without": [lost], "devices": [self.identity, *devices], "by": self.identity}
            await self.node.ac.group(old).send([part(msg)])
        self.state.left_behind.append(lost)
        # From here this device follows its own move, as every other member does.
        self.state.moving = {
            "fleet": new,
            "old": old,
            "by": self.identity,
            "devices": devices,
            "without": [lost],
            "since": time.time(),
            "accepted": True,
        }
        self.save()
        await self._finish_move()  # what fails here is tried again from housekeeping
        return new

    def _moved_to(self, new: str, old: str) -> None:
        self.state.fleet, self.state.previous_fleet = new, old
        self.state.moved_at = time.time()
        self.registry.set_status({"fleet": True})
        self.save()
        self._spawn(self.announce())
        self._spawn(self.deliver_early(new))

    async def _new_host_group(self, m: dict[str, Any]) -> None:
        """This machine's sessions in a new group of the new fleet, for the move's
        devices; then the old group is left. Each step is recorded in `m` (the saved
        move), so a retry goes on from where it stopped. The old group serves until the
        new one exists: a failure leaves the sessions where they were."""
        m.setdefault("old_host", self.state.host_group)
        group = m.get("host_group")
        if not group:
            group = await self.node.create_group(f"pi@{self.state.machine}", GROUP_POLICY)
            m["host_group"] = group
            self.save()
        if self.state.host_group != group:
            for side in (self._host, self.streamer, self.attention):
                if side is not None:
                    side.close()
            self._host = self.streamer = self.attention = None
            self.state.host_group = group
            self.save()
            self._start_host()
        invited = m.setdefault("invited", [])
        for d in m["devices"]:
            if d != self.identity and d not in invited:
                await self.invite_to(group, d, self.identity, self.state.machine, via=m["old"])
                invited.append(d)
                self.save()
        if m["by"] != self.identity and not m.get("handed"):
            self.hand_over(group, m["by"], keep_admin=self.state.device)
            m["handed"] = True
            self.save()
        old = m.get("old_host")
        if old and old != group:
            await self._abandon(old)
            m["old_host"] = None
            self.save()

    async def _move(self, old: str, by: str, p: dict[str, Any]) -> None:
        """An admin moves the fleet without a lost member: follow it."""
        new, link = p.get("fleet"), p.get("link")
        if not isinstance(new, str) or not isinstance(link, str) or new == self.state.fleet:
            return
        if self.state.moving:
            return  # following one already (the same, delivered again, or another: first wins)
        devices = [d for d in p.get("devices", []) if isinstance(d, str)]
        lost = [x for x in p.get("without", []) if isinstance(x, str)]
        if self.identity in lost:
            return
        self.state.left_behind.extend(x for x in lost if x not in self.state.left_behind)
        self._introduced.update(devices)
        self.state.moving = {
            "fleet": new,
            "old": old,
            "by": by,
            "link": link,
            "devices": devices,
            "without": lost,
            "since": time.time(),
        }
        self.save()
        await self._finish_move()

    async def _finish_move(self) -> bool:
        """Carry the saved move on: into the new fleet, then this machine's sessions into
        a new group. True once done. On a failure it is tried again from housekeeping; a
        restart picks it up at start."""
        m = self.state.moving
        if m is None or self._finishing:
            return m is None
        self._finishing = True
        try:
            if not m.get("accepted"):
                await self.accept_into(m["fleet"], m["link"], "", "")
                m["accepted"] = True
                self.save()
            left = m["since"] + MOVE_TTL_SECS - time.time()
            try:
                async with asyncio.timeout(max(0.0, left)):
                    await self.wait_joined(m["fleet"])
            except TimeoutError:
                log.warning("move: never got into the new fleet; staying in the old one")
                self.state.moving = None
                self.save()
                return False
            if self.state.fleet != m["fleet"]:
                self._moved_to(m["fleet"], m["old"])
            await self._new_host_group(m)
            for x in m["without"]:
                await self.forget(x)
            self.state.moving = None
            self.save()
            return True
        except Exception:
            log.exception("move: a step failed; trying again shortly")
            return False
        finally:
            self._finishing = False

    async def _housekeeping(self) -> None:
        """A move that stopped halfway goes on; expired join approvals go; and a week
        after a move the old fleet is left: by then the machines that were offline have
        had the relay's whole retention to follow."""
        if self.state.moving and not self._finishing:
            self._spawn(self._finish_move())
        now = time.time()
        for group, wanted in list(self._expect.items()):
            for identity, until in list(wanted.items()):
                if until < now:
                    del wanted[identity]
            if not wanted:
                del self._expect[group]
                self.save()
        moved = self.state.moved_at
        if self.state.previous_fleet and moved and time.time() - moved > MOVE_KEEP_SECS:
            old = self.state.previous_fleet
            self.state.previous_fleet = self.state.moved_at = None
            self.save()
            await self._abandon(old)

    # -- removal (ADR-002 "Removing") -------------------------------------------

    def find(self, name: str) -> str | None:
        """A fleet member's identity by its name."""
        matches = [i for i, n in self.state.names.items() if n == name]
        return matches[0] if len(matches) == 1 else None

    async def owned_by(self, identity: str) -> list[str]:
        """The groups of this fleet that `identity` owns (other than its own host group)."""
        its_own = {g for g, h in self.state.hosts.items() if h["identity"] == identity}
        groups = [
            g
            for g in (self.state.host_group, *self.state.hosts, self.state.fleet)
            if g and g not in its_own
        ]
        return [g for g in groups if await self.role(g, identity) == "owner"]

    async def remove(self, identity: str) -> list[str]:
        """Take a member out of `fleet` and every session group this device is in.
        Returns the groups it was removed from. Only a device may; nobody can remove a
        group's owner (SPEC §9.2)."""
        if not self.state.device:
            raise PermissionError("only a device can remove members")
        # Session groups first, `fleet` last: once out of `fleet` the member leaves the
        # rest on its own, and a removal could then race its leave.
        # A host's own group goes with it (forget() leaves it), so it isn't removed from
        # there: right after pairing it may even still own that group.
        its_own = {g for g, h in self.state.hosts.items() if h["identity"] == identity}
        groups = [
            g
            for g in (self.state.host_group, *self.state.hosts, self.state.fleet)
            if g and g not in its_own
        ]
        owned = []
        for group in groups:
            if await self.role(group, identity) == "owner":
                owned.append(group)
        if owned:
            raise PermissionError(
                f"{self.name_of(identity)} owns {len(owned)} of your groups, and nobody can "
                "remove a group's owner. Remove it from itself (pi-connect leave there); if "
                "it's lost, run pi-connect leave on every other machine and pair them again "
                "(docs/adr/005-removing-a-lost-owner.md)"
            )
        done = []
        for group in groups:
            if await self.role(group, identity) is None:
                continue
            try:
                await self.node.remove(group, identity)
            except HumanApiError as e:
                if e.code != "not_found":  # gone already: it left on its own
                    raise
            done.append(group)
        await self.forget(identity)
        return done

    async def forget(self, identity: str) -> None:
        """A member left the fleet: drop its host group and its name."""
        for group, host in list(self.state.hosts.items()):
            if host["identity"] == identity:
                del self.state.hosts[group]
                self.device.hosts.pop(group, None)
                await self._abandon(group)
        self._introduced.discard(identity)
        self.state.names.pop(identity, None)
        self.save()

    async def _abandon(self, group: str) -> None:
        """Leave a group nobody needs; the owner waits until it is the last member."""
        try:
            await self.node.leave(group)
            self._leaving.discard(group)
        except HumanApiError as e:
            if e.code == "not_found":
                self._leaving.discard(group)
            else:
                self._leaving.add(group)

    async def leave_fleet(self) -> None:
        """This machine leaves its fleet and every group in it."""
        for group in [self.state.host_group, *self.state.hosts, self.state.fleet]:
            if group:
                await self._abandon(group)
        self._reset()

    async def _removed_from(self, group: str) -> None:
        if group == self.state.fleet:
            for g in [self.state.host_group, *self.state.hosts]:
                if g:
                    await self._abandon(g)
            self._reset()
        elif group in self.state.hosts:
            del self.state.hosts[group]
            self.device.hosts.pop(group, None)
            self.save()
        elif group == self.state.host_group:
            self.state.host_group = None
            self.save()

    def _reset(self) -> None:
        if self._host is not None:
            self._host.close()
            self._host = None
        if self.streamer is not None:
            self.streamer.close()
            self.streamer = None
        if self.attention is not None:
            self.attention.close()
            self.attention = None
        self.state.fleet = self.state.host_group = None
        self.registry.set_status({"fleet": False})
        self.state.hosts.clear()
        self.state.names.clear()
        self.device.hosts.clear()
        self._introduced.clear()
        self.state.moving = None
        self.save()

    def introduce(self, identity: str) -> None:
        """A device this machine vouches for: promote it in the groups it owns."""
        self._introduced.add(identity)

    async def _on_joined(self, gid: str) -> None:
        if gid not in self._joining and self.pair_join is not None:
            joined, handler = self.pair_join
            if not joined.done():
                self.pairings[gid] = handler
                await self.deliver_early(gid)
                joined.set_result(gid)
                # Others were held only in case they were this pairing's.
                self._early = {g: held for g, held in self._early.items() if self._is_early(g)}
                return
        joining = self._joining.get(gid)  # kept until done: see _is_early, and a retry
        if joining is not None:
            host, host_name = joining
            if host:
                # A host that moved (ADR-005) brings a new group: drop its old one.
                for old, h in list(self.state.hosts.items()):
                    if h["identity"] == host and old != gid:
                        del self.state.hosts[old]
                        self.device.hosts.pop(old, None)
                        await self._abandon(old)
                if not await self._in_our_fleet(host):
                    # Removed while this device was joining: the fleet's removal came
                    # first, so forget() never saw this group.
                    self._joining.pop(gid, None)
                    self._early.pop(gid, None)
                    await self._abandon(gid)
                else:
                    self.state.hosts[gid] = {"identity": host, "name": host_name}
                    self.device.add_host(gid, host, host_name)
                    self.save()
                    await self.deliver_early(gid)
                    self._spawn(self._catch_up(gid))
        self._joining.pop(gid, None)
        event = self._joined.setdefault(gid, asyncio.Event())
        event.set()

    async def _in_our_fleet(self, identity: str) -> bool:
        """Whether `identity` is still in this machine's fleet, or in the one it is
        moving out of (ADR-005); True when that can't be told now."""
        try:
            for fleet in (self.state.fleet, self.state.previous_fleet):
                if fleet and await self.role(fleet, identity) is not None:
                    return True
        except Exception:
            log.warning("couldn't check whether a host is still in the fleet; keeping it")
            return True
        return not self.state.fleet

    async def _catch_up(self, gid: str) -> None:
        """Ask a host for its sessions and what this device lacks of their journals (on
        joining, at start, and when the relay is back)."""
        view = self.device.hosts.get(gid)
        have = {sid: view.last_seq(sid) for sid in view.entries} if view else {}
        try:
            await self.send_to_host(
                gid, {"t": "catchup", "session": "*", "after_seq": 0, "have": have}
            )
        except Exception:
            log.warning("catch-up with %s failed; asking again when the relay is back", gid)

    async def _next_page(self, gid: str, page: dict[str, Any]) -> None:
        """A host said there is more history: ask from where that page ended (live
        entries may already sit further on, past the pages still to come)."""
        seqs = [e["seq"] for e in page.get("entries", []) if isinstance(e, dict)]
        seqs = [s for s in seqs if isinstance(s, int)]
        if not seqs:
            return
        try:
            await self.send_to_host(
                gid, {"t": "catchup", "session": page["session"], "after_seq": max(seqs)}
            )
        except Exception:
            log.warning("history from %s: the next page failed", gid)

    async def _on_message(self, msg: Message, group: Group) -> None:
        if msg.sender.identity == self.identity:
            return
        parts = decode(msg.parts)
        gid = group.id
        pairing = self.pairings.get(gid)
        if pairing is not None:
            await pairing(msg.sender.identity, parts)
            return
        if not parts:
            return
        if self._is_early(gid):
            held = self._early.setdefault(gid, [])
            if len(held) < EARLY_KEPT:
                held.append((msg, group))
            return
        if gid == self.state.host_group:
            await self._from_device(msg, parts)
        elif gid in (self.state.fleet, self.state.previous_fleet):
            await self._in_fleet(gid, msg, parts)
        elif gid in self.state.hosts:
            if msg.sender.identity != self.state.hosts[gid]["identity"]:
                return  # session news comes only from the host itself
            for p in parts:
                self.device.apply(gid, p)
                if p.get("t") == "history" and p.get("more") and isinstance(p.get("session"), str):
                    await self._next_page(gid, p)

    def _is_early(self, gid: str) -> bool:
        """Whether a message comes from a group this machine is joining but hasn't
        registered yet."""
        state = self.state
        if gid in (state.host_group, state.fleet, state.previous_fleet) or gid in state.hosts:
            return False
        pairing = self.pair_join is not None and not self.pair_join[0].done()
        return pairing or gid in self._joining or gid in self._entering

    async def deliver_early(self, gid: str) -> None:
        """Handle what a group sent before it was registered, in order. Never raises: the
        runtime counts these as handled, so what fails is tried again here."""
        self._entering.discard(gid)
        held = self._early.get(gid, [])
        failed = []
        while held:
            try:
                await self._on_message(*held[0])
            except Exception:
                log.warning("a held message failed; trying it again", exc_info=True)
                failed.append(held[0])
            held.pop(0)  # only now: a cancelled run leaves the rest for the next
        self._early.pop(gid, None)
        if failed:
            self._spawn(self._retry_early(failed))

    async def _retry_early(self, failed: list[tuple[Message, Group]]) -> None:
        for msg, group in failed:
            for delay in EARLY_RETRY_SECS:
                await asyncio.sleep(delay)
                try:
                    await self._on_message(msg, group)
                    break
                except Exception:
                    log.warning("a held message failed again", exc_info=True)
            else:
                log.error("dropping a held message after %d tries", len(EARLY_RETRY_SECS) + 1)

    def _on_news(self, group: str, msg: dict[str, Any]) -> None:
        """A host says a session needs the person: tell them in every Pi open here."""
        if msg.get("t") != "attention" or (group, msg.get("session")) in self.watching:
            return
        host = self.device.hosts.get(group)
        where = f"{host.name if host else 'another machine'} · {msg.get('name', '')}"
        title = " ".join(str(msg.get("title", "")).split())[:200]
        why = msg.get("why")
        if why == "question":
            text, level = f"{where} needs you: {title}", "warning"
        elif why == "failed":
            text, level = f"{where} stopped: {title}", "error"
        else:
            text, level = f"{where} is done", "info"
        self.registry.tell_latest({"t": "notify", "text": f"pi-connect: {text}", "level": level})

    async def _on_task(self, msg: Message, group: Group) -> None:
        """Live updates for a watch this device asked for, from that host only."""
        host = self.state.hosts.get(group.id)
        if host is None or msg.sender.identity != host["identity"]:
            return
        for p in decode(msg.parts):
            self.device.apply(group.id, p)

    async def _from_device(self, msg: Message, parts: list[dict[str, Any]]) -> None:
        """Every other member of this machine's own group is a device (ADR-003)."""
        if self._host is None or not self.state.host_group:
            return
        sender = self.name_of(msg.sender.identity, msg.sender.display_name)
        answers = []
        for p in parts:
            if p.get("t") == "watch" and isinstance(p.get("session"), str) and self.streamer:
                on = p.get("on", True) is not False
                self.streamer.watch(p["session"], msg.sender.identity, sender, msg, on=on)
                continue
            if p.get("t") in ("new_session", "resume"):
                if (answer := self._once(p)) is not None:
                    answers.append(answer)
                continue
            if p.get("t") == "catchup" and p.get("session") == "*":
                # Only what the device lacks: after a short blip, that is little or nothing.
                have = p.get("have")
                have = have if isinstance(have, dict) else {}
                answers.append(self._host.sessions_message())
                for s in self.registry.summaries():
                    after = have.get(s["session"], 0)
                    page = self._host.history(s["session"], after if isinstance(after, int) else 0)
                    if page["entries"]:
                        answers.append(page)
                continue
            if p.get("t") == "prompt" and isinstance(p.get("session"), str) and self.attention:
                self.attention.prompted(p["session"])
            answer = self._host.handle(p, sender)
            if answer is not None:
                answers.append(answer)
        # Through the host's queue: within the size and rate limits, retried there, and
        # never raised here (a raised handler gets the request delivered again).
        for answer in answers:
            self._host.enqueue(answer)

    def _once(self, p: dict[str, Any]) -> dict[str, Any] | None:
        """Start or resume Pi at most once per request id, whatever reaches us twice.

        The id is claimed, and saved, before tmux runs, and tmux runs in the
        background: a handler held up past the runtime's timeout is cancelled and its
        message delivered again, which must not start Pi again. The answer goes out
        when tmux is done; a repeat gets the same answer, or none while it runs.
        """
        request = p.get("id")
        if not isinstance(request, str):
            self._spawn(self._start_and_answer(None, p))
            return None
        spawned = self.state.spawned
        if request in spawned:
            if spawned[request] or request in self._starting:
                return spawned[request] or None
            # Claimed before a restart that came before the answer: Pi may be running.
            answer = {"t": "spawned", "id": request, "ok": False, "error": RESTARTED}
            spawned[request] = answer
            self.save()
            return answer
        spawned[request] = {}
        while len(spawned) > SPAWN_IDS_KEPT:
            del spawned[next(iter(spawned))]
        self._starting.add(request)
        self.save()
        self._spawn(self._start_and_answer(request, p))
        return None

    async def _start_and_answer(self, request: str | None, p: dict[str, Any]) -> None:
        try:
            if p.get("t") == "resume":
                answer = await self._resume_for(p)
            else:
                answer = await self._spawn_for(p)
        finally:
            if request is not None:
                self._starting.discard(request)
        if request is not None and request in self.state.spawned:
            self.state.spawned[request] = answer
            self.save()
        if self._host is not None:
            self._host.enqueue(answer)

    async def _spawn_for(self, p: dict[str, Any]) -> dict[str, Any]:
        answer: dict[str, Any] = {"t": "spawned", "id": p.get("id"), "cwd": p.get("cwd")}
        name, prompt = p.get("name"), p.get("prompt")
        try:
            await spawn(
                self.registry.launcher,
                p.get("cwd"),
                name=name if isinstance(name, str) else None,
                prompt=prompt if isinstance(prompt, str) else None,
            )
        except SpawnError as e:
            return answer | {"ok": False, "error": str(e)}
        return answer | {"ok": True}

    async def _resume_for(self, p: dict[str, Any]) -> dict[str, Any]:
        """Reopen an ended session where it ran, the way Pi runs here."""
        sid = p.get("session")
        session = self.registry.sessions.get(sid) if isinstance(sid, str) else None
        answer: dict[str, Any] = {"t": "spawned", "id": p.get("id"), "session": sid}
        if session is None:
            return answer | {"ok": False, "error": "no such session on this machine"}
        if not session.ended:
            return answer | {"ok": False, "error": "that session is still running"}
        try:
            await spawn(self.registry.launcher, session.cwd, resume=session.id, name=session.name)
        except SpawnError as e:
            return answer | {"ok": False, "error": str(e)}
        return answer | {"ok": True, "cwd": session.cwd}

    async def _in_fleet(self, gid: str, msg: Message, parts: list[dict[str, Any]]) -> None:
        sender = msg.sender.identity
        if sender in self.state.left_behind:
            return  # a lost device keeps its rights in the old fleet; it gets no hearing
        sender_role = await self.role(gid, sender)
        for p in parts:
            t = p.get("t")
            # Only a move in the current fleet: once moved, the old fleet is read for
            # invitations, never for another move (the lost device is an admin there).
            if (
                t == "move"
                and gid == self.state.fleet
                and p.get("for") == self.identity
                and sender_role in ADMIN_ROLES
            ):
                # In the background: it waits for the join, and a handler mustn't wait.
                self._spawn(self._move(gid, sender, p))
                continue
            if t == "invite" and p.get("for") == self.identity:
                group, link = p.get("group"), p.get("link")
                host, host_name = str(p.get("host", "")), str(p.get("host_name", ""))
                # From an admin, or from the host itself inviting us to its own group.
                if not isinstance(group, str) or not isinstance(link, str):
                    continue
                if sender_role in ADMIN_ROLES or sender == host:
                    await self.accept_into(group, link, host, host_name)
            elif t == "member" and isinstance(p.get("name"), str) and sender_role is not None:
                # Only from a current member: a name sent just before a removal can
                # arrive after it, and must not bring the removed machine back.
                name = " ".join(p["name"].split())[:MAX_NAME]
                if name and self.state.names.get(sender) != name:
                    self.state.names[sender] = name
                    self.save()
            elif t == "device" and sender_role in ADMIN_ROLES and isinstance(p.get("id"), str):
                self._introduced.add(p["id"])
                if self.state.fleet:
                    await self._owner_duties(self.state.fleet)
                if self.state.host_group:
                    await self._owner_duties(self.state.host_group)

    # -- as a device -----------------------------------------------------------------

    async def watch(self, group: str, session: str, *, on: bool = True) -> None:
        """Ask a host to stream a session live; renew within a minute (ADR-003)."""
        await self.send_to_host(group, {"t": "watch", "session": session, "on": on})

    async def send_to_host(self, group: str, msg: dict[str, Any]) -> None:
        """A device's command or request, sent as the person (hop 0)."""
        await self.node.send(group, human_body(group, msg))
