# ADR-003: Fitting AgentConnect v0

- **Status:** Proposed
- **Date:** 2026-11-29
- **Deciders:** Marko Bocevski

## Context

ADR-001 and ADR-002 were written against AgentConnect's README. Checked
against SPEC.md and the reference runtime, four rules change the design.
Each is quoted by section.

1. **Verified flags come only from a completed emoji run between the two
   members** (§11.5: "A run whose codes the human confirmed marks the peer
   identity verified at this instance"). There is no way to mark a member
   verified because a trusted member vouches for it.
2. **`require_verified` gates delivery to the agent, at each receiver, until
   that receiver's human has verified every other member** (§10.4; the
   runtime's `_gated`). It holds nothing a member sends: a provisional member
   receives and can decrypt everything sent after its Add. In a group of N
   members it needs a run per pair.
3. **"Codes differ" makes the answering instance leave the group** (§11.5),
   because the views may be forked. Pairing inside `fleet` and answering
   "differ" on the existing device would take that device out of the fleet.
4. **Rates** (§10.2): each sender instance 30 messages a minute, the group
   120; task updates 300 a minute per task and sender, the group 1200. Local
   policy may only lower them (§10.6).

Also confirmed: a member's role can't change except by a policy change, which
only the owner commits (§9.2), so a host that is a plain member can't
promote itself; and with `invite: "admins"`, `remove: "admins"` it can't add
or remove anyone. One allowance to note: any instance of an identity may add
another instance of the same identity (§9.2), so a host can add replicas of
itself, which reach nothing a host doesn't already reach.

## Decision

### Pair in a fresh group of two

Pairing doesn't happen in `fleet`. The existing device creates a new group of
two for the pairing only:

1. `/connect` → *Add a device* (or a new machine's first run) creates a
   group of two and its single-use invite; the QR code carries it.
2. The newcomer joins; the existing device approves the join at once (it is
   a group of two that holds nothing).
3. Both humans run the emoji check (§11). Both questions are asked: the code,
   and the two names the other way round ("devbox · laptop" on one side,
   "laptop · devbox" on the other). The UI puts them on one screen.
4. **Match:** the existing device creates an invite to `fleet`, sends it
   inside the verified pair group, and approves only a join request whose
   identity is the one it just verified. The newcomer's daemon accepts it on
   its own. The pair group is then left and deleted by both.
5. **Mismatch, timeout or `n`:** both leave the pair group, as §11.5
   requires. `fleet` is never touched.

The newcomer never enters `fleet` unverified, so nothing is sent to it before
the check, and a mismatch costs nothing but the pair group.

### Trust in `fleet` and the host groups: added by an admin

`require_verified` stays off in `fleet` and in every `pi@<machine>` group. In
its place:

- Only admins (devices) can add members (`invite: "admins"`), and every
  honest member enforces that on each commit (§9.2). An admin adds only an
  identity it verified in a pair group (above) or one already in `fleet`.
- `pi-connectd` acts on a message only if its sender is in `fleet`'s roster
  with a role that allows it: a device for session commands, a host for its
  own group's session traffic.

The emoji check binds the newcomer to the device that paired it; the MLS
commit rules bind every other member to that device's decision. One check
per newcomer, as ADR-002 wants.

**Residual, to analyse before release:** a relay that forks `fleet`'s view
between existing members. A fork that starts after two members agreed can
split them but not put anyone between them (§11.5); members of `fleet` that
never ran an emoji check with each other rely on their chains of pairings.
Whether that chain argument holds for every pair, and what a periodic check
(for example a roster hash compared across devices) should add, is open.

### The residual, analysed (2026-11-29)

Against SPEC §11.6 and §14.4, with the fleet as built:

- **A relay alone adds nobody.** A join needs the invite secret, which only
  the link's fragment carries and clients never send to the relay (SPEC
  §4.4); external commits are refused; pi-connect approves a join only from
  the identity it expects (the one just verified, or the one an invitation
  named). The pair group's first join is approved blindly, but the emoji
  check that follows exposes anyone in the middle (§11.6: one run, one
  chance in 2^42).
- **A relay alone reads nothing.** Everything is MLS; it can withhold,
  delay and reorder, which costs availability and freshness, never
  confidentiality or authenticity.
- **Members that never compared codes** trust each other through MLS's
  commit rules: an honest member applies a commit only if its committer may
  make it, so a fork can split honest members but can't put a stranger
  between them. A host never has to trust a sender beyond "a member of my
  own group", which only admins can add.
- **The gap: a relay working with a removed device.** Removal is a commit.
  A compromised relay can withhold it from one host and keep giving that
  host only the old epoch's traffic. The host then keeps encrypting its
  sessions for the old membership, which still includes the removed device,
  and the device (or whoever holds it) keeps reading them. Nothing in v0
  tells the host: it sees fewer messages, not wrong ones. Both conditions
  must hold: the relay compromised, and a removed device still in the
  attacker's hands: a compromised relay host plus a stolen device.
- **Mitigations, not yet built:** hosts stop sending session traffic to a
  group they have heard nothing new from for a while (a device's watch
  renewals and catch-ups give a heartbeat), and devices post the fleet's
  epoch and roster hash in `fleet` so a host that is behind notices. An
  AgentConnect-level answer would be a freshness check on epochs, worth
  proposing there.

### Streaming as tasks

- A device's `watch` is an A2A message from the device (sent as the human:
  the person is watching). The host answers it with a task, and streams the
  session's drafts and tool progress as that task's status and artifact
  updates: 300 a minute per watching device, about 5 a second.
- A watch lapses unless renewed every 60 s; a renewal continues the same
  task. When the watch lapses the task completes.
- Everything else from a host is a message, kept within 30 a minute:
  - finished entries are batched: one `entries` message per session at most
    every 5 s, holding everything finished since the last;
  - the session list at most every 5 s;
  - `attention` at once (a person waits on it; at most a few a minute).
- Prompts and commands from a device are messages sent as the human
  (hop 0), so the loop guard (§10.3) never counts them; the host's answers
  have hop 1 and devices have no agent to trigger.
- Groups run with `floor: "free"`, pinned. `pi-connectd` reads every
  delivery whether or not it is addressed to it, so the floor never hides
  anything from it.

## Consequences

- Pairing stays one check, one keypress per side, and a failed check leaves
  the fleet alone.
- No change to AgentConnect is required for phase 1.
- The UI shows the emoji with both names, and asks both questions on one
  screen.
- AgentConnect's own "N of M verified" is meaningless in these groups; the
  UI shows the roster instead.
- Changes worth proposing to AgentConnect later, none blocking:
  - an "introduced by" trust state, so a member added by a verified admin can
    be shown as such by AgentConnect itself;
  - a sender-side gate under `require_verified` (hold sends while a member is
    unverified), which would make provisional membership safe in general.
