// /connect (docs/ux.md): set this machine up, pair it, and reach the others' sessions.

import {
  AdminError,
  call,
  NoDaemonError,
  type Reply,
  type Stream,
  stream,
} from "./admin.ts";
import { type Installed, install } from "./install.ts";
import { qrLines } from "./qr.ts";
import { type ListChoice, SessionsScreen } from "./sessions-screen.ts";
import { VERSION } from "./version.ts";
import {
  type Paint,
  type RenderMarkdown,
  type WatchAction,
  WatchScreen,
} from "./watch.ts";

/** The dialogs /connect uses: Pi's own, never the ones mirrored to devices. */
export interface Dialogs {
  select(title: string, options: string[]): Promise<string | undefined>;
  confirm(title: string, message: string): Promise<boolean>;
  input(title: string, placeholder?: string): Promise<string | undefined>;
  notify(message: string, type?: "info" | "warning" | "error"): void;
  setWidget(key: string, lines: string[] | undefined): void;
  /** A full-screen panel of lines (Pi's `ui.custom`) that Esc or `close` dismisses. */
  panel?(lines: (width: number) => string[]): {
    close(): void;
    done: Promise<void>;
  };
  /** The session list full screen (Pi's `ui.custom`), where the terminal has one. */
  list?(
    open: (env: ListEnv) => SessionsScreen,
  ): Promise<ListChoice | undefined>;
  /** A full-screen view (Pi's `ui.custom`), where the terminal has one. */
  watch?(open: (env: WatchEnv) => WatchScreen): Promise<WatchAction>;
}

/** What Pi gives the session list: its height, its theme, a redraw, and done. */
interface ListEnv {
  height: () => number;
  paint: Paint;
  redraw: () => void;
  done: (choice: ListChoice | undefined) => void;
}

/** What Pi gives a full-screen view: its height, its theme, a redraw, and done. */
interface WatchEnv {
  rows: () => number;
  paint: Paint;
  markdown?: RenderMarkdown;
  redraw: () => void;
  done: (action: WatchAction) => void;
}

export interface ConnectDeps {
  call: typeof call;
  stream: typeof stream;
  install: () => Promise<Installed>;
  env: NodeJS.ProcessEnv;
  /** This extension's version: a daemon of another version is reinstalled. */
  version: string;
}

const defaults: ConnectDeps = {
  call,
  stream,
  install: () => install(),
  env: process.env,
  version: VERSION,
};

const WIDGET = "pi-connect";
/** A public relay offered at setup; the person chooses, there is no default. */
export const SUGGESTED_RELAY = "wss://connect.yggdrasill.network";
export const OTHER_RELAY = "Another relay…";
export const OFFER = "Show a link to open on another machine";
export const JOIN = "Use a link from another machine";
export const SESSIONS = "Sessions on other machines";
export const PAIR = "Pair another machine";
export const STATUS = "Status";
export const PAIR_AGAIN =
  "pi-connect: the upgrade can't use this machine's old pairing. " +
  "Upgrade your other machines too, then pair them again.";
export const START = "Start a session on another machine";
export const REMOVE = "Remove a machine";
const OTHER_DIR = "Another directory…";
const SEND = "Send a prompt";
const STOP = "Stop what it's doing";
const RESUME = "Resume it";
/** Pi's thinking levels (pi --thinking). */
const THINKING = ["off", "minimal", "low", "medium", "high", "xhigh", "max"];
/** Lines of a remote session's transcript shown above the editor. */
/** Pi shows at most this many lines of an extension's widget (MAX_WIDGET_LINES). */
const WIDGET_LINES = 10;
const MAX_DRAFT_LINES = 4;
const MAX_TOOL_LINES = 2;

export class Connect {
  readonly ui: Dialogs;
  readonly deps: ConnectDeps;
  /** The full-screen link and QR code, while the other side hasn't joined. */
  linkPanel: { close(): void } | undefined;

  closeLinkPanel(): void {
    this.linkPanel?.close();
    this.linkPanel = undefined;
  }

  /** The pairing under way, so /connect doesn't start a second one. */
  pairing: Stream | undefined;

