# Run repo tools at the version pinned in mise.toml, even when the shell has not activated mise.
mx := "mise exec --"
# The extension's pnpm commands run in its folder.
ext := "mise exec -- pnpm --dir extension"
# The daemon's uv commands run in its folder.
py := "mise exec -- uv run --directory daemon"
# Its tests also get the relay the integration tests run against (scripts/fetch-relay.sh).
pytest := "PI_CONNECT_RELAY_BIN=$(scripts/fetch-relay.sh) mise exec -- uv run --directory daemon"

default:
    @just --list

# Install the pinned tools from mise.lock
tools:
    mise install --locked

# Install the locked dependencies of the daemon and the extension
deps:
    {{mx}} uv sync --locked --directory daemon
    {{ext}} install --frozen-lockfile

# Install the git hooks
hooks:
    {{mx}} prek install

# Run every hook on every tracked file
lint:
    {{mx}} prek run --all-files

# Run the daemon's and the extension's tests
test: test-daemon test-extension

# Run the daemon's tests
test-daemon:
    {{pytest}} pytest

# Run the extension's tests once
test-extension:
    {{ext}} exec vitest run

# Format the code and fix what can be fixed
fmt:
    {{py}} ruff format
    {{ext}} exec biome check --write .

# Type check the daemon and the extension
types:
    {{py}} ty check
    {{ext}} exec tsc -b

# Run the tests under coverage. The thresholds are in daemon/pyproject.toml and extension/vitest.config.ts
cov:
    {{pytest}} coverage run -m pytest
    {{py}} coverage report
    {{ext}} exec vitest run --coverage

# Build pi-connectd as one self-contained binary for this platform: just build-daemon dist/pi-connectd
build-daemon out="dist/pi-connectd":
    {{mx}} scripts/build-daemon.sh {{out}}

# Find unused files, dependencies and exports in the extension
unused:
    {{ext}} exec knip

# Check the locked dependencies for known vulnerabilities
audit:
    {{ext}} audit
    {{mx}} osv-scanner scan source --lockfile daemon/uv.lock --lockfile extension/pnpm-lock.yaml

# Show outdated tools and dependencies
outdated:
    {{mx}} mise outdated --bump
    {{mx}} uv tree --outdated --depth 1 --directory daemon
    {{ext}} outdated

# Lint the GitHub Actions workflows
workflows:
    {{mx}} actionlint
    {{mx}} zizmor .github/workflows

# Cut a release locally: just release 1.2.3. It bumps both versions, builds the changelog, commits and tags, but never pushes or publishes
release version:
    git diff --quiet
    git diff --cached --quiet
    {{mx}} uv version {{version}} --directory daemon
    {{ext}} version {{version}} --no-git-tag-version --no-git-checks
    {{mx}} towncrier build --yes --version {{version}}
    git add -A
    git commit -m "chore(release): {{version}}"
    git tag -a "v{{version}}" -m "Release {{version}}"
    {{mx}} uv build --directory daemon

# Prose lint only
prose:
    {{mx}} vale --no-wrap docs changelog.d *.md daemon/*.md

# Scan the whole git history for secrets
secrets:
    {{mx}} gitleaks git --redact -v

# Add a changelog fragment: just change added my-slug "What changed"
change type slug message:
    {{mx}} towncrier create --content "{{message}}" "+{{slug}}.{{type}}.md"

# Preview the changelog entries waiting for the next release
changelog:
    {{mx}} towncrier build --draft --version Unreleased

# Sync .github/rulesets/main.json and the required checks to GitHub (needs gh, as an admin)
apply-ruleset:
    scripts/apply-ruleset.sh
