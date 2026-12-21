#!/usr/bin/env python3
"""Watchtower digest and alerts for the HQ Slack workspace.

Reads only the data files the collector already wrote (data/*.json) and posts to Slack with the
Watchtower app's bot token. It collects nothing itself and never writes to the repo.

    collector/run.sh digest.py daily            # yesterday's digest (UTC) -> the digest channel
    collector/run.sh digest.py alerts           # new alerts since the last run -> alert channels
    python3 collector/digest.py daily --dry-run # print instead of posting (no token needed)

Config: the "digest" block of watchtower.config.json (see watchtower.config.example.json):
channel (required), alerts_channel (default: channel), suite_channels {suite: channel},
org_channels {GitHub org: channel} (where a service's down/up alerts go), meter_alert (default 0.9),
ledger_stale_hours (default 36), collector_stale_hours (default 2).

Token: SLACK_BOT_TOKEN, or the file named by WATCHTOWER_SLACK_TOKEN_FILE
(default ~/.config/fgl-watchtower/slack-bot-token, mode 600). Scope: chat:write.

Alerts are deduplicated in $WATCHTOWER_STATE_DIR/digest/alerts.json: each condition posts once,
and once more after it clears and comes back. Service outages and the health module's infra alerts
also post when they clear.

Stdlib only, like the rest of the collector.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
UTC = timezone.utc
LIVE_FILES = ("factory", "subscriptions", "velocity", "health")  # what the digest reads
OTHER_FILES = ("ai_usage",)                                      # mentioned only when not collected yet


# ---------------------------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------------------------

def repo_dir() -> Path:
    return Path(os.environ.get("WATCHTOWER_REPO_DIR", HERE.parent)).resolve()


def state_dir() -> Path:
    return Path(os.environ.get("WATCHTOWER_STATE_DIR", HERE / "state")).resolve()


def load_config() -> dict:
    p = Path(os.environ.get("WATCHTOWER_CONFIG", HERE / "watchtower.config.json"))
    cfg = json.loads(p.read_text()) if p.exists() else {}
    d = dict(cfg.get("digest") or {})
    d.setdefault("meter_alert", 0.9)
    d.setdefault("ledger_stale_hours", 36)
    d.setdefault("collector_stale_hours", 2)
    d.setdefault("suite_channels", {})
    d.setdefault("org_channels", {})
    if d.get("channel"):
        d.setdefault("alerts_channel", d["channel"])
    return d


def load_data(base: Path) -> dict[str, dict]:
    out = {}
    for name in LIVE_FILES + OTHER_FILES:
        try:
            out[name] = json.loads((base / "data" / f"{name}.json").read_text())
        except (OSError, ValueError):
            out[name] = {}
    return out


def parse_ts(s: Any) -> datetime | None:
    if not isinstance(s, str) or not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def is_live(doc: dict) -> bool:
    return bool(doc) and not (doc.get("collector") or {}).get("mock", False)


def age_hours(doc: dict, now: datetime) -> float | None:
    t = parse_ts(doc.get("generated_at"))
    return None if t is None else (now - t).total_seconds() / 3600


# ---------------------------------------------------------------------------------------------
# Digest
# ---------------------------------------------------------------------------------------------

def money(x: float) -> str:
    return f"${x:,.0f}" if x >= 100 else f"${x:,.2f}"


def pct(x: Any) -> str:
    return f"{round(float(x) * 100)}%" if isinstance(x, (int, float)) else "?"


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def on_day(ts: Any, day: date) -> bool:
    t = parse_ts(ts)
    return t is not None and t.date() == day


def factory_lines(fac: dict, day: date, now: datetime, cfg: dict) -> list[str]:
    suites = fac.get("suites") or []
    if not is_live(fac) or not suites:
        return ["_No factory ledgers collected yet._"]
    lines, month = [], day.strftime("%Y-%m")
    for s in suites:
        name = s.get("suite", "?")
        if s.get("status") != "ok":
            lines.append(f"• *{name}*: ledger unreadable ({s.get('error') or 'unknown error'})")
            continue
        reqs = s.get("requests") or []
        merged = sum(on_day(r.get("merged_at"), day) for r in reqs)
        opened = sum(on_day(r.get("created_at"), day) for r in reqs)
        open_now = sum(r.get("status") == "open" for r in reqs)
        rows = [d for d in s.get("days") or [] if d.get("date") == day.isoformat()]
        usd = sum(float(d.get("api_usd") or 0) for d in rows)
        runs = sum(int(d.get("runs") or 0) for d in rows)
        errors = sum(int(d.get("errors") or 0) for d in rows)
        line = f"• *{name}*: {merged} merged · {opened} new · {open_now} open · {runs} runs"
        if errors:
            line += f" ({errors} failed)"
        line += f" · {money(usd)} API-equiv."
        m = next((m for m in s.get("months") or [] if m.get("month") == month), None)
        if m:
            spend = (m.get("spend") or {}).get("api_usd") or 0
            bits = [f"{m.get('merged', 0)} merged", f"{m.get('delivered_hours', 0):g} h delivered", money(float(spend))]
            if m.get("api_usd_per_delivered_hour") is not None:
                bits.append(f"{money(float(m['api_usd_per_delivered_hour']))}/h")
            if m.get("first_pass_rate") is not None:
                bits.append(f"{pct(m['first_pass_rate'])} first pass")
            line += f"\n    _{month}: " + " · ".join(bits) + "_"
        stale = age_hours(s, now)
        if stale is not None and stale > cfg["ledger_stale_hours"]:
            line += f"\n    :warning: ledger is {stale:.0f} h old"
        lines.append(line)
    return lines


def meter_lines(sub: dict) -> list[str]:
    if not is_live(sub) or not sub.get("meter"):
        return ["_No usage meter readings yet._"]
    latest: dict[str, dict] = {}
    for m in sub["meter"]:
        latest[m.get("account", "?")] = m  # rows are in time order; the last one wins
    roles = {a.get("label"): a.get("role", "") for a in sub.get("accounts") or []}
    lines = []
    for acct in sorted(latest):
        m = latest[acct]
        role = f" ({roles[acct]})" if roles.get(acct) else ""
        flag = " :warning:" if str(m.get("status", "")).startswith(("rejected", "allowed_warning")) else ""
        lines.append(f"• *{acct}*{role}: 5-hour {pct(m.get('five_hour'))} · week {pct(m.get('seven_day'))}{flag}")
    return lines


def velocity_lines(vel: dict, day: date) -> list[str]:
    row = next((d for d in vel.get("days") or [] if d.get("date") == day.isoformat()), None) if is_live(vel) else None
    if not row or not row.get("by_project"):
        return ["_No commits recorded._"]
    by_org: dict[str, dict] = {}
    for proj, v in row["by_project"].items():
        o = by_org.setdefault(proj.split("/")[0], {"commits": 0, "prs": 0, "claude": 0, "repos": 0})
        o["commits"] += int(v.get("commits") or 0)
        o["prs"] += int(v.get("prs") or 0)
        o["claude"] += int(v.get("claude") or 0)
        o["repos"] += 1
    lines = []
    for org, o in sorted(by_org.items(), key=lambda kv: -kv[1]["commits"]):
        lines.append(f"• *{org}*: {plural(o['commits'], 'commit')} ({o['claude']} with Claude) · "
                     f"{plural(o['prs'], 'PR')} · {plural(o['repos'], 'repo')}")
    return lines


def health_lines(h: dict) -> list[str]:
    if not is_live(h):
        return ["_Not collected yet._"]
    svcs = h.get("services") or []
    lines = []
    if svcs:
        online = sum(s.get("status") == "ONLINE" for s in svcs)
        line = f"• Services: {online}/{len(svcs)} online"
        for status, label in (("DEGRADED", "slow"), ("OFFLINE", "down")):
            names = [s.get("name", s.get("id", "?")) for s in svcs if s.get("status") == status]
            if names:
                line += f" · {label}: {', '.join(names)}"
        lines.append(line)
    infra = h.get("infra") or {}
    nodes = infra.get("nodes") or []
    if nodes:
        up = sum(n.get("status") == "online" for n in nodes)
        lines.append(f"• Proxmox nodes: {up}/{len(nodes)} online")
    for b in infra.get("backups") or []:
        if b.get("ok"):
            lines.append(f"• Backup {b.get('name', b.get('id'))}: {b.get('age_hours', 0):.0f} h old")
        else:
            lines.append(f"• :warning: Backup {b.get('name', b.get('id'))}: {b.get('problem') or b.get('error') or 'failed'}")
    for a in infra.get("alerts") or []:
        if a.get("level") in ("warn", "critical"):
            icon = ":rotating_light:" if a["level"] == "critical" else ":warning:"
            lines.append(f"• {icon} {a.get('title', a.get('id'))}")
    return lines or ["_Nothing checked._"]


def build_daily(data: dict, day: date, now: datetime, cfg: dict) -> str:
    parts = [f"*Watchtower digest · {day.strftime('%a %d %b %Y')}* (UTC day)",
             "", "*Factories*", *factory_lines(data["factory"], day, now, cfg),
             "", "*Claude accounts* (latest reading)", *meter_lines(data["subscriptions"]),
             "", "*Engineering*", *velocity_lines(data["velocity"], day),
             "", "*Health* (now)", *health_lines(data["health"])]
    missing = [n.replace("_", " ") for n in OTHER_FILES if not is_live(data.get(n) or {})]
    stale = [n for n in LIVE_FILES if is_live(data[n]) and (age_hours(data[n], now) or 0) > cfg["collector_stale_hours"]]
    notes = []
    if stale:
        notes.append(f":warning: collector data is stale: {', '.join(stale)}")
    if missing:
        notes.append(f"_Not collected yet: {', '.join(missing)}._")
    if notes:
        parts += ["", *notes]
    return "\n".join(parts)


# ---------------------------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------------------------

def current_alerts(data: dict, now: datetime, cfg: dict) -> dict[str, tuple]:
    """Conditions true right now: key -> (channel, text[, recovery text]). Keys are stable while a
    condition lasts; an alert with a recovery text also posts that when it clears."""
    out: dict[str, tuple] = {}
    alerts_ch, suite_ch = cfg.get("alerts_channel", ""), cfg.get("suite_channels") or {}

    sub = data["subscriptions"]
    if is_live(sub):
        latest: dict[str, dict] = {}
        for m in sub.get("meter") or []:
            latest[m.get("account", "?")] = m
        for acct, m in latest.items():
            for window, label, resets in (("five_hour", "5-hour", "five_hour_resets"), ("seven_day", "weekly", "seven_day_resets")):
                v = m.get(window)
                if isinstance(v, (int, float)) and v >= cfg["meter_alert"]:
                    when = ""
                    if isinstance(m.get(resets), (int, float)):
                        when = " Resets " + datetime.fromtimestamp(m[resets], UTC).strftime("%a %H:%M UTC") + "."
                    out[f"meter:{acct}:{window}:{m.get(resets)}"] = (
                        alerts_ch, f":hourglass: Claude account *{acct}* is at {pct(v)} of its {label} limit.{when}")

    fac = data["factory"]
    if is_live(fac):
        for s in fac.get("suites") or []:
            name = s.get("suite", "?")
            ch = suite_ch.get(name) or alerts_ch
            if s.get("status") != "ok":
                out[f"ledger-error:{name}"] = (ch, f":rotating_light: *{name}* factory ledger can't be read: {s.get('error') or 'unknown error'}")
                continue
            a = age_hours(s, now)
            if a is not None and a > cfg["ledger_stale_hours"]:
                out[f"ledger-stale:{name}"] = (ch, f":warning: *{name}* factory ledger hasn't been published for {a:.0f} h (nightly publish failing?)")

    h = data.get("health") or {}
    if is_live(h):
        org_ch = cfg.get("org_channels") or {}
        for svc in h.get("services") or []:
            if svc.get("status") == "OFFLINE":
                name = svc.get("name", svc.get("id", "?"))
                where = f" ({svc['host']})" if svc.get("host") else ""
                out[f"svc:{svc.get('id')}"] = (org_ch.get(svc.get("org")) or alerts_ch,
                                               f":red_circle: *{name}*{where} is down.",
                                               f":large_green_circle: *{name}* is back up.")
        for a in (h.get("infra") or {}).get("alerts") or []:
            if a.get("level") in ("warn", "critical"):
                icon = ":rotating_light:" if a["level"] == "critical" else ":warning:"
                detail = f" {a['detail']}" if a.get("detail") else ""
                out[f"infra:{a.get('id')}"] = (alerts_ch, f"{icon} {a.get('title', a.get('id'))}.{detail}",
                                               f":white_check_mark: Resolved: {a.get('title', a.get('id'))}")

    for n in LIVE_FILES:
        a = age_hours(data[n], now) if is_live(data[n]) else None
        if a is not None and a > cfg["collector_stale_hours"]:
            out[f"collector-stale:{n}"] = (alerts_ch, f":warning: Watchtower collector hasn't refreshed *{n}* for {a:.1f} h")
    return out


def load_active(state_path: Path) -> dict[str, dict]:
    """What's been posted and not cleared: key -> {"channel", "recovery"}."""
    try:
        active = json.loads(state_path.read_text()).get("active", {})
    except (OSError, ValueError):
        return {}
    if isinstance(active, list):  # older state: keys only
        return {k: {"channel": "", "recovery": None} for k in active}
    return active if isinstance(active, dict) else {}


