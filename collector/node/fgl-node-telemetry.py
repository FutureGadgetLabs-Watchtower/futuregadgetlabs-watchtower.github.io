#!/usr/bin/env python3
"""Watchtower node telemetry: runs as root on each Proxmox node from a systemd timer (every 5 min), reads storage
and container health that the Proxmox API doesn't expose, and sends one JSON document to the Watchtower collector
host over ssh. The ssh key it uses can only run the receiver, which only stores this node's file.

Read-only: lvs/vgs, pvesh, pct list, and per running container /proc/mounts, df and the kernel log. Python 3
standard library only. Usage: fgl-node-telemetry.py [--print]   (--print shows the document instead of sending)."""

import json
import os
import re
import socket
import subprocess
import sys
import time

DEST = os.environ.get("FGL_TELEMETRY_DEST", "")  # user@collector-host, from /etc/fgl-watchtower/telemetry.env
KEY = "/etc/fgl-watchtower/telemetry_ed25519"
STATE = "/var/lib/fgl-watchtower"


def run(cmd, timeout=30):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.stdout if p.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def lvm():
    lvs = json.loads(run(["lvs", "--reportformat", "json", "--units", "b", "--nosuffix", "-o",
                          "lv_name,vg_name,lv_attr,lv_size,data_percent,metadata_percent,pool_lv"]) or '{"report":[{"lv":[]}]}')
    vgs = json.loads(run(["vgs", "--reportformat", "json", "--units", "b", "--nosuffix", "-o", "vg_name,vg_size,vg_free"])
                     or '{"report":[{"vg":[]}]}')
    lvs = lvs["report"][0]["lv"]
    pools, volumes = [], {}
    for lv in lvs:
        if lv["lv_attr"].startswith("t"):  # thin pool
            virt = sum(num(v["lv_size"]) or 0 for v in lvs if v["pool_lv"] == lv["lv_name"] and v["vg_name"] == lv["vg_name"])
            size = num(lv["lv_size"]) or 0
            pools.append({"vg": lv["vg_name"], "pool": lv["lv_name"], "size": size,
                          "data_pct": num(lv["data_percent"]), "meta_pct": num(lv["metadata_percent"]),
                          "virtual": virt, "overcommit": round(virt / size, 3) if size else None})
        elif lv["pool_lv"]:
            m = re.match(r"(?:vm|base)-(\d+)-disk-\d+$", lv["lv_name"])
            if m:
                volumes.setdefault(m.group(1), []).append({"lv": lv["lv_name"], "size": num(lv["lv_size"]),
                                                           "data_pct": num(lv["data_percent"])})
    vgroups = [{"vg": v["vg_name"], "size": num(v["vg_size"]), "free": num(v["vg_free"])} for v in vgs["report"][0]["vg"]]
    return pools, vgroups, volumes


def storages(node):
    try:
        rows = json.loads(run(["pvesh", "get", f"/nodes/{node}/storage", "--output-format", "json"]) or "[]")
    except ValueError:
        rows = []
    return [{"storage": s.get("storage"), "type": s.get("type"), "active": bool(s.get("active")),
             "enabled": bool(s.get("enabled", 1)), "shared": bool(s.get("shared")),
             "used": s.get("used"), "total": s.get("total")} for s in rows]


def oom_kills(since_s):
    out = run(["journalctl", "-k", "--since", f"-{int(since_s)}s", "-o", "cat", "--no-pager"])
    counts = {}
    for line in out.splitlines():
        if "oom-kill" in line or "Killed process" in line:
            m = re.search(r"/lxc/(\d+)", line)
            if m:
                counts[m.group(1)] = counts.get(m.group(1), 0) + 1
    return counts


