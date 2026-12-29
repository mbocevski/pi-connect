"""Pairing two machines in a group of two, with one emoji check (ADR-002, ADR-003).

One side offers (`pi-connect pair` shows a link), the other joins with the link.
Both say who they are, run the emoji check, and the person answers on each side.
On a match the side already in a fleet (the existing device, "E") brings the other
(the newcomer, "N") in:

- E invites N to `fleet` through the verified pair group and approves only N;
- N, now a host in the fleet, creates `pi@<N>`, invites every device and hands the
  group to E;
- if N is a device, E introduces it in `fleet` and invites it to every host group.

If neither is in a fleet yet, the device creates one. Both then leave the pair group.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from agentconnect.sas_emoji import describe_emoji, render_emoji

from .fleet import GROUP_POLICY, Machine
from .node import HumanApiError
from .wire import part

log = logging.getLogger(__name__)

#: How long the link and the whole pairing stay valid.
PAIR_TTL_SECS = 600
#: How long each side has to answer the code (ADR-002: 60 s).
ANSWER_SECS = 60.0
#: How often a SAS run is polled while it is under way.
POLL_SECS = 0.2

Emit = Callable[[dict[str, Any]], None]


class PairingError(Exception):
    """A pairing that can't go on; `fix` says what the person can do."""

    def __init__(self, message: str, fix: str) -> None:
        super().__init__(message)
        self.fix = fix