def plan(current: dict[str, tuple], active: dict[str, dict]):
    """(new alerts to post, recoveries to post) as lists of (key, channel, text)."""
    fresh = [(k, v[0], v[1]) for k, v in sorted(current.items()) if k not in active]
    resolved = [(k, a.get("channel", ""), a["recovery"]) for k, a in sorted(active.items())
                if k not in current and a.get("recovery")]
    return fresh, resolved


def new_alerts(current: dict[str, tuple], state_path: Path) -> list[tuple[str, str, str]]:
    return plan(current, load_active(state_path))[0]


def save_active(active: dict[str, dict] | set[str], state_path: Path) -> None:
    if isinstance(active, set):
        active = {k: {"channel": "", "recovery": None} for k in active}
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"active": active}, indent=1, sort_keys=True) + "\n")
    tmp.replace(state_path)


# ---------------------------------------------------------------------------------------------
# Slack
# ---------------------------------------------------------------------------------------------

def slack_token() -> str:
    tok = os.environ.get("SLACK_BOT_TOKEN", "")
    if not tok:
        f = Path(os.path.expanduser(os.environ.get("WATCHTOWER_SLACK_TOKEN_FILE", "~/.config/fgl-watchtower/slack-bot-token")))
        tok = f.read_text().strip() if f.exists() else ""
    if not tok.startswith("xoxb-"):
        raise SystemExit("digest: no Slack bot token (SLACK_BOT_TOKEN or ~/.config/fgl-watchtower/slack-bot-token)")
    return tok


