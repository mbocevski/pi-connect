"""The machine's Pi sessions and their journals (ADR-001 "Journals").

The registry is the daemon's one source of truth about sessions. The session socket
feeds it from Pi; the AgentConnect side reads it and is told about changes through
listeners. Nothing here does I/O except through a session's `Link`.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from .spawn import Launcher

#: Journals of ended sessions are kept this long: the relay's own retention.
ENDED_RETENTION_SECS = 7 * 24 * 3600
#: Tool output kept in an entry; the full output stays in Pi's session file.
TOOL_OUTPUT_TAIL = 16 * 1024
#: Longest text kept in one entry, a draft or a question.
MAX_TEXT = 192 * 1024
#: Tool progress forwarded while watched.
TOOL_PROGRESS_TAIL = 4 * 1024

#: Longest entry key or session id.
MAX_ID = 256

STATES = frozenset({"idle", "working", "waiting"})
ENTRY_KINDS = frozenset({"user", "assistant", "tool", "notice"})
ASK_KINDS = frozenset({"confirm", "select", "input", "custom"})


class ProtocolError(ValueError):
    """A message from the extension that breaks docs/protocol.md."""


class Link(Protocol):
    """The connection to one Pi process."""

    def send(self, msg: dict[str, Any]) -> None: ...


@dataclass
class Entry:
    seq: int
    key: str
    data: dict[str, Any]

    def wire(self) -> dict[str, Any]:
        return {"seq": self.seq, **self.data}


@dataclass
class Session:
    id: str
    name: str
    cwd: str
    pid: int | None = None
    pane: str | None = None
    model: str | None = None
    thinking: str | None = None
    state: str = "idle"
    last_at: float = field(default_factory=time.time)
    ended_at: float | None = None
    entries: list[Entry] = field(default_factory=list)
    keys: dict[str, int] = field(default_factory=dict)
    asks: dict[str, dict[str, Any]] = field(default_factory=dict)
    watchers: set[str] = field(default_factory=set)
    link: Link | None = None

    @property
    def ended(self) -> bool:
        return self.ended_at is not None

    def summary(self) -> dict[str, Any]:
        return {
            "session": self.id,
            "name": self.name,
            "cwd": self.cwd,
            "state": "ended" if self.ended else self.state,
            "model": self.model,
            "thinking": self.thinking,
            "last_at": int(self.last_at),
            "ended": self.ended,
            "waiting": len(self.asks),
        }


#: A change, for listeners: ("sessions", None, None) when the list or a summary
#: changed; ("entries", sid, [Entry]); ("ask"|"asked"|"draft"|"tool"|"typing", sid, data).
Event = tuple[str, str | None, Any]
Listener = Callable[[Event], None]


#: Models a registration may list.
MAX_MODELS = 200


def _models(raw: Any) -> list[dict[str, Any]] | None:
    """A registration's model list, cleaned; None when it has none."""
    if not isinstance(raw, list):
        return None
    out = []
    for m in raw[:MAX_MODELS]:
        if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]:
            name = m.get("name") if isinstance(m.get("name"), str) else m["id"]
            out.append(
                {"id": m["id"][:256], "name": name[:256], "reasoning": bool(m.get("reasoning"))}
            )
    return out


def _text(value: Any, limit: int = MAX_TEXT) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ProtocolError("expected a string")
    return value[:limit]


def _tail(value: Any, limit: int) -> str:
    text = _text(value, len(value) if isinstance(value, str) else 0)
    return text[-limit:]


def _opt_str(msg: dict[str, Any], key: str) -> str | None:
    value = msg.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ProtocolError(f"{key}: expected a string")
    return value[:512]


def clean_entry(raw: Any) -> tuple[str, dict[str, Any]]:
    """Validate one entry from the extension; return its key and the fields we keep."""
    if not isinstance(raw, dict):
        raise ProtocolError("entry: expected an object")
    key, kind = raw.get("key"), raw.get("kind")
    if not isinstance(key, str) or not key or len(key) > MAX_ID:
        raise ProtocolError("entry: key must be a non-empty string")
    if kind not in ENTRY_KINDS:
        raise ProtocolError(f"entry: unknown kind {kind!r}")
    at = raw.get("at")
    data: dict[str, Any] = {"kind": kind, "at": int(at) if isinstance(at, int | float) else None}
    if kind == "tool":
        data["name"] = _text(raw.get("name"), 128)
        data["title"] = _text(raw.get("title"), 512)
        data["ok"] = bool(raw.get("ok", True))
        data["output"] = _tail(raw.get("output"), TOOL_OUTPUT_TAIL)
    else:
        data["text"] = _text(raw.get("text"))
        if kind == "assistant" and raw.get("error") is not None:
            data["error"] = _text(raw.get("error"), 2000)
    sender = raw.get("from")
    if sender is not None:
        data["from"] = _text(sender, 128)
    return key, data


