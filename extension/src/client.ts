// The connection to pi-connectd (docs/protocol.md, "Local: session socket").
//
// Rule 5 of docs/ux.md: Pi never waits for pi-connect. Nothing here throws into Pi, blocks,
// or buffers while disconnected: sends while disconnected are dropped, and every (re)connect
// starts with `onReady`, where the caller sends a fresh register and snapshot.

import { createConnection, type Socket } from "node:net";

export const PROTO = 1;
/** Longest line either side may send. */
const MAX_LINE = 1024 * 1024;
const BACKOFF_MIN_MS = 1000;
const BACKOFF_MAX_MS = 30_000;

export type Msg = { t: string; [key: string]: unknown };
export type Status = {
  state: "connecting" | "ready" | "down";
  machine?: string;
  update?: boolean;
};

export interface ClientOptions {
  /** The session socket, or how to find it: asked again on each attempt, since
   *  installing the daemon can change where it is (linger makes /run/user/<uid>). */
  path: string | (() => string);
  hello: Omit<Msg, "t" | "proto">;
  /** Called once per connection, after the daemon's welcome: send register and snapshot here. */
  onReady: (send: (msg: Msg) => void) => void;
  onMessage: (msg: Msg) => void;
  onStatus?: (status: Status) => void;
  /** Test seam. */
  backoff?: { min: number; max: number };
}

export class DaemonClient {
  private sock: Socket | undefined;
  private ready = false;
  private closed = false;
  private buffer = "";
  private delay: number;
  private timer: NodeJS.Timeout | undefined;
  private readonly min: number;
  private readonly max: number;
  private readonly opts: ClientOptions;

  constructor(opts: ClientOptions) {
    this.opts = opts;
    this.min = opts.backoff?.min ?? BACKOFF_MIN_MS;
    this.max = opts.backoff?.max ?? BACKOFF_MAX_MS;
    this.delay = this.min;
  }

  start(): void {
    this.closed = false;
    this.connect();
  }

  /** Send if connected and past the handshake; otherwise drop it (the next snapshot covers it). */
  send(msg: Msg): boolean {
    if (!this.ready || !this.sock) return false;
    const line = `${JSON.stringify(msg)}\n`;
    if (Buffer.byteLength(line) > MAX_LINE) return false;
    this.sock.write(line);
    return true;
  }

  get isReady(): boolean {
    return this.ready;
  }

  close(): void {
    this.closed = true;
    clearTimeout(this.timer);
    this.sock?.end();
    this.sock?.destroy();
    this.sock = undefined;
    this.ready = false;
  }

  private connect(): void {
    if (this.closed) return;
    this.opts.onStatus?.({ state: "connecting" });
    const where = this.opts.path;
    const sock = createConnection(
      typeof where === "function" ? where() : where,
    );
    this.sock = sock;
    this.buffer = "";
    sock.setEncoding("utf8");
    sock.on("connect", () => {
      sock.write(
        `${JSON.stringify({ t: "hello", proto: PROTO, ...this.opts.hello })}\n`,
      );
    });
    sock.on("data", (chunk: string) => this.onData(chunk));
    sock.on("error", () => {}); // "close" follows and handles it
    sock.on("close", () => {
      if (this.sock !== sock) return;
      this.sock = undefined;
      this.ready = false;
      if (this.closed) return;
      this.opts.onStatus?.({ state: "down" });
      this.timer = setTimeout(() => this.connect(), this.delay);
      this.timer.unref?.();
      this.delay = Math.min(this.delay * 2, this.max);
    });
  }

  private onData(chunk: string): void {
    this.buffer += chunk;
    if (this.buffer.length > MAX_LINE && !this.buffer.includes("\n")) {
      this.sock?.destroy();
      return;
    }
    for (
      let nl = this.buffer.indexOf("\n");
      nl >= 0;
      nl = this.buffer.indexOf("\n")
    ) {
      const line = this.buffer.slice(0, nl);
      this.buffer = this.buffer.slice(nl + 1);
      let msg: Msg;
      try {
        msg = JSON.parse(line);
      } catch {
        continue;
      }
      if (!msg || typeof msg.t !== "string") continue;
      if (msg.t === "welcome") {
        this.ready = true;
        this.delay = this.min;
        this.opts.onStatus?.({
          state: "ready",
          machine: String(msg.machine ?? ""),
          update: msg.update === true,
        });
        this.opts.onReady((m) => this.send(m));
        continue;
      }
      try {
        this.opts.onMessage(msg);
      } catch {
        // A command that fails is the command's problem, never the connection's.
      }
    }
  }
}
