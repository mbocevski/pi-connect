import assert from "node:assert/strict";
import { test } from "vitest";
import { AdminError, NoDaemonError, type Reply, type Stream } from "./admin.ts";
import {
  Connect,
  type ConnectDeps,
  type Dialogs,
  JOIN,
  LiveView,
  linkPanelLines,
  OFFER,
  OTHER_RELAY,
  offlineSince,
  PAIR,
  PAIR_AGAIN,
  REMOVE,
  SESSIONS,
  START,
  STATUS,
  SUGGESTED_RELAY,
} from "./connect.ts";
import type { ListChoice } from "./sessions-screen.ts";
import type { WatchAction } from "./watch.ts";

/** Dialogs that answer from a script, and record what was shown. */
class FakeUI implements Dialogs {
  watch?: Dialogs["watch"];
  list?: Dialogs["list"];
  panel?: Dialogs["panel"];
  answers: unknown[];
  shown: { kind: string; title: string; detail?: unknown }[] = [];
  notes: [string, string | undefined][] = [];
  widget: string[] | undefined;
  constructor(...answers: unknown[]) {
    this.answers = answers;
  }
  private next(kind: string, title: string, detail?: unknown): unknown {
    this.shown.push({ kind, title, detail });
    return this.answers.shift();
  }
  async select(title: string, options: string[]) {
    const answer = this.next("select", title, options) as string | undefined;
    // A person can only pick what is on offer.
    if (answer !== undefined && !options.includes(answer))
      throw new Error(`"${answer}" isn't among ${JSON.stringify(options)}`);
    return answer;
  }
  async confirm(title: string, message: string) {
    return this.next("confirm", title, message) as boolean;
  }
  async input(title: string) {
    return this.next("input", title) as string | undefined;
  }
  notify(message: string, type?: "info" | "warning" | "error") {
    this.notes.push([message, type]);
  }
  setWidget(_key: string, lines: string[] | undefined) {
    this.widget = lines;
  }
}

/** A fake daemon behind call/stream. */
function fakeDaemon(state: Reply, extra: Partial<ConnectDeps> = {}) {
  const calls: Reply[] = [];
  const sent: Reply[] = [];
  const closed: Reply[] = [];
  let steps: (send: (m: Reply) => void) => Reply[] = () => [];
  const deps: Partial<ConnectDeps> = {
    env: {},
    version: "0.0.1",
    call: async (req) => {
      calls.push(req);
      if (req.op === "status") return { ok: true, ...state };
      if (req.op === "setup") {
        Object.assign(state, { relay: req.relay, device: req.device });
        return { ok: true };
      }
      if (req.op === "hosts")
        return {
          ok: true,
          hosts: [{ group: "g", name: "devbox", dirs: ["/srv/app"] }],
        };
      if (req.op === "new_session") return { ok: true, cwd: req.cwd };
      if (req.op === "models")
        return {
          ok: true,
          models: [
            { id: "anthropic/opus", name: "Opus", reasoning: true },
            { id: "local/qwen", name: "Qwen", reasoning: false },
          ],
        };
      if (req.op === "sessions")
        return {
          ok: true,
          remote: [
            {
              machine: "devbox",
              name: "fix",
              state: "waiting",
              waiting: 1,
              group: "g",
              session: "s1",
            },
          ],
        };
      return { ok: true };
    },
    stream: async (req, onLine) => {
      calls.push(req);
      let finish: () => void = () => {};
      const done = new Promise<void>((r) => {
        finish = r;
      });
      const s: Stream = {
        send: (m) => sent.push(m),
        close: () => {
          closed.push(req);
          finish();
        },
        done,
      };
      if (req.op === "watch") {
        queueMicrotask(() => {
          for (const line of WATCH) onLine(line);
        });
        return s;
      }
      queueMicrotask(async () => {
        for (const line of steps((m) => sent.push(m))) {
          onLine(line);
          await new Promise((r) => setTimeout(r, 5));
        }
        finish();
      });
      return s;
    },
    ...extra,
  };
  return {
    deps,
    calls,
    sent,
    closed,
    script(fn: typeof steps) {
      steps = fn;
    },
  };
}