class Pairing:
    def __init__(self, machine: Machine, emit: Emit, *, answer_secs: float = ANSWER_SECS) -> None:
        self.m = machine
        self.emit = emit
        self.answer_secs = answer_secs
        self.group = ""
        self.peer = ""
        self.url = ""
        self.offerer = False
        self._peer_hello: asyncio.Future[dict[str, Any]] = asyncio.Future()
        self._peer_ok: asyncio.Future[bool] = asyncio.Future()
        self._fleet_link: asyncio.Future[dict[str, Any]] = asyncio.Future()
        self._done: asyncio.Future[bool] = asyncio.Future()
        self._present = asyncio.Event()
        self._answer: asyncio.Future[bool] = asyncio.Future()
        #: Set once this side left the pair group (a mismatch leaves it at once).
        self.group_left = False

    def answer(self, same: bool) -> None:
        if not self._answer.done():
            self._answer.set_result(same)

    # -- the two ways in -------------------------------------------------------

    async def offer(self) -> None:
        """Make the pair group and its link, then pair with whoever joins."""
        self.offerer = True
        await self._run(self._offer)

    async def join(self, url: str) -> None:
        """Join the pair group behind another machine's link, then pair."""
        self.url = url
        await self._run(self._join)

    async def _offer(self) -> None:
        self.group = await self.m.node.create_group("pair", GROUP_POLICY | {"max_members": 2})
        self.m.pairings[self.group] = self._on
        url = await self.m.node.invite(self.group, ttl_secs=PAIR_TTL_SECS)
        self.emit({"step": "link", "url": url})
        await self._approve_first_join()
        await self._pair()

    async def _join(self) -> None:
        joined: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        # The machine registers our handler as it resolves this, so nothing the other
        # side sends right after the join can arrive before we listen (fleet._on_joined).
        self.m.pair_join = (joined, self._on)
        await self.m.node.accept(self.url)
        self.emit({"step": "waiting"})
        async with asyncio.timeout(PAIR_TTL_SECS):
            self.group = await joined
        self._present.set()
        await self._pair()

    async def _approve_first_join(self) -> None:
        async with asyncio.timeout(PAIR_TTL_SECS):
            while True:
                requests = await self.m.node.join_requests(self.group)
                if requests:
                    await self.m.node.approve(requests[0]["request_id"])
                    break
                await asyncio.sleep(POLL_SECS)
            await self._present.wait()

    # -- what arrives in the pair group ------------------------------------------

    async def _on(self, sender: str | None, parts: list[dict[str, Any]]) -> None:
        for p in parts:
            t = p.get("t")
            if t in ("_member_joined", "_joined"):
                self._present.set()
            elif sender is None or (self.peer and sender != self.peer):
                continue
            elif t == "pair_hello":
                _settle(self._peer_hello, {**p, "identity": sender})
            elif t == "pair_ok":
                _settle(self._peer_ok, True)
            elif t == "pair_fleet":
                _settle(self._fleet_link, p)
            elif t == "pair_done":
                _settle(self._done, True)

    async def _send(self, msg: dict[str, Any]) -> None:
        await self.m.node.ac.group(self.group).send([part(msg)])

    # -- the run -----------------------------------------------------------------

    async def _run(self, steps: Callable[[], Awaitable[None]]) -> None:
        """Run a pairing to its end: done, failed with a fix, or cancelled (the person
        went away). Whatever the end, this side leaves the pair group."""
        try:
            await steps()
        except PairingError as e:
            self.emit({"step": "failed", "error": str(e), "fix": e.fix})
            await self._leave()
        except TimeoutError:
            self.emit(
                {"step": "failed", "error": "timed out", "fix": "Start again with a new code."}
            )
            await self._leave()
        except HumanApiError as e:
            self.emit({"step": "failed", "error": e.message or e.code, "fix": "Start again."})
            await self._leave()
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await asyncio.shield(self._leave())
            raise
        finally:
            self.m.pairings.pop(self.group, None)
            if self.m.pair_join is not None and self.m.pair_join[1] == self._on:
                self.m.pair_join = None

    async def _pair(self) -> None:
        state = self.m.state
        hello = {
            "t": "pair_hello",
            "machine": state.machine,
            "device": state.device,
            "fleet": state.fleet is not None,
        }
        await self._send(hello)
        async with asyncio.timeout(PAIR_TTL_SECS):
            peer = await self._peer_hello
        self.peer = peer["identity"]
        self.emit({"step": "joined", "peer": peer.get("machine", "")})
        existing = self._existing(hello, peer)

        await self._check(str(peer.get("machine", "")))
        if existing:
            await self._bring_in(peer)
        else:
            await self._come_in()
        self.emit({"step": "done", "peer": peer.get("machine", "")})
        await self._leave()

    def _existing(self, me: dict[str, Any], peer: dict[str, Any]) -> bool:
        """Whether this side is E. Both sides decide the same from the two hellos."""
        if me["fleet"] and peer.get("fleet"):
            raise PairingError(
                "both machines are already in a fleet",
                "Remove one of them from its fleet first (pi-connect leave).",
            )
        for side in (me, peer):
            if side["fleet"] and not side.get("device"):
                raise PairingError(
                    f"{side.get('machine')} only hosts sessions and can't add members",
                    "Pair from one of your devices instead.",
                )
        if me["fleet"] or peer.get("fleet"):
            return bool(me["fleet"])
        if not me["device"] and not peer.get("device"):
            raise PairingError(
                "neither machine is a device",
                "Run the pairing with --device on the machine you use to reach the others.",
            )
        if me["device"] and peer.get("device"):
            return self.offerer
        return bool(me["device"])

    async def _check(self, peer_name: str) -> None:
        """The emoji check, and the person's answer on this side."""
        run = await self.m.node.sas_start(self.group, self.peer)
        async with asyncio.timeout(self.answer_secs):
            while run["state"] not in ("done", "aborted"):
                await asyncio.sleep(POLL_SECS)
                run = await self.m.node.sas_run(self.group, run["run"])
        if run["state"] != "done":
            raise PairingError(
                f"the emoji check stopped: {run.get('reason') or 'aborted'}",
                "Start again with a new code.",
            )
        indices = run["sas"]["emoji_indices"]
        self.emit(
            {
                "step": "code",
                "emoji": render_emoji(indices),
                "words": describe_emoji(indices),
                "decimal": run["sas"]["decimal"],
                "names": [self.m.state.machine, peer_name],
            }
        )
        try:
            async with asyncio.timeout(self.answer_secs):
                same = await self._answer
        except TimeoutError:
            await self.m.node.sas_cancel(self.group, run["run"])
            raise PairingError(
                "no answer within a minute", "Start again with a new code."
            ) from None
        if not same:
            await self.m.node.sas_differ(self.group, run["run"])
            self.group_left = True
            raise PairingError(
                "the codes differ: someone may be in the middle",
                "Nothing was shared. Start again, and check you scanned the right code.",
            )
        await self.m.node.sas_same(self.group, self.peer, run["run"])
        await self._send({"t": "pair_ok"})
        self.emit({"step": "confirmed"})
        async with asyncio.timeout(self.answer_secs):
            await self._peer_ok

    async def _bring_in(self, peer: dict[str, Any]) -> None:
        """E: invite N to the fleet, and as a device to every host group."""
        n = self.peer
        fleet = self.m.state.fleet or await self.m.create_fleet()
        if not self.m.state.host_group:
            await self.m.create_host_group()
        link = await self.m.node.invite(fleet, ttl_secs=PAIR_TTL_SECS)
        self.m.expect(fleet, n)
        if peer.get("device"):
            self.m.introduce(n)
        await self._send({"t": "pair_fleet", "link": link, "fleet": fleet})
        async with asyncio.timeout(PAIR_TTL_SECS):
            while n not in {m["identity"] for m in await self.m.members(fleet)}:  # noqa: ASYNC110 (the runtime's view, polled)
                await asyncio.sleep(POLL_SECS)
        if peer.get("device"):
            await self.m.node.ac.group(fleet).send([part({"t": "device", "id": n})])
            await self.m.invite_to(
                self.m.state.host_group or "", n, self.m.identity, self.m.state.machine
            )
            for group, host in self.m.state.hosts.items():
                await self.m.invite_to(group, n, host["identity"], host["name"])
        async with asyncio.timeout(PAIR_TTL_SECS):
            await self._done

    async def _come_in(self) -> None:
        """N: join the fleet, make this machine's host group, hand it to E."""
        async with asyncio.timeout(PAIR_TTL_SECS):
            offer = await self._fleet_link
        fleet = str(offer["fleet"])
        await self.m.accept_into(fleet, str(offer["link"]), "", "")
        async with asyncio.timeout(PAIR_TTL_SECS):
            await self.m.wait_joined(fleet)
        self.m.state.fleet = fleet
        self.m.registry.set_status({"fleet": True})
        self.m.save()
        await self.m.deliver_early(fleet)
        await self.m.announce()
        group = self.m.state.host_group or await self.m.create_host_group()
        for d in await self.m.devices():
            await self.m.invite_to(group, d["identity"], self.m.identity, self.m.state.machine)
        self.m.hand_over(group, self.peer, keep_admin=self.m.state.device)
        await self._send({"t": "pair_done"})

    async def _leave(self) -> None:
        if not self.group or self.group_left:
            return
        for _ in range(10):
            try:
                await self.m.node.leave(self.group)
                return
            except HumanApiError as e:
                if e.code != "forbidden":  # the owner leaves last
                    log.info("pairing: leaving the pair group: %s", e)
                    return
                await asyncio.sleep(1)


def _settle(future: asyncio.Future[Any], value: Any) -> None:
    with contextlib.suppress(asyncio.InvalidStateError):
        future.set_result(value)
