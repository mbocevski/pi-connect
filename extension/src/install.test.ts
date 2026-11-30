import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir, userInfo } from "node:os";
import { join } from "node:path";
import { afterEach, test } from "vitest";
import type { AdminError } from "./admin.ts";
import {
  daemonSource,
  dataDir,
  download,
  install,
  LAUNCHD_LABEL,
  launchdPlist,
  type Run,
  releaseTarget,
  revive,
  shQuote,
  systemdQuote,
  systemdUnit,
} from "./install.ts";

let home = "";
afterEach(() => {
  if (home) rmSync(home, { recursive: true, force: true });
});

function fakeRun(
  fail: Record<string, string> = {},
  out: Record<string, string> = {},
) {
  const ran: string[] = [];
  const r: Run = async (cmd, args) => {
    const line = `${cmd} ${args.join(" ")}`;
    ran.push(line);
    const failing = Object.keys(fail).find((k) => line.startsWith(k));
    if (failing) return { code: 1, stdout: "", stderr: fail[failing] };
    const key = Object.keys(out).find((k) => line.startsWith(k));
    return { code: 0, stdout: key ? out[key] : "", stderr: "" };
  };
  return { ran, r };
}

test("this checkout has a daemon to install", () => {
  assert.ok(daemonSource()?.endsWith("/daemon"));
  assert.equal(daemonSource("/nowhere/src/install.ts"), undefined);
});

test("the service files run the installed daemon", () => {
  assert.match(systemdUnit("/b/pi-connectd"), /ExecStart="\/b\/pi-connectd"\n/);
  assert.match(systemdUnit("/b/pi-connectd"), /WantedBy=default.target/);
  assert.match(
    launchdPlist("/b/pi-connectd"),
    new RegExp(`<string>${LAUNCHD_LABEL}</string>`),
  );
  assert.match(
    launchdPlist("/b/pi-connectd"),
    /<string>\/b\/pi-connectd<\/string>/,
  );
});

test("on Linux: uv installs it, systemd runs it, linger keeps it after logout", async () => {
  home = mkdtempSync(join(tmpdir(), "pi-connect-home-"));
  const { ran, r } = fakeRun(
    {},
    {
      "uv tool dir --bin": "/home/me/.local/bin\n",
      "loginctl show-user": "no",
    },
  );
  const done = await install({
    run: r,
    platform: "linux",
    env: { XDG_RUNTIME_DIR: "/run/user/1000" },
    home,
    source: "/src/daemon",
    ready: async () => true,
    exists: () => true,
  });
  assert.equal(done.bin, "/home/me/.local/bin/pi-connectd");
  assert.equal(done.warning, undefined);
  assert.deepEqual(ran.slice(0, 6), [
    "uv --version",
    "uv tool install --reinstall /src/daemon",
    "uv tool dir --bin",
    "systemctl --user daemon-reload",
    "systemctl --user enable pi-connect.service",
    "systemctl --user restart pi-connect.service",
  ]);
  assert.ok(ran.some((l) => l.startsWith("loginctl enable-linger")));
  const unit = readFileSync(
    join(home, ".config/systemd/user/pi-connect.service"),
    "utf8",
  );
  assert.match(unit, /ExecStart="\/home\/me\/.local\/bin\/pi-connectd"/);
});

test("without linger the person is told how to keep it running", async () => {
  home = mkdtempSync(join(tmpdir(), "pi-connect-home-"));
  const { r } = fakeRun(
    { "loginctl enable-linger": "denied" },
    { "uv tool dir --bin": "/b" },
  );
  const done = await install({
    run: r,
    platform: "linux",
    env: { XDG_CONFIG_HOME: join(home, "cfg"), XDG_RUNTIME_DIR: "/run/u" },
    home,
    source: "/s",
    ready: async () => true,
    exists: () => true,
  });
  assert.match(done.warning ?? "", /sudo loginctl enable-linger/);
  assert.ok(
    readFileSync(join(home, "cfg/systemd/user/pi-connect.service"), "utf8"),
  );
});

