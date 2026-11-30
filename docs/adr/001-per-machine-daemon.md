# ADR-001: One daemon per machine; Pi sessions are thin clients

- **Status:** Proposed
- **Date:** 2026-11-29
- **Deciders:** Marko Bocevski

## Context

pi-connect lets your devices follow and drive Pi sessions on your machines,
over AgentConnect: MLS groups end to end, through a relay that sees only
ciphertext. Something on each machine has to hold the machine's identity and
keys, keep the relay connection, know which Pi sessions are running, keep
enough history for a device to catch up, and start new sessions when a
device asks.

Several Pi processes run on one machine at once, and sometimes none.
AgentConnect's runtime allows one runtime per data directory.

The experience rules ([ux.md](../ux.md)) constrain the answer: Pi never waits
for pi-connect (rule 5), a device can start a session (so something listens
when no Pi runs), and nothing is lost (rule 8).

## Options

### A. A hub inside one Pi session

The first Pi to start hosts the runtime; the others link to it; when it
exits another takes over (pi-mobile's model).

- Connectivity lives and dies with an agent session. An exit or crash means
  an election, a handover, a reconnect, and a gap on the phone.
- A Pi blocked in a long tool call or a modal dialog stalls the event loop
  every other session's traffic goes through.
- The keys, pairing and spawning run inside the agent's process, beside the
  model's tools.
- With no Pi running, nothing listens: a device cannot start a session.

### B. A dedicated daemon per machine (chosen)

`pi-connectd` runs as a user service. It embeds the AgentConnect runtime as a
library. Each Pi's extension connects to it over a Unix socket.

### C. A daemon per Pi session

Each Pi runs its own runtime with its own identity.

- One identity per session means one pairing per session, against rule 3.
- Nothing listens between sessions, as in A.

## Decision

Option B.

```text
pi (tmux:1) ─ extension ─┐
pi (tmux:2) ─ extension ─┼─ session socket ─┐
pi (tmux:3) ─ extension ─┘                  ├─ pi-connectd ═══ MLS ═══ relay
pi-connect CLI (the human) ─ admin socket ──┘    ├─ AgentConnect runtime (library)
                                                 ├─ session registry and journals
                                                 └─ spawner (tmux)
```

### The daemon

- **Language and packaging.** Python, on AgentConnect's embedded SDK
  (`AgentConnect.embedded`), so AgentConnect is a library inside it, with no
  second daemon. Shipped as one signed binary per platform (a bundled Python,
  e.g. PyApp), published as a release of this repo with build provenance.
  The extension downloads the build its version pins, checks the hash and
  the attestation, and installs it under `~/.local/share/pi-connect/`.
- **As built (phase 2).** `scripts/build-daemon.sh` packs a standalone
  CPython with the daemon and its locked dependencies (hashes from `uv.lock`)
  into one PyApp executable, so nothing is downloaded when it first runs; the
  same binary runs the CLI as `pi-connectd cli …`. A `v*` tag builds it for
  Linux and macOS, x86_64 and arm64, and publishes the binaries with
  `SHA256SUMS` as the tag's release. Build provenance is attested only once
  the repository is public: GitHub's attestations need that (or Enterprise
  Cloud), and so does downloading release assets without a token. The
  extension installs from a git checkout with `uv tool install`; outside one
  it downloads its own version's build, checks the checksum, and with `gh`
  the provenance, before anything runs.
- **Service.** A `systemd --user` unit on Linux (with linger, so it runs
  without a login session) and a launchd agent on macOS, written and enabled
  by `/connect`. It runs whether or not any Pi does. Where Linux runs without
  systemd (containers, cloud VMs such as Firecracker microVMs), `/connect`
  starts it detached instead, and Pi starts it again when it opens and the
  daemon doesn't answer. One daemon per user either way: it holds a lock on
  `pi-connectd.pid` in its runtime directory, and a second copy exits.
- **State.** One data directory, `~/.local/state/pi-connect/`: the
  AgentConnect data directory (its MLS store and runtime database, both
  SQLCipher-encrypted), `state.json` (settings and groups, no secrets) and
  `journals.db`, a plain SQLite file, 0600. Built that way in phase 1: Pi
  keeps the same transcripts as plain files under `~/.pi`, so an encrypted
  second copy would protect nothing more; the disk's encryption covers both.