/** What a host says about a watched session: its state, then live updates. */
const WATCH: Reply[] = [
  {
    t: "state",
    entries: [
      { seq: 2, kind: "assistant", text: "hello" },
      { seq: 1, kind: "user", text: "hi", from: "laptop" },
    ],
    asks: [{ id: "q", kind: "confirm", title: "Run it?" }],
    draft: null,
    tools: [],
  },
  {
    t: "history",
    entries: [{ seq: 3, kind: "tool", name: "bash", title: "ls", ok: false }],
  },
  {
    t: "tool",
    id: "c",
    name: "bash",
    title: "just test",
    progress: "ok 1\nok 2\n",
  },
  { t: "draft", text: "All tests" },
];

const PAIRING: Reply[] = [
  { step: "link", url: "https://r/i/x" },
  { step: "joined", peer: "devbox" },
  {
    step: "code",
    emoji: "🐶 🐱",
    words: "Dog, Cat",
    names: ["laptop", "devbox"],
  },
  { step: "confirmed" },
  { step: "done", peer: "devbox" },
];

test("first run: installs, asks for the relay and the role, then pairs", async () => {
  let installed = false;
  const state: Reply = { machine: "laptop", relay: null, in_fleet: false };
  const d = fakeDaemon(state, {
    install: async () => {
      installed = true;
      return { bin: "/bin/pi-connectd", warning: "stops at logout" };
    },
  });
  const first = d.deps.call;
  let up = false;
  d.deps.call = async (req) => {
    if (!up && !installed) throw new NoDaemonError("not running");
    up = true;
    return first?.(req) as Promise<Reply>;
  };
  d.script(() => PAIRING);
  const ui = new FakeUI(true, SUGGESTED_RELAY, true, OFFER, true);
  const c = new Connect(ui, d.deps);
  await c.flow();
  await until(() => ui.notes.some(([n]) => n.includes("paired with devbox")));
  assert.ok(installed);
  assert.deepEqual(
    d.calls.filter((r) => r.op === "setup"),
    [{ op: "setup", relay: SUGGESTED_RELAY, device: true }],
  );
  assert.ok(!ui.shown.some((x) => x.kind === "input"));
  assert.match(ui.shown[1].title, /^Which relay/);
  assert.equal(
    ui.shown[2].title,
    "Will you use laptop to reach your other machines?",
  );
  const code = ui.shown.find((s) => s.title === "Same on both screens?");
  assert.match(String(code?.detail), /🐶 🐱\nDog, Cat\nlaptop · devbox/);
  assert.deepEqual(d.sent, [{ answer: true }]);
  assert.ok(ui.notes.some(([n]) => n.includes("stops at logout")));
  assert.equal(ui.widget, undefined);
});

test("declining the install changes nothing", async () => {
  const d = fakeDaemon(
    {},
    {
      call: async () => {
        throw new NoDaemonError("not running");
      },
      install: async () => assert.fail("installed"),
    },
  );
  const ui = new FakeUI(false);
  await new Connect(ui, d.deps).run();
  assert.deepEqual(ui.notes, []);
});

test("the relay can come from the environment", async () => {
  const d = fakeDaemon({
    machine: "devbox",
    relay: null,
    in_fleet: true,
    device: false,
  });
  d.deps.env = { PI_CONNECT_RELAY: "wss://env" };
  const ui = new FakeUI(false, undefined);
  await new Connect(ui, d.deps).flow();
  assert.deepEqual(
    d.calls.find((r) => r.op === "setup"),
    { op: "setup", relay: "wss://env", device: false },
  );
  assert.deepEqual(ui.shown.at(-1)?.detail, [PAIR, STATUS]);
});

test("joining with a link, and a failed pairing says why", async () => {
  const d = fakeDaemon({
    machine: "devbox",
    relay: "wss://r",
    in_fleet: false,
  });
  d.script(() => [
    { step: "waiting" },
    { step: "failed", error: "timed out", fix: "Again." },
  ]);
  const ui = new FakeUI(JOIN, " https://r/i/x ");
  const c = new Connect(ui, d.deps);
  const handle = await c.pair();
  await handle?.done;
  assert.deepEqual(d.calls.at(-1), { op: "pair", link: "https://r/i/x" });
  assert.deepEqual(ui.notes.at(-1), [
    "pi-connect: pairing failed: timed out. Again.",
    "warning",
  ]);
});

