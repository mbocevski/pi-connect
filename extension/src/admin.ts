// The daemon's admin socket (docs/protocol.md "Local: admin socket"): one request per
// connection, answered by one line, or by a stream of steps for a pairing.

import { createConnection, type Socket } from "node:net";
import { join } from "node:path";
import { runtimeDir } from "./paths.ts";

export type Reply = Record<string, unknown>;

export class AdminError extends Error {
  readonly fix: string;
  constructor(message: string, fix = "") {
    super(message);
    this.fix = fix;
  }
}

/** The daemon isn't running (no socket, or nobody listening). */
export class NoDaemonError extends AdminError {}

export function adminPath(env: NodeJS.ProcessEnv = process.env): string {
  return join(runtimeDir(env), "admin.sock");
}

export interface Stream {
  send(msg: Reply): void;
  close(): void;
  /** Resolves when the daemon closes the connection. */
  done: Promise<void>;
}

/** Open one request; `onLine` gets every line the daemon sends. */
export function stream(
  request: Reply,
  onLine: (msg: Reply) => void,
  path = adminPath(),
): Promise<Stream> {
  return new Promise((resolve, reject) => {
    const sock: Socket = createConnection(path);
    let buffer = "";
    let opened = false;
    let finish: () => void = () => {};
    const done = new Promise<void>((r) => {
      finish = r;
    });
    sock.setEncoding("utf8");
    sock.on("connect", () => {
      opened = true;
      sock.write(`${JSON.stringify(request)}\n`);
      resolve({
        send: (msg) => {
          if (!sock.destroyed) sock.write(`${JSON.stringify(msg)}\n`);
        },
        close: () => sock.destroy(),
        done,
      });
    });
    sock.on("data", (chunk: string) => {
      buffer += chunk;
      for (let nl = buffer.indexOf("\n"); nl >= 0; nl = buffer.indexOf("\n")) {
        const line = buffer.slice(0, nl);
        buffer = buffer.slice(nl + 1);
        try {
          onLine(JSON.parse(line) as Reply);
        } catch {
          // a line that isn't JSON: ignore it
        }
      }
    });
    sock.on("error", (e: NodeJS.ErrnoException) => {
      if (!opened) {
        reject(
          e.code === "ENOENT" || e.code === "ECONNREFUSED"
            ? new NoDaemonError("pi-connectd isn't running on this machine")
            : e,
        );
      }
      finish();
    });
    sock.on("close", () => finish());
  });
}

/** One request, one answer. Throws AdminError with the daemon's fix when it says no. */
export async function call(request: Reply, path = adminPath()): Promise<Reply> {
  let answer: Reply | undefined;
  const s = await stream(
    request,
    (msg) => {
      answer ??= msg;
    },
    path,
  );
  await s.done;
  if (!answer) throw new AdminError("pi-connectd closed the connection");
  if (answer.ok === false)
    throw new AdminError(
      String(answer.error ?? "failed"),
      String(answer.fix ?? ""),
    );
  return answer;
}
