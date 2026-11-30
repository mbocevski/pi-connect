"""Session traffic between machines (docs/protocol.md "Wire", ADR-003 "Streaming").

The host side turns registry changes into `pi-connect/v1` messages in this machine's
`pi@<machine>` group and applies the commands devices send there. The device side
keeps what every host it is a member of has said about its sessions.

A host stays under AgentConnect's 30 messages a minute by sending at most one
message per flush interval, holding every change since the last as separate parts.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar

from .registry import Entry, Event, Registry
from .spawn import recent_dirs
from .wire import part

log = logging.getLogger(__name__)

#: Seconds between two messages from a host (ADR-003: at most every 5 s).
FLUSH_SECS = 5.0
#: Budget for one message's parts; AgentConnect's limit is 256 KiB (docs/protocol.md).
MESSAGE_BUDGET = 192 * 1024
#: A host repeats its session list this often, so devices can tell it is online;
#: a device calls a host offline after OFFLINE_SECS without a word from it.
HEARTBEAT_SECS = 120.0
OFFLINE_SECS = 300.0
#: A message that fails this many sends in a row is dropped (logged), not retried forever.
MAX_SEND_FAILURES = 10
#: Longest history page.
HISTORY_PAGE = 160 * 1024

#: Seconds between two live updates to one watcher: 4 a second, inside the 300 a
#: minute AgentConnect gives each task (SPEC §10.2, ADR-003).
STREAM_SECS = 0.25
#: A watch not renewed for this long lapses (devices renew every 60 s).
WATCH_LAPSE_SECS = 90.0

#: Commands a device may send for a session, passed on to Pi as they are.
SESSION_COMMANDS = frozenset({"prompt", "abort", "answer", "rename", "model", "compact"})

Send = Callable[[list[dict[str, Any]]], Awaitable[None]]


def _size(msg: dict[str, Any]) -> int:
    return len(json.dumps(msg, separators=(",", ":"), ensure_ascii=False).encode())


def fit(msg: dict[str, Any], budget: int = MESSAGE_BUDGET - 1024) -> dict[str, Any]:
    """`msg` within `budget` bytes once encoded: its longest text fields keep their
    tails, marked `truncated`. Text can grow sixfold as JSON (control characters)."""
    if _size(msg) <= budget:
        return msg
    out = dict(msg)
    for key in ("output", "text", "message", "title", "progress"):
        value = out.get(key)
        while isinstance(value, str) and value and _size(out) > budget:
            value = value[len(value) // 2 :] if len(value) > 1 else ""
            out[key] = value
            out["truncated"] = True
    return out


class HostSide:
    """This machine's sessions, published to its host group."""

    def __init__(
        self,
        registry: Registry,
        send: Send,
        *,
        flush_secs: float = FLUSH_SECS,
        heartbeat: float = HEARTBEAT_SECS,
    ) -> None:
        self.registry = registry
        self._send = send
        self._flush_secs = flush_secs
        self._heartbeat = heartbeat
        self._sessions_dirty = True  # a fresh start announces the list
        self._entries: dict[str, list[Entry]] = {}
        self._asks: list[dict[str, Any]] = []
        #: What a failed send left, sent again first.
        self._retry: list[dict[str, Any]] = []
        self._failures = 0
        self._wake = asyncio.Event()
        self._wake.set()
        self._unlisten = registry.listen(self._on_change)

    def close(self) -> None:
        self._unlisten()

    def _on_change(self, event: Event) -> None:
        kind, sid, data = event
        if kind == "sessions":
            self._sessions_dirty = True
        elif kind == "entries" and sid is not None:
            self._entries.setdefault(sid, []).extend(data)
        elif kind == "ask" and sid is not None:
            self._asks.append({"t": "ask", "session": sid, **data})
        elif kind == "asked" and sid is not None:
            self._asks.append({"t": "asked", "session": sid, **data})
        else:
            return
        self._wake.set()

    def pending(self) -> list[dict[str, Any]]:
        """The parts of the next message, within the budget; what doesn't fit waits.
        Parts a failed send left come first, as they were."""
        parts: list[dict[str, Any]] = []
        used = 0
        while self._retry and (not parts or used + _size(self._retry[0]) <= MESSAGE_BUDGET):
            msg = self._retry.pop(0)
            parts.append(msg)
            used += _size(msg)
        if self._retry:
            return parts
        if self._sessions_dirty:
            msg = self.sessions_message()
            parts.append(msg)
            used += _size(msg)
            self._sessions_dirty = False
        while self._asks:
            msg = fit(self._asks[0])
            if parts and used + _size(msg) > MESSAGE_BUDGET:
                break
            self._asks.pop(0)
            parts.append(msg)
            used += _size(msg)
        for sid in list(self._entries):
            batch: list[dict[str, Any]] = []
            pending = self._entries[sid]
            while pending:
                wire = fit(pending[0].wire())
                cost = _size(wire) + 2
                if (parts or batch) and used + cost > MESSAGE_BUDGET:
                    break
                batch.append(wire)
                used += cost
                pending.pop(0)
            if batch:
                parts.append({"t": "entries", "session": sid, "entries": batch})
            if not pending:
                del self._entries[sid]
            if pending or used >= MESSAGE_BUDGET:
                break
        return parts

    def enqueue(self, msg: dict[str, Any]) -> None:
        """Send `msg` with the next message (attention: a person waits on it)."""
        self._asks.append(msg)
        self._wake.set()

    def sessions_message(self) -> dict[str, Any]:
        summaries = self.registry.summaries()
        return {
            "t": "sessions",
            "sessions": summaries,
            "dirs": recent_dirs(summaries),
            "models": self.registry.models,
        }

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            try:
                await asyncio.wait_for(self._wake.wait(), self._heartbeat)
            except TimeoutError:
                self._sessions_dirty = True  # nothing changed: say we're here anyway
            self._wake.clear()
            started = loop.time()
            parts = self.pending()
            if parts:
                try:
                    await self._send([part(p) for p in parts])
                    self._failures = 0
                except Exception:
                    self._failures += 1
                    if self._failures >= MAX_SEND_FAILURES:
                        log.exception(
                            "host: dropping a message after %d failed sends", self._failures
                        )
                        self._failures = 0
                        self._sessions_dirty = True
                    else:
                        log.warning("host: send failed, retrying", exc_info=True)
                        self._retry[:0] = parts
            if self._entries or self._asks or self._retry:
                self._wake.set()
            await asyncio.sleep(max(0.0, self._flush_secs - (loop.time() - started)))

    def handle(self, msg: dict[str, Any], sender: str) -> dict[str, Any] | None:
        """A device's message; returns an answer to send back, if any."""
        t, sid = msg.get("t"), msg.get("session")
        if not isinstance(sid, str):
            return None
        if t in SESSION_COMMANDS:
            command = {k: v for k, v in msg.items() if k != "session"}
            command["from"] = sender
            self.registry.command(sid, command)
            return None
        if t == "catchup":
            after = msg.get("after_seq", 0)
            return self.history(sid, after if isinstance(after, int) else 0)
        return None

    def history(self, sid: str, after_seq: int) -> dict[str, Any]:
        entries, used, more = [], 0, False
        for entry in self.registry.catchup(sid, after_seq):
            wire = fit(entry.wire(), HISTORY_PAGE)
            cost = _size(wire) + 2
            if entries and used + cost > HISTORY_PAGE:
                more = True
                break
            entries.append(wire)
            used += cost
        return {
            "t": "history",
            "session": sid,
            "from_seq": after_seq,
            "entries": entries,
            "more": more,
        }


