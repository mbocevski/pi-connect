import assert from "node:assert/strict";
import { test } from "vitest";
import { FakeDaemon, setup, until } from "../test-support/fake-daemon.ts";
import { DaemonClient, type Msg, PROTO, type Status } from "./client.ts";

test("handshakes, registers on ready and receives commands", async () => {
  const { path, cleanup } = setup();
  const daemon = new FakeDaemon(path);
  await daemon.listen();
  const commands: Msg[] = [];
  const statuses: Status[] = [];
  const client = new DaemonClient({
    path,
    hello: { ext: "0.0.1" },
    onReady: (send) => send({ t: "register", session: "s1" }),
    onMessage: (m) => commands.push(m),
    onStatus: (s) => statuses.push(s),
  });
  client.start();
  await until(() => daemon.received.some((m) => m.t === "register"));
  assert.deepEqual(daemon.received[0], {
    t: "hello",
    proto: PROTO,
    ext: "0.0.1",
  });
  assert.ok(
    statuses.some((s) => s.state === "ready" && s.machine === "devbox"),
  );
  daemon.push({ t: "prompt", text: "go" });
  await until(() => commands.length > 0);
  assert.deepEqual(commands[0], { t: "prompt", text: "go" });
  client.close();
  await daemon.close();
  cleanup();
});

test("drops sends while disconnected and re-registers after the daemon comes back", async () => {
  const { path, cleanup } = setup();
  const client = new DaemonClient({
    path,
    hello: {},
    onReady: (send) => send({ t: "register", session: "s1" }),
    onMessage: () => {},
    backoff: { min: 20, max: 40 },
  });
  client.start();
  assert.equal(client.send({ t: "state", state: "working" }), false);

  const daemon = new FakeDaemon(path);
  await daemon.listen();
  await until(
    () => daemon.received.filter((m) => m.t === "register").length === 1,
  );
  assert.equal(client.send({ t: "state", state: "working" }), true);

  daemon.dropAll();
  await until(
    () => daemon.received.filter((m) => m.t === "register").length === 2,
  );
  client.close();
  await daemon.close();
  cleanup();
});

test("ignores lines that are not protocol messages", async () => {
  const { path, cleanup } = setup();
  const daemon = new FakeDaemon(path);
  await daemon.listen();
  const commands: Msg[] = [];
  const client = new DaemonClient({
    path,
    hello: {},
    onReady: () => {},
    onMessage: (m) => commands.push(m),
  });
  client.start();
  await until(() => client.isReady);
  for (const s of daemon.sockets)
    s.write('not json\n{"no":"t"}\n{"t":"abort"}\n');
  await until(() => commands.length > 0);
  assert.deepEqual(commands, [{ t: "abort" }]);
  client.close();
  await daemon.close();
  cleanup();
});
