#!/usr/bin/env bash
# Install Watchtower node telemetry on a Proxmox node. Run as root ON THE NODE:
#   curl -fsSL <raw URL of this file> | bash -s -- <collector user@host>
# It installs the exporter and a 5-minute timer, makes this node's own ssh key, and prints the one line to send
# back (a public key: safe to share). Nothing is sent until that line is added on the collector host.
set -euo pipefail
DEST=${1:?usage: install.sh user@collector-host}
BASE=${FGL_TELEMETRY_BASE:-https://raw.githubusercontent.com/FutureGadgetLabs-Watchtower/futuregadgetlabs-watchtower.github.io/main/collector/node}
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
install -d -m 755 /usr/local/lib/fgl-watchtower /var/lib/fgl-watchtower
install -d -m 700 /etc/fgl-watchtower
curl -fsSL "$BASE/fgl-node-telemetry.py" -o /usr/local/lib/fgl-watchtower/fgl-node-telemetry.py
chmod 755 /usr/local/lib/fgl-watchtower/fgl-node-telemetry.py
printf 'FGL_TELEMETRY_DEST=%s\n' "$DEST" > /etc/fgl-watchtower/telemetry.env
[ -f /etc/fgl-watchtower/telemetry_ed25519 ] || ssh-keygen -q -t ed25519 -N '' -C "fgl-telemetry@$(hostname)" -f /etc/fgl-watchtower/telemetry_ed25519
cat > /etc/systemd/system/fgl-node-telemetry.service <<UNIT
[Unit]
Description=Watchtower node telemetry (read-only storage and container health)
[Service]
Type=oneshot
EnvironmentFile=/etc/fgl-watchtower/telemetry.env
ExecStart=/usr/bin/python3 -I /usr/local/lib/fgl-watchtower/fgl-node-telemetry.py
Nice=10
UNIT
cat > /etc/systemd/system/fgl-node-telemetry.timer <<UNIT
[Unit]
Description=Watchtower node telemetry every 5 minutes
[Timer]
OnBootSec=2min
OnUnitActiveSec=5min
RandomizedDelaySec=30
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now fgl-node-telemetry.timer
/usr/bin/python3 -I /usr/local/lib/fgl-watchtower/fgl-node-telemetry.py --print > /dev/null && echo "exporter test: ok"
echo
echo "Send this line back (public key, safe to share):"
echo "$(hostname) $(cat /etc/fgl-watchtower/telemetry_ed25519.pub)"