#: No notification while someone typed on this machine within this many seconds (ux.md 7).
QUIET_SECS = 120.0


class Attention:
    """When a session needs the person (docs/ux.md "Notifications"): a question, a turn
    that failed, or the end of work a device asked for. Once per thing, and never
    while someone is typing on this machine."""

    def __init__(
        self,
        registry: Registry,
        emit: Callable[[dict[str, Any]], None],
        *,
        clock: Callable[[], float] = time.monotonic,
        quiet: float = QUIET_SECS,
    ) -> None:
        self.registry = registry
        self._emit, self._clock, self._quiet = emit, clock, quiet
        self._typed: float | None = None
        self._sent: set[str] = set()
        #: Sessions a device prompted: "sent" until Pi works on it, then "working".
        self._asked_by_device: dict[str, str] = {}
        self._unlisten = registry.listen(self._on_change)

    def close(self) -> None:
        self._unlisten()

    def prompted(self, sid: str) -> None:
        self._asked_by_device[sid] = "sent"

    def _on_change(self, event: Event) -> None:
        kind, sid, data = event
        if kind == "typing":
            self._typed = self._clock()
        elif kind == "ask" and sid is not None:
            self._maybe(sid, "question", str(data.get("title") or "a question"), f"q:{data['id']}")
        elif kind == "entries" and sid is not None:
            for e in data:
                if e.data.get("error") is not None:
                    self._maybe(sid, "failed", str(e.data["error"]), f"f:{sid}:{e.seq}")
        elif kind == "sessions":
            self._check_done()

    def _check_done(self) -> None:
        for sid, phase in list(self._asked_by_device.items()):
            session = self.registry.sessions.get(sid)
            if session is None or session.ended:
                del self._asked_by_device[sid]
            elif session.state == "working":
                self._asked_by_device[sid] = "working"
            elif session.state == "idle" and phase == "working":
                del self._asked_by_device[sid]
                self._maybe(sid, "done", "", f"d:{sid}:{len(session.entries)}")

    def _maybe(self, sid: str, why: str, title: str, key: str) -> None:
        if key in self._sent:
            return
        self._sent.add(key)
        if self._typed is not None and self._clock() - self._typed < self._quiet:
            return
        session = self.registry.sessions.get(sid)
        name = session.name if session is not None else sid
        self._emit({"t": "attention", "session": sid, "why": why, "title": title, "name": name})


