"""What pi-connectd keeps between starts: its settings and the groups it is in.

`state.json` in the state directory. No secrets: AgentConnect keeps the keys and
the encrypted databases in `agentconnect/` next to it.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

STATE_FILE = "state.json"


def state_dir(environ: dict[str, str] | None = None) -> Path:
    """`PI_CONNECT_STATE_DIR`, else `$XDG_STATE_HOME/pi-connect` (`~/.local/state`),
    or `~/Library/Application Support/pi-connect` on macOS."""
    env = os.environ if environ is None else environ
    override = env.get("PI_CONNECT_STATE_DIR")
    if override:
        return Path(override)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "pi-connect"
    base = env.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "pi-connect"


@dataclass
class State:
    #: The relay's URL; None until /connect sets it.
    relay: str | None = None
    #: This machine's name, as the fleet shows it.
    machine: str = ""
    #: A device can see and drive sessions and add members (ADR-002); every machine hosts.
    device: bool = False
    #: The `fleet` group's id, once this machine is in one.
    fleet: str | None = None
    #: An upgrade of AgentConnect cost this machine its fleet: say so until it is in one.
    pair_again: bool = False
    #: This machine's own `pi@<machine>` group.
    host_group: str | None = None
    #: The host groups this machine is in as a device: group id -> {"identity", "name"}.
    hosts: dict[str, dict[str, str]] = field(default_factory=dict)
    #: Fleet members' names as they announce them in `fleet`: identity -> name.
    names: dict[str, str] = field(default_factory=dict)
    #: The fleet this machine moved out of (ADR-005): still read for the invitations
    #: of machines that move later, and left once `moved_at` is a week old.
    previous_fleet: str | None = None
    moved_at: float | None = None
    #: Identities a move left behind: nothing they send is acted on again.
    left_behind: list[str] = field(default_factory=list)
    #: Join requests to approve, kept across restarts: group -> {identity: until}.
    expect: dict[str, dict[str, float]] = field(default_factory=dict)
    #: Groups to hand over once the new owner is an admin: group -> [to, keep_admin].
    handover: dict[str, list[Any]] = field(default_factory=dict)
    #: Devices introduced in `fleet` by an admin, not yet promoted.
    introduced: list[str] = field(default_factory=list)
    #: A fleet move this machine is following, until it is done (ADR-005): `fleet`,
    #: `old`, `by`, `link`, `devices`, `without`, `since`, and its progress.
    moving: dict[str, Any] | None = None
    #: How Pi runs here (spawn.Launcher), so a device can start a session after a restart.
    launcher: dict[str, Any] | None = None
    #: Start and resume requests by id, newest last, with their answers ({} while
    #: starting): a request delivered again starts nothing.
    spawned: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def load(cls, directory: Path) -> State:
        try:
            raw = json.loads((directory / STATE_FILE).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls()
        known = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    def save(self, directory: Path) -> None:
        """Write atomically: a crash leaves the old file or the new one."""
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = directory / f".{STATE_FILE}.tmp"
        tmp.write_text(json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8")
        tmp.replace(directory / STATE_FILE)

    def without_fleet(self) -> State:
        """This machine's own settings only: what outlives its AgentConnect identity."""
        return State(
            relay=self.relay,
            machine=self.machine,
            device=self.device,
            launcher=self.launcher,
            pair_again=self.pair_again or self.fleet is not None,
        )

    def public(self) -> dict[str, Any]:
        return asdict(self)