def post(token: str, channel: str, text: str) -> None:
    body = json.dumps({"channel": channel, "text": text, "unfurl_links": False, "unfurl_media": False}).encode()
    req = urllib.request.Request("https://slack.com/api/chat.postMessage", data=body, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        out = json.loads(resp.read().decode())
    if not out.get("ok"):
        raise RuntimeError(f"slack: {out.get('error', 'unknown error')}")  # Slack's error code only, never the token


# ---------------------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["daily", "alerts"])
    ap.add_argument("--date", help="daily: the UTC day to report (YYYY-MM-DD); default yesterday")
    ap.add_argument("--dry-run", action="store_true", help="print instead of posting; alerts state is not updated")
    args = ap.parse_args(argv)

    cfg, now = load_config(), datetime.now(UTC)
    data = load_data(repo_dir())
    if not args.dry_run and not cfg.get("channel"):
        raise SystemExit('digest: set "digest": {"channel": "C…"} in watchtower.config.json')

    if args.command == "daily":
        day = date.fromisoformat(args.date) if args.date else (now - timedelta(days=1)).date()
        text = build_daily(data, day, now, cfg)
        if args.dry_run:
            print(text)
        else:
            post(slack_token(), cfg["channel"], text)
        return 0

    state_path = state_dir() / "digest" / "alerts.json"
    current = current_alerts(data, now, cfg)
    active = load_active(state_path)
    fresh, resolved = plan(current, active)
    if args.dry_run:
        for _, ch, text in fresh + resolved:
            print(f"[{ch or '-'}] {text}")
        return 0
    token = slack_token() if fresh or resolved else ""
    for key, ch, text in fresh:
        try:
            post(token, ch, text)
            v = current[key]
            active[key] = {"channel": v[0], "recovery": v[2] if len(v) > 2 else None}
        except Exception as e:  # keep going; an unposted alert stays new and is retried next run
            print(f"digest: alert {key}: {e}", file=sys.stderr)
    for key, ch, text in resolved:
        try:
            post(token, ch, text)
            del active[key]
        except Exception as e:  # stays active, so the recovery is retried next run
            print(f"digest: recovery {key}: {e}", file=sys.stderr)
    for key in [k for k in active if k not in current and not active[k].get("recovery")]:
        del active[key]  # cleared, nothing to announce
    save_active(active, state_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
