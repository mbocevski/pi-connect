# Protocol

Two layers: the local socket between a Pi process and `pi-connectd` on the
same machine, and the `pi-connect/v1` messages that daemons and device
clients exchange inside AgentConnect groups.

## Local: session socket

- Path: `$XDG_RUNTIME_DIR/pi-connect/session.sock` (macOS:
  `~/Library/Application Support/pi-connect/session.sock`), in a `0700`
  directory. The daemon checks the peer's uid on accept.
- Framing: JSON lines, UTF-8, one object per line, at most 1 MiB.
- Every message has `t` (its type). The connection carries one session.

### Handshake

```json
→ {"t":"hello","proto":1,"ext":"0.1.0","pi":"1.5.1"}
← {"t":"welcome","proto":1,"daemon":"0.1.0","machine":"devbox","update":false}
```

`update: true` when the daemon is older than the extension expects; the
extension shows `⇄ update` and keeps working with what both speak.

### Extension → daemon

| `t` | Fields | When |
| --- | --- | --- |
| `register` | `session` (id), `name`, `cwd`, `pid`, `pane` (tmux pane id or null), `model`, `thinking`, `launcher` (`argv`: how this Pi was started, `path`: its PATH), `models` (those Pi can use: `id` as `provider/id`, `name`, `reasoning`) | After `welcome` |
| `snapshot` | `entries` (the session's transcript as entries), `state` | After `register`, and after any reset (compaction, tree navigation) |
| `state` | `state`: `idle`, `working`, `waiting` (a question is open) | On change |
| `info` | `name`, `model`, `thinking` | On change (rename, model or thinking select) |
| `entry` | `entry` (below) | A message or tool call finished |
| `draft` | `text`, `thinking` (optional) | The reply being written, at most every 300 ms |
| `tool` | `id`, `name`, `title`, `progress` (tail, at most 4 KiB) | Tool progress, at most every 500 ms |
| `ask` | `id`, `kind` (`confirm`, `select`, `input`, `custom`), `title`, `options` | A dialog opened |
| `asked` | `id`, `answer`, `by` (`terminal` or a device name) | A dialog closed |
| `typing` | none | The person typed in this terminal (debounced to once per 30 s) |

The extension sends `draft` and `tool` only while the daemon has said a
device is watching (`watch` below), so an unwatched session costs one
`entry` per finished step.

### Daemon → extension

| `t` | Fields | Effect in Pi |
| --- | --- | --- |
| `watch` | `on` (bool), `devices` (names) | Start or stop `draft`/`tool`; footer `⇄ <device>` |
| `prompt` | `text`, `images`, `from` | `sendUserMessage`; while working, delivered as a steer |
| `abort` | `from` | Abort the current turn |
| `answer` | `id`, `value`, `from` | Answer the open dialog, if it is still open |
| `rename` | `name`, `from` | Set the session name |
| `model` | `model`, `thinking`, `from` | Select model and thinking level |
| `compact` | `from` | Compact |
| `notify` | `text`, `level` (`info`, `warning`, `error`) | A notice: a session on another machine needs the person. The daemon sends it to the Pi used most recently, so it shows once |
| `status` | `relay` (`up`, `down` with `since`), `fix` (text or null), `fleet` (this machine is in one), `pair_again` (an upgrade cost it its fleet; left out otherwise) | Footer `⇄ offline`, `⇄ connected` in a fleet, or `⇄ pair again`. Sent at registration and to every running Pi when it changes. The daemon says `down` only for a machine in a fleet, after 20 s without the relay |

Messages from a device show in the transcript as "From phone: …".

### Entries

The extension sends each entry with a `key` that is stable for the life of
the session (Pi's message id, or the tool call id):

```json
{"key": "m-17", "kind": "user", "text": "…", "from": "phone", "at": 1764424800}
{"key": "m-18", "kind": "assistant", "text": "…", "at": 1764424815}
{"key": "m-19", "kind": "assistant", "text": "", "error": "429 rate limited", "at": 1764424816}
{"key": "call_9", "kind": "tool", "name": "bash", "title": "just test", "ok": true, "output": "… (tail, at most 16 KiB)", "at": 1764424820}
```

`kind` is `user`, `assistant`, `tool` or `notice`. The daemon journals an
entry the first time it sees its key and gives it `seq`: per session,
monotonic, surviving the Pi process. An entry whose key it has seen is
ignored, so the snapshot sent after every reconnect never renumbers or
duplicates the journal. Devices see entries with `seq` and without `key`.

A message of a type the daemon doesn't know is ignored, so an extension
newer than the daemon never loops on reconnects. A known message that breaks
this page gets `{"t":"error","error":"…"}` and the connection is closed; the
extension reconnects with backoff.

## Local: admin socket

`admin.sock` in the same directory, `0600`, same-user peers only. Used by the
`pi-connect` CLI and the extension's `/connect` command, never by a tool.
One request per connection, a JSON line with `op`. The answer is one line,
`{"ok": true, ...}`, or `{"ok": false, "error": "...", "fix": "..."}` where
`fix` tells the person what to do.

| `op` | Request | Answer |
| --- | --- | --- |
| `status` | none | `version` (the daemon's; `/connect` reinstalls a daemon of another version), `machine`, `device`, `relay`, `in_fleet`, `pair_again` (an upgrade cost it its fleet), `sessions` (running here); once connected also `connected`, `hosts`, `members` (names) |
| `setup` | `relay`, `name`, `device` (each optional) | `machine`, `device`; connects the machine if it wasn't |
| `pair` | `link` to join a pairing; none to offer one | A stream of steps, below |
| `sessions` | none | `local` (this machine's), `remote` (every host's, each with `machine`, `group`, `online` and `heard_at`; an offline host's last) |
| `entries` | `group`, `session` | `entries` this device holds for that session, and its open questions (`asks`) |
| `send` | `group`, `msg` (a device → host message with `session`) | `{}` once queued |
| `remove` | `name` (a fleet member), `move` (bool) | `removed`, then `groups` (how many it left), or `moved: true` with `move`; a device only. A machine that owns groups is removed only with `move`: the fleet moves to new groups without it (ADR-005) |
| `leave` | none | `{}`: this machine leaves its fleet and every group in it |
| `models` | `group` | `models` Pi can use on that machine |
| `hosts` | none | `hosts`: `{group, name, dirs}` for each machine this device reaches |
| `new_session` | `group`, `cwd`, `name`, `prompt` | `cwd` once the host started Pi, or an error |
| `resume` | `group`, `session` | `cwd` once the host reopened the session, or an error |
| `follow` | none | A stream of `{"t": "sessions", "remote": […]}`, as `sessions` answers: now, whenever a host's list or questions change, and every 30 s (for the offline marks) |
| `watch` | `group`, `session` | A stream: `{"t": "session", …}` (its line of the host's list: `state`, `name`, …), `{"t": "state", entries, asks, draft, tools}`, then every change to that session (`entries`, `history`, `ask`, `asked`, `draft`, `tool`, and `session` whenever the host's list changes). The daemon watches the session on the host while the connection stays open, renewing every 60 s |

A pairing streams `{"step": ...}` lines: `link` (`url`, offering side),
`waiting` (joining side), `joined` (`peer`), `code` (`emoji`, `words`,
`decimal`, `names`: this machine first), `confirmed`, then `done` (`peer`) or
`failed` (`error`, `fix`). After `code` the client sends `{"answer": true}`
when the person says both screens match, `{"answer": false}` when not.

## Wire: `pi-connect/v1`

Each message is an A2A data part, `{"data": {...}, "mediaType":
"application/vnd.pi-connect.v1+json"}`, inside an AgentConnect message. One
AgentConnect message may carry several parts; a receiver reads only parts
with this media type whose `data` is an object with a string `t`, and ignores
types it doesn't know. The sender is the authenticated AgentConnect member,
so no part names it.

### In `pi@<machine>`, host → everyone

A host sends at most one message per flush interval (5 s), holding every
change since the last as separate parts, so it stays under 30 messages a
minute (SPEC §10.2).

| `t` | Fields | Sent |
| --- | --- | --- |
| `sessions` | `sessions`: `{session, name, cwd, state, model, thinking, last_at, ended, waiting}`, `dirs` (recent directories that exist), `models` (those Pi can use there) | When the list or a summary changed, in answer to `catchup` `*`, and every 2 minutes regardless: a device calls a host offline after 5 minutes without a word from it |
| `spawned` | `id`, `cwd`, `ok`, `error` | Answer to `new_session` |
| `attention` | `session`, `name`, `why` (`question`, `failed`, `done`), `title` | A session needs the person: a question opened, a turn failed (`title` is the error), or work a device asked for ended. Once per thing, and not while someone typed on the host in the last 2 minutes. A device shows it unless it is watching that session |
| `entries` | `session`, `entries` (each with `seq`, no `key`) | Entries finished since the last message |
| `ask`, `asked` | `session` and the fields of the local messages | A dialog opened or closed |
| `history` | `session`, `from_seq`, `entries`, `more` | Answer to `catchup`, at most 160 KiB a page |

### In `pi@<machine>`, device → host

Sent with the human token, as the person (hop 0). The host acts on a message
from any member of its own group but itself: only admins (devices) can add
members there (ADR-003).

| `t` | Fields |
| --- | --- |
| `prompt`, `abort`, `answer`, `rename`, `model`, `compact` | `session` and the fields of the local commands; the host passes them to Pi with `from` set to the device's name |
| `catchup` | `session`, `after_seq`; `session: "*"` asks for the list and every journal after `have` (session -> the last seq the device holds; a session missing from it from the start), which a device sends when it joins, at start and when the relay is back. A host leaves out the sessions with nothing new |
| `watch` | `session`, `on` (default true); renewed every 60 s, lapses after 90 s without renewal |
| `new_session` | `id`, `cwd` (an existing absolute directory on the host), `name`, `prompt` (both optional) |
| `resume` | `id`, `session` (an ended session of the host's): Pi reopens it in its directory with `--session` |

The host starts Pi for `new_session` in a new window of the tmux session
`pi-connect`, the way the last registering Pi was started (`launcher`), with
that Pi's PATH; tmux runs it directly, with no shell. The new session then
registers like any other.

Both are answered with `spawned`.

### Streaming: one task per watch

A `watch` is a request (sent as the person), and the host answers it with A2A
task updates on that request's task: `a2a.task_artifact` updates with
`artifactId` `live`, `append: true`, whose parts are `draft` (`session`,
`text`, `thinking`) and `tool` (`session`, `id`, `name`, `title`,
`progress`) messages. The host keeps only the latest draft and the latest
progress of each tool and sends them at most every 250 ms, so a watcher gets
at most 240 updates a minute, inside the 300 a task gets (SPEC §10.2). A
renewal is a new request and so a new task. When the watch ends or lapses,
the host completes the task (`a2a.task_status`, `completed`). A device takes
task updates for a host group only from that host.

### In `fleet`

| `t` | Fields | Sent by |
| --- | --- | --- |
| `member` | `name`, `device` | Every member, on joining and whenever another member joins: names are carried here (ADR-002) |
| `invite` | `group`, `for` (identity), `link`, `host` (the host's identity), `host_name` | An admin, or a host for its own group. Only `for` accepts it, and only from an admin or from `host` itself |
| `device` | `id` | An admin introducing a device it paired; each group's owner makes it an admin there |
| `move` | `fleet`, `link`, `for`, `without`, `devices`, `by` | An admin moving the fleet to new groups without a lost owner (ADR-005); only `for` can use the link |

### In a pair group

| `t` | Fields | Meaning |
| --- | --- | --- |
| `pair_hello` | `machine`, `device`, `fleet` (bool) | Who this side is; both sides decide from the two which one brings the other in |
| `pair_ok` | none | This side's person answered "same" |
| `pair_fleet` | `fleet`, `link` | The existing device's invite to `fleet` |
| `pair_done` | none | The newcomer is in and has handed its group over |

## Limits

- One AgentConnect message at most 256 KiB (the default `max_message_bytes`);
  `history` pages at 192 KiB.
- AgentConnect's rates (SPEC §10.2), which local policy can only lower: per
  sender instance 30 messages a minute (group 120), task updates 300 a minute
  per task (group 1200). A host's messages stay under 30 a minute by
  batching (`sessions` and `entries` at most every 5 s each, `attention`
  rare); live output rides in tasks.
- A watched session sends at most 4 task updates a second, well inside the
  relay's 100 frames a second.
- Tool output in entries is a tail of 16 KiB; the full output stays in Pi's
  session file on the host.