class Registry:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.sessions: dict[str, Session] = {}
        self._listeners: list[Listener] = []
        #: The models Pi can use here, from the last Pi that said: `{id, name, reasoning}`.
        self.models: list[dict[str, Any]] = []
        #: How Pi runs here, from the last Pi that said (spawn.Launcher).
        self.launcher: Launcher | None = None
        #: The relay status every Pi shows in its footer (docs/protocol.md `status`).
        #: What every Pi here shows in its footer: the relay, and whether this machine
        #: is in a fleet (docs/protocol.md `status`).
        self.status: dict[str, Any] = {"t": "status", "relay": "up", "fix": None, "fleet": False}
        self._clock = clock

    # -- listeners ---------------------------------------------------------

    def listen(self, listener: Listener) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def _emit(self, kind: str, sid: str | None = None, data: Any = None) -> None:
        for listener in list(self._listeners):
            listener((kind, sid, data))

    # -- from Pi -----------------------------------------------------------

    def register(self, link: Link, msg: dict[str, Any]) -> Session:
        """A Pi process announced its session. The same id again (after /reload or a
        reconnect) re-attaches to the session and keeps its journal."""
        sid = msg.get("session")
        if not isinstance(sid, str) or not sid or len(sid) > MAX_ID:
            raise ProtocolError("register: session must be a non-empty string")
        cwd = _text(msg.get("cwd"), 4096)
        name = _text(msg.get("name"), 256)
        session = self.sessions.get(sid)
        if session is None:
            session = Session(id=sid, name=name, cwd=cwd)
            self.sessions[sid] = session
        elif session.link is not None and session.link is not link:
            raise ProtocolError("register: this session is already connected")
        session.name, session.cwd = name or session.name, cwd or session.cwd
        session.pid = msg.get("pid") if isinstance(msg.get("pid"), int) else None
        session.pane = _opt_str(msg, "pane")
        session.model = _opt_str(msg, "model")
        session.thinking = _opt_str(msg, "thinking")
        session.ended_at = None
        session.state = "idle"
        session.asks.clear()
        session.link = link
        session.last_at = self._clock()
        models = _models(msg.get("models"))
        if models is not None and models != self.models:
            self.models = models
            self._emit("sessions")
        launcher = Launcher.parse(msg.get("launcher"))
        if launcher is not None and launcher != self.launcher:
            self.launcher = launcher
            self._emit("launcher", None, launcher)
        if session.watchers:
            link.send({"t": "watch", "on": True, "devices": sorted(session.watchers)})
        link.send(self.status)
        self._emit("sessions")
        return session

    def detach(self, sid: str, link: Link) -> None:
        """The Pi process's connection closed: the session ended."""
        session = self.sessions.get(sid)
        if session is None or session.link is not link:
            return
        session.link = None
        session.ended_at = self._clock()
        session.state = "idle"
        if session.asks:
            for ask_id in list(session.asks):
                self._emit("asked", sid, {"id": ask_id, "answer": None, "by": "ended"})
            session.asks.clear()
        self._emit("sessions")

    def apply(self, sid: str, msg: dict[str, Any]) -> None:
        """One message from a registered session's extension."""
        session = self.sessions[sid]
        kind = msg.get("t")
        handler = _HANDLERS.get(kind)  # type: ignore[arg-type]
        if handler is None:
            # A newer extension may send types this daemon doesn't know yet: ignore them,
            # so a version skew never turns into a reconnect loop.
            return
        session.last_at = self._clock()
        handler(self, session, msg)

    def _on_snapshot(self, session: Session, msg: dict[str, Any]) -> None:
        entries = msg.get("entries", [])
        if not isinstance(entries, list):
            raise ProtocolError("snapshot: entries must be a list")
        self._append(session, entries)
        state = msg.get("state")
        if state is not None:
            self._set_state(session, state)

    def _on_entry(self, session: Session, msg: dict[str, Any]) -> None:
        self._append(session, [msg.get("entry")])

    def _append(self, session: Session, raws: list[Any]) -> None:
        """Journal entries we haven't seen; an entry seen before (same key) keeps its
        number, so a snapshot after a reconnect never renumbers the journal."""
        added: list[Entry] = []
        for raw in raws:
            key, data = clean_entry(raw)
            if key in session.keys:
                continue
            entry = Entry(seq=len(session.entries) + 1, key=key, data=data)
            session.entries.append(entry)
            session.keys[key] = entry.seq
            added.append(entry)
        if added:
            self._emit("entries", session.id, added)

    def _on_state(self, session: Session, msg: dict[str, Any]) -> None:
        self._set_state(session, msg.get("state"))

    def _set_state(self, session: Session, state: Any) -> None:
        if state not in STATES:
            raise ProtocolError(f"unknown state {state!r}")
        if state != session.state:
            session.state = state
            self._emit("sessions")

    def _on_info(self, session: Session, msg: dict[str, Any]) -> None:
        if "name" in msg:
            session.name = _text(msg.get("name"), 256)
        for key in ("model", "thinking"):
            if key in msg:
                setattr(session, key, _opt_str(msg, key))
        self._emit("sessions")

    def _on_ask(self, session: Session, msg: dict[str, Any]) -> None:
        ask_id, kind = msg.get("id"), msg.get("kind")
        if not isinstance(ask_id, str) or not ask_id:
            raise ProtocolError("ask: id must be a non-empty string")
        if kind not in ASK_KINDS:
            raise ProtocolError(f"ask: unknown kind {kind!r}")
        options = msg.get("options")
        ask = {
            "id": ask_id,
            "kind": kind,
            "title": _text(msg.get("title"), 1024),
            "message": _text(msg.get("message"), 8192),
            "options": [_text(o, 512) for o in options][:64] if isinstance(options, list) else [],
        }
        session.asks[ask_id] = ask
        self._emit("ask", session.id, ask)
        self._emit("sessions")

    def _on_asked(self, session: Session, msg: dict[str, Any]) -> None:
        ask_id = msg.get("id")
        if session.asks.pop(ask_id, None) is None:  # type: ignore[arg-type]
            return
        by = _text(msg.get("by"), 128) or "terminal"
        self._emit("asked", session.id, {"id": ask_id, "answer": msg.get("answer"), "by": by})
        self._emit("sessions")

    def _on_draft(self, session: Session, msg: dict[str, Any]) -> None:
        if session.watchers:
            data = {"text": _text(msg.get("text"))}
            if msg.get("thinking") is not None:
                data["thinking"] = _text(msg.get("thinking"))
            self._emit("draft", session.id, data)

    def _on_tool(self, session: Session, msg: dict[str, Any]) -> None:
        if session.watchers:
            self._emit(
                "tool",
                session.id,
                {
                    "id": _text(msg.get("id"), 256),
                    "name": _text(msg.get("name"), 128),
                    "title": _text(msg.get("title"), 512),
                    "progress": _tail(msg.get("progress"), TOOL_PROGRESS_TAIL),
                },
            )

    def _on_typing(self, session: Session, _msg: dict[str, Any]) -> None:
        self._emit("typing", session.id, None)

    # -- towards Pi --------------------------------------------------------

    def command(self, sid: str, msg: dict[str, Any]) -> bool:
        """Send a command to a running session; False when it isn't running."""
        session = self.sessions.get(sid)
        if session is None or session.link is None:
            return False
        session.link.send(msg)
        return True

    def set_status(self, status: dict[str, Any]) -> None:
        """Change part of the status (`relay`, `fix`, `since`, `fleet`, `pair_again`);
        every running Pi hears of it when that changes anything."""
        status = {**self.status, **status, "t": "status"}
        if status == self.status:
            return
        self.status = status
        for session in self.sessions.values():
            if session.link is not None:
                session.link.send(status)

    def tell_latest(self, msg: dict[str, Any]) -> bool:
        """Send a message to the running Pi used most recently: one notice, not one per
        terminal. False when no Pi runs here."""
        running = [s for s in self.sessions.values() if s.link is not None]
        if not running:
            return False
        latest = max(running, key=lambda s: s.last_at)
        if latest.link is not None:
            latest.link.send(msg)
        return True

    def watch(self, sid: str, device: str, on: bool) -> bool:
        """A device started or stopped watching a session (ADR-003: one task per watch)."""
        session = self.sessions.get(sid)
        if session is None:
            return False
        before = set(session.watchers)
        if on:
            session.watchers.add(device)
        else:
            session.watchers.discard(device)
        if session.watchers != before and session.link is not None:
            session.link.send(
                {"t": "watch", "on": bool(session.watchers), "devices": sorted(session.watchers)}
            )
        return True

    def catchup(self, sid: str, after_seq: int) -> list[Entry]:
        session = self.sessions.get(sid)
        if session is None:
            return []
        return session.entries[max(after_seq, 0) :]

    # -- housekeeping ------------------------------------------------------

    def prune(self) -> list[str]:
        """Forget sessions that ended more than ENDED_RETENTION_SECS ago."""
        cutoff = self._clock() - ENDED_RETENTION_SECS
        gone = [
            sid
            for sid, s in self.sessions.items()
            if s.ended_at is not None and s.ended_at < cutoff
        ]
        for sid in gone:
            del self.sessions[sid]
        if gone:
            self._emit("sessions")
        return gone

    def summaries(self) -> list[dict[str, Any]]:
        order = {"waiting": 0, "working": 1, "idle": 2, "ended": 3}
        items = [s.summary() for s in self.sessions.values()]
        items.sort(key=lambda s: (order[s["state"]], -s["last_at"]))
        return items


_HANDLERS: dict[str, Callable[[Registry, Session, dict[str, Any]], None]] = {
    "snapshot": Registry._on_snapshot,
    "entry": Registry._on_entry,
    "state": Registry._on_state,
    "info": Registry._on_info,
    "ask": Registry._on_ask,
    "asked": Registry._on_asked,
    "draft": Registry._on_draft,
    "tool": Registry._on_tool,
    "typing": Registry._on_typing,
}
