# pi-connect

Your [Pi](https://pi.dev) sessions, on every machine and device you own,
from anywhere, without a VPN. Messages travel end to end encrypted over
[AgentConnect](https://github.com/mbocevski/agent-connect): the relay in the
middle carries ciphertext and can neither read a session nor drive one.

From any of your machines you can:

- see every Pi session on every other machine, with what needs you first;
- watch one live as Pi writes, answer its questions, prompt it or stop it;
- switch its model and thinking level, rename or compact it;
- start Pi on another machine, or resume a session that ended;
- get a notification when a session elsewhere needs you or is done.

## Install

pi-connect is early (0.1). Install it from a checkout; the extension builds
its daemon from the same checkout with [uv](https://docs.astral.sh/uv/). Each
[release](https://github.com/mbocevski/pi-connect/releases) also carries a
prebuilt, attested daemon for Linux and macOS. Starting Pi on another machine needs
[tmux](https://github.com/tmux/tmux) there: each session started that way gets a
window in the `pi-connect` tmux session, so you can attach to it later.

```sh
git clone https://github.com/mbocevski/pi-connect
pi install ./pi-connect/extension
```

Then, in any Pi, on each machine:

```text
/connect
```

The first time, `/connect` installs the daemon as a user service, asks which
relay to use, and asks whether this machine is one you work at (a device) or
one that only runs sessions (a server). Then it pairs: one machine shows a
link and a QR code, the other opens it, and both show the same emoji to
compare. Pair a new machine with any one of yours and it reaches all of them.

After that, `/connect` opens your sessions on the other machines. The
`pi-connect` command does the same from a shell: `pi-connect status`,
`pi-connect sessions`, `pi-connect pair`, `pi-connect remove <machine>`.

**Relay.** Every machine of yours must use the same AgentConnect relay. Run
your own (see agent-connect), or use a public one; `/connect` offers one.
Setting `PI_CONNECT_RELAY` skips the question.

## How it works

Each machine runs one daemon, `pi-connectd`, which embeds the AgentConnect
runtime. Every Pi on the machine registers with it over a local socket, and
the daemon publishes the sessions to your other machines over MLS groups on
the relay: one group for your fleet, and one per machine for its sessions.
Devices can see and drive sessions; servers can only be reached. Pairing
needs one emoji comparison, and a lost device is removed from every group in
one step.

| Document | What it settles |
| --- | --- |
| [docs/ux.md](docs/ux.md) | The experience, screen by screen, and the rules every change is held to |
| [docs/protocol.md](docs/protocol.md) | The local socket between Pi and the daemon, and the messages between machines |
| [ADR-001](docs/adr/001-per-machine-daemon.md) | One daemon per machine owns connectivity; Pi sessions are thin clients |
| [ADR-002](docs/adr/002-fleet-and-pairing.md) | Pair once, reach everything: the fleet, its groups and who owns them |
| [ADR-003](docs/adr/003-fitting-agentconnect-v0.md) | What AgentConnect v0 requires, and the gaps it leaves |
| [ADR-004](docs/adr/004-phones-and-browsers.md) | Proposed: how phones and browsers join |
| [ADR-005](docs/adr/005-removing-a-lost-owner.md) | Removing a lost device that owns the groups |

## Status

Used daily on Linux, between machines that run Pi in a terminal. macOS
support (a launchd user agent) is written but less used. Not yet: phones and
browsers (ADR-004), a signed release build, and running the daemon as its own
OS user. The protocol between machines may change before 1.0.

## Development

| Part | Language | What it is |
| --- | --- | --- |
| `extension/` | TypeScript | The Pi extension: `/connect`, and each session's link to the daemon |
| `daemon/` | Python | `pi-connectd` and the `pi-connect` command |

1. Install [mise](https://mise.jdx.dev) and [just](https://just.systems),
   then run `mise trust` once in the repo.
2. `just tools` installs the pinned tools, and `just deps` the locked
   packages of both parts.
3. `just hooks` installs the git hooks.

`just test` runs both test suites; `just --list` shows every command. See
[AGENTS.md](AGENTS.md) for the conventions.

## Licence

[Apache-2.0](LICENSE)