@dataclass
class Watch:
    """One device watching one session: `request` is what its updates answer."""

    session: str
    device: str
    name: str
    request: Any
    renewed: float


#: Sends one live update (`parts`) to a watcher, or ends its task (`parts` is None).
Stream = Callable[[Watch, list[dict[str, Any]] | None], Awaitable[None]]


class Streamer:
    """Live drafts and tool progress for the devices watching a session (ADR-003).

    The registry tells Pi to send drafts only while someone watches; this keeps
    the latest of each per session and sends them to every watcher at most every
    `tick` seconds, as one update holding both.
    """

    def __init__(
        self,
        registry: Registry,
        stream: Stream,
        *,
        tick: float = STREAM_SECS,
        lapse: float = WATCH_LAPSE_SECS,
    ) -> None:
        self.registry = registry
        self._stream = stream
        self._tick, self._lapse = tick, lapse
        self.watches: dict[tuple[str, str], Watch] = {}
        self._drafts: dict[str, dict[str, Any]] = {}
        self._tools: dict[str, dict[str, dict[str, Any]]] = {}
        #: Finished entries of watched sessions, sent with the live output.
        self._done: dict[str, list[dict[str, Any]]] = {}
        self._wake = asyncio.Event()
        self._ending: set[asyncio.Future[None]] = set()
        self._unlisten = registry.listen(self._on_change)

    def close(self) -> None:
        self._unlisten()

    def watch(self, session: str, device: str, name: str, request: Any, *, on: bool) -> None:
        key = (session, device)
        loop = asyncio.get_running_loop()
        if on:
            self.watches[key] = Watch(session, device, name, request, loop.time())
            self.registry.watch(session, name, on=True)
            return
        ended = self.watches.pop(key, None)
        if ended is not None:
            self._end(ended)

    def _end(self, watch: Watch) -> None:
        if not any(
            w.name == watch.name and w.session == watch.session for w in self.watches.values()
        ):
            self.registry.watch(watch.session, watch.name, on=False)
        task = asyncio.ensure_future(self._send(watch, None))
        self._ending.add(task)
        task.add_done_callback(self._ending.discard)

    def _on_change(self, event: Event) -> None:
        kind, sid, data = event
        if sid is None:
            return
        if kind == "draft":
            self._drafts[sid] = {"t": "draft", "session": sid, **data}
        elif kind == "tool":
            self._tools.setdefault(sid, {})[data["id"]] = {"t": "tool", "session": sid, **data}
        elif kind == "entries":
            # A finished message replaces its draft; a finished tool, its progress.
            self._drafts.pop(sid, None)
            self._tools.pop(sid, None)
            # Watchers get it now, with the live output: the host's own message waits
            # for its 5 s batch, and a prompt would show after the reply it started.
            if any(w.session == sid for w in self.watches.values()):
                self._done.setdefault(sid, []).extend(fit(e.wire()) for e in data)
        else:
            return
        self._wake.set()

    def pending(self, sid: str) -> list[dict[str, Any]]:
        parts: list[dict[str, Any]] = []
        done = self._done.get(sid, [])
        batch, used = [], 0
        while done and (not batch or used + _size(done[0]) <= MESSAGE_BUDGET // 2):
            used += _size(done[0])
            batch.append(done.pop(0))
        if batch:
            parts.append({"t": "entries", "session": sid, "entries": batch})
        if not done:
            self._done.pop(sid, None)
        if sid in self._drafts:
            parts.append(self._drafts.pop(sid))
        parts.extend(self._tools.pop(sid, {}).values())
        return parts

    async def _send(self, watch: Watch, parts: list[dict[str, Any]] | None) -> None:
        try:
            await self._stream(watch, parts)
        except Exception:
            log.exception("stream: update to %s failed", watch.name)

    def lapse(self) -> None:
        now = asyncio.get_running_loop().time()
        for key, watch in list(self.watches.items()):
            if now - watch.renewed > self._lapse:
                del self.watches[key]
                self._end(watch)

    async def run(self) -> None:
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self._lapse / 3)
            self._wake.clear()
            self.lapse()
            watched = {w.session for w in self.watches.values()}
            for sid in list({*self._done, *self._drafts, *self._tools}):
                parts = self.pending(sid)
                if sid not in watched or not parts:
                    continue
                for watch in [w for w in self.watches.values() if w.session == sid]:
                    await self._send(watch, parts)
            if self._done:  # more than one update held: the rest go next
                self._wake.set()
            await asyncio.sleep(self._tick)


