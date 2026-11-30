"""Starting a Pi session on this machine for a device (ADR-001 "Spawning").

New sessions run in the tmux session `pi-connect`, one window each, so the person can
attach to them later (`tmux attach -t pi-connect`). Pi is started the way the last Pi
that registered here was: the same program and arguments, the same PATH. A daemon run
by systemd has a bare environment and would not find Pi or the tools Pi runs.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TMUX_SESSION = "pi-connect"
#: Longest initial prompt passed on the command line.
MAX_PROMPT = 8 * 1024
#: A launcher is Pi's program and at most a few arguments (node and its script).
MAX_ARGV = 4
MAX_ARG = 4096
MAX_PATH_VAR = 16 * 1024


class SpawnError(Exception):
    pass


@dataclass(frozen=True)
class Launcher:
    """How Pi runs on this machine, as a registering Pi described itself."""

    argv: tuple[str, ...]
    path: str

    @classmethod
    def parse(cls, raw: Any) -> Launcher | None:
        if not isinstance(raw, dict):
            return None
        argv, path = raw.get("argv"), raw.get("path")
        if (
            not isinstance(argv, list)
            or not 1 <= len(argv) <= MAX_ARGV
            or not all(isinstance(a, str) and a and len(a) < MAX_ARG for a in argv)
            or not Path(argv[0]).is_absolute()
            or not isinstance(path, str)
            or len(path) > MAX_PATH_VAR
        ):
            return None
        return cls(tuple(argv), path)

    def public(self) -> dict[str, Any]:
        return {"argv": list(self.argv), "path": self.path}


def command(
    launcher: Launcher, name: str | None, prompt: str | None, resume: str | None = None
) -> list[str]:
    argv = list(launcher.argv)
    if resume:
        argv += ["--session", resume]
    if name:
        argv += ["--name", name]
    if prompt:
        argv += ["--", prompt]
    return argv


def directory(raw: Any) -> Path:
    """The directory a device asked for, if it exists here."""
    if not isinstance(raw, str) or not raw.strip():
        raise SpawnError("no directory given")
    path = Path(raw.strip()).expanduser()
    if not path.is_absolute():
        raise SpawnError(f"{raw} isn't an absolute path")
    if not path.is_dir():
        raise SpawnError(f"{path} isn't a directory on this machine")
    return path.resolve()


async def _tmux(*args: str) -> tuple[int, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            "tmux",
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except FileNotFoundError:
        raise SpawnError("tmux isn't installed on this machine") from None
    out, _ = await proc.communicate()
    return proc.returncode or 0, out.decode(errors="replace").strip()


async def spawn(  # noqa: PLR0913 - keyword-only after the two that matter
    launcher: Launcher | None,
    cwd: Any,
    *,
    name: str | None = None,
    prompt: str | None = None,
    resume: str | None = None,
    tmux_session: str = TMUX_SESSION,
    extra_env: Sequence[str] = (),
) -> None:
    """Start Pi in `cwd`, in a new window of the `pi-connect` tmux session; with
    `resume`, reopen that session (Pi's `--session`)."""
    if launcher is None:
        raise SpawnError("Pi hasn't run on this machine since pi-connectd started; start it once")
    where = directory(cwd)
    if name is not None:
        name = " ".join(name.split())[:64] or None
    if prompt is not None:
        prompt = prompt[:MAX_PROMPT] or None
    # Several arguments: tmux runs them directly, with no shell (so no quoting, and no
    # login shell's startup files resetting PATH). env sets Pi's PATH.
    argv = ["/usr/bin/env", f"PATH={launcher.path}", *extra_env]
    argv += command(launcher, name, prompt, resume)
    window = ["-n", name or where.name]
    code, _ = await _tmux("has-session", "-t", f"={tmux_session}")
    if code == 0:
        args = ["new-window", "-d", "-t", f"={tmux_session}:", *window, "-c", str(where)]
    else:
        args = ["new-session", "-d", "-s", tmux_session, *window, "-c", str(where)]
    code, out = await _tmux(*args, *argv)
    if code != 0:
        raise SpawnError(f"tmux couldn't start Pi: {out or code}")


def recent_dirs(summaries: list[dict[str, Any]], limit: int = 12) -> list[str]:
    """The directories of this machine's sessions, most recent first."""
    seen: list[str] = []
    for s in sorted(summaries, key=lambda s: -s.get("last_at", 0)):
        cwd = s.get("cwd")
        if isinstance(cwd, str) and cwd and cwd not in seen and os.path.isdir(cwd):
            seen.append(cwd)
    return seen[:limit]