test("a machine that an upgrade took out of its fleet says why it pairs", async () => {
  const d = fakeDaemon({
    machine: "devbox",
    relay: "wss://r",
    in_fleet: false,
    pair_again: true,
  });
  const ui = new FakeUI(undefined);
  await new Connect(ui, d.deps).flow();
  assert.deepEqual(ui.notes[0], [PAIR_AGAIN, "warning"]);
});

test("one pairing at a time", async () => {
  const d = fakeDaemon({ relay: "wss://r", in_fleet: true, device: true });
  d.deps.stream = async () => ({
    send: () => {},
    close: () => {},
    done: new Promise<void>(() => {}),
  });
  const ui = new FakeUI(PAIR, OFFER, PAIR);
  const c = new Connect(ui, d.deps);
  await c.flow();
  await c.flow();
  assert.ok(ui.notes.some(([n]) => n.includes("already under way")));
});

test("a device reads a session on another machine and answers its question", async () => {
  const d = fakeDaemon({ relay: "wss://r", in_fleet: true, device: true });
  const ui = new FakeUI(
    SESSIONS,
    "devbox · fix · waiting · needs you",
    "Answer: Run it?",
    true,
  );
  await new Connect(ui, d.deps).flow();
  const shown = ui.shown.find((s) => s.title === "devbox · fix");
  assert.deepEqual(shown?.detail, [
    "Answer: Run it?",
    "Send a prompt",
    "Stop what it's doing",
  ]);
  assert.deepEqual(d.calls.at(-1), {
    op: "send",
    group: "g",
    msg: { t: "answer", id: "q", value: true, session: "s1" },
  });
});

test("a device sends a prompt or stops a session", async () => {
  const d = fakeDaemon({ relay: "wss://r", in_fleet: true, device: true });
  const pick = "devbox · fix · waiting · needs you";
  await new Connect(
    new FakeUI(SESSIONS, pick, "Send a prompt", "run it"),
    d.deps,
  ).flow();
  assert.deepEqual(d.calls.at(-1), {
    op: "send",
    group: "g",
    msg: { t: "prompt", text: "run it", session: "s1" },
  });
  await new Connect(
    new FakeUI(SESSIONS, pick, "Stop what it's doing"),
    d.deps,
  ).flow();
  assert.deepEqual(d.calls.at(-1), {
    op: "send",
    group: "g",
    msg: { t: "abort", session: "s1" },
  });
});

test("the session shows live above the editor while choosing, and stops when done", async () => {
  const d = fakeDaemon({ relay: "wss://r", in_fleet: true, device: true });
  const ui = new FakeUI(SESSIONS, "devbox · fix · waiting · needs you");
  let seen: string[] | undefined;
  const select = ui.select.bind(ui);
  ui.select = async (title, options) => {
    if (title === "devbox · fix") seen = ui.widget;
    return select(title, options);
  };
  await new Connect(ui, d.deps).flow();
  assert.deepEqual(seen, [
    "pi-connect: devbox · fix",
    "  laptop: hi",
    "  pi: hello",
    "  ✗ bash ls",
    "  ⋯ bash just test: ok 2",
    "  pi is writing:",
    "    All tests",
  ]);
  assert.equal(ui.widget, undefined);
  assert.deepEqual(d.closed, [{ op: "watch", group: "g", session: "s1" }]);
});

test("answers to select and input questions", async () => {
  const c = new Connect(new FakeUI("b", "typed"), {});
  assert.equal(
    await c.answer({ kind: "select", title: "Which?", options: ["a", "b"] }),
    "b",
  );
  assert.equal(await c.answer({ kind: "input", title: "Name?" }), "typed");
});