@dataclass
class HostView:
    """What one host has told this device."""

    group: str
    identity: str
    name: str
    sessions: list[dict[str, Any]] = field(default_factory=list)
    entries: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    asks: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    #: While watched: the reply being written and the running tools' progress.
    drafts: dict[str, dict[str, Any]] = field(default_factory=dict)
    tools: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    #: The host's recent directories, for starting a session there.
    dirs: list[str] = field(default_factory=list)
    #: The models Pi can use on the host: `{id, name, reasoning}`.
    models: list[dict[str, Any]] = field(default_factory=list)
    #: When this device last heard from the host (seconds since the epoch), if ever.
    heard_at: float | None = None

    def online(self, now: float) -> bool:
        return self.heard_at is not None and now - self.heard_at < OFFLINE_SECS

    def apply(self, msg: dict[str, Any]) -> bool:
        """Take one host message in; True if it changed anything (or is news to pass on)."""
        t = msg.get("t")
        if t == "sessions" and isinstance(msg.get("sessions"), list):
            self.sessions = [s for s in msg["sessions"] if isinstance(s, dict)]
            dirs = msg.get("dirs")
            if isinstance(dirs, list):
                self.dirs = [d for d in dirs if isinstance(d, str)]
            models = msg.get("models")
            if isinstance(models, list):
                self.models = [m for m in models if isinstance(m, dict) and "id" in m]
            return True
        if t in ("spawned", "attention"):
            return True
        sid = msg.get("session")
        handler = self._HANDLERS.get(str(t))
        return isinstance(sid, str) and handler is not None and handler(self, sid, msg)

    def _on_entries(self, sid: str, msg: dict[str, Any]) -> bool:
        if not isinstance(msg.get("entries"), list):
            return False
        # Finished entries end the draft and the progress, but only new ones: the
        # host's batch repeats what the live stream already sent.
        if self._merge(sid, msg["entries"]) and msg["t"] == "entries":
            self.drafts.pop(sid, None)
            self.tools.pop(sid, None)
        return True

    def _on_ask(self, sid: str, msg: dict[str, Any]) -> bool:
        if not isinstance(msg.get("id"), str):
            return False
        self.asks.setdefault(sid, {})[msg["id"]] = msg
        return True

    def _on_asked(self, sid: str, msg: dict[str, Any]) -> bool:
        self.asks.get(sid, {}).pop(msg.get("id"), None)  # type: ignore[arg-type]
        return True

    def _on_draft(self, sid: str, msg: dict[str, Any]) -> bool:
        self.drafts[sid] = msg
        return True

    def _on_tool(self, sid: str, msg: dict[str, Any]) -> bool:
        if not isinstance(msg.get("id"), str):
            return False
        self.tools.setdefault(sid, {})[msg["id"]] = msg
        return True

    _HANDLERS: ClassVar[dict[str, Callable[[HostView, str, dict[str, Any]], bool]]] = {
        "entries": _on_entries,
        "history": _on_entries,
        "ask": _on_ask,
        "asked": _on_asked,
        "draft": _on_draft,
        "tool": _on_tool,
    }

    def _merge(self, sid: str, entries: list[Any]) -> bool:
        """Adds the entries not yet held; true when there were any."""
        journal = self.entries.setdefault(sid, [])
        seen = {e["seq"] for e in journal}
        added = False
        for e in entries:
            if isinstance(e, dict) and isinstance(e.get("seq"), int) and e["seq"] not in seen:
                journal.append(e)
                seen.add(e["seq"])
                added = True
        journal.sort(key=lambda e: e["seq"])
        return added

    def last_seq(self, sid: str) -> int:
        journal = self.entries.get(sid)
        return journal[-1]["seq"] if journal else 0


