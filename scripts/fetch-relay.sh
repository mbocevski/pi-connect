#!/bin/sh
# Download the AgentConnect relay the integration tests run against, pinned by
# version and checksum, into daemon/.relay/. Prints the binary's path.
set -eu

VERSION=v0.2.3
case "$(uname -s)-$(uname -m)" in
Linux-x86_64)
	ASSET=agentconnect-relay-x86_64-linux
	SHA256=21e6a5862e218ee2b4f149ed9c99306246103904df0021211fef1a47b1973eac
	;;
Linux-aarch64 | Linux-arm64)
	ASSET=agentconnect-relay-aarch64-linux
	SHA256=9570ad0fa06f37d85dd9b073711d220092e4a5cd350721972b807edef6d84e29
	;;
*)
	echo "no relay build for $(uname -s)-$(uname -m); set PI_CONNECT_RELAY_BIN to one you built" >&2
	exit 1
	;;
esac

dir="$(cd "$(dirname "$0")/.." && pwd)/daemon/.relay"
bin="$dir/$ASSET-$VERSION"
if [ ! -x "$bin" ]; then
	mkdir -p "$dir"
	tmp="$bin.part"
	curl -fsSL --retry 3 -o "$tmp" \
		"https://github.com/mbocevski/agent-connect/releases/download/$VERSION/$ASSET"
	echo "$SHA256  $tmp" | sha256sum -c --quiet -
	chmod +x "$tmp"
	mv "$tmp" "$bin"
fi
echo "$bin"
