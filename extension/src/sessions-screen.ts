// Every session on every machine, full screen and live (docs/ux.md "The session list").
//
// What needs you first, then what works, then the rest; an offline machine's sessions
// last. Enter watches one; the list comes back when that screen closes.

import { Key, matchesKey, truncateToWidth } from "@earendil-works/pi-tui";
import type { Reply } from "./admin.ts";
import type { Paint } from "./watch.ts";

export type ListChoice = { session: Reply } | { start: true };

/** Lines kept free: the title and keys, and Pi's own footer below. */
const CHROME = 6;

const ORDER: Record<string, number> = {
  waiting: 0,
  working: 1,
  idle: 2,
  ended: 3,
};

/** The list as the screen shows it: needs you, working, idle, ended; offline last. */
export function ordered(rows: Reply[]): Reply[] {
  const rank = (s: Reply) =>
    s.online === false
      ? 9
      : Number(s.waiting)
        ? -1
        : (ORDER[String(s.state)] ?? 5);
  return [...rows].sort(
    (a, b) =>
      rank(a) - rank(b) || Number(b.last_at ?? 0) - Number(a.last_at ?? 0),
  );
}

/** "now", "5 min", "3 h", "2 d" since `at` (seconds since the epoch). */
export function age(at: unknown, now = Date.now() / 1000): string {
  if (typeof at !== "number") return "";
  const secs = Math.max(0, now - at);
  if (secs < 60) return "now";
  if (secs < 3600) return `${Math.floor(secs / 60)} min`;
  if (secs < 86_400) return `${Math.floor(secs / 3600)} h`;
  return `${Math.floor(secs / 86_400)} d`;
}

export class SessionsScreen {
  private selected = 0;
  /** The highlighted session, so a re-sorted list keeps it under the cursor. */
  private chosen: string | undefined;
  private cache: { width: number; lines: string[] } | undefined;
  private readonly rows: () => Reply[];
  private readonly height: () => number;
  private readonly paint: Paint;
  private readonly redraw: () => void;
  private readonly done: (choice: ListChoice | undefined) => void;

  constructor(opts: {
    rows: () => Reply[];
    height: () => number;
    paint: Paint;
    redraw: () => void;
    done: (choice: ListChoice | undefined) => void;
  }) {
    this.rows = opts.rows;
    this.height = opts.height;
    this.paint = opts.paint;
    this.redraw = opts.redraw;
    this.done = opts.done;
  }

  /** The list changed: draw again. */
  update(): void {
    this.cache = undefined;
    this.redraw();
  }

  invalidate(): void {
    this.cache = undefined;
  }

  private line(s: Reply, chosen: boolean, width: number): string {
    const p = this.paint;
    let mark: string;
    let state: string;
    if (s.online === false) {
      mark = p.fg("muted", "⨯");
      state = p.fg("muted", "offline");
    } else if (Number(s.waiting)) {
      mark = p.fg("warning", "●");
      state = p.fg("warning", "needs you");
    } else if (s.state === "working") {
      mark = p.fg("success", "◐");
      state = p.fg("success", "working");
    } else if (s.state === "ended") {
      mark = p.fg("muted", "─");
      state = p.fg("muted", "ended");
    } else {
      mark = p.fg("muted", "○");
      state = "idle";
    }
    const cwd = String(s.cwd ?? "").replace(
      /^\/home\/[^/]+|^\/Users\/[^/]+/,
      "~",
    );
    const cells = [
      `${chosen ? p.fg("accent", "›") : " "} ${mark} ${pad(state, 9)}`,
      pad(String(s.name ?? ""), 24),
      pad(String(s.machine ?? ""), 10),
      pad(cwd, 28),
      p.fg("muted", age(s.last_at)),
    ];
    return truncateToWidth(cells.join("  "), width);
  }

  /** The list in order, with the cursor moved to where the chosen session went. */
  private list(): Reply[] {
    const rows = ordered(this.rows());
    const at = rows.findIndex((s) => key(s) === this.chosen);
    if (at >= 0) this.selected = at;
    this.selected = Math.min(this.selected, Math.max(0, rows.length - 1));
    this.chosen = rows[this.selected] ? key(rows[this.selected]) : undefined;
    return rows;
  }

  render(width: number): string[] {
    if (this.cache?.width === width) return this.cache.lines;
    const p = this.paint;
    const rows = this.list();
    const machines = new Set(rows.map((s) => s.machine)).size;
    const room = Math.max(3, this.height() - CHROME);
    const start = Math.max(
      0,
      Math.min(this.selected - Math.floor(room / 2), rows.length - room),
    );
    const lines = [
      truncateToWidth(
        `${p.fg("accent", "⇄ Your sessions")} ${p.fg("muted", `· ${rows.length} on ${machines} machine${machines === 1 ? "" : "s"}`)}`,
        width,
      ),
      truncateToWidth(
        p.fg("dim", "enter watch · ↑↓ j k move · n new session · esc close"),
        width,
      ),
      "",
      ...(rows.length
        ? rows
            .slice(start, start + room)
            .map((s, i) => this.line(s, start + i === this.selected, width))
        : [
            p.fg(
              "muted",
              "  No sessions on your other machines yet: n starts one.",
            ),
          ]),
    ];
    this.cache = { width, lines };
    return lines;
  }

  handleInput(data: string): void {
    const rows = this.list();
    if (matchesKey(data, Key.escape) || data === "q") {
      this.done(undefined);
      return;
    }
    if (matchesKey(data, Key.enter) && rows[this.selected]) {
      this.done({ session: rows[this.selected] });
      return;
    }
    if (data === "n") {
      this.done({ start: true });
      return;
    }
    if (matchesKey(data, Key.up) || data === "k")
      this.selected = Math.max(0, this.selected - 1);
    else if (matchesKey(data, Key.down) || data === "j")
      this.selected = Math.min(rows.length - 1, this.selected + 1);
    else return;
    this.chosen = rows[this.selected] ? key(rows[this.selected]) : undefined;
    this.update();
  }
}

function key(s: Reply): string {
  return `${s.group}/${s.session}`;
}

function pad(text: string, width: number): string {
  return truncateToWidth(text, width, "…", true);
}