  constructor(ui: Dialogs, deps: Partial<ConnectDeps> = {}) {
    this.ui = ui;
    this.deps = { ...defaults, ...deps };
  }

  /** The whole command. Never throws: every failure is a notice with its fix. */
  async run(): Promise<void> {
    try {
      await this.flow();
    } catch (e) {
      const fix = e instanceof AdminError && e.fix ? ` ${e.fix}` : "";
      this.ui.notify(`pi-connect: ${(e as Error).message}.${fix}`, "error");
    }
  }

  async flow(): Promise<void> {
    let status = await this.status();
    if (!status) return;
    if (!status.relay) {
      status = await this.setUp(status);
      if (!status) return;
    }
    if (!status.in_fleet) {
      if (status.pair_again) this.ui.notify(PAIR_AGAIN, "warning");
      await this.pair();
      return;
    }
    const options = status.device
      ? [SESSIONS, START, PAIR, REMOVE, STATUS]
      : [PAIR, STATUS];
    const choice = await this.ui.select("pi-connect", options);
    if (choice === SESSIONS) await this.sessions();
    else if (choice === START) await this.start();
    else if (choice === REMOVE) await this.remove(status);
    else if (choice === PAIR) await this.pair();
    else if (choice === STATUS) this.showStatus(status);
  }

  /** The daemon's status, installing the daemon first if it isn't running. */
  async status(): Promise<Reply | undefined> {
    try {
      const status = await this.deps.call({ op: "status" });
      if (status.version === undefined || status.version === this.deps.version)
        return status;
      this.ui.setWidget(WIDGET, [
        `pi-connect: updating pi-connectd to ${this.deps.version}…`,
      ]);
      try {
        const installed = await this.deps.install();
        if (installed.warning)
          this.ui.notify(`pi-connect: ${installed.warning}`, "warning");
      } finally {
        this.ui.setWidget(WIDGET, undefined);
      }
      return await this.deps.call({ op: "status" });
    } catch (e) {
      if (!(e instanceof NoDaemonError)) throw e;
    }
    const ok = await this.ui.confirm(
      "Set up pi-connect on this machine?",
      "This installs pi-connectd, a small service that keeps this machine's Pi sessions " +
        "reachable from your other machines, end to end encrypted. It runs in the background.",
    );
    if (!ok) return undefined;
    this.ui.setWidget(WIDGET, ["pi-connect: installing pi-connectd…"]);
    try {
      const installed = await this.deps.install();
      if (installed.warning)
        this.ui.notify(`pi-connect: ${installed.warning}`, "warning");
    } finally {
      this.ui.setWidget(WIDGET, undefined);
    }
    return await this.deps.call({ op: "status" });
  }

  async setUp(status: Reply): Promise<Reply | undefined> {
    // The relay carries every message (as ciphertext), so the person picks it:
    // PI_CONNECT_RELAY, or a choice here. Every machine of a fleet uses the same one.
    const relay =
      this.deps.env.PI_CONNECT_RELAY?.trim() || (await this.chooseRelay());
    if (!relay) return undefined;
    const machine = String(status.machine);
    const device = await this.ui.confirm(
      `Will you use ${machine} to reach your other machines?`,
      "Yes for a computer you work at. No for a server: it only hosts sessions.",
    );
    await this.deps.call({ op: "setup", relay, device });
    return await this.deps.call({ op: "status" });
  }

  /** The relay's URL: the suggested public one, or one the person types. */
  private async chooseRelay(): Promise<string | undefined> {
    const picked = await this.ui.select(
      "Which relay should carry your sessions? It sees only ciphertext. Use the same one on every machine.",
      [SUGGESTED_RELAY, OTHER_RELAY],
    );
    if (picked !== OTHER_RELAY) return picked;
    const typed = (
      await this.ui.input("The relay's URL", "wss://relay.example.com")
    )?.trim();
    if (!typed) return undefined;
    if (!/^wss?:\/\/[^\s/]+/.test(typed)) {
      this.ui.notify(
        "pi-connect: a relay URL starts with wss://. Run /connect again to retry.",
        "warning",
      );
      return undefined;
    }
    return typed;
  }

