// Installing pi-connectd as a user service (ADR-001 "Service").
//
// From a git checkout (Pi installs a git package as a clone, so `daemon/` sits next to
// `extension/`) the daemon is built with `uv tool install`. Otherwise this extension's
// own version of the single-file build (ADR-001) is downloaded from the release and
// checked: its checksum always, its build provenance when gh can.

import { execFile, spawn } from "node:child_process";
import { createHash } from "node:crypto";
import {
  appendFileSync,
  closeSync,
  existsSync,
  openSync,
  statSync,
  truncateSync,
} from "node:fs";
import {
  mkdir,
  readdir,
  readFile,
  rename,
  rm,
  writeFile,
} from "node:fs/promises";
import { homedir, userInfo } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { AdminError, call } from "./admin.ts";
import { mine, stateDir, USER_RUN } from "./paths.ts";
import { VERSION } from "./version.ts";

interface RunResult {
  code: number;
  stdout: string;
  stderr: string;
}
export type Run = (
  cmd: string,
  args: string[],
  env?: NodeJS.ProcessEnv,
) => Promise<RunResult>;

const run: Run = (cmd, args, env) =>
  new Promise((done) => {
    const opts = { timeout: 300_000, env: env ?? process.env };
    execFile(cmd, args, opts, (error, stdout, stderr) => {
      const code = error
        ? typeof error.code === "number"
          ? error.code
          : 1
        : 0;
      done({
        code,
        stdout: String(stdout),
        stderr: String(stderr || error?.message || ""),
      });
    });
  });

const SERVICE = "pi-connect.service";
/** In the state directory where no service manager runs the daemon: `{"bin"}`. */
const UNMANAGED = "unmanaged.json";
/** In the state directory: the running daemon's pid (the daemon's `PID_FILE`). */
const PID_FILE = "pi-connectd.pid";
/** Starts the daemon in a session of its own, so it outlives the shell and Pi. */
type Start = (bin: string, log: string) => void;

/** Past this, the log starts over when the daemon starts. */
const LOG_MAX = 1024 * 1024;

const startDetached: Start = (bin, log) => {
  try {
    if (statSync(log).size > LOG_MAX) truncateSync(log, 0);
  } catch {
    // no log yet
  }
  const out = openSync(log, "a", 0o600);
  try {
    // As a service would: from home, and without the terminal's tmux, so sessions it
    // starts go to its own tmux server. The PI_CONNECT_* settings stay: they say where
    // its sockets and state are.
    const { TMUX: _t, TMUX_PANE: _p, ...env } = process.env;
    const child = spawn(bin, [], {
      detached: true,
      stdio: ["ignore", out, out],
      cwd: homedir(),
      env,
    });
    // A binary that can't run fails here, later: it must not take Pi down with it.
    child.on("error", (e) => {
      try {
        appendFileSync(
          log,
          `pi-connect: couldn't start ${bin}: ${e.message}\n`,
        );
      } catch {
        // nowhere to say it
      }
    });
    child.unref();
  } finally {
    closeSync(out);
  }
};
export const LAUNCHD_LABEL = "dev.pi-connect.daemon";

/** The daemon's source in this checkout, or undefined outside one. */
export function daemonSource(
  here = fileURLToPath(import.meta.url),
): string | undefined {
  const dir = resolve(dirname(here), "..", "..", "daemon");
  return existsSync(join(dir, "pyproject.toml")) ? dir : undefined;
}

