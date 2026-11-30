// Test helpers shared by the extension's tests: a fake pi-connectd on a Unix socket.

import { mkdtempSync, rmSync } from "node:fs";
import { createServer, type Server, type Socket } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { type Msg, PROTO } from "../src/client.ts";

/** A fake pi-connectd: answers hello with welcome and records what it receives. */
export class FakeDaemon {
  server: Server;
  received: Msg[] = [];
  sockets: Socket[] = [];
  readonly path: string;
  /** Extra fields of the welcome, such as `update`. */
  welcome: Record<string, unknown> = {};
  constructor(path: string) {
    this.path = path;
    this.server = createServer((sock) => {
      this.sockets.push(sock);
      let buf = "";
      sock.setEncoding("utf8");
      sock.on("data", (chunk: string) => {
        buf += chunk;
        for (let nl = buf.indexOf("\n"); nl >= 0; nl = buf.indexOf("\n")) {
          const msg = JSON.parse(buf.slice(0, nl)) as Msg;
          buf = buf.slice(nl + 1);
          this.received.push(msg);
          if (msg.t === "hello")
            sock.write(
              `${JSON.stringify({ t: "welcome", proto: PROTO, daemon: "0.0.1", machine: "devbox", update: false, ...this.welcome })}\n`,
            );
        }
      });
    });
  }
  listen(): Promise<void> {
    return new Promise((resolve) => this.server.listen(this.path, resolve));
  }
  push(msg: Msg): void {
    for (const s of this.sockets) s.write(`${JSON.stringify(msg)}\n`);
  }
  /** Messages received of one type. */
  of(t: string): Msg[] {
    return this.received.filter((m) => m.t === t);
  }
  dropAll(): void {
    for (const s of this.sockets) s.destroy();
    this.sockets = [];
  }
  close(): Promise<void> {
    this.dropAll();
    return new Promise((resolve) => this.server.close(() => resolve()));
  }
}

export async function until(
  predicate: () => boolean,
  ms = 2000,
): Promise<void> {
  const end = Date.now() + ms;
  while (!predicate()) {
    if (Date.now() > end) throw new Error("timed out");
    await new Promise((r) => setTimeout(r, 10));
  }
}

export function setup() {
  const dir = mkdtempSync(join(tmpdir(), "pi-connect-"));
  return {
    dir,
    path: join(dir, "session.sock"),
    cleanup: () => rmSync(dir, { recursive: true, force: true }),
  };
}