  /** Start a pairing; it goes on in the background while the person reads the code. */
  async pair(): Promise<{ done: Promise<void> } | undefined> {
    if (this.pairing) {
      this.ui.notify("pi-connect: a pairing is already under way.", "warning");
      return undefined;
    }
    const how = await this.ui.select("Pair this machine with another one", [
      OFFER,
      JOIN,
    ]);
    if (!how) return undefined;
    const request: Reply = { op: "pair" };
    if (how === JOIN) {
      const link = (
        await this.ui.input("The link the other machine shows")
      )?.trim();
      if (!link) return undefined;
      request.link = link;
    }
    let s: Stream | undefined;
    s = await this.deps.stream(request, (msg) => {
      void this.onStep(msg, () => s);
    });
    this.pairing = s;
    // A handle, not the promise itself: awaiting pair() must not wait for the pairing.
    const done = s.done.then(() => {
      this.pairing = undefined;
      this.ui.setWidget(WIDGET, undefined);
    });
    return { done };
  }

  async onStep(msg: Reply, current: () => Stream | undefined): Promise<void> {
    const w = (lines: string[] | undefined) => this.ui.setWidget(WIDGET, lines);
    if (msg.ok === false) {
      w(undefined);
      this.ui.notify(
        `pi-connect: ${msg.error}. ${msg.fix ?? ""}`.trim(),
        "warning",
      );
      return;
    }
    switch (msg.step) {
      case "link": {
        const url = String(msg.url);
        w([
          "pi-connect: on the other machine, run /connect, choose",
          `"${JOIN}" and paste this link (valid 10 minutes):`,
          url,
        ]);
        // Full screen, the link as a QR code too: a phone scans it (ADR-004).
        if (this.ui.panel)
          this.linkPanel = this.ui.panel((width) => linkPanelLines(url, width));
        return;
      }
      case "waiting":
        w(["pi-connect: joining…"]);
        return;
      case "joined":
        this.closeLinkPanel();
        w([`pi-connect: ${msg.peer} is here, checking the code…`]);
        return;
      case "code": {
        const [me, peer] = (msg.names as string[]) ?? ["", ""];
        w(undefined);
        const same = await this.ui.confirm(
          "Same on both screens?",
          `${msg.emoji}\n${msg.words}\n${me} · ${peer}\n\n` +
            `${peer} shows the same, with the names the other way round.`,
        );
        current()?.send({ answer: same });
        return;
      }
      case "confirmed":
        w(["pi-connect: waiting for the other machine…"]);
        return;
      case "done":
        this.closeLinkPanel();
        w(undefined);
        this.ui.notify(`pi-connect: paired with ${msg.peer}.`, "info");
        return;
      case "failed":
        this.closeLinkPanel();
        w(undefined);
        this.ui.notify(
          `pi-connect: pairing failed: ${msg.error}. ${msg.fix ?? ""}`.trim(),
          "warning",
        );
        return;
      default:
        return;
    }
  }

  showStatus(status: Reply): void {
    const members = (status.members as string[] | undefined) ?? [];
    const lines = [
      `${status.machine} (${status.device ? "device" : "host"}), relay ${status.relay}`,
      status.connected ? "connected" : "offline: the relay can't be reached",
      `fleet: ${members.length ? members.join(", ") : "not paired yet"}`,
    ];
    this.ui.notify(
      `pi-connect: ${lines.join("\n")}`,
      status.connected ? "info" : "warning",
    );
  }

  /** Pick a session on another machine, read it, and act on it. */
  async sessions(): Promise<void> {
    if (this.ui.list && this.ui.watch) {
      await this.sessionsScreen();
      return;
    }
    const r = await this.deps.call({ op: "sessions" });
    const remote = (r.remote as Reply[]) ?? [];
    if (!remote.length) {
      this.ui.notify(
        "pi-connect: no sessions on your other machines right now.",
        "info",
      );
      return;
    }
    const labels = remote.map((s) => {
      if (s.online === false)
        return `${s.machine} · ${s.name} · ${offlineSince(s.heard_at)}`;
      const waiting = Number(s.waiting) ? " · needs you" : "";
      return `${s.machine} · ${s.name} · ${s.state}${waiting}`;
    });
    const picked = await this.ui.select(SESSIONS, labels);
    const target = remote[labels.indexOf(picked ?? "")];
    if (!target) return;
    await this.openSession(target);
  }

