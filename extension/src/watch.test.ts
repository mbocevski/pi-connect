import assert from "node:assert/strict";
import { visibleWidth } from "@earendil-works/pi-tui";
import { test } from "vitest";
import { LiveView } from "./connect.ts";
import { type WatchAction, WatchScreen } from "./watch.ts";

const plain = { fg: (_color: string, text: string) => text };

function screen(live: LiveView, opts: { state?: string; rows?: number } = {}) {
  const actions: WatchAction[] = [];
  let redraws = 0;
  const s = new WatchScreen({
    live,
    state: () => opts.state ?? "working",
    rows: () => opts.rows ?? 10,
    paint: plain,
    redraw: () => {
      redraws++;
    },
    done: (a) => actions.push(a),
  });
  return { s, actions, redraws: () => redraws };
}

function session(n = 1): LiveView {
  const live = new LiveView("devbox · fix");
  const entries = [];
  for (let i = 1; i <= n; i++) {
    entries.push({
      seq: 2 * i - 1,
      kind: "user",
      text: `question ${i}`,
      from: i === 1 ? "laptop" : undefined,
    });
    entries.push({ seq: 2 * i, kind: "assistant", text: `answer ${i}` });
  }
  live.apply({ t: "state", entries, asks: [], draft: null, tools: [] });
  return live;
}

test("the whole reply wraps to the width, and the live part follows", () => {
  const live = session();
  live.apply({
    t: "tool",
    id: "c",
    name: "bash",
    title: "just test",
    progress: "ok 1\nok 2",
  });
  live.apply({ t: "draft", text: "word ".repeat(30).trim() });
  const { s } = screen(live, { rows: 20 });
  const lines = s.render(40);
  assert.ok(lines.length <= 20 - 4); // room left for Pi's own footer
  assert.equal(lines[0], "⇄ devbox · fix working");
  assert.ok(lines.some((l) => l === "› laptop"));
  assert.ok(lines.some((l) => l.includes("⋯ bash just test")));
  assert.ok(lines.some((l) => l === "  ok 2"));
  const draft = lines.filter((l) => l.trim().startsWith("word"));
  assert.ok(draft.length >= 3); // wrapped, not cut
  for (const l of lines) assert.ok(visibleWidth(l) <= 40, l);
  assert.match(lines[1], /p prompt · s stop/); // keys at the top: a short terminal cuts the bottom
});

test("scrolling up stops following; End follows again", () => {
  const live = session(20);
  const { s } = screen(live, { rows: 10 });
  const bottom = s.render(60);
  assert.ok(bottom.some((l) => l.includes("answer 20")));
  s.handleInput("\x1b[5~"); // PageUp
  const up = s.render(60);
  assert.ok(!up.some((l) => l.includes("answer 20")));
  assert.match(up[0], /lines up/);
  live.apply({
    t: "entries",
    entries: [{ seq: 41, kind: "assistant", text: "news" }],
  });
  s.update();
  assert.ok(!s.render(60).some((l) => l.includes("news"))); // stays where the person is
  s.handleInput("\x1b[F"); // End
  assert.ok(s.render(60).some((l) => l.includes("news")));
  s.handleInput("\x1b[H"); // Home
  assert.ok(s.render(60).some((l) => l.includes("question 1")));
});

test("keys act on the session; answer and resume only when they apply", () => {
  const live = session();
  const { s, actions } = screen(live);
  s.handleInput("a"); // nothing to answer
  s.handleInput("r"); // not ended
  s.handleInput("x"); // not a key
  live.apply({ t: "ask", id: "q", kind: "confirm", title: "Run it?" });
  s.update();
  assert.ok(s.render(60).some((l) => l === "? Run it?  (a to answer)"));
  for (const k of ["p", "s", "a", "n", "c", "\x1b"]) s.handleInput(k);
  assert.deepEqual(actions, [
    "prompt",
    "stop",
    "answer",
    "rename",
    "compact",
    "close",
  ]);

  const ended = screen(session(), { state: "ended" });
  ended.s.handleInput("p");
  ended.s.handleInput("r");
  ended.s.handleInput("q");
  assert.deepEqual(ended.actions, ["resume", "close"]);
  assert.match(ended.s.render(60)[1], /r resume/);
});

