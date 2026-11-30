# ADR-002: The fleet: pair once, reach everything

- **Status:** Proposed
- **Date:** 2026-11-29
- **Deciders:** Marko Bocevski

## Context

The experience asks for one pairing per new member, with one keypress per
side ([ux.md](../ux.md) rules 3 and 4). AgentConnect gives us MLS groups with
an owner, admins and members, a policy every member enforces on each commit,
join requests approved with the human token, a short code (emoji) that two
humans compare, a `require_verified` policy, and removal of a whole member or
some of its instances.

Two threats shape the design:

- **A compromised machine.** devbox runs public services; a cloud box is
  someone else's computer. A machine that only hosts sessions must not be
  able to let anyone in, nor reach other machines' sessions.
- **A compromised relay.** It sees ciphertext and routing data. It must not
  be able to add a member, which the emoji check prevents: a relay in the
  middle gives the two sides different group states and the codes differ.

## Decision

### Two roles

| Role | Who | Can |
| --- | --- | --- |
| **device** | A thing you use: laptop, phone, browser | See and drive every session in the fleet; add and remove members |
| **host** | A thing that runs sessions: devbox, a cloud box | Run sessions and be reached; nothing else |

A laptop that runs Pi is both: it hosts its own sessions and is a device.
A machine is host-only by default when it is a server (no interactive login
seen by `/connect`, or the person says so on first run); `/connect` asks this
once, on first run, with the default preselected: "Will you use devbox to reach
your other machines? [n]".

The rule behind it: a member that can drive others can add others; a member
that only hosts can do neither. A compromised device is already the end of
the story (it can drive every session); a compromised host is contained.

### Groups

- **`fleet`**: one group for everything you own. Devices are admins; hosts are
  members. Its owner is a device. It carries only the roster: who is in the
  fleet, their names and roles, and the invitations below. No session
  traffic.
- **`pi@<machine>`**: one group per host, carrying that machine's sessions.
  Members: the host and every device. Devices are admins; the host is a plain
  member, so it cannot add anyone to its own group. Its owner is a device.

Both use `invite: "admins"` and `remove: "admins"`, `floor: "free"`
(pinned), and `require_verified` off: trust is "added by an admin", enforced
by every member on each commit (ADR-003).

### Pairing a new device (one emoji check)

The emoji check runs in a fresh group of two, never in `fleet`, so a newcomer
is never in the fleet unverified and a failed check leaves the fleet alone
(ADR-003 has the rules that force this).

1. On an existing device, `/connect` → *Add a device* shows a QR code and a
   link: a single-use invite to a new pair group, valid 10 minutes.
2. The new device opens it and joins the pair group.
3. Both sides start the emoji check immediately and show the code with both
   names. The person presses `y` on each side.
4. On a match the existing device invites the new one to `fleet` through the
   verified pair group, approves only the identity it just verified, and
   makes it an admin; both then leave the pair group. On `n`, a mismatch, or
   60 s without an answer, both leave the pair group; the screen says so and
   offers a fresh code.
5. The existing device then adds the new one to every `pi@<machine>` group:
   it creates an invitation per group, posts them in `fleet` (so only fleet
   members can read them), the new device accepts them on its own, and the
   existing device (an admin there) approves its own invitations, only for
   that identity. No host has to be online: the relay queues the commits.

### Pairing a new machine (one emoji check)

1. On the new machine, `/connect` (first run) shows its QR code.
2. An existing device scans it. The two run the emoji check in a pair group,
   as above; on a match the device adds the new machine to `fleet` as a host.
3. On a match, the new machine creates `pi@<itself>` and invites every device
   through `fleet`; it approves those invitations (it owns the group for this
   moment only), then hands ownership to the pairing device and becomes a
   plain member.

The new machine's ownership window is trust on first use, at the moment a
human has just checked its emoji. After it, the host can let no one in.