  /** Every session full screen and live; Enter watches one, then the list comes back. */
  async sessionsScreen(): Promise<void> {
    const list = this.ui.list;
    if (!list) return;
    let rows: Reply[] = [];
    let screen: SessionsScreen | undefined;
    let ready: () => void = () => {};
    const first = new Promise<void>((r) => {
      ready = r;
    });
    const following = await this.deps.stream({ op: "follow" }, (msg) => {
      if (msg.ok === false) {
        this.ui.notify(
          `pi-connect: ${msg.error}. ${msg.fix ?? ""}`.trim(),
          "warning",
        );
        ready();
        return;
      }
      if (msg.t === "sessions") {
        rows = (msg.remote as Reply[]) ?? [];
        screen?.update();
        ready();
      }
    });
    await Promise.race([first, following.done]);
    try {
      for (;;) {
        const choice = await list((env) => {
          screen = new SessionsScreen({ rows: () => rows, ...env });
          return screen;
        });
        screen = undefined;
        if (!choice) return;
        if ("start" in choice) await this.start();
        else await this.openSession(choice.session);
      }
    } finally {
      following.close();
    }
  }

  /** One session on another machine: full screen where Pi has it, else a menu. */
  async openSession(target: Reply): Promise<void> {
    // Watch it while it's on screen: the host streams its draft and tool progress.
    const live = new LiveView(`${target.machine} · ${target.name}`);
    let screen: WatchScreen | undefined;
    const full = this.ui.watch !== undefined;
    const render = () => {
      if (full) screen?.update();
      else this.ui.setWidget(WIDGET, live.lines());
    };
    let ready: () => void = () => {};
    const first = new Promise<void>((r) => {
      ready = r;
    });
    const watching = await this.deps.stream(
      { op: "watch", group: target.group, session: target.session },
      (msg) => {
        if (msg.ok === false) {
          ready();
          return;
        }
        live.apply(msg);
        render();
        if (msg.t === "state") ready();
      },
    );
    await Promise.race([first, watching.done]);
    if (full) {
      try {
        await this.watchScreen(target, live, (s) => {
          screen = s;
        });
      } finally {
        watching.close();
      }
      return;
    }
    const asks = live.openAsks();
    try {
      const ended = target.state === "ended";
      const actions = ended
        ? [RESUME]
        : [...asks.map((a) => `Answer: ${a.title || a.kind}`), SEND, STOP];
      const action = await this.ui.select(
        `${target.machine} · ${target.name}`,
        actions,
      );
      const send = (msg: Reply) =>
        this.deps.call({
          op: "send",
          group: target.group,
          msg: { ...msg, session: target.session },
        });
      if (action === RESUME) {
        this.ui.setWidget(WIDGET, [
          `pi-connect: reopening ${target.name} on ${target.machine}…`,
        ]);
        await this.deps.call({
          op: "resume",
          group: target.group,
          session: target.session,
        });
        this.ui.notify(
          `pi-connect: ${target.name} is running again on ${target.machine}.`,
          "info",
        );
      } else if (action === SEND) {
        const text = (await this.ui.input(`Prompt for ${target.name}`))?.trim();
        if (text) {
          await send({ t: "prompt", text });
          this.ui.notify(
            `pi-connect: sent to ${target.machine} · ${target.name}.`,
            "info",
          );
        }
      } else if (action === STOP) {
        await send({ t: "abort" });
      } else if (action) {
        const ask = asks[actions.indexOf(action)];
        const value = await this.answer(ask);
        if (value !== undefined) await send({ t: "answer", id: ask.id, value });
      }
    } finally {
      watching.close();
      this.ui.setWidget(WIDGET, undefined);
    }
  }

