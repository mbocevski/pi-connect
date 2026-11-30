import assert from "node:assert/strict";
import { createServer, type Server } from "node:net";
import { afterEach, test } from "vitest";
import { setup } from "../test-support/fake-daemon.ts";
import {
  type AdminError,
  adminPath,
  call,
  NoDaemonError,
  stream,
} from "./admin.ts";

let server: Server | undefined;
let cleanup = () => {};

afterEach(async () => {
  await new Promise<void>((r) => (server ? server.close(() => r()) : r()));
  server = undefined;
  cleanup();
});

/** A fake admin socket that answers every request with `lines`, then reads answers. */
async function fake(lines: string[], heard: string[] = []): Promise<string> {
  const s = setup();
  cleanup = s.cleanup;
  server = createServer((sock) => {
    sock.setEncoding("utf8");
    sock.once("data", () => {
      for (const l of lines) sock.write(`${l}\n`);
      sock.on("data", (d: string) => {
        heard.push(d.trim());
        sock.end();
      });
      if (!lines.some((l) => l.includes("code"))) sock.end();
    });
  });
  await new Promise<void>((r) => server?.listen(s.path, r));
  return s.path;
}

test("the socket sits next to the session socket", () => {
  assert.equal(adminPath({ PI_CONNECT_RUNTIME_DIR: "/r" }), "/r/admin.sock");
});

test("call returns the answer, or throws with the daemon's fix", async () => {
  let path = await fake(['{"ok":true,"machine":"devbox"}']);
  assert.deepEqual(await call({ op: "status" }, path), {
    ok: true,
    machine: "devbox",
  });
  await new Promise<void>((r) => server?.close(() => r()));
  path = await fake([
    "not json",
    '{"ok":false,"error":"nope","fix":"Do this."}',
  ]);
  await assert.rejects(
    call({ op: "x" }, path),
    (e: AdminError) => e.message === "nope" && e.fix === "Do this.",
  );
});

test("an empty answer is an error", async () => {
  const path = await fake([]);
  await assert.rejects(call({ op: "status" }, path), /closed the connection/);
});

test("no daemon is its own error", async () => {
  const s = setup();
  cleanup = s.cleanup;
  await assert.rejects(call({ op: "status" }, s.path), NoDaemonError);
});

test("a stream delivers every line and takes answers", async () => {
  const heard: string[] = [];
  const path = await fake(['{"step":"link"}', '{"step":"code"}'], heard);
  const seen: unknown[] = [];
  const s = await stream(
    { op: "pair" },
    (m) => {
      seen.push(m);
      if (m.step === "code") s.send({ answer: true });
    },
    path,
  );
  await s.done;
  assert.deepEqual(seen, [{ step: "link" }, { step: "code" }]);
  assert.deepEqual(heard, ['{"answer":true}']);
  s.close();
});
