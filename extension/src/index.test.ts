import assert from "node:assert/strict";
import type {
  ExtensionAPI,
  ExtensionContext,
} from "@earendil-works/pi-coding-agent";
import { afterEach, beforeEach, test } from "vitest";
import { FakeDaemon, setup, until } from "../test-support/fake-daemon.ts";
import type { Msg } from "./client.ts";
import piConnect from "./index.ts";

type Handler = (event: unknown, ctx: ExtensionContext) => unknown;

/** Just enough of Pi's extension API and context to drive the extension. */
class FakePi {
  handlers = new Map<string, Handler[]>();
  commands = new Map<
    string,
    { handler: (args: string, ctx: ExtensionContext) => unknown }
  >();
  sent: { text: string; opts?: unknown }[] = [];
  name: string | undefined;
  thinking = "medium";
  model: unknown;
  idle = true;
  aborted = 0;
  compacted = 0;
  status = new Map<string, string | undefined>();
  notes: [string, string][] = [];
  dialogs: {
    kind: string;
    resolve: (v: unknown) => void;
    signal?: AbortSignal;
  }[] = [];
  branch: unknown[] = [];

  api = {
    on: (event: string, handler: Handler) => {
      this.handlers.set(event, [...(this.handlers.get(event) ?? []), handler]);
    },
    registerCommand: (
      name: string,
      cmd: { handler: (a: string, c: ExtensionContext) => unknown },
    ) => {
      this.commands.set(name, cmd);
    },
    sendUserMessage: (text: string, opts?: unknown) =>
      this.sent.push({ text, opts }),
    getSessionName: () => this.name,
    setSessionName: (name: string) => {
      this.name = name;
    },
    getThinkingLevel: () => this.thinking,
    setThinkingLevel: (level: string) => {
      this.thinking = level;
    },
    setModel: async (model: unknown) => {
      this.model = model;
      return true;
    },
  } as unknown as ExtensionAPI;

  private dialog(kind: string) {
    return (_title: string, _x: unknown, opts?: { signal?: AbortSignal }) =>
      new Promise((resolve, reject) => {
        this.dialogs.push({ kind, resolve, signal: opts?.signal });
        opts?.signal?.addEventListener("abort", () =>
          reject(new Error("dismissed")),
        );
      });
  }

  ctx = {
    hasUI: true,
    cwd: "/home/me/dev/shop",
    model: { provider: "anthropic", id: "claude-x" },
    ui: {
      setStatus: (key: string, text: string | undefined) =>
        this.status.set(key, text),
      notify: (text: string, level: string) => this.notes.push([text, level]),
      select: this.dialog("select"),
      confirm: this.dialog("confirm"),
      input: this.dialog("input"),
      setWidget: () => {},
    },
    sessionManager: {
      getSessionId: () => "sess-1",
      getBranch: () => this.branch,
    },
    modelRegistry: {
      find: (provider: string, id: string) =>
        provider === "openai" ? { provider, id } : undefined,
    },
    isIdle: () => this.idle,
    abort: () => this.aborted++,
    compact: () => this.compacted++,
  } as unknown as ExtensionContext;

  emit(event: string, payload: unknown = {}): unknown[] {
    return (this.handlers.get(event) ?? []).map((h) => h(payload, this.ctx));
  }
}

let daemon: FakeDaemon;
let pi: FakePi;
let cleanup: () => void;

beforeEach(async () => {
  const s = setup();
  cleanup = s.cleanup;
  process.env.PI_CONNECT_RUNTIME_DIR = s.dir;
  daemon = new FakeDaemon(s.path);
  await daemon.listen();
  pi = new FakePi();
  piConnect(pi.api);
});

afterEach(async () => {
  pi.emit("session_shutdown");
  await daemon.close();
  cleanup();
  delete process.env.PI_CONNECT_RUNTIME_DIR;
});

async function start(): Promise<void> {
  pi.emit("session_start");
  await until(() => daemon.of("snapshot").length > 0);
}

/** Send a command down and wait until the extension has acted on it. */
async function command(msg: Msg, done: () => boolean): Promise<void> {
  daemon.push(msg);
  await until(done);
}

