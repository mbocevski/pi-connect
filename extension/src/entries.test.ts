import assert from "node:assert/strict";
import { test } from "vitest";
import {
  fitEntry,
  MAX_ENTRY_BYTES,
  type PiMessage,
  SNAPSHOT_CHUNK,
  snapshotMessages,
  TOOL_OUTPUT_TAIL,
  type ToolCalls,
  toEntries,
  toolTitle,
} from "./entries.ts";

test("a user message becomes one entry, tagged with the device it came from", () => {
  const calls: ToolCalls = new Map();
  const [entry] = toEntries(
    { role: "user", content: "fix it", timestamp: 5000 },
    calls,
    "phone",
  );
  assert.deepEqual(entry, {
    key: "u-5000",
    kind: "user",
    at: 5,
    text: "fix it",
    from: "phone",
  });
});

test("tool results take the title of the call that started them", () => {
  const calls: ToolCalls = new Map();
  const assistant: PiMessage = {
    role: "assistant",
    timestamp: 6000,
    content: [
      { type: "text", text: "Running the tests." },
      {
        type: "toolCall",
        id: "call_1",
        name: "bash",
        arguments: { command: "just test\n--verbose" },
      },
    ],
  };
  assert.deepEqual(toEntries(assistant, calls), [
    { key: "a-6000", kind: "assistant", at: 6, text: "Running the tests." },
  ]);
  const [tool] = toEntries(
    {
      role: "toolResult",
      toolCallId: "call_1",
      toolName: "bash",
      isError: true,
      timestamp: 7000,
      content: [{ type: "text", text: "boom" }],
    },
    calls,
  );
  assert.deepEqual(tool, {
    key: "call_1",
    kind: "tool",
    at: 7,
    name: "bash",
    title: "just test",
    ok: false,
    output: "boom",
  });
});

test("an assistant message with only tool calls adds no entry", () => {
  const calls: ToolCalls = new Map();
  const entries = toEntries(
    {
      role: "assistant",
      timestamp: 1,
      content: [
        {
          type: "toolCall",
          id: "c",
          name: "read",
          arguments: { path: "a.txt" },
        },
      ],
    },
    calls,
  );
  assert.deepEqual(entries, []);
  assert.equal(calls.get("c")?.title, "a.txt");
});

test("tool output keeps only its tail", () => {
  const output = `${"x".repeat(TOOL_OUTPUT_TAIL)}END`;
  const [tool] = toEntries(
    {
      role: "toolResult",
      toolCallId: "t",
      timestamp: 1,
      content: [{ type: "text", text: output }],
    },
    new Map(),
  );
  assert.equal(tool.output?.length, TOOL_OUTPUT_TAIL);
  assert.ok(tool.output?.endsWith("END"));
});

test("the same message always gets the same key", () => {
  const message: PiMessage = {
    role: "assistant",
    timestamp: 42,
    content: [{ type: "text", text: "hi" }],
  };
  assert.equal(
    toEntries(message, new Map())[0].key,
    toEntries(message, new Map())[0].key,
  );
});

test("toolTitle falls back to the tool's name", () => {
  assert.equal(toolTitle("grep", { pattern: "TODO" }), "TODO");
  assert.equal(toolTitle("custom", { other: 1 }), "custom");
  assert.equal(toolTitle("custom", undefined), "custom");
});

test("a failed turn is an entry carrying the error, even without text", () => {
  const [entry] = toEntries(
    {
      role: "assistant",
      timestamp: 9000,
      content: [],
      stopReason: "error",
      errorMessage: "429 rate limited",
    },
    new Map(),
  );
  assert.deepEqual(entry, {
    key: "a-9000",
    kind: "assistant",
    at: 9,
    text: "",
    error: "429 rate limited",
  });
});

test("a long transcript goes as several snapshot lines, the state on the last", () => {
  const entries = Array.from({ length: 100 }, (_, i) => ({
    key: `t${i}`,
    kind: "tool" as const,
    at: i,
    output: "x".repeat(16 * 1024),
  }));
  const msgs = snapshotMessages(entries, "working");
  assert.ok(msgs.length > 2);
  for (const m of msgs)
    assert.ok(Buffer.byteLength(JSON.stringify(m)) < SNAPSHOT_CHUNK + 1024);
  assert.equal(msgs.at(-1)?.state, "working");
  assert.equal(msgs[0].state, undefined);
  assert.equal(msgs.flatMap((m) => m.entries as unknown[]).length, 100);
  assert.deepEqual(snapshotMessages([], "idle"), [
    { t: "snapshot", entries: [], state: "idle" },
  ]);
});

test("one huge entry keeps the tail of its text", () => {
  const big = fitEntry({
    key: "a",
    kind: "user",
    at: 1,
    text: `${"é".repeat(400_000)}END`,
  });
  assert.ok(Buffer.byteLength(JSON.stringify(big)) <= MAX_ENTRY_BYTES);
  assert.ok(big.text?.endsWith("END"));
});
