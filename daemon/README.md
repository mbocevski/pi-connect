# pi-connectd

The per-machine daemon ([ADR-001](../docs/adr/001-per-machine-daemon.md)).

What is built so far:

- the session socket ([protocol.md](../docs/protocol.md) "Local: session
  socket") and the session registry with per-session journals;
- the AgentConnect side as a library: the machine's node (`node.py`),
  pairing with one emoji check (`pairing.py`), the fleet's groups, roles and
  invitations (`fleet.py`), and session traffic between hosts and devices
  (`link.py`).

- the admin socket and the `pi-connect` CLI: `setup`, `pair`, `status`,
  `sessions`, `prompt`.

Not built yet: streaming drafts while a device watches, starting and resuming
sessions from a device, removal, and the `/connect` setup in Pi.

From the repo root:

```sh
mise exec -- uv run --directory daemon pi-connectd   # run the daemon in the foreground
mise exec -- uv run --directory daemon pi-connect    # the CLI
just test-daemon                                     # tests
```

`PI_CONNECT_RUNTIME_DIR` overrides where the sockets live (default
`$XDG_RUNTIME_DIR/pi-connect`), and `PI_CONNECT_STATE_DIR` where the state and
AgentConnect's data directory live (default `~/.local/state/pi-connect`).

Upgrading from pi-connect 0.1: AgentConnect 0.2 can't read the data of 0.1. The
daemon keeps the old directory as `agentconnect-0.1` in the state directory, and
the machine starts outside any fleet, with its relay, name and session history.
Upgrade every machine, then pair them again. Delete `agentconnect-0.1` once you
no longer need it: it holds old keys.

Pairing two machines by hand:

```sh
pi-connect setup --relay wss://relay.example.com --device   # on the laptop
pi-connect setup --relay wss://relay.example.com            # on the server
pi-connect pair                                             # on one: shows a link
pi-connect pair <link>                                      # on the other
```
