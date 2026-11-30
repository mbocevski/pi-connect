import { mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { homedir, tmpdir, userInfo } from "node:os";
import { join } from "node:path";
import { expect, test } from "vitest";
import { runtimeDir, socketPath, stateDir } from "./paths.ts";

test("matches the daemon's choice of runtime directory", () => {
  const none = join(tmpdir(), "pi-connect-no-such-run");
  expect(socketPath({ PI_CONNECT_RUNTIME_DIR: "/r" }, "linux")).toBe(
    "/r/session.sock",
  );
  const xdg = mkdtempSync(join(tmpdir(), "pi-connect-xdg-"));
  try {
    expect(runtimeDir({ XDG_RUNTIME_DIR: xdg }, "linux", none)).toBe(
      join(xdg, "pi-connect"),
    );
  } finally {
    rmSync(xdg, { recursive: true, force: true });
  }
  // su without -: another user's XDG_RUNTIME_DIR doesn't count.
  expect(runtimeDir({ XDG_RUNTIME_DIR: "/" }, "linux", none)).toBe(
    `/tmp/pi-connect-${userInfo().uid}`,
  );
  expect(runtimeDir({}, "linux", none)).toBe(
    `/tmp/pi-connect-${userInfo().uid}`,
  );
  expect(runtimeDir({ XDG_RUNTIME_DIR: "/x" }, "darwin")).toBe(
    `${homedir()}/Library/Application Support/pi-connect`,
  );
});

test("a shell from su or sudo finds the directory the service uses", () => {
  const run = mkdtempSync(join(tmpdir(), "pi-connect-run-"));
  try {
    mkdirSync(join(run, String(userInfo().uid)));
    expect(runtimeDir({}, "linux", run)).toBe(
      join(run, String(userInfo().uid), "pi-connect"),
    );
  } finally {
    rmSync(run, { recursive: true, force: true });
  }
});

test("matches the daemon's choice of state directory", () => {
  expect(stateDir({ PI_CONNECT_STATE_DIR: "/s" }, "linux", "/h")).toBe("/s");
  expect(stateDir({ XDG_STATE_HOME: "/x" }, "linux", "/h")).toBe(
    "/x/pi-connect",
  );
  expect(stateDir({}, "linux", "/h")).toBe("/h/.local/state/pi-connect");
});