test("registers the session, named after its folder, with the branch as a snapshot", async () => {
  pi.branch = [
    {
      type: "message",
      message: { role: "user", content: "hello", timestamp: 1000 },
    },
    { type: "label" },
  ];
  await start();
  const [register] = daemon.of("register");
  assert.equal(register.session, "sess-1");
  assert.equal(register.name, "shop");
  assert.equal(register.model, "anthropic/claude-x");
  assert.equal(register.thinking, "medium");
  assert.deepEqual((register.launcher as { argv: string[] }).argv, [
    process.execPath,
    process.argv[1],
  ]);
  const [snapshot] = daemon.of("snapshot");
  assert.deepEqual(snapshot.entries, [
    { key: "u-1000", kind: "user", at: 1, text: "hello" },
  ]);
  assert.equal(snapshot.state, "idle");
});

test("state follows the agent and open dialogs", async () => {
  await start();
  pi.emit("agent_start");
  pi.emit("ui_prompt_start");
  pi.idle = false;
  pi.emit("ui_prompt_end");
  pi.emit("ui_prompt_start");
  pi.emit("agent_settled");
  pi.idle = true;
  pi.emit("ui_prompt_end");
  await until(() => daemon.of("state").length === 5);
  assert.deepEqual(
    daemon.of("state").map((m) => m.state),
    ["working", "waiting", "working", "waiting", "idle"],
  );
});

test("a prompt from a device is sent, steered while busy, and its entry says who sent it", async () => {
  await start();
  await command(
    { t: "prompt", text: "run the tests", from: "phone" },
    () => pi.sent.length === 1,
  );
  assert.deepEqual(pi.sent[0], { text: "run the tests", opts: undefined });
  pi.idle = false;
  await command(
    { t: "prompt", text: "stop", from: "phone" },
    () => pi.sent.length === 2,
  );
  assert.deepEqual(pi.sent[1], { text: "stop", opts: { deliverAs: "steer" } });
  daemon.push({ t: "prompt", text: "" });

  pi.emit("message_end", {
    message: { role: "user", content: "run the tests", timestamp: 2000 },
  });
  pi.emit("message_end", {
    message: { role: "user", content: "typed here", timestamp: 3000 },
  });
  await until(() => daemon.of("entry").length === 2);
  const [fromPhone, typed] = daemon.of("entry").map((m) => m.entry as Msg);
  assert.equal(fromPhone.from, "phone");
  assert.equal(typed.from, undefined);
});

test("watching turns on drafts, tool progress and the footer", async () => {
  await start();
  pi.emit("message_update", {
    message: {
      role: "assistant",
      content: [{ type: "text", text: "unwatched" }],
    },
  });
  await command(
    { t: "watch", on: true, devices: ["phone"] },
    () => pi.status.get("pi-connect") === "⇄ phone",
  );

  pi.emit("message_update", {
    message: {
      role: "assistant",
      content: [{ type: "text", text: "Wor" }, { type: "toolCall" }],
    },
  });
  pi.emit("tool_execution_start", {
    toolCallId: "c1",
    toolName: "bash",
    args: { command: "just test" },
  });
  pi.emit("tool_execution_update", {
    toolCallId: "c1",
    toolName: "bash",
    args: { command: "just test" },
    partialResult: { content: [{ type: "text", text: "ok 1" }] },
  });
  pi.emit("tool_execution_update", {
    toolCallId: "c2",
    toolName: "bash",
    parentToolCallId: "c1",
  });
  await until(() => daemon.of("tool").length === 1);
  assert.deepEqual(
    daemon.of("draft").map((m) => m.text),
    ["Wor"],
  );
  assert.deepEqual(daemon.of("tool")[0], {
    t: "tool",
    id: "c1",
    name: "bash",
    title: "just test",
    progress: "ok 1",
  });

  await command(
    { t: "status", relay: "down" },
    () => pi.status.get("pi-connect") === "⇄ offline",
  );
  await command(
    { t: "watch", on: false, devices: [] },
    () => pi.status.get("pi-connect") === "⇄ offline",
  );
  await command(
    { t: "status", relay: "up" },
    () => pi.status.get("pi-connect") === undefined,
  );
});

test("a machine in a fleet says so in the footer, and loses it with the daemon", async () => {
  await start();
  await command(
    { t: "status", relay: "up", fleet: true },
    () => pi.status.get("pi-connect") === "⇄ connected",
  );
  await command(
    { t: "watch", devices: ["laptop"] },
    () => pi.status.get("pi-connect") === "⇄ laptop",
  );
  await command(
    { t: "watch", devices: [] },
    () => pi.status.get("pi-connect") === "⇄ connected",
  );
  daemon.dropAll();
  await until(() => pi.status.get("pi-connect") === undefined);
});

