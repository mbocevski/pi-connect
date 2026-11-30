// Installing pi-connectd as a user service (ADR-001 "Service").
//
// From a git checkout (Pi installs a git package as a clone, so `daemon/` sits next to
// `extension/`) the daemon is built with `uv tool install`. Otherwise this extension's
// own version of the single-file build (ADR-001) is downloaded from the release and
// checked: its checksum always, its build provenance when gh can.

import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync } from "node:fs";
import { mkdir, readdir, rename, rm, writeFile } from "node:fs/promises";
import { homedir, userInfo } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { AdminError, call } from "./admin.ts";
import { VERSION } from "./version.ts";

interface RunResult {
  code: number;
  stdout: string;
  stderr: string;
}
export type Run = (cmd: string, args: string[]) => Promise<RunResult>;

const run: Run = (cmd, args) =>
  new Promise((done) => {
    execFile(cmd, args, { timeout: 300_000 }, (error, stdout, stderr) => {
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
): Promise<string> {
  const res = await r(cmd, args);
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
    const base = env.XDG_CONFIG_HOME || join(home, ".config");
    const unit = join(base, "systemd", "user", SERVICE);
    await mkdir(dirname(unit), { recursive: true });
    await writeFile(unit, systemdUnit(bin));
    const fix = "Check: journalctl --user -u pi-connect";
    await must(r, "systemctl", ["--user", "daemon-reload"], fix);
    await must(r, "systemctl", ["--user", "enable", SERVICE], fix);
    await must(r, "systemctl", ["--user", "restart", SERVICE], fix);
    const user = userInfo().username;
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
          : "Check: journalctl --user -u pi-connect",
      );
    await new Promise((r2) => setTimeout(r2, 250));
  }
  return { bin, warning: warnings.length ? warnings.join(" ") : undefined };
}
