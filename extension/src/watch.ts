// The watch screen: a session on another machine, full screen and live (docs/ux.md).
//
// It looks like Pi's own transcript: replies rendered as Markdown in Pi's theme, the
// person's messages and tools in Pi's colours. It follows new output, the reply being
// written included, unless the person scrolled up. Keys act on the session; the screen
// closes with the action, and /connect reopens it on the same live view afterwards.

import {
  Key,
  matchesKey,
  truncateToWidth,
  visibleWidth,
  wrapTextWithAnsi,
} from "@earendil-works/pi-tui";
import type { LiveView } from "./connect.ts";

export type WatchAction =
  | "close"
  | "prompt"
  | "stop"
  | "answer"
  | "resume"
  | "rename"
  | "compact"
  | "model";

/** The parts of Pi's theme the screen uses. */
export interface Paint {
  fg(color: string, text: string): string;
  bg?(color: string, text: string): string;
  bold?(text: string): string;
}

/** Markdown as terminal lines of at most `width` columns (Pi's own renderer). */
export type RenderMarkdown = (text: string, width: number) => readonly string[];

/** Lines kept free: the screen's title and keys, and Pi's own footer below it. */
const CHROME = 6;
/** Entries rendered at most: older ones stay in the journal, not on screen. */
const MAX_ENTRIES = 300;
/** Lines of a running tool's output shown. */
const TOOL_TAIL = 3;

/** Text wrapped, for a terminal without Pi's Markdown renderer (tests, RPC). */
const plainMarkdown: RenderMarkdown = (text, width) =>
  text.split("\n").flatMap((l) => (l ? wrapTextWithAnsi(l, width) : [""]));

export class WatchScreen {
  /** How many lines up from the end the view is; 0 follows the output. */
  private offset = 0;
  /** The body's length when last drawn, to hold a scrolled-up view still. */
  private drawn: { width: number; length: number } | undefined;
  private cache: { width: number; lines: string[] } | undefined;
  /** Rendered entries, by seq: Markdown is too slow to redo on every update. */
  private rendered = new Map<number, { width: number; lines: string[] }>();

  private readonly live: LiveView;
  private readonly state: () => string;
  private readonly rows: () => number;
  private readonly paint: Paint;
  private readonly markdown: RenderMarkdown;
  private readonly redraw: () => void;
  private readonly done: (action: WatchAction) => void;
  /** Sends a prompt without leaving the screen; without it, p closes the screen. */
  private readonly send: ((text: string) => void) | undefined;
  /** The prompt being written, when there is one. */
  private composing: string | undefined;

  constructor(opts: {
    live: LiveView;
    state: () => string;
    rows: () => number;
    paint: Paint;
    markdown?: RenderMarkdown;
    redraw: () => void;
    done: (action: WatchAction) => void;
    send?: (text: string) => void;
  }) {
    this.live = opts.live;
    this.state = opts.state;
    this.rows = opts.rows;
    this.paint = opts.paint;
    this.markdown = opts.markdown ?? plainMarkdown;
    this.redraw = opts.redraw;
    this.done = opts.done;
    this.send = opts.send;
  }

  /** The live view changed: draw again. */
  update(): void {
    this.cache = undefined;
    this.redraw();
  }

  /** The theme changed: everything is drawn again. */
  invalidate(): void {
    this.cache = undefined;
    this.rendered.clear();
  }

  private bold(text: string): string {
    return this.paint.bold ? this.paint.bold(text) : text;
  }

  /** A person's message the way Pi shows one: its own colours across the width. */
  private userLines(who: string, text: string, width: number): string[] {
    const p = this.paint;
    const inner = Math.max(10, width - 2);
    const lines = [p.fg("accent", this.bold(`› ${who}`))];
    for (const raw of text.split("\n")) {
      for (const l of raw ? wrapTextWithAnsi(raw, inner) : [""]) {
        const padded = ` ${l}${" ".repeat(Math.max(0, inner - visibleWidth(l)))} `;
        const coloured = p.fg("userMessageText", padded);
        lines.push(p.bg ? p.bg("userMessageBg", coloured) : coloured);
      }
    }
    return lines;
  }

  private entryLines(e: Record<string, unknown>, width: number): string[] {
    const p = this.paint;
    if (e.kind === "user") {
      return [
        "",
        ...this.userLines(
          e.from ? String(e.from) : "you",
          String(e.text ?? ""),
          width,
        ),
      ];
    }
    if (e.kind === "assistant") {
      const out = e.text ? ["", ...this.markdown(String(e.text), width)] : [];
      if (e.error)
        out.push(...wrapTextWithAnsi(p.fg("error", `✗ ${e.error}`), width));
      return out;
    }
    if (e.kind === "tool") {
      const mark = e.ok === false ? p.fg("error", "✗") : p.fg("success", "✓");
      const line = `${mark} ${p.fg("toolTitle", String(e.name))} ${p.fg("muted", String(e.title ?? ""))}`;
      return [truncateToWidth(line, width)];
    }
    return e.text ? wrapTextWithAnsi(p.fg("muted", String(e.text)), width) : [];
  }