test("on macOS: a launch agent", async () => {
  home = mkdtempSync(join(tmpdir(), "pi-connect-home-"));
  const { ran, r } = fakeRun(
    { "launchctl bootout": "not loaded" },
    { "uv tool dir --bin": "/b" },
  );
  await install({
    run: r,
    platform: "darwin",
    env: {},
    home,
    source: "/s",
    ready: async () => true,
  });
  assert.ok(ran.some((l) => l.startsWith("launchctl bootstrap gui/")));
  assert.ok(
    readFileSync(
      join(home, `Library/LaunchAgents/${LAUNCHD_LABEL}.plist`),
      "utf8",
    ),
  );
});

test("failures name their fix", async () => {
  const noUv = fakeRun({ "uv --version": "not found" });
  await assert.rejects(
    install({ run: noUv.r, platform: "linux", source: "/s" }),
    (e: AdminError) => e.fix.includes("Install uv"),
  );
  const ok = fakeRun({}, { "uv tool dir --bin": "/b" });
  await assert.rejects(
    install({ run: ok.r, platform: "win32", source: "/s" }),
    /isn't supported/,
  );
  home = mkdtempSync(join(tmpdir(), "pi-connect-home-"));
  await assert.rejects(
    install({
      run: ok.r,
      platform: "linux",
      env: {},
      home,
      source: "/s",
      wait: 10,
      ready: async () => false,
    }),
    (e: AdminError) => e.fix.includes("journalctl"),
  );
});

const BUILD = Buffer.from("#!/bin/sh\necho daemon\n");
const SUM = createHash("sha256").update(BUILD).digest("hex");

function release(
  sums = `${SUM}  pi-connectd-x86_64-linux\n`,
  body = BUILD,
): typeof fetch {
  return (async (url: string | URL) => {
    const u = String(url);
    if (u.endsWith("/SHA256SUMS")) return new Response(sums);
    if (u.endsWith("/pi-connectd-x86_64-linux")) return new Response(body);
    return new Response("", { status: 404 });
  }) as typeof fetch;
}

const notFound = (async () =>
  new Response("", { status: 404 })) as unknown as typeof fetch;

test("release builds are named per platform, and live in the data directory", () => {
  assert.equal(releaseTarget("linux", "x64"), "x86_64-linux");
  assert.equal(releaseTarget("darwin", "arm64"), "aarch64-macos");
  assert.equal(releaseTarget("win32", "x64"), undefined);
  assert.equal(
    dataDir("linux", { XDG_DATA_HOME: "/d" }, "/h"),
    "/d/pi-connect",
  );
  assert.equal(
    dataDir("darwin", {}, "/h"),
    "/h/Library/Application Support/pi-connect",
  );
});

test("outside a checkout the release build is downloaded, checked and installed", async () => {
  home = mkdtempSync(join(tmpdir(), "pi-connect-home-"));
  const { ran, r } = fakeRun();
  const base = {
    platform: "linux",
    arch: "x64",
    env: {},
    home,
    version: "1.2.3",
  };
  const got = await download({ ...base, run: r, fetch: release() });
  assert.equal(
    got.bin,
    join(home, ".local/share/pi-connect/bin/pi-connectd-1.2.3"),
  );
  assert.equal(got.warning, undefined);
  assert.deepEqual(readFileSync(got.bin), BUILD);
  assert.ok(
    ran.some(
      (l) =>
        l.startsWith("gh attestation verify") &&
        l.endsWith("--repo mbocevski/pi-connect"),
    ),
  );
  const cli = readFileSync(join(home, ".local/bin/pi-connect"), "utf8");
  assert.match(cli, /exec '.*pi-connectd-1\.2\.3' cli "\$@"/);
});