class DeviceSide:
    """Every host this device can reach, keyed by host group id."""

    def __init__(self) -> None:
        self.hosts: dict[str, HostView] = {}
        self._listeners: list[Callable[[str, dict[str, Any]], None]] = []

    def listen(self, listener: Callable[[str, dict[str, Any]], None]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def add_host(self, group: str, identity: str, name: str) -> HostView:
        view = self.hosts.get(group)
        if view is None:
            view = self.hosts[group] = HostView(group, identity, name)
        return view

    def apply(self, group: str, msg: dict[str, Any], *, now: float | None = None) -> None:
        view = self.hosts.get(group)
        if view is None:
            return
        view.heard_at = time.time() if now is None else now  # any word: it is online
        if not view.apply(msg):
            return
        for listener in list(self._listeners):
            with contextlib.suppress(Exception):
                listener(group, msg)

    def sessions(self, now: float | None = None) -> list[dict[str, Any]]:
        """Every host's sessions, with whether the host is online and when it was last
        heard from; an offline host's sessions come last."""
        now = time.time() if now is None else now
        out = []
        for view in self.hosts.values():
            where: dict[str, Any] = {"machine": view.name, "group": view.group}
            where |= {"online": view.online(now), "heard_at": view.heard_at}
            out.extend({**s, **where} for s in view.sessions)
        out.sort(key=lambda s: not s["online"])  # stable: the host's own order otherwise
        return out
