import { homedir, userInfo } from "node:os";
import { expect, test } from "vitest";
import { runtimeDir, socketPath } from "./paths.ts";

test("matches the daemon's choice of runtime directory", () => {
  expect(socketPath({ PI_CONNECT_RUNTIME_DIR: "/r" }, "linux")).toBe(
    "/r/session.sock",
  );
  expect(runtimeDir({ XDG_RUNTIME_DIR: "/run/user/1" }, "linux")).toBe(
    "/run/user/1/pi-connect",
  );
  expect(runtimeDir({}, "linux")).toBe(`/tmp/pi-connect-${userInfo().uid}`);
  expect(runtimeDir({ XDG_RUNTIME_DIR: "/x" }, "darwin")).toBe(
    `${homedir()}/Library/Application Support/pi-connect`,
  );
});
