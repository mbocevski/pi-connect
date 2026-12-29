# The experience

pi-connect is judged by how it feels, not by what it can do. This page is the
contract: every feature is described as what the person sees and does, and
every change is checked against the rules below. When the design and this
page disagree, this page wins and the design changes.

## Rules

1. **One command.** `/connect` does whatever comes next: set up, pair, show
   sessions, or say what is wrong. Subcommands exist for scripts and for
   people who want them, never because a flow needs them.
2. **No questions with a right answer.** The ports, the names, the service
   manager: defaults that work. A question is asked only when the answer is
   the person's to give, and then once: which relay carries their sessions
   (it sees only ciphertext, but it is someone's server, so there is no
   silent default), and whether this machine is their device.
3. **Pair once, reach everything.** A device paired with any of your machines
   reaches all of them, and a machine paired with any of your devices is
   reachable from all of them. Never N times M pairings.
4. **One confirmation per pairing.** The person compares emoji and presses
   one key on each side. Approval, verification and ownership happen behind
   that keypress.
5. **Pi never waits for pi-connect.** Pi starts, runs and exits exactly as it
   would without it. A missing daemon, a dead relay or a slow network are
   statuses, never prompts, stalls or errors in the transcript.
6. **Every failure names its fix.** A status line says what is wrong and the
   one thing to do, in words: "Relay unreachable since 14:02. Retrying; check
   the network on devbox." Never a stack trace, never an error code alone.
7. **Silence by default.** No notification while you are typing in a terminal
   on that machine (the last two minutes). One notification per thing that
   needs you, never per turn.
8. **Nothing is lost.** A device that was asleep, offline or closed catches
   up from where it stopped, including sessions that ended meanwhile.
9. **Names are human.** Sessions show their name, never an id; machines show
   their name, never a key. Unnamed sessions name themselves from their first
   task, and either side can rename.
10. **Undo is one step.** Remove a device, stop sharing a machine, leave a
    session: one action, from any of your devices, effective at once.

## First run on a machine

```text
> /connect

  pi-connect on devbox
  ✓ installed pi-connectd 0.1.0 (verified)
  ✓ starts at boot
  ✓ connected to relay.example.com

  Pair a device: scan this, or open the link on it.

  ██████████████
  ██  QR  ██████        https://relay.example.com/p#…
  ██████████████

  Waiting for a device… (Esc closes this; the link stays valid for 10 minutes)
```

Behind it: download the pinned daemon, check its signature and hash, write
and enable the user service (with linger on Linux, so it survives logout),
create the machine's identity and its group, connect. Each line appears as
it completes; a failed step stops there with its fix (rule 6). One question
at most, with its answer preselected: "Will you use devbox to reach your other
machines? [n]" (whether this machine is a device or only a host; ADR-002).

If the machine is not the first in the fleet, the screen offers the shorter
path instead: "Already have pi-connect on another device? Run `/connect` there
and choose *Add a machine*, or scan this." Either side can start a pairing.

## Pairing a device