  /** The session full screen, until the person closes it; each action returns to it. */
  async watchScreen(
    target: Reply,
    live: LiveView,
    attach: (screen: WatchScreen | undefined) => void,
  ): Promise<void> {
    const watch = this.ui.watch;
    if (!watch) return;
    let state = String(target.state ?? "idle");
    const send = (msg: Reply) =>
      this.deps.call({
        op: "send",
        group: target.group,
        msg: { ...msg, session: target.session },
      });
    for (;;) {
      const action = await watch((env) => {
        const screen = new WatchScreen({
          live,
          state: () => live.state ?? state,
          // A prompt goes from the screen itself: it stays open and live.
          send: (text) => {
            send({ t: "prompt", text }).catch((e: Error) =>
              this.ui.notify(
                `pi-connect: the prompt didn't go: ${e.message}`,
                "error",
              ),
            );
          },
          ...env,
        });
        attach(screen);
        return screen;
      });
      attach(undefined);
      if (action === "close") return;
      if (action === "prompt") {
        const text = (await this.ui.input(`Prompt for ${target.name}`))?.trim();
        if (text) await send({ t: "prompt", text });
      } else if (action === "stop") {
        await send({ t: "abort" });
      } else if (action === "answer") {
        const asks = live.openAsks();
        const titles = asks.map((a) => String(a.title || a.kind));
        const ask =
          asks.length === 1
            ? asks[0]
            : asks[
                titles.indexOf(
                  (await this.ui.select("Answer which?", titles)) ?? "",
                )
              ];
        const value = ask ? await this.answer(ask) : undefined;
        if (ask && value !== undefined)
          await send({ t: "answer", id: ask.id, value });
      } else if (action === "rename") {
        const name = (
          await this.ui.input(
            `New name for ${target.name}`,
            String(target.name),
          )
        )?.trim();
        if (name) {
          await send({ t: "rename", name });
          target.name = name;
          live.title = `${target.machine} · ${name}`;
        }
      } else if (action === "model") {
        await this.chooseModel(target, live, send);
      } else if (action === "compact") {
        const sure = await this.ui.confirm(
          `Compact ${target.name}?`,
          "Pi summarises the conversation so far to free context, as /compact does there.",
        );
        if (sure) await send({ t: "compact" });
      } else if (action === "resume") {
        await this.deps.call({
          op: "resume",
          group: target.group,
          session: target.session,
        });
        state = "idle";
        live.state = undefined;
        this.ui.notify(
          `pi-connect: ${target.name} is running again on ${target.machine}.`,
          "info",
        );
      }
    }
  }

  /** A model from those Pi can use on that machine, then a thinking level. */
  async chooseModel(
    target: Reply,
    live: LiveView,
    send: (msg: Reply) => Promise<Reply>,
  ): Promise<void> {
    const models =
      ((await this.deps.call({ op: "models", group: target.group }))
        .models as Reply[]) ?? [];
    if (!models.length) {
      this.ui.notify(
        `pi-connect: ${target.machine} hasn't said which models it has; a Pi started there since its daemon did will.`,
        "info",
      );
      return;
    }
    const current = live.model ?? String(target.model ?? "");
    const labels = models.map(
      (m) => `${m.id === current ? "● " : "  "}${m.name}  ${m.id}`,
    );
    const picked =
      models[
        labels.indexOf(
          (await this.ui.select(`Model for ${target.name}`, labels)) ?? "",
        )
      ];
    if (!picked) return;
    let thinking: string | undefined;
    if (picked.reasoning) {
      const now = live.thinking ?? String(target.thinking ?? "");
      const levels = THINKING.map((l) => (l === now ? `● ${l}` : `  ${l}`));
      const chosen = await this.ui.select("Thinking", levels);
      if (!chosen) return;
      thinking = chosen.slice(2);
    }
    await send({
      t: "model",
      model: picked.id,
      ...(thinking ? { thinking } : {}),
    });
    live.model = String(picked.id);
    if (thinking) live.thinking = thinking;
  }

