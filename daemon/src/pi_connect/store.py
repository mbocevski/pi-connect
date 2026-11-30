"""Journals that outlive the daemon (ADR-001 "Journals").

One SQLite file, `journals.db`, 0600 in the state directory. Pi keeps the same
transcripts as plain files under ~/.pi, so this copy gets the same protection: the
user's own file, and the disk's encryption. The store follows the registry through
its listener, so the registry stays free of I/O.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from .registry import Entry, Event, Registry, Session

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    cwd TEXT NOT NULL,
    model TEXT,
    thinking TEXT,
    last_at REAL NOT NULL,
    ended_at REAL
);
CREATE TABLE IF NOT EXISTS entries (
    session TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    key TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (session, seq),
    UNIQUE (session, key)
);
"""


class JournalStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        os.close(fd)
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        self._registry: Registry | None = None

    def close(self) -> None:
        self.db.close()

    def attach(self, registry: Registry, now: float | None = None) -> None:
        """Load the journals into `registry`, then keep them in step with it.

        Sessions that were running when the daemon stopped load as ended: a Pi still
        running reconnects and registers again, which reopens its session."""
        now = time.time() if now is None else now
        rows = self.db.execute(
            "SELECT id, name, cwd, model, thinking, last_at, ended_at FROM sessions"
        ).fetchall()
        for sid, name, cwd, model, thinking, last_at, ended_at in rows:
            if sid in registry.sessions:
                continue
            session = Session(
                id=sid, name=name, cwd=cwd, model=model, thinking=thinking, last_at=last_at
            )
            session.ended_at = ended_at if ended_at is not None else now
            for seq, key, data in self.db.execute(
                "SELECT seq, key, data FROM entries WHERE session = ? ORDER BY seq", (sid,)
            ):
                session.entries.append(Entry(seq=seq, key=key, data=json.loads(data)))
                session.keys[key] = seq
            registry.sessions[sid] = session
        self._registry = registry
        registry.listen(self._on_change)
        self._sync_sessions()

    def _on_change(self, event: Event) -> None:
        kind, sid, data = event
        if kind == "sessions":
            self._sync_sessions()
        elif kind == "entries" and sid is not None:
            self._save_session(sid)
            self._add_entries(sid, data)

    def _row(self, s: Session) -> tuple[Any, ...]:
        return (s.id, s.name, s.cwd, s.model, s.thinking, s.last_at, s.ended_at)

    def _save_session(self, sid: str) -> None:
        if self._registry is None or sid not in self._registry.sessions:
            return
        self.db.execute(
            "INSERT INTO sessions (id, name, cwd, model, thinking, last_at, ended_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET name = excluded.name, "
            "cwd = excluded.cwd, model = excluded.model, thinking = excluded.thinking, "
            "last_at = excluded.last_at, ended_at = excluded.ended_at",
            self._row(self._registry.sessions[sid]),
        )

    def _add_entries(self, sid: str, entries: list[Entry]) -> None:
        self.db.executemany(
            "INSERT OR IGNORE INTO entries (session, seq, key, data) VALUES (?, ?, ?, ?)",
            [(sid, e.seq, e.key, json.dumps(e.data, ensure_ascii=False)) for e in entries],
        )

    def _sync_sessions(self) -> None:
        """Every session's details; sessions the registry pruned go, entries with them."""
        if self._registry is None:
            return
        self.db.execute("BEGIN")
        try:
            for sid in self._registry.sessions:
                self._save_session(sid)
            known = list(self._registry.sessions)
            marks = ",".join("?" * len(known))
            self.db.execute(f"DELETE FROM sessions WHERE id NOT IN ({marks})", known)  # noqa: S608
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