On the device (another machine's Pi, or later the phone):

```text
  Join devbox?

  🐙 🌵 🎺 🧊 🦉 🚲 🍋        laptop · devbox

  Does devbox show the same emoji, with the names
  the other way round (devbox · laptop)?   [y] yes   [n] no
```

On devbox, at the same moment:

```text
  laptop wants to join your fleet

  🐙 🌵 🎺 🧊 🦉 🚲 🍋        devbox · laptop

  Does laptop show the same emoji, with the names
  the other way round (laptop · devbox)?   [y] yes   [n] no
```

Two keypresses, one per side, and it is done:

```text
  ✓ laptop is in your fleet. It can see and drive every session on
    devbox, and on your other machines as they join.
```

A mismatch, a `n`, or 60 seconds without an answer cancels the pairing; the
screen says so and offers a new code. There is no separate "approve" step:
the check runs in a throwaway group of two, and the device joins the fleet
only after it passes (ADR-002, ADR-003). The one screen asks both questions
the emoji check requires: the same emoji, and the names mirrored.

## The session list

`/connect` on a paired machine, or the device client's home screen:

```text
  Your sessions                                    3 machines · 2 devices

  ● needs you   release notes        devbox     ~/dev/api      2 min
  ◐ working     fix the flaky test   devbox     ~/dev/site    now
  ○ idle        search stack         laptop   ~/dev/pi-setup     1 h
  ─ ended       spike: mls in wasm   devbox     ~/dev/agent-connect  yesterday
  ⨯ offline     laptop since 14:02

  [enter] open   [n] new session   [r] rename   [d] devices   [?] help
```

- Sorted by what needs you first, then by recent activity.
- A machine that is offline shows once, with since when; its sessions stay
  listed with their last known state.
- Ended sessions stay for a week, readable, and can be resumed in place.

## In a session

- Live: the reply forms as it is written, tool calls appear as one line
  each, expandable.
- Typing sends a prompt; while Pi works, it becomes a steer (sent between
  tool calls). A stop button aborts.
- A question from Pi or an extension (confirm, choose, type an answer) shows
  on every device and in the terminal. Whichever answers first wins; the
  others see the answer.
- A question drawn with a custom terminal UI cannot be mirrored: the device
  shows "Answer this in the terminal on devbox" with the question's title.
- Model and thinking level are one tap; so is compact.

## A new session from a device

`[n]` asks two things: which machine (preselected: the last one used) and
which directory (recent directories on that machine, or a path). Pi starts
there in a window of the `pi-connect` tmux session, so you can attach to it
from a terminal later (`tmux attach -t pi-connect`) and it behaves like any
other Pi.

## Devices and machines

```text
  Your fleet

  devbox      machine   this one
  laptop    machine   last seen 14:02
  phone     device    last seen now

  [x] remove   [a] add a machine or device
```

Removing works from any member of the fleet, takes effect at once, and is
the answer to "I lost my phone".

## Status at a glance

The extension adds one segment to the Pi footer:

| Footer | Meaning |
| --- | --- |
| `⇄ connected` | In a fleet and connected, nobody watching (changed after first use: an empty footer read as "not working") |
| (nothing) | Not set up, or the daemon isn't running |
| `⇄ phone` | A device is watching this session |
| `⇄ offline` | The relay is unreachable; Pi is unaffected; the daemon retries |
| `⇄ pair again` | An upgrade can't use this machine's old pairing; `/connect` says so and pairs it |
| `⇄ update` | The daemon is older than the extension; `/connect` updates it |

## Notifications

- Sent when a session needs you (a question, an error that stopped it) or
  finishes a task you started from a device.
- Not sent while you typed in a terminal on that machine in the last two
  minutes, nor for a session you are watching.
- The text is encrypted to the device; the push service sees an opaque
  payload.

## As built (phases 1 and 2, 2026-11-29)

What exists differs from the screens above in these ways; the screens stay as
the target.

- **First run:** `/connect` asks to install the daemon (built from the git
  checkout with `uv`, or the release build downloaded and checked), then
  asks which relay to use (a public one is offered; `PI_CONNECT_RELAY` skips
  the question), then whether this machine is a device. The daemon runs as a
  systemd user service, or a launchd agent on macOS. On a machine without
  systemd (a container, a cloud VM) it runs on its own, and Pi starts it again
  when it opens after a restart. A shell from `su` or `sudo` reaches the user's
  systemd through `/run/user/<uid>`, or says how to get a session. Where tmux
  is missing, setup says that starting Pi here from other machines needs it.
- **Pairing:** one side shows the link full screen, as a QR code too (Esc
  hides it; the pairing goes on), and the other pastes it;
  both see the emoji and the mirrored names, and confirm. The CLI does the
  same: `pi-connect pair`, `pi-connect pair <link>`.
- **The session list** (`/connect` → *Sessions on other machines*) is a live
  full-screen list of every session on every machine, as drawn above: what
  needs you first, then working, idle, ended; Enter watches one and Esc from
  it comes back to the list, `n` starts a new one. Without a full terminal
  UI it is a menu. Within it, an offline machine's sessions come last, marked
  "offline since 14:02" (a machine is offline after 5 minutes without a
  word: hosts repeat their list every 2 minutes).
- **In a session:** a full-screen view in Pi's colours, Markdown rendered,
  live as Pi writes, following unless you scroll up. Keys at the top: `p`
  prompt, `a` answer, `s` stop, `r` resume (ended sessions), `j`/`k`, `u`/`d`,
  `g`/`G` to scroll (Pi keeps PgUp/PgDn for its own transcript), `esc`
  close. `p` opens a prompt line under the keys: you type while the session
  goes on streaming, Enter sends it, and the screen stays. A prompt sent while
  Pi works arrives as a steer. `m` switches the model
  (and the thinking level, for a reasoning model), `n` renames, `c` compacts
  (after a yes); questions
  drawn with custom UI aren't mirrored.
- **A new session:** *Start a session on another machine* → machine →
  recent directory or a path → optional first prompt.
- **Machines:** *Remove a machine* asks once. A device that owns the fleet's
  groups (the one that paired the others) can't be removed by another
  device: AgentConnect forbids removing an owner. Instead `/connect` offers
  to move the fleet without it (ADR-005): every other machine follows to new
  groups as it comes online.
- **Notifications:** a notice in the Pi you used last on a device, for a
  question, a failed turn, or the end of work you started from a device.
  Phones and Web Push wait on ADR-004.

## What we do not do

- No accounts, no sign-up, no email.
- No settings page to get started. Settings exist for the relay URL, the
  machine's name and notifications, and all three have working defaults.
- No "advanced mode" that is required for a common task.