test("status, and errors become a notice with the fix", async () => {
  const d = fakeDaemon({
    machine: "devbox",
    relay: "wss://r",
    in_fleet: true,
    device: false,
    members: ["laptop"],
  });
  const ui = new FakeUI(STATUS);
  await new Connect(ui, d.deps).flow();
  assert.match(
    ui.notes[0][0],
    /devbox \(host\), relay wss:\/\/r\noffline.*\nfleet: laptop/,
  );
  const failing = new Connect(new FakeUI(), {
    call: async () => {
      throw new AdminError("not set up", "Run setup.");
    },
  });
  failing.ui.notify = (m, t) => ui.notes.push([m, t]);
  await failing.run();
  assert.deepEqual(ui.notes.at(-1), [
    "pi-connect: not set up. Run setup.",
    "error",
  ]);
});

test("no sessions elsewhere yet", async () => {
  const d = fakeDaemon({ relay: "wss://r", in_fleet: true, device: true });
  const call = d.deps.call;
  d.deps.call = async (r) =>
    r.op === "sessions"
      ? { ok: true, remote: [] }
      : (call?.(r) as Promise<Reply>);
  const ui = new FakeUI(SESSIONS);
  await new Connect(ui, d.deps).flow();
  assert.match(ui.notes[0][0], /no sessions/);
});

async function until(predicate: () => boolean, ms = 2000): Promise<void> {
  const end = Date.now() + ms;
  while (!predicate()) {
    if (Date.now() > end) throw new Error("timed out");
    await new Promise((r) => setTimeout(r, 5));
  }
}

test("a live view drops the draft when the message is done, and closed questions", () => {
  const v = new LiveView("devbox · fix");
  v.apply({ t: "ask", id: "q", kind: "confirm" });
  v.apply({ t: "draft", text: "Wri" });
  v.apply({ t: "tool", id: "c", name: "bash", title: "ls", progress: "" });
  v.apply({ t: "asked", id: "q" });
  v.apply({ t: "unknown" });
  assert.deepEqual(v.openAsks(), []);
  assert.deepEqual(v.lines().slice(-2), ["  pi is writing:", "    Wri"]);
  v.apply({
    t: "entries",
    entries: [{ seq: 1, kind: "assistant", text: "Written." }],
  });
  assert.deepEqual(v.lines(), ["pi-connect: devbox · fix", "  pi: Written."]);
});

test("a device starts Pi on another machine in a recent directory", async () => {
  const d = fakeDaemon({ relay: "wss://r", in_fleet: true, device: true });
  const ui = new FakeUI(START, "devbox", "/srv/app", "fix the tests");
  await new Connect(ui, d.deps).flow();
  assert.deepEqual(d.calls.at(-1), {
    op: "new_session",
    group: "g",
    cwd: "/srv/app",
    prompt: "fix the tests",
  });
  assert.match(
    ui.notes.at(-1)?.[0] ?? "",
    /Pi started on devbox in \/srv\/app/,
  );
  assert.equal(ui.widget, undefined);
});

test("or in another directory, without a first prompt", async () => {
  const d = fakeDaemon({ relay: "wss://r", in_fleet: true, device: true });
  await new Connect(
    new FakeUI(START, "devbox", "Another directory…", " /tmp/x ", ""),
    d.deps,
  ).flow();
  assert.deepEqual(d.calls.at(-1), {
    op: "new_session",
    group: "g",
    cwd: "/tmp/x",
  });
});

test("starting needs another machine", async () => {
  const d = fakeDaemon({ relay: "wss://r", in_fleet: true, device: true });
  const call = d.deps.call;
  d.deps.call = async (r) =>
    r.op === "hosts" ? { ok: true, hosts: [] } : (call?.(r) as Promise<Reply>);
  const ui = new FakeUI(START);
  await new Connect(ui, d.deps).flow();
  assert.match(ui.notes[0][0], /no other machines/);
});

test("a device removes a machine after one confirmation", async () => {
  const d = fakeDaemon({
    relay: "wss://r",
    in_fleet: true,
    device: true,
    members: ["devbox", "phone"],
  });
  const ui = new FakeUI(REMOVE, "phone", true);
  await new Connect(ui, d.deps).flow();
  assert.deepEqual(d.calls.at(-1), { op: "remove", name: "phone" });
  assert.equal(ui.shown.at(-1)?.title, "Remove phone?");
  const no = fakeDaemon({
    relay: "wss://r",
    in_fleet: true,
    device: true,
    members: ["devbox"],
  });
  await new Connect(new FakeUI(REMOVE, "devbox", false), no.deps).flow();
  assert.ok(!no.calls.some((c) => c.op === "remove"));
  const alone = new FakeUI(REMOVE);
  await new Connect(
    alone,
    fakeDaemon({ relay: "wss://r", in_fleet: true, device: true }).deps,
  ).flow();
  assert.match(alone.notes[0][0], /no other machines/);
});