- **Keys.** AgentConnect's keystore is set to `file` (0600 files in its data
  directory), never `auto`: a user service can start before the OS keyring
  is unlocked, and `auto` would then pick files on one boot and the keyring
  on the next, losing the identity. Disk encryption protects them at rest.
- **Upgrade.** The extension and the daemon speak a versioned local
  protocol. An extension newer than the daemon shows `⇄ update`; `/connect`
  fetches the pinned build and restarts the service. Pi sessions reconnect on
  their own; nothing restarts Pi.

### The extension

Thin by design: no keys, no relay connection, no state that outlives the
process.

- On `session_start` it connects to the session socket and registers the
  session: id, name, cwd, pid, tmux pane if any, Pi and extension versions.
  The daemon checks the peer's user id (`SO_PEERCRED`, `getpeereid` on macOS)
  and refuses any other user.
- A closed socket is the end of a session: no heartbeats, no timeouts to
  tune. `session_shutdown` closes it cleanly.
- It streams Pi's events up (see [protocol.md](../protocol.md)) and applies
  commands that come down: prompt, steer, abort, answer, rename, model.
- With no daemon it does nothing visible and retries with backoff (rule 5).
  On every (re)connect it sends a snapshot of the session, so it buffers
  nothing while disconnected.

### Journals

The daemon keeps each session's entries (finished messages, tool calls,
questions and answers) in a database, numbered per session. A
device asks for a session from the last number it saw, and gets the rest,
also after the Pi process has gone (rule 8). Journals of ended sessions are
kept for 7 days, the relay's own retention. Older sessions are listed from
Pi's own session files and resumed by spawning `pi --session <file>`.

### Streaming

AgentConnect delivers every group message to every member; addressing one
instance decides who is triggered, not who receives. So the daemon streams a
session's live output (reply drafts, tool progress) only while some device is
watching that session, and sends everyone the small things: the session
list, state changes, questions. A device watching a session renews its
subscription every 60 s; an unrenewed one lapses. Drafts are coalesced into
replaceable snapshots, at most 4 a second, sent as updates of a task that
answers the watch, because AgentConnect's rates allow a sender 30 messages a
minute but a task 300 updates (ADR-003).

### Spawning

A device's `new_session` starts `pi` in the given directory as a new window
of the tmux session `pi-connect` (created if missing). Every session started
this way is an ordinary terminal Pi with the extension loaded: attachable
from a terminal, its dialogs work in both places, and no headless mode is
involved. The daemon starts only `pi`, only in a directory that exists and
that the person can read, never a command a message names.

### Human operations

Pairing, approvals, the emoji check, removal and the relay setting go through
a second socket, the admin socket, which holds AgentConnect's human token.
The `pi-connect` CLI and the extension's `/connect` command use it; the
extension exposes none of it as a tool, so the model has no path to it
through Pi. (The model can still run the CLI through its shell as the same
user; see Consequences.)

## Consequences

- No election, handover or hub state. Pi's lifecycle and connectivity's are
  independent: restarting or upgrading the daemon never touches a running
  session; a crashing session never touches a device's connection.
- A machine is reachable whenever it is on, Pi or not.
- One more process per machine, installed and kept current by the extension.
- **Same-user trust.** In the default mode the daemon runs as you, so Pi,
  which has a shell as you, could read its keys or drive the CLI. That adds
  little to what a shell as you can already do; the protections that matter
  are that pairing needs the emoji check on the other device too, and that
  the group's owner is a device, not this machine (ADR-002).
- **Hardened mode** follows from the split: `pi-connectd` can run as its own
  OS user, with AgentConnect's separate-user isolation. Pi then cannot read
  the keys or the human token. Spawning needs a helper that runs as you: a
  small user service that accepts one request from the daemon, "start `pi`
  in this directory", and nothing else.
- The device client in browsers and phones needs AgentConnect's device side
  in a runtime that is not Python. That is AgentConnect's work (a Rust
  runtime with WASM bindings, or a device-only TypeScript runtime on the core
  compiled to WASM) and phase 3 here.