# Runs inside a container that has Docker (as root, via pct exec). Prints one JSON object. Postgres containers are
# recognised by image name; their data directory is found from the container's mounts.
DOCKER_PROBE = r"""
command -v docker >/dev/null 2>&1 || { echo null; exit 0; }
python3 - <<'PY' 2>/dev/null || echo null
import json, subprocess, glob, os
def sh(*a, t=30):
    try:
        p = subprocess.run(list(a), capture_output=True, text=True, timeout=t)
        return p.stdout if p.returncode == 0 else ""
    except Exception:
        return ""
ps = [json.loads(l) for l in sh("docker", "ps", "-a", "--format", "{{json .}}").splitlines() if l.strip()]
conts = [{"name": c.get("Names"), "image": c.get("Image"), "state": c.get("State"), "status": c.get("Status")} for c in ps]
df = {}
for l in sh("docker", "system", "df", "--format", "{{json .}}").splitlines():
    try:
        d = json.loads(l)
        df[d.get("Type")] = {"size": d.get("Size"), "reclaimable": d.get("Reclaimable")}
    except ValueError:
        pass
dangling_images = len([x for x in sh("docker", "images", "-qf", "dangling=true").split() if x])
dangling_volumes = len([x for x in sh("docker", "volume", "ls", "-qf", "dangling=true").split() if x])
pg = []
for c in ps:
    if "postgres" not in (c.get("Image") or "").lower():
        continue
    name = c.get("Names")
    info = {"name": name, "running": c.get("State") == "running"}
    try:
        mounts = json.loads(sh("docker", "inspect", "-f", "{{json .Mounts}}", name) or "[]")
    except ValueError:
        mounts = []
    data = next((m.get("Source") for m in mounts if str(m.get("Destination", "")).startswith("/var/lib/postgresql")), None)
    if data:
        base = data if os.path.isdir(os.path.join(data, "pg_wal")) else os.path.join(data, "data")
        info["core_files"] = len(glob.glob(os.path.join(base, "core*")))
        wal = os.path.join(base, "pg_wal")
        info["wal_bytes"] = sum(os.path.getsize(os.path.join(wal, f)) for f in os.listdir(wal)) if os.path.isdir(wal) else None
    if info["running"]:
        try:
            info["ready"] = subprocess.run(["docker", "exec", name, "pg_isready", "-q"], capture_output=True, timeout=20).returncode == 0
        except Exception:
            info["ready"] = False
        size = sh("docker", "exec", name, "sh", "-c",
                  'psql -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-${POSTGRES_USER:-postgres}}" -Atc '
                  '"select sum(pg_database_size(datname)) from pg_database"').strip()
        info["db_bytes"] = int(size) if size.isdigit() else None
    pg.append(info)
print(json.dumps({"containers": conts, "df": df, "dangling_images": dangling_images,
                  "dangling_volumes": dangling_volumes, "postgres": pg}))
PY
"""


def docker_probe(vmid):
    out = run(["pct", "exec", vmid, "--", "sh", "-c", DOCKER_PROBE], timeout=90).strip().splitlines()
    try:
        return json.loads(out[-1]) if out else None
    except ValueError:
        return None


def containers(volumes, ooms):
    out = []
    for line in run(["pct", "list"]).splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2:
            continue
        vmid, status = parts[0], parts[1]
        ct = {"vmid": vmid, "status": status, "oom_kills": ooms.get(vmid, 0), "volumes": volumes.get(vmid, [])}
        if status == "running":
            probe = run(["pct", "exec", vmid, "--", "sh", "-c",
                         "awk '$2==\"/\"{print $4}' /proc/mounts | head -1; df -B1 --output=size,used / | tail -1;"
                         " cat /var/lib/fgl-watchtower/last-fstrim 2>/dev/null || true"], timeout=20).splitlines()
            if len(probe) >= 2:
                opts = probe[0].split(",")
                size_used = probe[1].split()
                ct["root_ro"] = "ro" in opts or any(o.startswith("emergency_ro") for o in opts)
                if len(size_used) == 2 and size_used[0].isdigit():
                    ct["root_used_pct"] = round(100 * int(size_used[1]) / max(1, int(size_used[0])), 1)
            ct["docker"] = docker_probe(vmid)
        out.append(ct)
    return out


def main():
    node = socket.gethostname()
    os.makedirs(STATE, exist_ok=True)
    last_path = os.path.join(STATE, "last-run")
    try:
        since = max(60, min(3600, time.time() - os.path.getmtime(last_path) + 30))
    except OSError:
        since = 360
    pools, vgroups, volumes = lvm()
    trim = os.path.join(STATE, "last-fstrim")
    doc = {
        "v": 1, "node": node, "ts": int(time.time()),
        "thin_pools": pools, "volume_groups": vgroups, "storages": storages(node),
        "containers": containers(volumes, oom_kills(since)),
        "last_fstrim": int(os.path.getmtime(trim)) if os.path.exists(trim) else None,
    }
    body = json.dumps(doc, separators=(",", ":"))
    if "--print" in sys.argv:
        print(json.dumps(doc, indent=1))
        return 0
    if not DEST:
        print("FGL_TELEMETRY_DEST is not set", file=sys.stderr)
        return 1
    p = subprocess.run(["ssh", "-i", KEY, "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                        "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={STATE}/known_hosts", DEST],
                       input=body, capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        print(f"send failed: {p.stderr.strip()[-300:]}", file=sys.stderr)
        return 1
    open(last_path, "w").close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
