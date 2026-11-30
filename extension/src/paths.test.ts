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
  expect(runtimeDir({ XDG_RUNTIME_DIR: "/run/user/1" }, "linux")).toBe(
    "/run/user/1/pi-connect",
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
