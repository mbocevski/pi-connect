#!/bin/sh
# Build pi-connectd as one self-contained binary for this platform (ADR-001):
# a standalone CPython with the daemon and its locked dependencies installed,
# packed into a PyApp executable. Nothing is downloaded when it first runs.
#
#   scripts/build-daemon.sh <output file>
#
# Needs uv and rustup. PYAPP_VERSION, PYTHON_VERSION and RUST_VERSION pin the
# inputs, exact versions all, so two builds of one commit bundle the same things.
set -eu

out=${1:?usage: build-daemon.sh <output file>}
PYAPP_VERSION=${PYAPP_VERSION:-0.31.0}
PYTHON_VERSION=${PYTHON_VERSION:-3.13.18}
RUST_VERSION=${RUST_VERSION:-1.99.1}

root="$(cd "$(dirname "$0")/.." && pwd)"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# The daemon's wheel and its locked runtime dependencies, with hashes.
uv build --wheel --directory "$root/daemon" --out-dir "$work/dist" -q
uv export --directory "$root/daemon" --frozen --no-dev --no-emit-project \
	--format requirements-txt -o "$work/requirements.txt" -q

# A standalone CPython (python-build-standalone, as uv installs it), copied so
# the build never touches uv's own copy.
uv python install "$PYTHON_VERSION" -q
src=$(uv python find --managed-python "$PYTHON_VERSION")
src=$(cd "$(dirname "$src")/.." && pwd)
mkdir -p "$work/python"
cp -a "$src/." "$work/python/"
# uv marks its interpreters as externally managed; this copy is ours.
find "$work/python/lib" -maxdepth 2 -name EXTERNALLY-MANAGED -delete

uv pip install -q --python "$work/python/bin/python3" --require-hashes \
	-r "$work/requirements.txt"
uv pip install -q --python "$work/python/bin/python3" --no-deps "$work"/dist/*.whl

tar -C "$work/python" -czf "$work/python.tar.gz" .

# Its own line: inside the cargo command's prefix a failure would go unnoticed.
version=$(uv version --short --directory "$root/daemon")
rustup toolchain install "$RUST_VERSION" --profile minimal --no-self-update

PYAPP_PROJECT_NAME=pi-connectd \
	PYAPP_PROJECT_VERSION="$version" \
	PYAPP_EXEC_SPEC=pi_connect.__main__:main \
	PYAPP_DISTRIBUTION_PATH="$work/python.tar.gz" \
	PYAPP_DISTRIBUTION_PYTHON_PATH=bin/python3 \
	PYAPP_FULL_ISOLATION=1 \
	PYAPP_SKIP_INSTALL=1 \
	cargo "+$RUST_VERSION" install pyapp --version "$PYAPP_VERSION" --locked --force --root "$work/pyapp" -q

mkdir -p "$(dirname "$out")"
cp "$work/pyapp/bin/pyapp" "$out"
echo "$out"
