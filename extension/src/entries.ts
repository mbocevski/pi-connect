// Pi's messages as journal entries (docs/protocol.md, "Entries").
//
// One function serves both the live path (message_end) and the snapshot (the session's branch),
// so an entry always gets the same key and the daemon never journals it twice.

export const TOOL_OUTPUT_TAIL = 16 * 1024;

export type Entry = {
  key: string;
  kind: "user" | "assistant" | "tool" | "notice";
  at: number;
  text?: string;
  from?: string;
  name?: string;
  title?: string;
  ok?: boolean;
  output?: string;
  /** An assistant turn that failed: what Pi said went wrong. */
  error?: string;
};

type Block = {
  type: string;
  text?: string;
  id?: string;
  name?: string;
  arguments?: Record<string, unknown>;
};
export type PiMessage = {
  role: string;
  content?: string | Block[];
  timestamp?: number;
  toolCallId?: string;
  toolName?: string;
  isError?: boolean;
  stopReason?: string;
  errorMessage?: string;
};

/** Tool calls seen in assistant messages, so a tool result can show what was run. */
export type ToolCalls = Map<string, { name: string; title: string }>;

function textOf(content: PiMessage["content"]): string {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .filter((b) => b.type === "text" && typeof b.text === "string")
    .map((b) => b.text)
    .join("");
}

/** One line saying what a tool call does: its command, path, pattern or query. */
export function toolTitle(
  name: string,
  args: Record<string, unknown> | undefined,
): string {
  if (args) {
    for (const key of [
      "command",
      "path",
      "file_path",
      "pattern",
      "query",
      "url",
      "description",
      "prompt",
    ]) {
      const value = args[key];
      if (typeof value === "string" && value)
        return value.split("\n")[0].slice(0, 200);
    }
  }
  return name;
}

function at(message: PiMessage): number {
  return Math.floor((message.timestamp ?? Date.now()) / 1000);
}

export function toEntries(
  message: PiMessage,
  calls: ToolCalls,
  from?: string,
): Entry[] {
  const ts = message.timestamp ?? 0;
  switch (message.role) {
    case "user": {
      const entry: Entry = {
        key: `u-${ts}`,
        kind: "user",
        at: at(message),
        text: textOf(message.content),
      };
      if (from) entry.from = from;
      return [entry];
    }
    case "assistant": {
      if (Array.isArray(message.content)) {
        for (const block of message.content) {
          if (block.type === "toolCall" && block.id && block.name) {
            calls.set(block.id, {
              name: block.name,
              title: toolTitle(block.name, block.arguments),
            });
          }
        }
      }
      const text = textOf(message.content);
      if (message.stopReason === "error") {
        const error = (message.errorMessage || "the turn failed").slice(
          0,
          2000,
        );
        return [
          { key: `a-${ts}`, kind: "assistant", at: at(message), text, error },
        ];
      }
      return text
        ? [{ key: `a-${ts}`, kind: "assistant", at: at(message), text }]
        : [];
    }
    case "toolResult": {
      const id = message.toolCallId ?? `t-${ts}`;
      const call = calls.get(id);
      const name = call?.name ?? message.toolName ?? "tool";
      const output = textOf(message.content);
      return [
        {
          key: id,
          kind: "tool",
          at: at(message),
          name,
          title: call?.title ?? name,
          ok: !message.isError,
          output: output.slice(-TOOL_OUTPUT_TAIL),
        },
      ];
    }
    default:
      return [];
  }
}

/** Largest snapshot line, well under the socket's 1 MiB line limit. */
export const SNAPSHOT_CHUNK = 512 * 1024;
/** Largest entry: its text keeps its tail beyond this (the daemon caps it too). */
export const MAX_ENTRY_BYTES = 256 * 1024;

const bytes = (value: unknown) => Buffer.byteLength(JSON.stringify(value));

/** An entry small enough for one line: its long text fields keep their tails. */
export function fitEntry(entry: Entry): Entry {
  if (bytes(entry) <= MAX_ENTRY_BYTES) return entry;
  const out: Entry = { ...entry };
  for (const key of ["output", "text", "title", "error"] as const) {
    let value = out[key];
    while (typeof value === "string" && value && bytes(out) > MAX_ENTRY_BYTES) {
      value = value.slice(Math.ceil(value.length / 2));
      out[key] = value;
    }
  }
  return out;
}

/** A session's transcript as snapshot messages of at most SNAPSHOT_CHUNK each; the
 *  last carries the state. The daemon adds what it hasn't seen, so the chunks add up. */
export type Snapshot = { t: "snapshot"; entries: Entry[]; state?: string };

export function snapshotMessages(entries: Entry[], state: string): Snapshot[] {
  const out: Snapshot[] = [];
  let chunk: Entry[] = [];
  let used = 0;
  for (const raw of entries) {
    const entry = fitEntry(raw);
    const cost = bytes(entry) + 1;
    if (chunk.length && used + cost > SNAPSHOT_CHUNK) {
      out.push({ t: "snapshot", entries: chunk });
      chunk = [];
      used = 0;
    }
    chunk.push(entry);
    used += cost;
  }
  out.push({ t: "snapshot", entries: chunk, state });
  return out;
}