test("failed turns and failed tools are marked", () => {
  const live = new LiveView("devbox · fix");
  live.apply({
    t: "state",
    entries: [
      { seq: 1, kind: "tool", name: "bash", title: "false", ok: false },
      { seq: 2, kind: "assistant", text: "", error: "429 rate limited" },
      { seq: 3, kind: "notice", text: "compacted" },
    ],
    asks: [],
  });
  const lines = screen(live).s.render(60);
  assert.ok(lines.some((l) => l.includes("✗ bash false")));
  assert.ok(lines.some((l) => l.includes("✗ 429 rate limited")));
  assert.ok(lines.some((l) => l.includes("compacted")));
});

test("it looks like Pi: its colours, and replies through its Markdown renderer", () => {
  const live = session();
  const tagged = {
    fg: (c: string, t: string) => `<${c}>${t}</${c}>`,
    bg: (c: string, t: string) => `[${c}]${t}[/${c}]`,
    bold: (t: string) => `*${t}*`,
  };
  const markdown = (text: string) => [`MD(${text})`];
  const s = new WatchScreen({
    live,
    state: () => "working",
    rows: () => 30,
    paint: tagged,
    markdown,
    redraw: () => {},
    done: () => {},
  });
  const lines = s.render(80);
  assert.ok(lines.some((l) => l.includes("<accent>*› laptop*</accent>")));
  assert.ok(
    lines.some((l) =>
      l.startsWith("[userMessageBg]<userMessageText> question 1"),
    ),
  );
  assert.ok(lines.includes("MD(answer 1)"));
  assert.match(lines[0], /<success>working<\/success>/);
});

test("letter keys scroll too: Pi keeps PgUp and PgDn for its own transcript", () => {
  const { s } = screen(session(20), { rows: 12 });
  const at = () => s.render(60).join("\n");
  assert.match(at(), /answer 20/);
  s.handleInput("u");
  assert.doesNotMatch(at(), /answer 20/);
  s.handleInput("d");
  assert.match(at(), /answer 20/);
  s.handleInput("g");
  assert.match(at(), /question 1\b/);
  s.handleInput("j");
  s.handleInput("k");
  s.handleInput("G");
  assert.match(at(), /answer 20/);
});

test("a prompt is written on the screen and sent from it, which stays open", () => {
  const live = session();
  const sent: string[] = [];
  const actions: WatchAction[] = [];
  const s = new WatchScreen({
    live,
    state: () => "working",
    rows: () => 20,
    paint: plain,
    redraw: () => {},
    done: (a) => actions.push(a),
    send: (t) => sent.push(t),
  });
  s.handleInput("p");
  for (const k of ["h", "i", "x", "\x7f", " there"]) s.handleInput(k);
  const lines = s.render(60);
  assert.match(lines[1], /enter send · esc drop/);
  assert.equal(lines[2], "› hi there▏");
  s.handleInput("s"); // a letter now types, it doesn't stop the session
  s.handleInput("\r");
  assert.deepEqual(sent, ["hi theres"]);
  s.handleInput("p");
  s.handleInput("never");
  s.handleInput("\x1b");
  assert.deepEqual(sent, ["hi theres"]);
  assert.deepEqual(actions, []); // never closed
  s.handleInput("\x1b");
  assert.deepEqual(actions, ["close"]);
});

test("scrolled up, the text in view holds still while output arrives", () => {
  const live = session(20);
  const { s } = screen(live, { rows: 10 });
  s.render(60);
  s.handleInput("\x1b[5~"); // PageUp
  const before = s.render(60).slice(2);
  live.apply({
    t: "entries",
    entries: [
      { seq: 41, kind: "user", text: "more" },
      { seq: 42, kind: "assistant", text: "and more" },
    ],
  });
  s.update();
  assert.deepEqual(s.render(60).slice(2), before);
});

test("entries already held keep the running tool and the draft", () => {
  const live = session(1);
  live.apply({ t: "tool", id: "c", name: "bash", progress: "building" });
  live.apply({ t: "draft", text: "writing" });
  live.apply({
    t: "entries",
    entries: [{ seq: 2, kind: "assistant", text: "answer 1" }],
  });
  assert.equal(live.tools.size, 1);
  assert.ok(live.draft);
  live.apply({
    t: "entries",
    entries: [{ seq: 3, kind: "user", text: "next" }],
  });
  assert.equal(live.tools.size, 0);
  assert.equal(live.draft, undefined);
});