test("a machine that lost its fleet to an upgrade says to pair again", async () => {
  await start();
  await command(
    { t: "status", relay: "up", fleet: false, pair_again: true },
    () => pi.status.get("pi-connect") === "⇄ pair again",
  );
  await command(
    { t: "status", relay: "up", fleet: true, pair_again: false },
    () => pi.status.get("pi-connect") === "⇄ connected",
  );
  await command(
    { t: "status", relay: "up", fleet: false, pair_again: true },
    () => pi.status.get("pi-connect") === "⇄ pair again",
  );
  daemon.dropAll();
  await until(() => pi.status.get("pi-connect") === undefined);
});

test("an older daemon shows as an update in the footer", async () => {
  daemon.welcome = { update: true };
  await start();
  await until(() => pi.status.get("pi-connect") === "⇄ update");
});

test("another machine's news shows as a notice", async () => {
  await start();
  await command(
    {
      t: "notify",
      text: "pi-connect: devbox · fix needs you: Run it?",
      level: "warning",
    },
    () => pi.notes.length === 1,
  );
  assert.deepEqual(pi.notes[0], [
    "pi-connect: devbox · fix needs you: Run it?",
    "warning",
  ]);
});

test("devices can abort, rename, pick a model and compact", async () => {
  await start();
  await command({ t: "abort" }, () => pi.aborted === 1);
  await command(
    { t: "rename", name: "  checkout flow  " },
    () => pi.name === "checkout flow",
  );
  await command(
    { t: "model", model: "openai/gpt/x", thinking: "high" },
    () => pi.thinking === "high",
  );
  assert.deepEqual(pi.model, { provider: "openai", id: "gpt/x" });
  await command({ t: "compact" }, () => pi.compacted === 1);
  daemon.push({ t: "model", model: "nobody/none" });
  daemon.push({ t: "from_the_future" });
  await command({ t: "rename", name: "   " }, () => true);
});

test("a device can answer a terminal dialog, and the first answer wins", async () => {
  await start();
  const answer = pi.ctx.ui.confirm("Run it?", "rm -rf build");
  await until(() => daemon.of("ask").length === 1);
  const [ask] = daemon.of("ask");
  assert.equal(ask.kind, "confirm");
  assert.equal(ask.title, "Run it?");
  daemon.push({ t: "answer", id: ask.id, value: true, from: "phone" });
  assert.equal(await answer, true);
  await until(() => daemon.of("asked").length === 1);
  assert.deepEqual(daemon.of("asked")[0], {
    t: "asked",
    id: ask.id,
    answer: true,
    by: "phone",
  });
  assert.equal(pi.dialogs[0].signal?.aborted, true);

  const picked = pi.ctx.ui.select("Which?", ["a", "b"]);
  await until(() => pi.dialogs.length === 2);
  pi.dialogs[1].resolve("b");
  assert.equal(await picked, "b");
  await until(() => daemon.of("asked").length === 2);
  assert.equal(daemon.of("asked")[1].by, "terminal");
});

test("a dialog cancelled in the terminal is closed for devices too", async () => {
  await start();
  const ctrl = new AbortController();
  const typed = pi.ctx.ui.input("Name?", undefined, { signal: ctrl.signal });
  await until(() => daemon.of("ask").length === 1);
  ctrl.abort();
  await assert.rejects(typed);
  await until(() => daemon.of("asked").length === 1);
  assert.deepEqual(daemon.of("asked")[0].answer, null);
});

test("dialogs work as before without a daemon", async () => {
  await daemon.close();
  pi.emit("session_start");
  const answer = pi.ctx.ui.confirm("Run it?", "");
  pi.dialogs[0].resolve(false);
  assert.equal(await answer, false);
});

test("typing, info changes and resets are passed on", async () => {
  await start();
  pi.emit("input", { source: "rpc", text: "x" });
  pi.emit("input", { source: "interactive", text: "x" });
  pi.emit("input", { source: "interactive", text: "y" });
  pi.name = "renamed";
  pi.emit("model_select");
  pi.emit("session_compact");
  await until(
    () => daemon.of("snapshot").length === 2 && daemon.of("info").length === 1,
  );
  assert.equal(daemon.of("typing").length, 1);
  assert.equal(daemon.of("info")[0].name, "renamed");
});

test("/connect asks in this terminal only, never on a device", async () => {
  await start();
  const connect = pi.commands.get("connect");
  const done = connect?.handler("", pi.ctx);
  await until(() => pi.dialogs.length === 1);
  assert.equal(pi.dialogs[0].kind, "confirm");
  pi.dialogs[0].resolve(false);
  await done;
  assert.equal(daemon.of("ask").length, 0);
});
