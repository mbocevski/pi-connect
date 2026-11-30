# ADR-005: Removing a lost device that owns groups

- **Status:** Accepted (option A), built 2026-11-29
- **Date:** 2026-11-29
- **Deciders:** Marko Bocevski

## Context

ux.md promises that "I lost my phone" is one action from any other device.
It isn't, today, for the device that owns the groups.

- AgentConnect: only the owner may remove the owner's instances, and the
  owner's last instance can't leave before handing ownership over (SPEC
  §9.2). Nothing lets other members take a group from an owner.
- pi-connect: the device that paired the others owns `fleet` and, after each
  hand-over, every `pi@<machine>` group (ADR-002, as built). In a fleet with
  one laptop and one phone, whichever paired the other owns everything.

So if the owning device is lost or stolen, no other device can remove it: it
keeps reading and driving every session until the person reaches it, which a
thief makes impossible. `pi-connect remove` refuses with "owns N of your
groups".

## Options

### A. Move the fleet to new groups (pi-connect alone)

Any other device can rebuild the fleet without the lost one:

1. It creates a new `fleet`, which it owns, and invites every member except
   the lost one, through the old `fleet` (members accept invitations from an
   admin, as today; the lost device can't join, because joins are approved
   only for the identities invited).
2. Each host creates a new `pi@<host>` group in the new fleet and invites the
   remaining devices, as at pairing.
3. Everyone leaves the old groups. The lost device is left alone in them, and
   sees nothing new.

No emoji check is needed: every member already trusts every other through the
old fleet. The cost is a migration that must survive members that are offline
for days (they move when they come back), and two devices doing it at once
(the first fleet to reach a member wins; the other device joins it).

### B. Ownership no single device can lose (AgentConnect)

Change AgentConnect so that admins can take a group from an owner, for
example when a quorum of admins commits it, or when the group's policy names
a successor. This is a SPEC change (§9.2) with its own security review, in
agent-connect.

### C. Keep ownership off devices that travel

Hand ownership to an always-on host instead of a device. A host can't be
lost the way a phone can, but ADR-002 made hosts plain members on purpose: a
compromised host that owns the groups could add anyone.

## Recommendation

A. It needs nothing from AgentConnect, keeps ADR-002's trust model, and makes
"I lost my phone" true for every device. B is worth proposing to
agent-connect later, as it would make A unnecessary; C trades one risk for a
worse one.

## As built

- `pi-connect remove --move <machine>`, or *Remove a machine* in `/connect`,
  which offers the move when the machine owns groups. The admin `remove`
  operation takes `move: true`.
- The moving device creates the new `fleet` and posts one `move` per other
  member in the old one (`fleet`, `link`, `for`, `without`, `devices`, `by`),
  each with an invitation only that member's identity can use, valid a
  week. A member acts on `move` only from an admin of the old fleet.
- Each member joins, then makes a new `pi@<machine>` group, invites the
  devices named in `devices` through the old fleet (every member still reads
  it, the lost one included; it can't use invitations made for others),
  hands the group to the moving device, and leaves its old group. A device
  that joins a host's new group drops that host's old one.
- Each machine saves the move it follows (`moving` in `state.json`), with its
  progress, and so do the join approvals and hand-overs it waits on: a restart
  or a failed step picks the move up where it stopped (at start, and every few
  seconds while it is unfinished). The new host group serves the sessions
  before the old one is left, so a failure leaves them reachable. Invitations
  made during a move last its week.
- Everyone keeps reading the old fleet for a week, so a machine offline
  during the move follows when it is back, then leaves it.
- A member acts on a `move` only in its current fleet, and remembers the
  identities a move left behind (`left_behind`): nothing they send is acted
  on again. Without that, the lost device, still an admin of the old fleet
  that members keep reading, could pull them into a fleet of its own.
- **The race that remains:** whoever holds the lost device can move first,
  and each member follows the first move that reaches it. A fast thief can
  split the fleet or take part of it; the person sees machines missing from
  their side. Only option B (AgentConnect letting admins take a group from
  its owner) closes this. Until then: move as soon as a device is lost.
- Two honest devices moving at once end the same way: each member follows
  the first move it sees.
