#!/usr/bin/env bash
# Forced command for a Proxmox node's telemetry key on the collector host (authorized_keys):
#   command="/home/phil/fgl-watchtower-collector/collector/node/receive-telemetry.sh proxmox1",restrict ssh-ed25519 AAAA... root@proxmox1
# The node name comes from authorized_keys, never from the node, so a node can only write its own file.
set -euo pipefail
node=${1:?node name}
[[ "$node" =~ ^[a-z0-9-]{1,32}$ ]] || exit 2
dir="${FGL_TELEMETRY_DIR:-$HOME/.local/state/fgl-watchtower/nodes}"
mkdir -p "$dir"
tmp=$(mktemp "$dir/.$node.XXXXXX")
trap 'rm -f "$tmp"' EXIT
head -c 1048576 > "$tmp"
/usr/bin/python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); assert isinstance(d, dict) and d.get("v") == 1' "$tmp"
mv "$tmp" "$dir/$node.json"
trap - EXIT