  private body(width: number): string[] {
    const p = this.paint;
    const out: string[] = [];
    for (const e of this.live.entries.slice(-MAX_ENTRIES)) {
      const seq = Number(e.seq);
      let r = this.rendered.get(seq);
      if (!r || r.width !== width) {
        r = { width, lines: this.entryLines(e, width) };
        this.rendered.set(seq, r);
      }
      out.push(...r.lines);
    }
    for (const t of this.live.tools.values()) {
      const head = `${p.fg("warning", "⋯")} ${p.fg("toolTitle", String(t.name))} ${p.fg("muted", String(t.title ?? ""))}`;
      out.push(truncateToWidth(head, width));
      const tail = String(t.progress ?? "")
        .trimEnd()
        .split("\n")
        .slice(-TOOL_TAIL);
      for (const l of tail)
        if (l) out.push(truncateToWidth(p.fg("toolOutput", `  ${l}`), width));
    }
    if (this.live.draft?.text)
      out.push("", ...this.markdown(String(this.live.draft.text), width));
    for (const a of this.live.openAsks()) {
      out.push(
        "",
        p.fg("warning", this.bold(`? ${a.title || a.kind}`)) +
          p.fg("muted", "  (a to answer)"),
      );
    }
    return out;
  }

  render(width: number): string[] {
    if (this.cache?.width === width) return this.cache.lines;
    const p = this.paint;
    const writing = this.composing !== undefined;
    const height = Math.max(3, this.rows() - CHROME - (writing ? 1 : 0));
    const body = this.body(width);
    // Scrolled up, the view stays on the same text while output arrives below.
    if (this.offset && this.drawn?.width === width)
      this.offset = Math.max(0, this.offset + body.length - this.drawn.length);
    this.drawn = { width, length: body.length };
    const end = Math.max(0, body.length - this.offset);
    const view = body.slice(Math.max(0, end - height), end);
    const state = this.state();
    const scroll = "↑↓ j k · u d page · g G top/end";
    const keys =
      state === "ended"
        ? `r resume · n rename · ${scroll} · esc close`
        : `p prompt · ${this.live.openAsks().length ? "a answer · " : ""}s stop · m model · n rename · c compact · ${scroll} · esc close`;
    const follow = this.offset
      ? p.fg("muted", ` · ${this.offset} lines up (G follows)`)
      : "";
    const stateColour =
      state === "working"
        ? "success"
        : state === "waiting"
          ? "warning"
          : "muted";
    // The keys go at the top: Pi keeps its footer below the screen, so the bottom
    // is the first thing a short terminal cuts.
    const title = `${p.fg("accent", this.bold(`⇄ ${this.live.title}`))} ${p.fg(stateColour, state)}${follow}`;
    // A prompt being written sits under the keys, where a short terminal keeps it.
    const prompt = writing
      ? [
          truncateToWidth(
            `${p.fg("accent", "› ")}${(this.composing ?? "").slice(-(width - 4))}${p.fg("accent", "▏")}`,
            width,
          ),
        ]
      : [];
    const hint = writing
      ? "enter send · esc drop · the session keeps streaming below"
      : keys;
    const lines = [
      truncateToWidth(title, width),
      truncateToWidth(p.fg("dim", hint), width),
      ...prompt,
      ...view.map((l) => truncateToWidth(l, width)),
    ];
    this.cache = { width, lines };
    return lines;
  }

  handleInput(data: string): void {
    if (this.composing !== undefined) {
      this.compose(data);
      return;
    }
    if (data === "p" && this.send && this.state() !== "ended") {
      this.composing = ""; // type here; the session keeps streaming above
      this.update();
      return;
    }
    const page = Math.max(1, this.rows() - CHROME - 1);
    const action = this.action(data, this.state() === "ended");
    if (action) {
      this.done(action);
      return;
    }
    // Pi's full-screen mode keeps PgUp/PgDn for its own transcript, so paging has
    // letter keys too.
    if (matchesKey(data, Key.up) || data === "k") this.offset += 1;
    else if (matchesKey(data, Key.down) || data === "j") this.offset -= 1;
    else if (matchesKey(data, Key.pageUp) || data === "u" || data === "b")
      this.offset += page;
    else if (matchesKey(data, Key.pageDown) || data === "d" || data === " ")
      this.offset -= page;
    else if (matchesKey(data, Key.home) || data === "g")
      this.offset = Number.MAX_SAFE_INTEGER;
    else if (matchesKey(data, Key.end) || data === "G") this.offset = 0;
    else return;
    this.offset = Math.max(0, Math.min(this.offset, this.maxOffset()));
    this.update();
  }

  /** A key while writing a prompt: Enter sends it, Esc drops it. */
  private compose(data: string): void {
    const text = this.composing ?? "";
    if (matchesKey(data, Key.escape)) {
      this.composing = undefined;
    } else if (matchesKey(data, Key.enter)) {
      if (text.trim()) this.send?.(text.trim());
      this.composing = undefined;
    } else if (matchesKey(data, Key.backspace)) {
      this.composing = [...text].slice(0, -1).join("");
    } else if (printable(data)) {
      this.composing = text + data;
    } else {
      return;
    }
    this.update();
  }

  /** The action a key asks for, if it applies to this session now. */
  private action(data: string, ended: boolean): WatchAction | undefined {
    if (matchesKey(data, Key.escape) || data === "q") return "close";
    if (data === "p" && !ended) return "prompt";
    if (data === "s" && !ended) return "stop";
    if (data === "a" && this.live.openAsks().length) return "answer";
    if (data === "r" && ended) return "resume";
    if (data === "n") return "rename";
    if (data === "c" && !ended) return "compact";
    if (data === "m" && !ended) return "model";
    return undefined;
  }

  private maxOffset(): number {
    const width = this.cache?.width ?? 80;
    return Math.max(
      0,
      this.body(width).length - Math.max(3, this.rows() - CHROME),
    );
  }
}

/** Typed text, not a key: no control characters (pasted text arrives as one string). */
function printable(data: string): boolean {
  if (!data) return false;
  for (const ch of data) {
    const code = ch.codePointAt(0) ?? 0;
    if (code < 0x20 || code === 0x7f) return false;
  }
  return true;
}
