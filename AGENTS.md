# pi-connect

Your Pi sessions on every machine and device you own, end to end encrypted over AgentConnect.

## Layout

- `daemon/` is `pi-connectd`, in Python. `src/pi_connect/` holds the code, `tests/` the tests. `tests/integration/` runs real machines on a real AgentConnect relay, which `scripts/fetch-relay.sh` downloads (pinned, checksum checked); `just test-daemon` sets it up, and without it those tests are skipped. `daemon/uv.lock` pins agentconnect-sdk, ruff, ty, pytest and coverage.
- `extension/` is the Pi extension, in TypeScript. Pi loads `src/index.ts` as source, so there is no build step. Tests sit next to the code as `*.test.ts`, and `test-support/` holds the fake daemon they share. `extension/pnpm-lock.yaml` pins TypeScript, Vitest, Biome and knip.
- `docs/` holds the design: `ux.md` is the UX contract every change is held to, `protocol.md` the local socket and the wire messages, `adr/` the decisions.
- `.scratch/` is for plans, drafts and transcripts. Git ignores it.
- `mise.toml` and `mise.lock` pin Node, pnpm, uv and the repo tools.
- The repo holds two languages on purpose: the daemon and the extension speak one protocol and change together.

## Commands

- `just tools` installs the pinned tools, and `just deps` installs the locked packages of both parts. `just hooks` installs the git hooks. Run `just hooks` again after a pin changes.
- `just lint` runs every hook on every tracked file, so `git add` new files first.
- `just test` runs both test suites; `just test-daemon` and `just test-extension` run one. `just fmt` formats both, and `just types` runs ty and tsc.
- `just cov` runs both suites under coverage and fails below the thresholds in `daemon/pyproject.toml` and `extension/vitest.config.ts`.
- `just unused` runs knip on the extension. `just audit` checks both lockfiles for known vulnerabilities. `just outdated` lists outdated tools and packages. `just workflows` lints the GitHub Actions files.
- `just release <version>` bumps both versions, builds the changelog, commits, tags and builds the daemon. It never pushes or publishes.
- Run tools through `just` or `mise exec -- <tool>`, never the bare system copy, so the pinned version runs. Run the extension's tools with `pnpm exec` and the daemon's with `uv run`, so the locked version runs.
- Fix hook failures. Never use `--no-verify`.

## Conventions

- Conventional Commits. The commit-msg hook rejects anything else.
- Do not edit `CHANGELOG.md` by hand. Add one fragment in `changelog.d/` with `just change <type> <slug> "<message>"`.
- Never read, print or commit `.env`, `.envrc` or `.env.local`. They hold real values and are gitignored. List variable names only in `.env.example`.
- A change to the local socket or the wire messages updates `docs/protocol.md`, the daemon and the extension in the same commit.
- Install the extension's packages with `pnpm add`, so `pnpm-lock.yaml` changes with `package.json`. Do not disable the settings in `extension/pnpm-workspace.yaml`. If a dependency needs an install script, allow it by name and say why.
- Biome uses two-space indents because pnpm rewrites `package.json` that way. Do not change it.
- CI in `.github/workflows/ci.yml` runs the same hooks, both test suites with coverage, the audit, a secrets scan and a workflow lint. Pin every action by commit SHA.
