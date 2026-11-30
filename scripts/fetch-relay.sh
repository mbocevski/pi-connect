#!/bin/sh
# Download the AgentConnect relay the integration tests run against, pinned by
# version and checksum, into daemon/.relay/. Prints the binary's path.
set -eu

VERSION=v0.1.0a4
case "$(uname -s)-$(uname -m)" in
Linux-x86_64)
	ASSET=agentconnect-relay-x86_64-linux
	SHA256=2431861e0205e50f3dd32709e842c579c45678af3729572d6fee0b83fa26f8f7
	;;
Linux-aarch64 | Linux-arm64)
	ASSET=agentconnect-relay-aarch64-linux
	SHA256=690ecb350c6f3ec90e7e05ee6fd597719a534661ef6ce811cd975b6e9f4fc825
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