test("a daemon of another version is updated before anything else", async () => {
  const state: Reply = {
    version: "0.0.1",
    machine: "devbox",
    relay: "wss://r",
    in_fleet: true,
    device: false,
  };
  let installs = 0;
  const d = fakeDaemon(state, {
    version: "0.0.2",
    install: async () => {
      installs++;
      state.version = "0.0.2";
      return { bin: "/b" };
    },
  });
  const ui = new FakeUI(STATUS);
  await new Connect(ui, d.deps).flow();
  assert.equal(installs, 1);
  await new Connect(new FakeUI(STATUS), d.deps).flow();
  assert.equal(installs, 1);
});

test("an ended session can be resumed", async () => {
  const d = fakeDaemon({ relay: "wss://r", in_fleet: true, device: true });
  const call = d.deps.call;
  d.deps.call = async (r) =>
    r.op === "sessions"
      ? {
          ok: true,
          remote: [
            {
              machine: "devbox",
              name: "old",
              state: "ended",
              group: "g",
              session: "s9",
            },
          ],
        }
      : (call?.(r) as Promise<Reply>);
  const ui = new FakeUI(SESSIONS, "devbox · old · ended", "Resume it");
  await new Connect(ui, d.deps).flow();
  assert.deepEqual(ui.shown.find((x) => x.title === "devbox · old")?.detail, [
    "Resume it",
  ]);
  assert.deepEqual(d.calls.at(-1), { op: "resume", group: "g", session: "s9" });
  assert.match(ui.notes.at(-1)?.[0] ?? "", /old is running again on devbox/);
});

test("an update's install warning is shown too", async () => {
  const state: Reply = {
    version: "0.0.1",
    machine: "devbox",
    relay: "wss://r",
    in_fleet: true,
    device: false,
  };
  const d = fakeDaemon(state, {
    version: "0.0.2",
    install: async () => {
      state.version = "0.0.2";
      return { bin: "/b", warning: "provenance wasn't checked" };
    },
  });
  const ui = new FakeUI(STATUS);
  await new Connect(ui, d.deps).flow();
  assert.ok(ui.notes.some(([n]) => n.includes("provenance wasn't checked")));
});

test("a long session still fits Pi's 10 widget lines, the live part always shown", () => {
  const v = new LiveView("devbox · fix");
  const entries = Array.from({ length: 30 }, (_, i) => ({
    seq: i + 1,
    kind: "user",
    text: `m${i + 1}`,
  }));
  v.apply({ t: "state", entries, asks: [], draft: null, tools: [] });
  assert.equal(v.lines().length, 10);
  assert.equal(v.lines().at(-1), "  you: m30");
  v.apply({
    t: "tool",
    id: "c",
    name: "bash",
    title: "just test",
    progress: "ok 1\nok 2",
  });
  v.apply({ t: "draft", text: "line 1\nline 2\n\nline 3\nline 4\nline 5" });
  const lines = v.lines();
  assert.equal(lines.length, 10);
  assert.deepEqual(lines.slice(-6), [
    "  ⋯ bash just test: ok 2",
    "  pi is writing:",
    "    line 2",
    "    line 3",
    "    line 4",
    "    line 5",
  ]);
  assert.equal(lines[1], "  you: m28");
});