  /** Start Pi on another machine, in one of its recent directories or another. */
  async start(): Promise<void> {
    const hosts =
      ((await this.deps.call({ op: "hosts" })).hosts as Reply[]) ?? [];
    if (!hosts.length) {
      this.ui.notify(
        "pi-connect: no other machines in your fleet yet.",
        "info",
      );
      return;
    }
    const names = hosts.map((h) => String(h.name));
    const host =
      hosts[names.indexOf((await this.ui.select("Start Pi on", names)) ?? "")];
    if (!host) return;
    const dirs = (host.dirs as string[]) ?? [];
    let cwd = dirs.length
      ? await this.ui.select(`Directory on ${host.name}`, [...dirs, OTHER_DIR])
      : OTHER_DIR;
    if (cwd === OTHER_DIR)
      cwd = (
        await this.ui.input(`Directory on ${host.name}`, "/home/you/project")
      )?.trim();
    if (!cwd) return;
    const prompt = (await this.ui.input("First prompt (optional)"))?.trim();
    this.ui.setWidget(WIDGET, [
      `pi-connect: starting Pi on ${host.name} in ${cwd}…`,
    ]);
    try {
      await this.deps.call({
        op: "new_session",
        group: host.group,
        cwd,
        ...(prompt ? { prompt } : {}),
      });
    } finally {
      this.ui.setWidget(WIDGET, undefined);
    }
    this.ui.notify(
      `pi-connect: Pi started on ${host.name} in ${cwd}. It shows under ${SESSIONS} in a moment.`,
      "info",
    );
  }

  /** Take a machine out of the fleet: "I lost my phone" is one action (ux.md). */
  async remove(status: Reply): Promise<void> {
    const members = (status.members as string[] | undefined) ?? [];
    if (!members.length) {
      this.ui.notify("pi-connect: no other machines in your fleet.", "info");
      return;
    }
    const name = await this.ui.select(REMOVE, members);
    if (!name) return;
    const sure = await this.ui.confirm(
      `Remove ${name}?`,
      `${name} stops seeing your sessions, and you stop seeing its. To add it back, pair it again.`,
    );
    if (!sure) return;
    try {
      await this.deps.call({ op: "remove", name });
    } catch (e) {
      // The machine that paired the others owns the groups, and AgentConnect lets
      // nobody remove an owner: the rest of the fleet moves without it (ADR-005).
      if (!(e instanceof AdminError) || !e.message.includes("owns")) throw e;
      const move = await this.ui.confirm(
        `Move your fleet without ${name}?`,
        `${name} owns your fleet's groups, so it can't simply be removed. Every other ` +
          `machine moves to new groups without it, each as it comes online.`,
      );
      if (!move) return;
      await this.deps.call({ op: "remove", name, move: true });
      this.ui.notify(
        `pi-connect: moving your fleet without ${name}. Each machine follows as it comes online.`,
        "info",
      );
      return;
    }
    this.ui.notify(`pi-connect: removed ${name} from your fleet.`, "info");
  }

  async answer(ask: Reply): Promise<unknown> {
    const title = String(ask.title || "Answer");
    if (ask.kind === "confirm")
      return await this.ui.confirm(title, String(ask.message ?? ""));
    if (ask.kind === "select")
      return await this.ui.select(title, (ask.options as string[]) ?? []);
    return await this.ui.input(title, String(ask.message ?? ""));
  }
}

/** The pairing link full screen: its QR code, then the link itself, wrapped. */
export function linkPanelLines(url: string, width: number): string[] {
  const text = (s: string) => {
    const out: string[] = [];
    for (let i = 0; i < s.length; i += Math.max(10, width))
      out.push(s.slice(i, i + width));
    return out;
  };
  let qr: string[] = [];
  try {
    qr = qrLines(url);
  } catch {
    // too long for a QR code here: the link alone
  }
  return [
    "pi-connect: pair a machine",
    "",
    ...qr,
    "",
    `On the other machine: /connect → "${JOIN}", and paste this link (valid 10 minutes):`,
    ...text(url),
    "",
    "Esc hides this; the pairing goes on, and the code shows when the other side joins.",
  ];
}

