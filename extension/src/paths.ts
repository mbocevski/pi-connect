import { statSync } from "node:fs";
import { homedir, userInfo } from "node:os";
import { join } from "node:path";

/** Where systemd makes each user's runtime directory. */
export const USER_RUN = "/run/user";

/** The daemon's session socket. Must match the daemon's `paths.runtime_dir()`. */
export function socketPath(
  env: NodeJS.ProcessEnv = process.env,
  platform = process.platform,
): string {
  return join(runtimeDir(env, platform), "session.sock");
}

/** Must match the daemon's `paths.runtime_dir()`. Without `XDG_RUNTIME_DIR` (a shell
 *  from su or sudo, or no systemd): systemd's directory for this user when it exists,
 *  as the user service sees it, else /tmp. */
export function runtimeDir(
  env: NodeJS.ProcessEnv = process.env,
  platform = process.platform,
  userRun = USER_RUN,
): string {
  if (env.PI_CONNECT_RUNTIME_DIR) return env.PI_CONNECT_RUNTIME_DIR;
  if (platform === "darwin")
    return join(homedir(), "Library", "Application Support", "pi-connect");
  if (env.XDG_RUNTIME_DIR) return join(env.XDG_RUNTIME_DIR, "pi-connect");
  const uid = userInfo().uid;
  const mine = join(userRun, String(uid));
  try {
    if (statSync(mine).uid === uid) return join(mine, "pi-connect");
  } catch {
    // no such directory: no systemd here
  }
  return `/tmp/pi-connect-${uid}`;
}

/** Must match the daemon's `state.state_dir()`. */
export function stateDir(
  env: NodeJS.ProcessEnv = process.env,
  platform = process.platform,
  home = homedir(),
): string {
  if (env.PI_CONNECT_STATE_DIR) return env.PI_CONNECT_STATE_DIR;
  if (platform === "darwin")
    return join(home, "Library", "Application Support", "pi-connect");
  return join(
    env.XDG_STATE_HOME || join(home, ".local", "state"),
    "pi-connect",
  );
}