test("with a full terminal the session opens full screen, and each action comes back to it", async () => {
  const d = fakeDaemon({ relay: "wss://r", in_fleet: true, device: true });
  const actions: WatchAction[] = ["prompt", "answer", "stop", "close"];
  const seen: string[][] = [];
  const ui = new FakeUI(
    SESSIONS,
    "devbox · fix · waiting · needs you",
    "go on",
    true,
  );
  ui.watch = async (open) => {
    const screen = open({
      rows: () => 12,
      paint: { fg: (_c, t) => t },
      redraw: () => {},
      done: () => {},
    });
    seen.push(screen.render(80));
    return actions.shift() ?? "close";
  };
  await new Connect(ui, d.deps).flow();
  const sends = d.calls.filter((c) => c.op === "send").map((c) => c.msg);
  assert.deepEqual(sends, [
    { t: "prompt", text: "go on", session: "s1" },
    { t: "answer", id: "q", value: true, session: "s1" },
    { t: "abort", session: "s1" },
  ]);
  assert.equal(seen.length, 4);
  assert.ok(seen[0].some((l) => l.includes("All tests")));
  assert.deepEqual(d.closed, [{ op: "watch", group: "g", session: "s1" }]);
  assert.equal(ui.widget, undefined); // the small widget isn't used
});

test("the screen renames and compacts the session, compact after a yes", async () => {
  const d = fakeDaemon({ relay: "wss://r", in_fleet: true, device: true });
  const actions: WatchAction[] = ["rename", "compact", "compact", "close"];
  const ui = new FakeUI(
    SESSIONS,
    "devbox · fix · waiting · needs you",
    "checkout flow",
    false,
    true,
  );
  ui.watch = async () => actions.shift() ?? "close";
  await new Connect(ui, d.deps).flow();
  const sends = d.calls.filter((c) => c.op === "send").map((c) => c.msg);
  assert.deepEqual(sends, [
    { t: "rename", name: "checkout flow", session: "s1" },
    { t: "compact", session: "s1" },
  ]);
});

test("removing the machine that owns the fleet offers to move the fleet without it", async () => {
  const d = fakeDaemon({
    relay: "wss://r",
    in_fleet: true,
    device: true,
    members: ["laptop"],
  });
  const call = d.deps.call;
  d.deps.call = async (r) => {
    if (r.op === "remove" && !r.move)
      throw new AdminError("laptop owns your fleet's groups", "");
    return call?.(r) as Promise<Reply>;
  };
  const ui = new FakeUI(REMOVE, "laptop", true, true);
  await new Connect(ui, d.deps).flow();
  assert.deepEqual(d.calls.at(-1), {
    op: "remove",
    name: "laptop",
    move: true,
  });
  assert.equal(ui.shown.at(-1)?.title, "Move your fleet without laptop?");
  assert.match(ui.notes.at(-1)?.[0] ?? "", /moving your fleet without laptop/);
  const no = new FakeUI(REMOVE, "laptop", true, false);
  d.calls.length = 0;
  await new Connect(no, d.deps).flow();
  assert.ok(!d.calls.some((c) => c.op === "remove" && c.move));
});

test("the screen switches the model, and the thinking level for a reasoning model", async () => {
  const d = fakeDaemon({ relay: "wss://r", in_fleet: true, device: true });
  const actions: WatchAction[] = ["model", "model", "close"];
  const ui = new FakeUI(
    SESSIONS,
    "devbox · fix · waiting · needs you",
    "  Opus  anthropic/opus",
    "  high",
    "  Qwen  local/qwen",
  );
  ui.watch = async () => actions.shift() ?? "close";
  await new Connect(ui, d.deps).flow();
  const sends = d.calls.filter((c) => c.op === "send").map((c) => c.msg);
  assert.deepEqual(sends, [
    { t: "model", model: "anthropic/opus", thinking: "high", session: "s1" },
    { t: "model", model: "local/qwen", session: "s1" },
  ]);
  const second = ui.shown.filter((x) => x.title === "Model for fix")[1];
  assert.ok((second.detail as string[]).includes("● Opus  anthropic/opus"));
});

test("an offline machine's sessions say since when", async () => {
  const d = fakeDaemon({ relay: "wss://r", in_fleet: true, device: true });
  const call = d.deps.call;
  const heard = Date.now() / 1000 - 600;
  d.deps.call = async (r) =>
    r.op === "sessions"
      ? {
          ok: true,
          remote: [
            {
              machine: "box",
              name: "old",
              state: "idle",
              group: "g",
              session: "s",
              online: false,
              heard_at: heard,
            },
          ],
        }
      : (call?.(r) as Promise<Reply>);
  const ui = new FakeUI(SESSIONS);
  await new Connect(ui, d.deps).flow();
  assert.match(
    ((ui.shown.at(-1)?.detail ?? []) as string[])[0],
    /^box · old · offline since \d/,
  );
  assert.equal(offlineSince(undefined), "offline");
  assert.match(
    offlineSince(0, new Date(86_400_000 * 3)),
    /^offline since \d+ \w+|^offline since \w+ \d+/,
  );
});