/** "offline since 14:02" (today), "offline since 28 Nov", or "offline" if never heard. */
export function offlineSince(heardAt: unknown, now = new Date()): string {
  if (typeof heardAt !== "number") return "offline";
  const at = new Date(heardAt * 1000);
  const today = at.toDateString() === now.toDateString();
  const when = today
    ? at.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
    : at.toLocaleDateString([], { day: "numeric", month: "short" });
  return `offline since ${when}`;
}

/** A session on another machine as it is now: its journal, questions and live output. */
export class LiveView {
  title: string;
  entries: Reply[] = [];
  asks = new Map<string, Reply>();
  draft: Reply | undefined;
  tools = new Map<string, Reply>();
  /** The session's state, model and thinking as its host last said (`session`). */
  state: string | undefined;
  model: string | undefined;
  thinking: string | undefined;

  constructor(title: string) {
    this.title = title;
  }

  apply(msg: Reply): void {
    switch (msg.t) {
      case "state":
        this.merge((msg.entries as Reply[]) ?? []);
        for (const a of (msg.asks as Reply[]) ?? [])
          this.asks.set(String(a.id), a);
        this.draft = (msg.draft as Reply | null) ?? undefined;
        for (const t of (msg.tools as Reply[]) ?? [])
          this.tools.set(String(t.id), t);
        return;
      case "entries":
      case "history":
        // Finished entries end the draft and the running tools, but only when they
        // are new: the host's batch repeats what the live stream already sent.
        if (this.merge((msg.entries as Reply[]) ?? []) && msg.t === "entries") {
          this.draft = undefined;
          this.tools.clear();
        }
        return;
      case "ask":
        this.asks.set(String(msg.id), msg);
        return;
      case "asked":
        this.asks.delete(String(msg.id));
        return;
      case "draft":
        this.draft = msg;
        return;
      case "session":
        if (typeof msg.state === "string") this.state = msg.state;
        if (typeof msg.model === "string") this.model = msg.model;
        if (typeof msg.thinking === "string") this.thinking = msg.thinking;
        return;
      case "tool":
        this.tools.set(String(msg.id), msg);
        return;
      default:
        return;
    }
  }

  /** Adds the entries not yet held; true when there were any. */
  private merge(entries: Reply[]): boolean {
    const seen = new Set(this.entries.map((e) => e.seq));
    const fresh = entries.filter((e) => !seen.has(e.seq));
    this.entries.push(...fresh);
    this.entries.sort((a, b) => Number(a.seq) - Number(b.seq));
    return fresh.length > 0;
  }

  openAsks(): Reply[] {
    return [...this.asks.values()];
  }

  /** What fits Pi's widget (WIDGET_LINES): the title, the live part (the reply
   *  being written, running tools) always, and the latest entries in what is left. */
  lines(): string[] {
    const live: string[] = [];
    for (const t of [...this.tools.values()].slice(-MAX_TOOL_LINES)) {
      const last =
        String(t.progress ?? "")
          .trimEnd()
          .split("\n")
          .at(-1) ?? "";
      live.push(`  ⋯ ${t.name} ${oneLine(t.title)}: ${oneLine(last)}`);
    }
    if (this.draft?.text) {
      const text = String(this.draft.text)
        .trimEnd()
        .split("\n")
        .filter((l) => l.trim());
      const shown = text
        .slice(-MAX_DRAFT_LINES)
        .map((l) => `    ${oneLine(l)}`);
      live.push("  pi is writing:", ...shown);
    }
    const room = Math.max(0, WIDGET_LINES - 1 - live.length);
    const entries = room ? this.entries.slice(-room).map(entryLine) : [];
    return [`pi-connect: ${this.title}`, ...entries, ...live];
  }
}

const oneLine = (s: unknown) =>
  String(s ?? "")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 110);

function entryLine(e: Reply): string {
  const text = (s: unknown) =>
    String(s ?? "")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 110);
  if (e.kind === "tool")
    return `  ${e.ok === false ? "✗" : "✓"} ${e.name} ${text(e.title)}`;
  const who =
    e.kind === "user"
      ? e.from
        ? `${e.from}`
        : "you"
      : e.kind === "assistant"
        ? "pi"
        : "·";
  return `  ${who}: ${text(e.text)}`;
}
