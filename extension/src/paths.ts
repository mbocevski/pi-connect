import { homedir, userInfo } from "node:os";
import { join } from "node:path";

/** The daemon's session socket. Must match the daemon's `paths.runtime_dir()`. */
export function socketPath(
  env: NodeJS.ProcessEnv = process.env,
  platform = process.platform,
): string {
  return join(runtimeDir(env, platform), "session.sock");
}

export function runtimeDir(
  env: NodeJS.ProcessEnv = process.env,
  platform = process.platform,
): string {
  if (env.PI_CONNECT_RUNTIME_DIR) return env.PI_CONNECT_RUNTIME_DIR;
  if (platform === "darwin")
    return join(homedir(), "Library", "Application Support", "pi-connect");
  if (env.XDG_RUNTIME_DIR) return join(env.XDG_RUNTIME_DIR, "pi-connect");
  return `/tmp/pi-connect-${userInfo().uid}`;
}
