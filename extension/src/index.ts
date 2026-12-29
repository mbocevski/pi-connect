// pi-connect: this Pi session, on every device you own (docs/adr/001-per-machine-daemon.md).
//
// The extension is thin: it registers the session with the machine's pi-connectd over a Unix
// socket, mirrors Pi's events up, and applies commands that come down. No keys, no relay, no
// state that outlives the process. Without a daemon it does nothing visible (docs/ux.md rule 5).

import { randomUUID } from "node:crypto";
import { basename } from "node:path";
import {
  type ExtensionAPI,
  type ExtensionContext,
  getMarkdownTheme,
} from "@earendil-works/pi-coding-agent";
import {
  Key,
  Markdown,
  matchesKey,
  truncateToWidth,
} from "@earendil-works/pi-tui";
import { DaemonClient, type Msg } from "./client.ts";
import { Connect, type Dialogs } from "./connect.ts";
import {
  type PiMessage,
  snapshotMessages,
  type ToolCalls,
  toEntries,
  toolTitle,
} from "./entries.ts";
import { revive } from "./install.ts";
import { socketPath } from "./paths.ts";
import type { ListChoice } from "./sessions-screen.ts";
import { VERSION } from "./version.ts";
import type { WatchAction } from "./watch.ts";

const DRAFT_EVERY_MS = 250;
const TOOL_EVERY_MS = 500;
const TYPING_EVERY_MS = 30_000;
const STATUS_KEY = "pi-connect";
const MAX_MODELS = 200;

type Answer = (value: unknown) => void;

