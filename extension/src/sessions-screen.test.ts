import assert from "node:assert/strict";
import { test } from "vitest";
import {
  age,
  type ListChoice,
  ordered,
  SessionsScreen,
} from "./sessions-screen.ts";

const plain = { fg: (_c: string, t: string) => t };
const now = Date.now() / 1000;
const rows = [
  {
    machine: "devbox",
    name: "idle one",
    state: "idle",
    last_at: now - 7200,
    session: "a",
    group: "g",
    cwd: "/home/me/x",
  },
  {
    machine: "box",
    name: "gone",
    state: "idle",
    online: false,
    last_at: now,
    session: "b",
    group: "h",
  },
  {
    machine: "devbox",
    name: "asks",
    state: "waiting",
    waiting: 1,
    last_at: now - 60,
    session: "c",
    group: "g",
  },
  {
    machine: "devbox",
    name: "busy",
    state: "working",
    last_at: now - 10,
    session: "d",
    group: "g",
  },
  {
    machine: "devbox",
    name: "old",
    state: "ended",
    last_at: now - 90_000,
    session: "e",
    group: "g",
  },
];

function screen(list = rows) {
  const chosen: (ListChoice | undefined)[] = [];
  const s = new SessionsScreen({
    rows: () => list,
    height: () => 20,
    paint: plain,
    redraw: () => {},
    done: (c) => chosen.push(c),
  });
  return { s, chosen };
}

test("what needs you comes first, offline machines last", () => {
  assert.deepEqual(
    ordered(rows).map((r) => r.name),
    ["asks", "busy", "idle one", "old", "gone"],
  );
});

test("each line says the state, the name, the machine, where and how long ago", () => {
  const lines = screen().s.render(120);
  assert.match(lines[0], /Your sessions · 5 on 2 machines/);
  assert.match(lines[3], /^› ● needs you\s+asks\s+devbox/);
  assert.match(lines.find((l) => l.includes("idle one")) ?? "", /~\/x\s+2 h/);
  assert.match(lines.at(-1) ?? "", /⨯ offline\s+gone\s+box/);
});

test("arrows choose, enter watches, n starts one, esc closes", () => {
  const { s, chosen } = screen();
  s.handleInput("j");
  s.handleInput("\x1b[B");
  s.handleInput("k");
  s.handleInput("\r");
  s.handleInput("n");
  s.handleInput("\x1b");
  assert.equal(
    (chosen[0] as { session: { name: string } }).session.name,
    "busy",
  );
  assert.deepEqual(chosen.slice(1), [{ start: true }, undefined]);
});

test("an empty list says how to start", () => {
  const { s, chosen } = screen([]);
  assert.match(s.render(80).at(-1) ?? "", /n starts one/);
  s.handleInput("\r");
  assert.deepEqual(chosen, []);
});

test("ages read short", () => {
  assert.equal(age(now - 5, now), "now");
  assert.equal(age(now - 300, now), "5 min");
  assert.equal(age(now - 3 * 86_400, now), "3 d");
  assert.equal(age(undefined), "");
});

test("the cursor stays on its session when the list re-sorts", () => {
  const list = [...rows];
  const { s, chosen } = screen(list);
  s.render(120);
  s.handleInput("j"); // "busy"
  list[0] = { ...list[0], state: "working", last_at: now }; // "idle one" starts working
  s.render(120);
  s.handleInput("\r");
  assert.equal(
    (chosen[0] as { session: { name: string } }).session.name,
    "busy",
  );
});