The first run of the first machine is the one exception: there is no device
yet, so `fleet` and `pi@<machine>` start owned by that machine, and the first
device to pair takes ownership of both.

### Who trusts whom

The emoji check runs once, between the new member and the device that paired
it. Every other member trusts the new one because an admin added it, which
every member checks on the commit (§9.2). `pi-connectd` acts on a message only
from a sender in `fleet`'s roster whose role allows it. AgentConnect's own
verified flags stay unset outside the pair group: they come only from a
pairwise check (ADR-003). One check, not one per pair, means trust is as
strong as the devices: the reason only devices are admins. The open question
of a relay forking `fleet` between existing members is in ADR-003.

### Removing

*Remove* on any device removes the member from `fleet` and from every
`pi@<machine>` group in one go, as the admin it is. A removed device stops
receiving at the next commit; a removed host's sessions disappear from every
device. "I lost my phone" is one action from any other device.

### Names

Each member has a display name, by default the machine's name (hostname, or
macOS's Computer Name) and a device's model ("iPhone"), renamed from any
device. Names are carried in `fleet`; they are labels, never identity.

## Amendment: as built in phase 1 (2026-11-29)

Building pairing against AgentConnect v0 changed four details. The rest stands.

- **No fleet before the first pairing.** A machine alone has nobody to show
  its sessions to, so `fleet` is created by the device in the first pairing,
  which owns it. This replaces the first-machine exception above: no host
  ever owns `fleet`.
- **Either side may show the code.** One side offers a link, the other joins
  with it. Both sides then decide the same thing from what each says about
  itself: the one already in a fleet brings the other in, and it must be a
  device; when neither is in one, the device does (the offering side if both
  are devices). Two hosts can't pair, and neither can two members of fleets.
- **Every machine hosts.** A newcomer, device or not, creates `pi@<itself>`
  once it is in `fleet`, invites the fleet's devices, makes them admins and
  hands the group to the device that paired it; a newcomer that is a device
  stays an admin of its own group, a host-only one becomes a plain member.
- **Roles are the owner's (SPEC §9.2).** Only a group's owner can make a
  member an admin, and the device that pairs a new device may not own every
  group. So the pairing device introduces the new one in `fleet` (`device`
  message), and each group's owner makes it an admin when it sees the
  introduction from an admin. Until then the new device can see and drive
  every session but can't add members to that group. Hosts don't use roles
  to trust commands: in a host's own group every other member is a device,
  because only admins can add members.

- **Removing.** A device removes a member from the session groups first and
  from `fleet` last, because a member that sees it is out of `fleet` leaves the
  rest on its own. Every device then forgets the removed host's group and
  leaves it; its owner, which may not leave while others are in it, leaves
  when it is the last. Nobody can remove a group's owner (SPEC §9.2): a device
  that owns groups is removed from the device that paired it, or leaves on its
  own (`pi-connect leave`). Handing ownership on before removal is left for
  later.

Names travel in `fleet`: every member announces its name there on joining,
and again whenever another member joins, so a later member learns everyone's.

## What pi-connect needs from AgentConnect

Nothing new. Everything above uses the local API as it is (groups of two,
invites, approvals with the human token, roles, owner transfer, the emoji
run, removal), driven by `pi-connectd`. Both checks this section first listed
were made against SPEC.md and are settled in ADR-003: provisional membership
is not safe in v0 (hence the pair group), and a plain member cannot change
its own role.

## Consequences

- One pairing per new member, one keypress per side.
- A compromised host can expose its own sessions and nothing else; it cannot
  add members or reach other machines.
- A compromised device is total: it can drive everything and add anyone.
  That is the trust a device carries in any remote-control design; removal
  from any other device is the remedy.
- Devices must be online to add members. The person is always at a device
  when adding one, so this costs nothing in practice.
- A group per host keeps each host's traffic away from the others: a host
  sees no other host's sessions, even encrypted.