/** A path as one systemd command-line word: quoted, with `%` and `$` kept literal. */
export function systemdQuote(path: string): string {
  const escaped = path
    .replace(/\\/g, "\\\\")
    .replace(/"/g, '\\"')
    .replace(/%/g, "%%")
    .replace(/\$/g, "$$$$");
  return `"${escaped}"`;
}

function xmlEscape(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

/** A word for sh, single-quoted. */
export function shQuote(word: string): string {
  return `'${word.replace(/'/g, "'\\''")}'`;
}

export function systemdUnit(bin: string): string {
  return [
    "[Unit]",
    "Description=pi-connect: your Pi sessions on every machine you own",
    "After=network-online.target",
    "",
    "[Service]",
    `ExecStart=${systemdQuote(bin)}`,
    "Restart=on-failure",
    "RestartSec=5",
    "",
    "[Install]",
    "WantedBy=default.target",
    "",
  ].join("\n");
}

export function launchdPlist(bin: string): string {
  return `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>${LAUNCHD_LABEL}</string>
  <key>ProgramArguments</key><array><string>${xmlEscape(bin)}</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict>
</plist>
`;
}

export interface InstallOptions {
  run?: Run;
  platform?: NodeJS.Platform;
  env?: NodeJS.ProcessEnv;
  home?: string;
  source?: string;
  /** How long to wait for the daemon to answer, in ms. */
  wait?: number;
  ready?: () => Promise<boolean>;
  /** Whether a path exists (systemd's markers); the file system by default. */
  exists?: (path: string) => boolean;
  start?: Start;
  /** How long to wait for linger to start the user's systemd, in ms. */
  busWait?: number;
  /** How long an unmanaged daemon gets to stop after SIGTERM, in ms. */
  stopWait?: number;
  /** Signals a process (stopping an unmanaged daemon before an update). */
  kill?: (pid: number, signal: NodeJS.Signals | 0) => void;
  arch?: string;
  version?: string;
  fetch?: typeof fetch;
}

export interface Installed {
  bin: string;
  /** Something the person should know, such as a service that stops at logout. */
  warning?: string;
}

async function must(
  r: Run,
  cmd: string,
  args: string[],
  fix: string,
  env?: NodeJS.ProcessEnv,
): Promise<string> {
  const res = await r(cmd, args, env);
  if (res.code !== 0)
    throw new AdminError(
      `${cmd} ${args.join(" ")} failed: ${res.stderr.trim()}`,
      fix,
    );
  return res.stdout.trim();
}

async function daemonAnswers(): Promise<boolean> {
  try {
    await call({ op: "status" });
    return true;
  } catch {
    return false;
  }
}

const REPO = "mbocevski/pi-connect";

/** The release asset for a platform, as the release workflow names them. */
export function releaseTarget(
  platform: string,
  arch: string,
): string | undefined {
  const os =
    platform === "linux"
      ? "linux"
      : platform === "darwin"
        ? "macos"
        : undefined;
  const cpu =
    arch === "x64" ? "x86_64" : arch === "arm64" ? "aarch64" : undefined;
  return os && cpu ? `${cpu}-${os}` : undefined;
}

export function dataDir(
  platform: string,
  env: NodeJS.ProcessEnv,
  home: string,
): string {
  if (platform === "darwin")
    return join(home, "Library", "Application Support", "pi-connect");
  return join(env.XDG_DATA_HOME || join(home, ".local", "share"), "pi-connect");
}

/** Download this version's daemon build, check it against the release's SHA256SUMS and,
 *  with gh, its build provenance; install it with a `pi-connect` command next to it. */
export async function download(
  opts: Omit<InstallOptions, "platform"> & {
    run: Run;
    platform: string;
    env: NodeJS.ProcessEnv;
    home: string;
  },
): Promise<Installed> {
  const version = opts.version ?? VERSION;
  const target = releaseTarget(opts.platform, opts.arch ?? process.arch);
  if (!target)
    throw new AdminError(
      `no pi-connectd build for ${opts.platform} ${opts.arch ?? process.arch}`,
      "pi-connect runs on Linux and macOS, x86_64 and arm64.",
    );
  const get = opts.fetch ?? fetch;
  const base = `https://github.com/${REPO}/releases/download/v${version}/`;
  const asset = `pi-connectd-${target}`;
  const fix =
    "Check the network, or install pi-connect from its git repository.";
  const sumsResp = await get(`${base}SHA256SUMS`);
  if (!sumsResp.ok)
    throw new AdminError(
      `couldn't fetch pi-connectd ${version}'s checksums (${sumsResp.status})`,
      fix,
    );
  const want = (await sumsResp.text())
    .split("\n")
    .map((l) => l.trim().split(/\s+/))
    .find(([, name]) => name === asset)?.[0];
  if (!want)
    throw new AdminError(
      `pi-connectd ${version} has no build for ${target}`,
      fix,
    );
  const binResp = await get(`${base}${asset}`);
  if (!binResp.ok)
    throw new AdminError(
      `couldn't download pi-connectd ${version} (${binResp.status})`,
      fix,
    );
  const body = Buffer.from(await binResp.arrayBuffer());
  const got = createHash("sha256").update(body).digest("hex");
  if (got !== want)
    throw new AdminError(
      "the downloaded pi-connectd doesn't match its checksum",
      "Nothing was installed. Try again; if it repeats, tell the maintainer.",
    );

  const dir = join(dataDir(opts.platform, opts.env, opts.home), "bin");
  await mkdir(dir, { recursive: true });
  const bin = join(dir, `pi-connectd-${version}`);
  await writeFile(`${bin}.part`, body, { mode: 0o755 });
  let warning: string | undefined;
  const gh = await opts.run("gh", ["--version"]);
  if (gh.code === 0) {
    const verified = await opts.run("gh", [
      "attestation",
      "verify",
      `${bin}.part`,
      "--repo",
      REPO,
    ]);
    if (verified.code !== 0 && cantCheck(verified.stderr)) {
      // gh can't check here (not logged in, or too old for `attestation`): say so.
      warning =
        "pi-connectd's checksum matched, but gh couldn't check its build provenance: " +
        "run gh auth login (and update gh) to check it next time.";
    } else if (verified.code !== 0) {
      // Anything else, a build with no attestation included, is a failed check.
      await rm(`${bin}.part`, { force: true });
      throw new AdminError(
        "pi-connectd's build provenance didn't verify",
        "Nothing was installed. Tell the maintainer.",
      );
    }
  } else {
    warning =
      "pi-connectd's checksum matched, but its build provenance wasn't checked: install gh to check it next time.";
  }
  await rename(`${bin}.part`, bin);
  // Earlier versions' builds (tens of MB each) are no longer needed.
  for (const name of await readdir(dir)) {
    if (name.startsWith("pi-connectd-") && name !== `pi-connectd-${version}`)
      await rm(join(dir, name), { force: true });
  }
  // `pi-connect` on PATH, where `uv tool install` would have put it.
  const binDir = join(opts.home, ".local", "bin");
  await mkdir(binDir, { recursive: true });
  await writeFile(
    join(binDir, "pi-connect"),
    `#!/bin/sh\nexec ${shQuote(bin)} cli "$@"\n`,
    {
      mode: 0o755,
    },
  );
  return { bin, warning };
}

/** gh's own failures, as opposed to a build that failed verification. */
function cantCheck(stderr: string): boolean {
  return /unknown command|gh auth login|not logged in|authentication required|HTTP 401/i.test(
    stderr,
  );
}

/** Install or update the daemon, start it as a user service and wait until it answers. */
export async function install(opts: InstallOptions = {}): Promise<Installed> {
  const r = opts.run ?? run;
  const platform = opts.platform ?? process.platform;
  const env = opts.env ?? process.env;
  const home = opts.home ?? homedir();
  const source = opts.source ?? daemonSource();
  const warnings: string[] = [];
  /** The daemon's log, when it runs without a service manager. */
  let log: string | undefined;
  let bin: string;
  if (source) {
    // A git checkout: build the daemon from it, matching this extension exactly.
    const uvFix =
      "Install uv (https://docs.astral.sh/uv/), then run /connect again.";
    await must(r, "uv", ["--version"], uvFix);
    await must(r, "uv", ["tool", "install", "--reinstall", source], uvFix);
    bin = join(
      await must(r, "uv", ["tool", "dir", "--bin"], uvFix),
      "pi-connectd",
    );
  } else {
    const got = await download({ ...opts, run: r, platform, env, home });
    bin = got.bin;
    if (got.warning) warnings.push(got.warning);
  }

  if (platform === "darwin") {
    const plist = join(
      home,
      "Library",
      "LaunchAgents",
      `${LAUNCHD_LABEL}.plist`,
    );
    await mkdir(dirname(plist), { recursive: true });
    await writeFile(plist, launchdPlist(bin));
    const domain = `gui/${userInfo().uid}`;
    await r("launchctl", ["bootout", `${domain}/${LAUNCHD_LABEL}`]);
    await must(
      r,
      "launchctl",
      ["bootstrap", domain, plist],
      "Check Console.app for launchd errors.",
    );
  } else if (platform === "linux") {
    const exists = opts.exists ?? existsSync;
    const marker = join(stateDir(env, platform, home), UNMANAGED);
    if (exists("/run/systemd/system")) {
      await systemdService(
        r,
        env,
        home,
        bin,
        exists,
        warnings,
        opts.busWait ?? 5_000,
      );
      await rm(marker, { force: true });
    } else {
      // No systemd (a container or a cloud VM): run it ourselves, and again whenever Pi
      // starts and it isn't answering (revive).
      log = await unmanaged(bin, { ...opts, env, home, platform }, marker);
      warnings.push(
        "This machine has no systemd, so pi-connectd runs on its own: it keeps running " +
          "while the machine is up, and Pi starts it again after a restart.",
      );
    }
    if ((await r("tmux", ["-V"])).code !== 0)
      warnings.push(
        "To start Pi on this machine from your other machines, install tmux here.",
      );
  } else {
    throw new AdminError(
      `${platform} isn't supported yet`,
      "pi-connect runs on Linux and macOS.",
    );
  }

  const ready = opts.ready ?? daemonAnswers;
  const until = Date.now() + (opts.wait ?? 15_000);
  while (!(await ready())) {
    if (Date.now() > until)
      throw new AdminError(
        "pi-connectd didn't start",
        platform === "darwin"
          ? "Check Console.app for dev.pi-connect.daemon."
          : log
            ? `Check: ${log}`
            : "Check: journalctl --user -u pi-connect",
      );
    await new Promise((r2) => setTimeout(r2, 250));
  }
  return { bin, warning: warnings.length ? warnings.join(" ") : undefined };
}

/** Write and start the systemd user service. A shell without a session (su, sudo) has
 *  no XDG_RUNTIME_DIR: reach the user's manager through its directory, starting it
 *  with linger when there is none yet. */
async function systemdService(
  r: Run,
  env: NodeJS.ProcessEnv,
  home: string,
  bin: string,
  exists: (path: string) => boolean,
  warnings: string[],
  busWait: number,
): Promise<void> {
  const user = userInfo().username;
  let sdEnv = env;
  // `su` without `-` keeps another user's XDG_RUNTIME_DIR: as good as none.
  if (!env.XDG_RUNTIME_DIR || !mine(env.XDG_RUNTIME_DIR)) {
    const dir = join(USER_RUN, String(userInfo().uid));
    const bus = join(dir, "bus");
    if (!exists(bus)) {
      // No user manager runs: linger starts one (and keeps it after logout).
      await r("loginctl", ["enable-linger", user]);
      const until = Date.now() + busWait;
      while (!exists(bus) && Date.now() < until)
        await new Promise((r2) => setTimeout(r2, 250));
    }
    if (!exists(bus))
      throw new AdminError(
        "this shell has no systemd user session (usual after su or sudo)",
        `Log in to this machine directly as ${user}, or run: sudo loginctl enable-linger ${user}. Then /connect again.`,
      );
    sdEnv = {
      ...env,
      XDG_RUNTIME_DIR: dir,
      DBUS_SESSION_BUS_ADDRESS: `unix:path=${bus}`,
    };
  }
  const base = env.XDG_CONFIG_HOME || join(home, ".config");
  const unit = join(base, "systemd", "user", SERVICE);
  await mkdir(dirname(unit), { recursive: true });
  await writeFile(unit, systemdUnit(bin));
  const fix = "Check: journalctl --user -u pi-connect";
  await must(r, "systemctl", ["--user", "daemon-reload"], fix, sdEnv);
  await must(r, "systemctl", ["--user", "enable", SERVICE], fix, sdEnv);
  await must(r, "systemctl", ["--user", "restart", SERVICE], fix, sdEnv);
  const linger = await r("loginctl", [
    "show-user",
    user,
    "--property=Linger",
    "--value",
  ]);
  if (linger.stdout.trim() !== "yes") {
    const enabled = await r("loginctl", ["enable-linger", user]);
    if (enabled.code !== 0)
      warnings.push(
        `pi-connect stops when you log out of this machine. To keep it running: sudo loginctl enable-linger ${user}`,
      );
  }
}

/** Run the daemon without a service manager: stop the one running (an update), note
 *  the binary for revive(), and start it detached. Returns its log's path. */
async function unmanaged(
  bin: string,
  opts: InstallOptions & {
    env: NodeJS.ProcessEnv;
    home: string;
    platform: string;
  },
  marker: string,
): Promise<string> {
  const states = dirname(marker);
  await mkdir(states, { recursive: true, mode: 0o700 });
  await stopUnmanaged(opts, states);
  await writeFile(marker, `${JSON.stringify({ bin })}\n`, { mode: 0o600 });
  const log = join(states, "pi-connectd.log");
  (opts.start ?? startDetached)(bin, log);
  return log;
}

/** Stop the daemon that runs without a service manager, if one answers. Its pid file
 *  counts only then: a stale pid may be anyone's. SIGTERM, then SIGKILL; one that
 *  outlives both would keep answering as the old version, so that is an error. */
async function stopUnmanaged(opts: InstallOptions, states: string) {
  const ready = opts.ready ?? daemonAnswers;
  if (!(await ready())) return;
  const kill = opts.kill ?? ((pid, sig) => process.kill(pid, sig));
  const file = join(states, PID_FILE);
  const pid = Number((await readFile(file, "utf8").catch(() => "")).trim());
  if (!Number.isInteger(pid) || pid <= 1) return;
  const gone = () => {
    try {
      kill(pid, 0);
      return false;
    } catch {
      return true;
    }
  };
  const goneWithin = async (ms: number) => {
    const end = Date.now() + ms;
    while (!gone() && Date.now() < end)
      await new Promise((r2) => setTimeout(r2, 100));
    return gone();
  };
  for (const [signal, wait] of [
    ["SIGTERM", opts.stopWait ?? 10_000],
    ["SIGKILL", 2_000],
  ] as const) {
    try {
      kill(pid, signal);
    } catch {
      return; // gone already
    }
    if (await goneWithin(wait)) return;
  }
  throw new AdminError(
    `the running pi-connectd (pid ${pid}) didn't stop`,
    `Stop it (kill ${pid}), then run /connect again.`,
  );
}

/** Where no service manager runs the daemon (no systemd), start it when Pi starts and
 *  it doesn't answer: after a restart of the machine, or if it stopped. True if started. */
export async function revive(
  opts: Pick<
    InstallOptions,
    "env" | "home" | "ready" | "start" | "platform" | "exists"
  > = {},
): Promise<boolean> {
  const platform = opts.platform ?? process.platform;
  if (platform !== "linux") return false;
  // With systemd the service runs it, even if a marker came here in a shared home.
  if ((opts.exists ?? existsSync)("/run/systemd/system")) return false;
  const env = opts.env ?? process.env;
  const marker = join(
    stateDir(env, platform, opts.home ?? homedir()),
    UNMANAGED,
  );
  const saved = await readFile(marker, "utf8").catch(() => undefined);
  if (saved === undefined) return false;
  if (await (opts.ready ?? daemonAnswers)()) return false;
  const bin = (JSON.parse(saved) as { bin?: unknown }).bin;
  if (typeof bin !== "string" || !existsSync(bin)) return false;
  (opts.start ?? startDetached)(bin, join(dirname(marker), "pi-connectd.log"));
  return true;
}