test("without gh the checksum is checked and the person told provenance wasn't", async () => {
  home = mkdtempSync(join(tmpdir(), "pi-connect-home-"));
  const { r } = fakeRun({ "gh --version": "not found" });
  const base = {
    platform: "linux",
    arch: "x64",
    env: {},
    home,
    version: "1.2.3",
  };
  const got = await download({ ...base, run: r, fetch: release() });
  assert.match(got.warning ?? "", /provenance wasn't checked/);
});

test("a build that doesn't match, or doesn't verify, is never installed", async () => {
  home = mkdtempSync(join(tmpdir(), "pi-connect-home-"));
  const base = {
    platform: "linux",
    arch: "x64",
    env: {},
    home,
    version: "1.2.3",
  };
  const ok = fakeRun();
  await assert.rejects(
    download({
      ...base,
      run: ok.r,
      fetch: release(undefined, Buffer.from("evil")),
    }),
    /doesn't match/,
  );
  const bad = fakeRun({ "gh attestation verify": "no attestation" });
  await assert.rejects(
    download({ ...base, run: bad.r, fetch: release() }),
    /provenance didn't verify/,
  );
  assert.equal(
    existsSync(join(home, ".local/share/pi-connect/bin/pi-connectd-1.2.3")),
    false,
  );
  await assert.rejects(
    download({ ...base, run: ok.r, fetch: release("nothing here\n") }),
    /no build for x86_64-linux/,
  );
  await assert.rejects(
    download({ ...base, run: ok.r, fetch: notFound }),
    /checksums \(404\)/,
  );
  await assert.rejects(
    download({ ...base, arch: "ia32", run: ok.r, fetch: notFound }),
    /no pi-connectd build/,
  );
});

test("install uses the download when there's no checkout", async () => {
  home = mkdtempSync(join(tmpdir(), "pi-connect-home-"));
  const { ran, r } = fakeRun();
  const got = await install({
    run: r,
    platform: "linux",
    arch: "x64",
    env: {},
    home,
    source: "" as never,
    version: "1.2.3",
    fetch: release(),
    ready: async () => true,
  });
  assert.match(got.bin, /pi-connectd-1\.2\.3$/);
  assert.ok(!ran.some((l) => l.startsWith("uv ")));
});

test("gh that can't check (not logged in, too old) warns instead of blocking", async () => {
  home = mkdtempSync(join(tmpdir(), "pi-connect-home-"));
  const base = {
    platform: "linux" as const,
    arch: "x64",
    env: {},
    home,
    version: "1.2.3",
  };
  for (const why of [
    'unknown command "attestation" for "gh"',
    "To get started with GitHub CLI, please run:  gh auth login",
  ]) {
    const { r } = fakeRun({ "gh attestation verify": why });
    const got = await download({ ...base, run: r, fetch: release() });
    assert.match(got.warning ?? "", /gh couldn't check/);
    assert.ok(existsSync(got.bin));
  }
  const none = fakeRun({
    "gh attestation verify": "no attestations found for subject",
  });
  await assert.rejects(
    download({ ...base, run: none.r, fetch: release() }),
    /didn't verify/,
  );
});

test("every warning reaches the person: provenance and linger together", async () => {
  home = mkdtempSync(join(tmpdir(), "pi-connect-home-"));
  const { r } = fakeRun({
    "gh --version": "not found",
    "loginctl enable-linger": "denied",
  });
  const got = await install({
    run: r,
    platform: "linux",
    arch: "x64",
    env: {},
    home,
    source: "" as never,
    version: "1.2.3",
    fetch: release(),
    ready: async () => true,
  });
  assert.match(got.warning ?? "", /provenance wasn't checked/);
  assert.match(got.warning ?? "", /enable-linger/);
});

test("odd paths stay one word for systemd and sh", () => {
  assert.equal(
    systemdQuote('/h/my data/50% "x"/$HOME'),
    '"/h/my data/50%% \\"x\\"/$$HOME"',
  );
  assert.equal(shQuote("/h/it's $x"), "'/h/it'\\''s $x'");
});

test("an update removes the previous builds", async () => {
  home = mkdtempSync(join(tmpdir(), "pi-connect-home-"));
  const base = {
    platform: "linux" as const,
    arch: "x64",
    env: {},
    home,
    fetch: release(),
  };
  const { r } = fakeRun();
  const old = await download({ ...base, run: r, version: "1.2.2" });
  const now = await download({ ...base, run: r, version: "1.2.3" });
  assert.equal(existsSync(old.bin), false);
  assert.equal(existsSync(now.bin), true);
});

test("without systemd it runs the daemon itself, and Pi starts it again after a restart", async () => {
  home = mkdtempSync(join(tmpdir(), "pi-connect-home-"));
  const { ran, r } = fakeRun(
    { "tmux -V": "not found" },
    { "uv tool dir --bin": home },
  );
  const started: string[][] = [];
  const env = { XDG_STATE_HOME: join(home, "state") };
  const done = await install({
    run: r,
    platform: "linux",
    env,
    home,
    source: "/s",
    exists: () => false,
    ready: (() => {
      let calls = 0;
      return async () => calls++ > 0; // nothing runs yet, then it answers
    })(),
    start: (bin, log) => started.push([bin, log]),
  });
  const states = join(home, "state", "pi-connect");
  assert.deepEqual(started, [
    [join(home, "pi-connectd"), join(states, "pi-connectd.log")],
  ]);
  assert.ok(
    !ran.some((l) => l.startsWith("systemctl") || l.startsWith("loginctl")),
  );
  assert.ok(!existsSync(join(home, ".config/systemd/user/pi-connect.service")));
  assert.match(done.warning ?? "", /no systemd/);
  assert.match(done.warning ?? "", /install tmux/);
  assert.deepEqual(
    JSON.parse(readFileSync(join(states, "unmanaged.json"), "utf8")),
    {
      bin: join(home, "pi-connectd"),
    },
  );

  // Pi starts after the machine restarted: nothing answers, so it starts the daemon.
  writeFileSync(join(home, "pi-connectd"), "");
  const again: string[] = [];
  const opts = {
    platform: "linux" as const,
    env,
    home,
    exists: () => false,
    start: (b: string) => again.push(b),
  };
  assert.equal(await revive({ ...opts, ready: async () => true }), false);
  assert.equal(await revive({ ...opts, ready: async () => false }), true);
  assert.deepEqual(again, [join(home, "pi-connectd")]);
  // A machine with systemd never has the marker: nothing to revive.
  assert.equal(
    await revive({
      ...opts,
      env: { XDG_STATE_HOME: join(home, "none") },
      ready: async () => false,
    }),
    false,
  );
});

test("an update without systemd stops the running daemon first", async () => {
  home = mkdtempSync(join(tmpdir(), "pi-connect-home-"));
  const states = join(home, "state", "pi-connect");
  mkdirSync(states, { recursive: true });
  writeFileSync(join(states, "pi-connectd.pid"), "4242\n");
  const { r } = fakeRun({}, { "uv tool dir --bin": home });
  const signals: [number, string | 0][] = [];
  let alive = true;
  const order: string[] = [];
  await install({
    run: r,
    platform: "linux",
    env: { XDG_STATE_HOME: join(home, "state") },
    home,
    source: "/s",
    exists: () => false,
    ready: async () => true, // the old one answers, then the new one
    kill: (pid, sig) => {
      signals.push([pid, sig]);
      if (sig === "SIGTERM") alive = false;
      else if (!alive) throw new Error("ESRCH");
    },
    start: () =>
      order.push(alive ? "started while the old one ran" : "started"),
  });
  assert.deepEqual(signals[0], [4242, "SIGTERM"]);
  assert.ok(!signals.some(([, sig]) => sig === "SIGKILL")); // it stopped in time
  assert.deepEqual(order, ["started"]);
});

test("a shell from su or sudo reaches the user's systemd, or says how to", async () => {
  home = mkdtempSync(join(tmpdir(), "pi-connect-home-"));
  const seen: (NodeJS.ProcessEnv | undefined)[] = [];
  const { r: base } = fakeRun(
    {},
    { "uv tool dir --bin": "/b", "loginctl show-user": "yes" },
  );
  const r: Run = async (cmd, args, env) => {
    if (cmd === "systemctl") seen.push(env);
    return base(cmd, args, env);
  };
  const uid = userInfo().uid;
  await install({
    run: r,
    platform: "linux",
    env: {},
    home,
    source: "/s",
    ready: async () => true,
    exists: () => true, // systemd, and the user's manager is up
  });
  assert.equal(seen.length, 3);
  assert.equal(seen[0]?.XDG_RUNTIME_DIR, `/run/user/${uid}`);
  assert.equal(
    seen[0]?.DBUS_SESSION_BUS_ADDRESS,
    `unix:path=/run/user/${uid}/bus`,
  );

  // No user manager, and linger can't start one: the fix, not systemctl's error.
  const { ran, r: none } = fakeRun(
    { "loginctl enable-linger": "denied" },
    { "uv tool dir --bin": "/b" },
  );
  await assert.rejects(
    install({
      run: none,
      platform: "linux",
      env: {},
      home,
      source: "/s",
      ready: async () => true,
      exists: (p) => p === "/run/systemd/system",
      busWait: 0,
    }),
    (e: AdminError) =>
      /no systemd user session/.test(e.message) &&
      /sudo loginctl enable-linger/.test(e.fix ?? ""),
  );
  assert.ok(ran.some((l) => l.startsWith("loginctl enable-linger")));
  assert.ok(!ran.some((l) => l.startsWith("systemctl")));
});

test("a daemon that ignores SIGTERM gets SIGKILL; one that outlives both is an error", async () => {
  home = mkdtempSync(join(tmpdir(), "pi-connect-home-"));
  const states = join(home, "state", "pi-connect");
  mkdirSync(states, { recursive: true });
  writeFileSync(join(states, "pi-connectd.pid"), "4242\n");
  const { r } = fakeRun({}, { "uv tool dir --bin": home });
  const base = {
    run: r,
    platform: "linux" as const,
    env: { XDG_STATE_HOME: join(home, "state") },
    home,
    source: "/s",
    exists: () => false,
    ready: async () => true,
    stopWait: 0,
  };
  const sent: (string | 0)[] = [];
  let alive = true;
  const started: string[] = [];
  await install({
    ...base,
    kill: (_pid, sig) => {
      if (sig !== 0) sent.push(sig);
      if (sig === "SIGKILL") alive = false;
      else if (sig === 0 && !alive) throw new Error("ESRCH");
    },
    start: (b) => started.push(b),
  });
  assert.deepEqual(sent, ["SIGTERM", "SIGKILL"]);
  assert.equal(started.length, 1);

  const never: string[] = [];
  await assert.rejects(
    install({ ...base, kill: () => {}, start: (b) => never.push(b) }),
    (e: AdminError) => /didn't stop/.test(e.message) && /kill 4242/.test(e.fix),
  );
  assert.deepEqual(never, []); // the old one still runs: no second copy
});

test("a saved daemon that can't run doesn't take Pi down", async () => {
  home = mkdtempSync(join(tmpdir(), "pi-connect-home-"));
  const states = join(home, "state", "pi-connect");
  mkdirSync(states, { recursive: true });
  const bin = join(home, "pi-connectd");
  writeFileSync(bin, "not a program", { mode: 0o644 }); // no exec bit: EACCES
  writeFileSync(join(states, "unmanaged.json"), JSON.stringify({ bin }));
  const started = await revive({
    platform: "linux",
    env: { XDG_STATE_HOME: join(home, "state") },
    home,
    exists: () => false,
    ready: async () => false,
  });
  assert.equal(started, true);
  await new Promise((r) => setTimeout(r, 200)); // spawn's error comes later
  assert.match(
    readFileSync(join(states, "pi-connectd.log"), "utf8"),
    /couldn't start/,
  );
});

test("su without -: another user's XDG_RUNTIME_DIR is as good as none", async () => {
  home = mkdtempSync(join(tmpdir(), "pi-connect-home-"));
  const seen: (NodeJS.ProcessEnv | undefined)[] = [];
  const { r: base } = fakeRun(
    {},
    { "uv tool dir --bin": "/b", "loginctl show-user": "yes" },
  );
  const r: Run = async (cmd, args, env) => {
    if (cmd === "systemctl") seen.push(env);
    return base(cmd, args, env);
  };
  await install({
    run: r,
    platform: "linux",
    env: { XDG_RUNTIME_DIR: "/" }, // root's, not ours
    home,
    source: "/s",
    ready: async () => true,
    exists: () => true,
  });
  assert.equal(seen[0]?.XDG_RUNTIME_DIR, `/run/user/${userInfo().uid}`);
});