export default function piConnect(pi: ExtensionAPI): void {
  let client: DaemonClient | undefined;
  let ctx: ExtensionContext | undefined;
  let calls: ToolCalls = new Map();
  let watchers: string[] = [];
  let relayDown = false;
  /** The daemon is older than this extension: /connect updates it. */
  let updateNeeded = false;
  /** An upgrade cost this machine its fleet: the footer says to pair it again. */
  let pairAgain = false;
  /** This machine is in a fleet: the footer says it is connected. */
  let inFleet = false;
  let state: "idle" | "working" | "waiting" = "idle";
  let openDialogs = 0;
  let lastDraft = 0;
  let lastTool = 0;
  let lastTyping = 0;
  /** Prompts sent from a device, matched to the user message they become. */
  const fromDevice: { text: string; from: string }[] = [];
  /** Dialogs open in the terminal that a device may answer. */
  const dialogs = new Map<string, Answer>();

  const send = (msg: Msg) => client?.send(msg) ?? false;

  function footer(): void {
    if (!ctx?.hasUI) return;
    const text = relayDown
      ? "⇄ offline"
      : watchers.length
        ? `⇄ ${watchers.join(", ")}`
        : updateNeeded
          ? "⇄ update"
          : inFleet
            ? "⇄ connected"
            : pairAgain
              ? "⇄ pair again"
              : undefined;
    ctx.ui.setStatus(STATUS_KEY, text);
  }

  function setState(next: typeof state): void {
    if (next === state) return;
    state = next;
    send({ t: "state", state });
  }

  function snapshotEntries(c: ExtensionContext) {
    calls = new Map();
    const out = [];
    for (const entry of c.sessionManager.getBranch()) {
      if (entry.type === "message")
        out.push(...toEntries(entry.message as PiMessage, calls));
    }
    return out;
  }

  function availableModels(c: ExtensionContext): Record<string, unknown>[] {
    try {
      return c.modelRegistry
        .getAvailable()
        .slice(0, MAX_MODELS)
        .map((m) => ({
          id: `${m.provider}/${m.id}`,
          name: m.name ?? m.id,
          reasoning: Boolean((m as { reasoning?: boolean }).reasoning),
        }));
    } catch {
      return [];
    }
  }

  function info(c: ExtensionContext): Msg {
    return {
      t: "info",
      name: pi.getSessionName() ?? "",
      model: c.model ? `${c.model.provider}/${c.model.id}` : null,
      thinking: pi.getThinkingLevel(),
    };
  }

  function onCommand(msg: Msg): void {
    const c = ctx;
    if (!c) return;
    const from = typeof msg.from === "string" ? msg.from : "a device";
    switch (msg.t) {
      case "watch":
        watchers = Array.isArray(msg.devices) ? msg.devices.map(String) : [];
        footer();
        return;
      case "status":
        relayDown = msg.relay === "down";
        inFleet = msg.fleet === true;
        pairAgain = msg.pair_again === true;
        footer();
        return;
      case "notify": {
        // Another machine's session needs the person (the daemon picked this Pi).
        const level =
          msg.level === "error" || msg.level === "warning" ? msg.level : "info";
        if (c.hasUI && typeof msg.text === "string")
          c.ui.notify(msg.text, level);
        return;
      }
      case "prompt": {
        const text = typeof msg.text === "string" ? msg.text : "";
        if (!text) return;
        fromDevice.push({ text, from });
        if (c.isIdle()) pi.sendUserMessage(text);
        else pi.sendUserMessage(text, { deliverAs: "steer" });
        return;
      }
      case "abort":
        c.abort();
        return;
      case "answer": {
        const answer = dialogs.get(String(msg.id));
        answer?.({ value: msg.value, from });
        return;
      }
      case "rename":
        if (typeof msg.name === "string" && msg.name.trim())
          pi.setSessionName(msg.name.trim().slice(0, 256));
        return;
      case "model": {
        // The model first: Pi sets thinking anew when the model changes, and clamps
        // a level to what the model can do.
        const thinking = msg.thinking;
        const setThinking = () => {
          if (typeof thinking === "string")
            pi.setThinkingLevel(thinking as never);
        };
        if (typeof msg.model === "string") {
          const [provider, ...rest] = msg.model.split("/");
          const model = c.modelRegistry.find(provider, rest.join("/"));
          if (model) {
            void pi.setModel(model).then(setThinking, setThinking);
            return;
          }
        }
        setThinking();
        return;
      }
      case "compact":
        c.compact();
        return;
      default:
        return;
    }
  }

  function connect(c: ExtensionContext): void {
    client?.close();
    ctx = c;
    // Without systemd nothing starts the daemon at boot: Pi does. The client below
    // keeps retrying until it answers.
    revive().catch(() => {});
    patchDialogs(c);
    client = new DaemonClient({
      path: () => socketPath(),
      hello: { ext: VERSION },
      onReady: (s) => {
        const { t: _t, ...rest } = info(c);
        s({
          t: "register",
          session: c.sessionManager.getSessionId(),
          cwd: c.cwd,
          pid: process.pid,
          pane: process.env.TMUX_PANE ?? null,
          // How Pi runs here, so the daemon can start Pi for a device the same way.
          launcher: {
            argv: [process.execPath, process.argv[1]].filter(Boolean),
            path: process.env.PATH ?? "",
          },
          // The models this Pi can use, so a device can switch between them.
          models: availableModels(c),
          ...rest,
          name: (rest.name as string) || basename(c.cwd),
        });
        for (const msg of snapshotMessages(snapshotEntries(c), state)) s(msg);
      },
      onMessage: onCommand,
      onStatus: (status) => {
        if (status.state !== "ready") {
          watchers = [];
          relayDown = false;
          inFleet = false;
          pairAgain = false;
        }
        updateNeeded = status.state === "ready" && status.update === true;
        footer();
      },
    });
    client.start();
  }

  // ── dialogs ────────────────────────────────────────────────────────────────────────────
  // ctx.ui is shared by every extension, so wrapping its dialogs lets a device answer any
  // extension's question. The terminal dialog stays open; whichever side answers first wins.

  const PATCHED = Symbol.for("pi-connect.dialogs");
  type RawDialogs = Pick<
    ExtensionContext["ui"],
    "select" | "confirm" | "input"
  >;
  type UI = ExtensionContext["ui"] & { [PATCHED]?: RawDialogs };

  function patchDialogs(c: ExtensionContext): void {
    if (!c.hasUI) return;
    const ui = c.ui as UI;
    if (ui[PATCHED]) return;
    const orig = { select: ui.select, confirm: ui.confirm, input: ui.input };
    ui[PATCHED] = orig;
    ui.select = (title, options, opts) =>
      race(
        "select",
        title,
        "",
        [...options],
        (signal) => orig.select.call(ui, title, options, { ...opts, signal }),
        opts,
      );
    ui.confirm = (title, message, opts) =>
      race(
        "confirm",
        title,
        message,
        [],
        (signal) => orig.confirm.call(ui, title, message, { ...opts, signal }),
        opts,
      );
    ui.input = (title, placeholder, opts) =>
      race(
        "input",
        title,
        placeholder ?? "",
        [],
        (signal) =>
          orig.input.call(ui, title, placeholder, { ...opts, signal }),
        opts,
      );
  }

  async function race<T>(
    kind: string,
    title: string,
    message: string,
    options: string[],
    local: (signal: AbortSignal | undefined) => Promise<T>,
    opts: { signal?: AbortSignal } | undefined,
  ): Promise<T> {
    if (!client?.isReady || opts?.signal?.aborted) return local(opts?.signal);
    const id = randomUUID();
    const ctrl = new AbortController();
    const signal = opts?.signal
      ? AbortSignal.any([opts.signal, ctrl.signal])
      : ctrl.signal;
    const remote = new Promise<{ by: string; v: T }>((resolve) => {
      dialogs.set(id, (a) => {
        const { value, from } = a as { value: unknown; from: string };
        resolve({ by: from, v: value as T });
      });
    });
    send({ t: "ask", id, kind, title, message, options });
    try {
      const terminal = local(signal).then((v) => ({ by: "terminal", v }));
      terminal.catch(() => {}); // dismissed after a device answered; nobody awaits it then
      const winner = await Promise.race([terminal, remote]);
      if (winner.by !== "terminal") ctrl.abort();
      send({ t: "asked", id, answer: winner.v ?? null, by: winner.by });
      return winner.v;
    } catch (e) {
      send({ t: "asked", id, answer: null, by: "terminal" });
      throw e;
    } finally {
      dialogs.delete(id);
    }
  }

  // ── Pi events ──────────────────────────────────────────────────────────────────────────

  pi.on("session_start", (_e, c) => connect(c));
  pi.on("session_shutdown", () => {
    client?.close();
    client = undefined;
  });

  pi.on("agent_start", () => setState("working"));
  pi.on("agent_settled", () => setState(openDialogs ? "waiting" : "idle"));
  pi.on("ui_prompt_start", () => {
    openDialogs++;
    setState("waiting");
  });
  pi.on("ui_prompt_end", (_e, c) => {
    openDialogs = Math.max(0, openDialogs - 1);
    if (!openDialogs) setState(c.isIdle() ? "idle" : "working");
  });

  pi.on("message_end", (e) => {
    const message = e.message as PiMessage;
    let from: string | undefined;
    if (message.role === "user" && fromDevice.length) {
      const text = typeof message.content === "string" ? message.content : "";
      const i = fromDevice.findIndex(
        (p) => text === "" || text.includes(p.text),
      );
      if (i >= 0) from = fromDevice.splice(i, 1)[0].from;
    }
    for (const entry of toEntries(message, calls, from))
      send({ t: "entry", entry });
  });

  pi.on("message_update", (e) => {
    if (!watchers.length) return;
    const now = Date.now();
    if (now - lastDraft < DRAFT_EVERY_MS) return;
    lastDraft = now;
    const message = e.message as PiMessage;
    const text = Array.isArray(message.content)
      ? message.content
          .filter((b) => b.type === "text")
          .map((b) => b.text ?? "")
          .join("")
      : "";
    send({ t: "draft", text });
  });

  pi.on("tool_execution_start", (e) => {
    if (e.parentToolCallId) return;
    calls.set(e.toolCallId, {
      name: e.toolName,
      title: toolTitle(e.toolName, e.args),
    });
  });
  pi.on("tool_execution_update", (e) => {
    if (!watchers.length || e.parentToolCallId) return;
    const now = Date.now();
    if (now - lastTool < TOOL_EVERY_MS) return;
    lastTool = now;
    const partial = e.partialResult as PiMessage | undefined;
    const progress = Array.isArray(partial?.content)
      ? partial.content
          .filter((b) => b.type === "text")
          .map((b) => b.text ?? "")
          .join("")
      : "";
    send({
      t: "tool",
      id: e.toolCallId,
      name: e.toolName,
      title: toolTitle(e.toolName, e.args),
      progress: progress.slice(-4096),
    });
  });

  pi.on("input", (e) => {
    if (e.source !== "interactive") return;
    const now = Date.now();
    if (now - lastTyping < TYPING_EVERY_MS) return;
    lastTyping = now;
    send({ t: "typing" });
  });

  const sendInfo = (_e: unknown, c: ExtensionContext) => {
    send(info(c));
  };
  pi.on("session_info_changed", sendInfo);
  pi.on("model_select", sendInfo);
  pi.on("thinking_level_select", sendInfo);
  const resnapshot = (_e: unknown, c: ExtensionContext) => {
    for (const msg of snapshotMessages(snapshotEntries(c), state)) send(msg);
  };
  pi.on("session_compact", resnapshot);
  pi.on("session_tree", resnapshot);

  /** Pi's own dialogs, not the mirrored ones: /connect asks this terminal only. */
  function rawDialogs(c: ExtensionContext): Dialogs {
    const ui = c.ui as UI;
    const raw = ui[PATCHED] ?? ui;
    return {
      select: (title, options) => raw.select.call(ui, title, options),
      confirm: (title, message) => raw.confirm.call(ui, title, message),
      input: (title, placeholder) => raw.input.call(ui, title, placeholder),
      notify: (message, type) => ui.notify(message, type),
      setWidget: (key, lines) => ui.setWidget(key, lines),
      // A full-screen panel (the pairing link and its QR code), in Pi's terminal UI.
      panel:
        c.mode === "tui"
          ? (lines) => {
              let close = () => {};
              const done = ui.custom<void>((_tui, _theme, _keys, finish) => {
                close = () => finish();
                return {
                  render: (width: number) =>
                    lines(width).map((l) => truncateToWidth(l, width)),
                  handleInput: (data: string) => {
                    if (matchesKey(data, Key.escape) || data === "q") finish();
                  },
                  invalidate: () => {},
                };
              });
              return { close: () => close(), done };
            }
          : undefined,
      // The session list, full screen, in Pi's terminal UI only.
      list:
        c.mode === "tui"
          ? (open) =>
              ui.custom<ListChoice | undefined>((tui, theme, _keys, done) =>
                open({
                  height: () => tui.terminal.rows,
                  paint: theme,
                  redraw: () => tui.requestRender(),
                  done,
                }),
              )
          : undefined,
      // The full-screen watch view, in Pi's terminal UI only.
      watch:
        c.mode === "tui"
          ? (open) =>
              ui.custom<WatchAction>((tui, theme, _keys, done) =>
                open({
                  rows: () => tui.terminal.rows,
                  paint: theme,
                  // Replies as Pi renders its own: Markdown in the current theme.
                  markdown: (text, width) =>
                    new Markdown(text, 0, 0, getMarkdownTheme()).render(width),
                  redraw: () => tui.requestRender(),
                  done,
                }),
              )
          : undefined,
    };
  }

  let connectFlow: Connect | undefined;
  pi.registerCommand("connect", {
    description: "Your Pi sessions on every machine you own",
    handler: async (_args, c) => {
      if (!c.hasUI) return;
      connectFlow ??= new Connect(rawDialogs(c));
      await connectFlow.run();
    },
  });
}