test("offering a pairing shows the link as a QR code full screen, until the other side joins", async () => {
  const d = fakeDaemon({ relay: "wss://r", in_fleet: true, device: true });
  d.script(() => PAIRING);
  const ui = new FakeUI(PAIR, OFFER, true);
  const panels: { lines: string[]; closed: boolean }[] = [];
  ui.panel = (lines) => {
    const p = { lines: lines(100), closed: false };
    panels.push(p);
    return { close: () => (p.closed = true), done: Promise.resolve() };
  };
  const c = new Connect(ui, d.deps);
  await c.flow();
  await until(() => ui.notes.some(([n]) => n.includes("paired with devbox")));
  assert.equal(panels.length, 1);
  assert.ok(panels[0].lines.some((l) => l.includes("▀")));
  assert.ok(panels[0].lines.includes("https://r/i/x"));
  assert.equal(panels[0].closed, true);
});

test("a link too long for a QR code still shows, as text", () => {
  const lines = linkPanelLines(`https://r/i/${"x".repeat(400)}`, 60);
  assert.ok(!lines.some((l) => l.includes("▀")));
  assert.ok(
    lines.filter((l) => l.startsWith("https://") || /^x+$/.test(l)).length > 2,
  );
});

test("with a full terminal, sessions open as a live list that comes back after each one", async () => {
  const d = fakeDaemon({ relay: "wss://r", in_fleet: true, device: true });
  const stream = d.deps.stream;
  d.deps.stream = async (req, onLine) => {
    if (req.op !== "follow")
      return (stream as typeof d.deps.stream & {})(req, onLine);
    d.calls.push(req);
    queueMicrotask(() =>
      onLine({
        t: "sessions",
        remote: [
          {
            machine: "devbox",
            name: "fix",
            state: "idle",
            group: "g",
            session: "s1",
          },
        ],
      }),
    );
    return {
      send: () => {},
      close: () => d.closed.push(req),
      done: new Promise<void>(() => {}),
    };
  };
  const ui = new FakeUI(SESSIONS);
  const choices: (ListChoice | undefined)[] = [];
  let listed = 0;
  ui.list = async (open) => {
    const screen = open({
      height: () => 20,
      paint: { fg: (_c, t) => t },
      redraw: () => {},
      done: () => {},
    });
    if (screen.render(80).some((l) => l.includes("fix"))) listed++;
    return choices.shift();
  };
  ui.watch = async () => "close";
  choices.push(
    {
      session: {
        machine: "devbox",
        name: "fix",
        state: "idle",
        group: "g",
        session: "s1",
      },
    },
    undefined,
  );
  await new Connect(ui, d.deps).flow();
  assert.equal(listed, 2); // the list, a session, the list again
  assert.ok(d.calls.some((c) => c.op === "watch"));
  assert.deepEqual(
    d.closed.map((c) => c.op),
    ["watch", "follow"],
  );
});

test("a relay of your own: typed, checked, and nothing set up without one", async () => {
  const state: Reply = { machine: "laptop", relay: null, in_fleet: true };
  const d = fakeDaemon(state);
  await new Connect(
    new FakeUI(OTHER_RELAY, " wss://relay.example.com ", false, undefined),
    d.deps,
  ).flow();
  assert.deepEqual(
    d.calls.filter((r) => r.op === "setup"),
    [{ op: "setup", relay: "wss://relay.example.com", device: false }],
  );
  const bad = fakeDaemon({ machine: "laptop", relay: null, in_fleet: false });
  const ui = new FakeUI(OTHER_RELAY, "relay.example.com");
  await new Connect(ui, bad.deps).flow();
  assert.ok(!bad.calls.some((r) => r.op === "setup"));
  assert.match(ui.notes.at(-1)?.[0] ?? "", /starts with wss:\/\//);
});
