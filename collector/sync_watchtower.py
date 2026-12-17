#!/usr/bin/env python3
"""Watchtower collector.

Runs on a Proxmox node (systemd timer or cron). Gathers telemetry, rewrites data/*.json in this
repo, and commits + pushes so the GitHub Pages workflow rebuilds the static site. The site never
calls the homelab, so when this script stops running the site keeps serving the last push and
shows it as cached/STALE.

Standard library only (Python 3.10+), so it runs on a stock Proxmox host without pip.

    python3 collector/sync_watchtower.py                 # collect everything, commit, push
    python3 collector/sync_watchtower.py --only health   # one module
    python3 collector/sync_watchtower.py --dry-run       # print what would change, write nothing
    python3 collector/sync_watchtower.py --no-push       # write + commit locally only

Modules fail independently: if GitHub is unreachable, health still updates, and the previous
velocity.json is kept as it was.
"""

from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import logging
import os
import re
import socket
import ssl
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

VERSION = "0.2.0"
SCHEMA_VERSION = 1
VELOCITY_SCHEMA_VERSION = 2
HERE = Path(__file__).resolve().parent
log = logging.getLogger("watchtower")

UTC = dt.timezone.utc


def now_utc() -> dt.datetime:
    return dt.datetime.now(UTC).replace(microsecond=0)


def iso(t: dt.datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def monday(d: dt.date) -> dt.date:
    return d - dt.timedelta(days=d.weekday())


# ---------------------------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------------------------


def load_dotenv(path: Path) -> None:
    """Minimal .env loader. Real environment variables win over the file."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip().strip('"').strip("'")
        os.environ.setdefault(k.strip(), v)


class Config:
    def __init__(self) -> None:
        load_dotenv(HERE / ".env")
        self.repo_dir = Path(os.environ.get("WATCHTOWER_REPO_DIR", HERE.parent)).resolve()
        self.data_dir = self.repo_dir / "data"
        self.state_dir = Path(os.environ.get("WATCHTOWER_STATE_DIR", HERE / "state")).resolve()
        self.node_name = os.environ.get("WATCHTOWER_NODE_NAME", socket.gethostname())
        cfg_path = Path(os.environ.get("WATCHTOWER_CONFIG", HERE / "watchtower.config.json"))
        if not cfg_path.exists():
            fallback = HERE / "watchtower.config.example.json"
            log.warning("%s not found, using %s", cfg_path.name, fallback.name)
            cfg_path = fallback
        self.targets: dict[str, Any] = json.loads(cfg_path.read_text())

        self.github_api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
        # GitHub App (preferred): one app installed on every org; short-lived per-org tokens are minted on demand.
        self.github_app_id = os.environ.get("GITHUB_APP_ID", "")
        self.github_app_key = os.path.expanduser(os.environ.get("GITHUB_APP_KEY", ""))
        self.app = GitHubApp(self)
        self.http_timeout = float(os.environ.get("HEALTH_HTTP_TIMEOUT", "8"))
        self.degraded_ms = int(os.environ.get("HEALTH_DEGRADED_MS", "800"))
        self.history_len = int(os.environ.get("HEALTH_HISTORY_LEN", "48"))

        self.pve_api_url = os.environ.get("PVE_API_URL", "")  # e.g. https://127.0.0.1:8006/api2/json
        self.pve_token_id = os.environ.get("PVE_TOKEN_ID", "")  # user@pam!watchtower
        self.pve_token_secret = os.environ.get("PVE_TOKEN_SECRET", "")
        self.pve_verify_tls = os.environ.get("PVE_VERIFY_TLS", "false").lower() == "true"

        self.git_remote = os.environ.get("GIT_REMOTE", "origin")
        self.git_branch = os.environ.get("GIT_BRANCH", "main")
        self.git_author = os.environ.get("GIT_AUTHOR", "Watchtower Collector <watchtower@localhost>")
        self.heartbeat_minutes = int(os.environ.get("SYNC_HEARTBEAT_MINUTES", "60"))

    @property
    def orgs(self) -> list[dict]:
        return self.targets.get("orgs", [])

    @property
    def projects(self) -> list[dict]:
        return self.targets.get("projects", [])

    def github_token(self, org: str) -> str:
        """The GitHub App's installation token for this org when the App is configured.

        Otherwise a PAT: fine-grained PATs are scoped to one owner, so GITHUB_TOKEN__FG_POLYLABS
        overrides GITHUB_TOKEN for org FG-PolyLabs.
        """
        if self.app.enabled:
            return self.app.token(org)
        key = "GITHUB_TOKEN__" + re.sub(r"[^A-Z0-9]", "_", org.upper())
        return os.environ.get(key) or os.environ.get("GITHUB_TOKEN", "")


def collector_meta(cfg: Config, started: float) -> dict:
    return {
        "host": cfg.node_name,
        "version": VERSION,
        "run_id": iso(now_utc()),
        "duration_ms": int((time.monotonic() - started) * 1000),
        "mock": False,
    }


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json_atomic(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(path)


# ---------------------------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------------------------


def http_json(url: str, *, method: str = "GET", headers: dict | None = None, body: Any = None,
              timeout: float = 20, context: ssl.SSLContext | None = None, retries: int = 3) -> Any:
    """JSON request. Retries 5xx and network errors with backoff (GitHub GraphQL 502s on heavy pages)."""
    for attempt in range(retries + 1):
        try:
            return _http_json(url, method=method, headers=headers, body=body, timeout=timeout, context=context)
        except urllib.error.HTTPError as e:
            if e.code < 500 or attempt == retries:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == retries:
                raise
        time.sleep(2 * (attempt + 1))


def _http_json(url: str, *, method: str, headers: dict | None, body: Any, timeout: float,
               context: ssl.SSLContext | None) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/json",
        "User-Agent": f"fgl-watchtower-collector/{VERSION}",
        **({"Content-Type": "application/json"} if data else {}),
        **(headers or {}),
    })
    with urllib.request.urlopen(req, timeout=timeout, context=context) as r:
        return json.loads(r.read().decode())


# ---------------------------------------------------------------------------------------------
# GitHub App auth: JWT signed with openssl (keeps the collector stdlib-only), per-org install tokens
# ---------------------------------------------------------------------------------------------


def _b64url(b: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class GitHubApp:
    """Read-only access to every org the Watchtower GitHub App is installed on.

    Tokens live in memory only and expire within the hour; nothing is written to disk.
    """

    def __init__(self, cfg: "Config"):
        self.cfg = cfg
        self._installs: dict[str, int] | None = None
        self._tokens: dict[str, tuple[str, float]] = {}

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.github_app_id and self.cfg.github_app_key)

    def _jwt(self) -> str:
        now = int(time.time())
        head = _b64url(b'{"alg":"RS256","typ":"JWT"}')
        body = _b64url(json.dumps({"iat": now - 60, "exp": now + 540, "iss": self.cfg.github_app_id}).encode())
        sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", self.cfg.github_app_key, "-binary"],
                             input=f"{head}.{body}".encode(), capture_output=True, check=True).stdout
        return f"{head}.{body}.{_b64url(sig)}"

    def _api(self, path: str, auth: str, **kw: Any) -> Any:
        return http_json(self.cfg.github_api.rstrip("/") + path,
                         headers={"Authorization": auth, "X-GitHub-Api-Version": "2022-11-28"}, **kw)

    def installations(self) -> dict[str, int]:
        if self._installs is None:
            self._installs = {}
            page = 1
            while True:
                batch = self._api(f"/app/installations?per_page=100&page={page}", f"Bearer {self._jwt()}")
                for i in batch:
                    self._installs[i["account"]["login"]] = i["id"]
                if len(batch) < 100:
                    break
                page += 1
        return self._installs

    def token(self, org: str) -> str:
        tok, exp = self._tokens.get(org, ("", 0.0))
        if tok and exp - time.time() > 300:
            return tok
        inst = self.installations().get(org)
        if not inst:
            raise RuntimeError(f"the GitHub App is not installed on {org}")
        res = self._api(f"/app/installations/{inst}/access_tokens", f"Bearer {self._jwt()}", method="POST", body={})
        self._tokens[org] = (res["token"], parse_iso(res["expires_at"]).timestamp())
        return res["token"]

    def repos(self, org: str) -> list[dict]:
        out, page = [], 1
        while True:
            batch = self._api(f"/installation/repositories?per_page=100&page={page}", f"token {self.token(org)}")
            out += batch["repositories"]
            if len(out) >= batch["total_count"] or not batch["repositories"]:
                return out
            page += 1


# ---------------------------------------------------------------------------------------------
# GitHub aggregator (GraphQL + REST)
# ---------------------------------------------------------------------------------------------


class GitHub:
    def __init__(self, cfg: Config):
        self.cfg = cfg

    def _headers(self, org: str) -> dict:
        tok = self.cfg.github_token(org)
        if not tok:
            raise RuntimeError(f"no GitHub token for {org}: set GITHUB_TOKEN or a per-org override")
        return {"Authorization": f"Bearer {tok}", "X-GitHub-Api-Version": "2022-11-28"}

    def graphql(self, org: str, query: str, variables: dict) -> dict:
        url = self.cfg.github_api.rstrip("/") + "/graphql"
        res = http_json(url, method="POST", headers=self._headers(org), body={"query": query, "variables": variables})
        if res.get("errors"):
            raise RuntimeError(f"GraphQL error for {org}: {res['errors'][0].get('message')}")
        return res["data"]

    def rest(self, org: str, path: str, params: dict | None = None) -> Any:
        qs = ("?" + urllib.parse.urlencode(params)) if params else ""
        return http_json(self.cfg.github_api.rstrip("/") + path + qs, headers=self._headers(org))

    # -- default-branch history, newest first, stopping at commits already cached ---------------
    HISTORY_Q = """
    query($owner:String!, $name:String!, $cursor:String, $n:Int!) {
      repository(owner:$owner, name:$name) {
        defaultBranchRef { target { ... on Commit {
          history(first:$n, after:$cursor) {
            pageInfo { hasNextPage endCursor }
            nodes { oid authoredDate additions deletions message parents { totalCount } author { name user { login } } }
          }
        } } }
      }
    }"""

    def commit_history(self, org: str, repo: str, known: set[str]) -> list[dict]:
        """New default-branch commits (not in `known`), newest first. Pages are kept small because
        GraphQL times out (502) on 100-commit pages that carry diff stats."""
        out, cursor = [], None
        while True:
            d = self.graphql(org, self.HISTORY_Q, {"owner": org, "name": repo, "cursor": cursor, "n": 40})
            ref = (d.get("repository") or {}).get("defaultBranchRef")
            if not ref:
                return out  # empty repo
            hist = ref["target"]["history"]
            for n in hist["nodes"]:
                if n["oid"] in known:
                    return out
                out.append(n)
            if not hist["pageInfo"]["hasNextPage"]:
                return out
            cursor = hist["pageInfo"]["endCursor"]

    # -- merged PRs for one org in a date range (search caps at 1000 hits, so callers go month by month)
    PRS_Q = """
    query($q:String!, $cursor:String) {
      search(query:$q, type:ISSUE, first:100, after:$cursor) {
        pageInfo { hasNextPage endCursor }
        nodes { ... on PullRequest { mergedAt repository { name } } }
      }
    }"""

    def merged_prs(self, org: str, start: dt.date, end: dt.date) -> list[tuple[str, str]]:
        """[(repo name, mergedAt iso)] for PRs merged in [start, end]."""
        out, cursor = [], None
        q = f"org:{org} is:pr is:merged merged:{start.isoformat()}..{end.isoformat()}"
        while True:
            d = self.graphql(org, self.PRS_Q, {"q": q, "cursor": cursor})["search"]
            out += [(n["repository"]["name"], n["mergedAt"]) for n in d["nodes"] if n and n.get("mergedAt")]
            if not d["pageInfo"]["hasNextPage"]:
                return out
            cursor = d["pageInfo"]["endCursor"]

    def releases(self, org: str, repo: str, limit: int = 20) -> list[dict]:
        return self.rest(org, f"/repos/{org}/{repo}/releases", {"per_page": limit})

    def roadmap_issues(self, org: str, repo: str, label: str) -> list[dict]:
        return self.rest(org, f"/repos/{org}/{repo}/issues", {"labels": label, "state": "all", "per_page": 100})


# ---------------------------------------------------------------------------------------------
# Velocity: every commit the GitHub App can see, cached per repo, published as daily totals
# ---------------------------------------------------------------------------------------------

# Defaults for watchtower.config.json "velocity"; every key can be overridden there.
VELOCITY_DEFAULTS: dict[str, Any] = {
    "timezone": "UTC",
    "include_orgs": [],               # empty = every org the App is installed on
    "exclude_orgs": [],
    "exclude_repos": [],              # "Org/repo"; e.g. data repos that a bot commits to under a human login
    "exclude_forks": True,
    "session_gap_minutes": 120,       # commits closer than this belong to one working session
    "session_lead_minutes": 30,       # work before a session's first commit
    "max_lines_per_commit": 5000,     # caps generated / vendored commits so they can't swamp the totals
    "automated_message_patterns": [r"^auto[ -]?update\b", r"^chore\(data\)", r"^data: sync\b", r"\[skip ci\]"],
    "file_fetch_budget": 600,         # per-commit file stats fetched per run; --backfill-files lifts the cap
    "file_rules": {},                 # extra regexes per category, tried before the built-in ones
    "publish_senior": True,           # off while calibrating, so the judge's numbers stay blind until you've scored
}

# File classification for code-only line counts and the judge's diffs. First match wins, in this order.
FILE_RULES: list[tuple[str, list[str]]] = [
    ("excluded", [
        r"(^|/)(package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|bun\.lockb?|poetry\.lock|uv\.lock|Pipfile\.lock"
        r"|Cargo\.lock|go\.sum|Gemfile\.lock|composer\.lock|flake\.lock)$",
        r"(^|/)(dist|build|out|node_modules|vendor|\.next|\.nuxt|coverage|__snapshots__|__pycache__|\.venv|site-packages)/",
        r"\.(min\.js|min\.css|map|lock|snap)$", r"(_pb2(_grpc)?\.py|\.pb\.go|\.generated\.[a-z]+)$",
        r"\.(csv|tsv|jsonl|ndjson|parquet|xlsx?|sqlite3?|db|pkl|npy|h5)$",
        r"(^|/)(data|datasets|fixtures|snapshots|samples|seeds?|seed-data|testdata|mock-data)/.*\.(json|ya?ml|xml|txt|html|csv)$",
        r"\.(png|jpe?g|gif|webp|avif|ico|icns|svg|pdf|woff2?|ttf|otf|eot|mp[34]|wav|mov|webm|zip|gz|tgz|tar|7z|wasm|bin|exe|dll|so|dylib)$",
    ]),
    ("test", [r"(^|/)(tests?|__tests__|specs?|e2e|cypress|playwright)/",
              r"(_test\.(go|py|rs)|\.(test|spec)\.[cm]?[jt]sx?|(^|/)test_[^/]*\.py|(^|/)conftest\.py)$"]),
    ("docs", [r"\.(md|mdx|rst|adoc|txt)$", r"(^|/)(LICENSE|CHANGELOG|AUTHORS)[^/]*$"]),
    ("config", [r"\.(ya?ml|toml|ini|cfg|conf|properties|env\.example|tf|tfvars|hcl|nix)$",
                r"(^|/)(Dockerfile[^/]*|Containerfile|Makefile|Procfile|Caddyfile|docker-compose[^/]*|\.[a-z]+rc|\.gitignore|\.dockerignore)$",
                r"(^|/)\.github/", r"\.json$"]),
]
CODE_CATS = ("code", "test", "config")  # what the judge reads and "code lines" counts; docs are tallied apart


def file_classifier(vcfg: dict) -> Callable[[str], str]:
    extra = vcfg.get("file_rules") or {}
    rules = [(cat, [re.compile(rx, re.I) for rx in extra.get(cat, []) + rxs]) for cat, rxs in FILE_RULES]
    rules += [(cat, [re.compile(rx, re.I) for rx in rxs]) for cat, rxs in extra.items() if cat not in dict(FILE_RULES)]

    def classify(path: str) -> str:
        for cat, rxs in rules:
            if any(rx.search(path) for rx in rxs):
                return cat
        return "code"
    return classify
ORG_PALETTE = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef",
               "#5ab4c4", "#c46a3a", "#8fa83a", "#b45fb0", "#6f86d6"]
EMPTY_DAY = {"commits": 0, "additions": 0, "deletions": 0, "claude": 0, "hours": 0.0, "prs": 0,
             "code": 0, "docs": 0, "tests": 0, "sets": 0, "unclassified": 0,
             "senior": 0.0, "senior_low": 0.0, "senior_high": 0.0, "judged": 0,
             "written": 0, "reworked": 0}
CLAUDE_TRAILER = re.compile(r"^co-authored-by:\s*claude\b", re.I | re.M)


def _commit_record(n: dict) -> dict:
    """What the collector keeps per commit (on the collector host only; never published)."""
    msg = n.get("message") or ""
    return {
        "oid": n["oid"], "t": n["authoredDate"],
        "login": ((n.get("author") or {}).get("user") or {}).get("login") or "",
        "add": n.get("additions") or 0, "del": n.get("deletions") or 0,
        "merge": (n.get("parents") or {}).get("totalCount", 1) > 1,
        "claude": bool(CLAUDE_TRAILER.search(msg)),
        "subj": msg.splitlines()[0][:200] if msg else "",
    }


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))
    tmp.replace(path)


def sync_commit_cache(cfg: Config, vcfg: dict, full: bool = False) -> tuple[list[dict], list[dict]]:
    """Refresh the per-repo commit cache from GitHub. Returns (repos, commits).

    A repo is only queried when its pushed_at moved since the last run, so a 15-minute timer costs a
    handful of API calls. `full` re-reads every repo from scratch (after a force-push or a pattern change).
    """
    gh = GitHub(cfg)
    store = cfg.state_dir / "velocity"
    meta_path = store / "repos.json"
    meta = {} if full else (read_json(meta_path, {}) or {})
    include, exclude_orgs = set(vcfg["include_orgs"]), set(vcfg["exclude_orgs"])
    exclude_repos = set(vcfg["exclude_repos"])
    repos, commits = [], []
    for org in sorted(cfg.app.installations()):
        if (include and org not in include) or org in exclude_orgs:
            continue
        for r in cfg.app.repos(org):
            full_name = f"{org}/{r['name']}"
            if full_name in exclude_repos or (r.get("fork") and vcfg["exclude_forks"]):
                continue
            path = store / "commits" / (full_name.replace("/", "__") + ".jsonl")
            cached = [] if full else _read_jsonl(path)
            if full or not path.exists() or meta.get(full_name, {}).get("pushed_at") != r.get("pushed_at"):
                try:
                    new = gh.commit_history(org, r["name"], {c["oid"] for c in cached})
                except Exception as e:  # noqa: BLE001 - keep what we had for this repo, carry on
                    log.warning("velocity: %s failed, keeping cached history: %s", full_name, e)
                else:
                    if new:
                        cached = [_commit_record(n) for n in new] + cached
                        _write_jsonl(path, cached)
                        log.info("velocity: %s +%d commits", full_name, len(new))
                    elif not path.exists():
                        _write_jsonl(path, [])
                    meta[full_name] = {"pushed_at": r.get("pushed_at")}
            repos.append({"id": full_name, "org": org, "name": r["name"], "private": bool(r.get("private")),
                          "archived": bool(r.get("archived"))})
            commits += [{**c, "project": full_name} for c in cached]
    write_json_atomic(meta_path, meta)
    return repos, commits


def merged_pr_days(cfg: Config, orgs: list[str], first: dt.date, tz: ZoneInfo) -> Counter:
    """{(Org/repo, local date): merged PRs}. Closed months are cached; only the last two are re-queried."""
    gh = GitHub(cfg)
    cache_path = cfg.state_dir / "velocity" / "prs.json"
    cache = read_json(cache_path, {}) or {}
    today = now_utc().date()
    recent = {(today.replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m"), today.strftime("%Y-%m")}
    out: Counter = Counter()
    for org in orgs:
        m = first.replace(day=1)
        while m <= today:
            key = f"{org}:{m:%Y-%m}"
            nxt = (m.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
            if key not in cache or m.strftime("%Y-%m") in recent:
                try:
                    cache[key] = gh.merged_prs(org, m, nxt - dt.timedelta(days=1))
                except Exception as e:  # noqa: BLE001
                    log.warning("velocity: PR search %s failed: %s", key, e)
            for repo, merged_at in cache.get(key, []):
                out[(f"{org}/{repo}", parse_iso(merged_at).astimezone(tz).date().isoformat())] += 1
            m = nxt
    write_json_atomic(cache_path, cache)
    return out


PATCH_LINES_PER_FILE = 400
PATCH_LINES_PER_COMMIT = 4000


def sync_commit_files(cfg: Config, vcfg: dict, work: list[dict], budget: int | None) -> dict[str, list]:
    """Per-file stats for every counted commit: {oid: [[path, status, additions, deletions], ...]}.

    Fetched once per commit (REST /commits/{sha}) and cached under state/velocity/files. The diff text of
    non-excluded files is kept too (state/velocity/diffs, gzip, truncated) for the change-set judge; it
    never leaves the collector host. `budget` caps fetches per run so a 15-minute timer stays quick.
    """
    import concurrent.futures as cf
    import gzip

    store = cfg.state_dir / "velocity"
    classify = file_classifier(vcfg)
    known: dict[str, list] = {}
    for proj in {c["project"] for c in work}:
        for row in _read_jsonl(store / "files" / (proj.replace("/", "__") + ".jsonl")):
            known[row["oid"]] = row["files"]
    todo = [c for c in reversed(work) if c["oid"] not in known]  # newest first, so recent weeks fill in first
    if budget is not None:
        todo = todo[:budget]
    if not todo:
        return known
    for org in {c["project"].split("/")[0] for c in todo}:
        cfg.app.token(org)  # mint tokens up front; the workers only read them

    gh = GitHub(cfg)

    def fetch(c: dict) -> tuple[dict, list, dict] | None:
        org, repo = c["project"].split("/", 1)
        try:
            res = gh.rest(org, f"/repos/{org}/{repo}/commits/{c['oid']}")
        except Exception as e:  # noqa: BLE001
            log.warning("velocity: files for %s@%s failed: %s", c["project"], c["oid"][:10], e)
            return None
        files, patches, budget_lines = [], {}, PATCH_LINES_PER_COMMIT
        for f in res.get("files") or []:
            files.append([f["filename"], f.get("status", ""), f.get("additions", 0), f.get("deletions", 0)])
            patch = f.get("patch")
            if patch and budget_lines > 0 and classify(f["filename"]) != "excluded":
                lines = patch.splitlines()[:min(PATCH_LINES_PER_FILE, budget_lines)]
                budget_lines -= len(lines)
                patches[f["filename"]] = "\n".join(lines)
        return c, files, patches

    fetched: dict[str, list[dict]] = defaultdict(list)
    with cf.ThreadPoolExecutor(max_workers=6) as pool:
        for res in pool.map(fetch, todo):
            if not res:
                continue
            c, files, patches = res
            known[c["oid"]] = files
            fetched[c["project"]].append({"oid": c["oid"], "files": files})
            if patches:
                d = store / "diffs" / c["project"].replace("/", "__")
                d.mkdir(parents=True, exist_ok=True)
                (d / f"{c['oid']}.json.gz").write_bytes(gzip.compress(json.dumps(patches).encode()))
    for proj, rows in fetched.items():
        path = store / "files" / (proj.replace("/", "__") + ".jsonl")
        _write_jsonl(path, _read_jsonl(path) + rows)
    log.info("velocity: file stats for %d commits (%d still to fetch)", sum(map(len, fetched.values())),
             sum(1 for c in work if c["oid"] not in known))
    return known


GENERATED_DATA_EXT = re.compile(r"\.(json|html?|xml)$", re.I)
DATA_FILE_LINES = 1000       # a json / html / xml file changing this much in one commit is data or generated output
GENERATED_FILE_LINES = 3000  # any file changing this much in one commit is almost certainly generated


def classify_change(path: str, add: int, dele: int, classify: Callable[[str], str]) -> str:
    """Path rules first, then size: hand-written files rarely change by thousands of lines in one commit."""
    cat = classify(path)
    if cat != "excluded" and (add + dele >= GENERATED_FILE_LINES
                              or (GENERATED_DATA_EXT.search(path) and add + dele >= DATA_FILE_LINES)):
        return "excluded"
    return cat


def commit_lines_by_category(files: list, classify: Callable[[str], str]) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for path, _status, add, dele in files:
        a = out.setdefault(classify_change(path, add, dele, classify), [0, 0])
        a[0] += add
        a[1] += dele
    return out


REWORK_WINDOW_DAYS = 21
TRIVIAL_LINE = re.compile(r"^[\s{}()\[\];,.:'\"`<>/*#=+-]*$|^(else|end|fi|done|pass|return|break|continue)\W*$|^(\}|\)|\])\s*(else|catch|finally)?\W*$")


def _diff_lines(patch: str) -> tuple[list[str], list[str]]:
    """(added, deleted) non-trivial lines of a unified-diff patch, whitespace-normalised."""
    added, deleted = [], []
    for line in patch.splitlines():
        if not line or line.startswith(("+++", "---", "@@", "\\")):
            continue
        sign, text = line[0], " ".join(line[1:].split())
        if sign not in "+-" or len(text) < 4 or TRIVIAL_LINE.match(text):
            continue
        (added if sign == "+" else deleted).append(text)
    return added, deleted


def rework_by_day(cfg: Config, work: list[dict], files: dict[str, list], classify: Callable[[str], str],
                  tz: ZoneInfo) -> dict[tuple[str, str], list[int]]:
    """{(local day written, project): [lines written, lines reworked]}.

    A line counts as written when it is added in a code, test or config file. It counts as reworked when an
    identical line is deleted from the same file within REWORK_WINDOW_DAYS by a later commit: code that was
    replaced or thrown away soon after it was written. Uses the stored diff text, so it measures only what the
    (truncated) patches show, for both the written and the reworked side.
    """
    import gzip
    from collections import deque
    store = cfg.state_dir / "velocity" / "diffs"
    window = dt.timedelta(days=REWORK_WINDOW_DAYS)
    out: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    by_project: dict[str, list[dict]] = defaultdict(list)
    for c in work:
        by_project[c["project"]].append(c)
    for proj, commits in by_project.items():
        pending: dict[tuple[str, str], deque] = defaultdict(deque)  # (path, line) -> deque[(time, day)]
        for c in commits:  # already in time order
            p = store / proj.replace("/", "__") / f"{c['oid']}.json.gz"
            if not p.exists():
                continue
            stats = {f[0]: f for f in files.get(c["oid"], [])}
            patches = json.loads(gzip.decompress(p.read_bytes()))
            day = c["_t"].astimezone(tz).date().isoformat()
            for path, patch in patches.items():
                st = stats.get(path)
                if not st or classify_change(path, st[2], st[3], classify) not in CODE_CATS:
                    continue
                added, deleted = _diff_lines(patch)
                for text in deleted:
                    q = pending.get((path, text))
                    while q and c["_t"] - q[0][0] > window:
                        q.popleft()
                    if q:
                        _t, d0 = q.popleft()
                        out[(d0, proj)][1] += 1
                for text in added:
                    pending[(path, text)].append((c["_t"], day))
                    out[(day, proj)][0] += 1
    return out


def collect_velocity(cfg: Config, started: float, full: bool = False, backfill_files: bool = False) -> dict:
    if not cfg.app.enabled:
        raise RuntimeError("velocity needs the GitHub App: set GITHUB_APP_ID and GITHUB_APP_KEY")
    vcfg = {**VELOCITY_DEFAULTS, **cfg.targets.get("velocity", {})}
    tz = ZoneInfo(vcfg["timezone"])
    repos, commits = sync_commit_cache(cfg, vcfg, full=full)

    bots = {b.lower() for b in cfg.targets.get("bot_logins", [])}
    auto_rx = re.compile("|".join(vcfg["automated_message_patterns"]), re.I) if vcfg["automated_message_patterns"] else None
    excluded: Counter = Counter()
    work = []
    for c in commits:
        login = c["login"].lower()
        if c["merge"]:
            excluded["merge_commits"] += 1
        elif login.endswith("[bot]") or login in bots:
            excluded["bot_commits"] += 1
        elif auto_rx and auto_rx.search(c["subj"]):
            excluded["automated_commits"] += 1
        else:
            work.append(c)
    for c in work:
        c["_t"] = parse_iso(c["t"])
    work.sort(key=lambda c: c["_t"])

    # "Your hours": one timeline for everything (one person directing every agent). A session is a run of
    # commits with gaps under session_gap_minutes; its span plus a lead-in is split evenly across its commits.
    gap = dt.timedelta(minutes=vcfg["session_gap_minutes"])
    lead = dt.timedelta(minutes=vcfg["session_lead_minutes"])
    sessions: list[list[dict]] = []
    for c in work:
        if not sessions or c["_t"] - sessions[-1][-1]["_t"] > gap:
            sessions.append([])
        sessions[-1].append(c)
    for i, s in enumerate(sessions):
        share = ((s[-1]["_t"] - s[0]["_t"]) + lead).total_seconds() / 3600 / len(s)
        for c in s:
            c["_h"] = share
            c["_s"] = i

    # Per-file stats → lines by category (code / test / config / docs / excluded) per commit.
    classify = file_classifier(vcfg)
    files = sync_commit_files(cfg, vcfg, work, None if backfill_files else vcfg["file_fetch_budget"])
    for c in work:
        f = files.get(c["oid"])
        c["_cats"] = commit_lines_by_category(f, classify) if f is not None else None

    cap = vcfg["max_lines_per_commit"]
    days: dict[str, dict[str, dict]] = defaultdict(dict)
    for c in work:
        d = c["_t"].astimezone(tz).date().isoformat()
        m = days[d].setdefault(c["project"], dict(EMPTY_DAY))
        m["commits"] += 1
        m["additions"] += min(c["add"], cap)
        m["deletions"] += min(c["del"], cap)
        m["claude"] += 1 if c["claude"] else 0
        m["hours"] += c["_h"]
        if c["_cats"] is not None:
            code = sum(sum(c["_cats"].get(k, [0, 0])) for k in CODE_CATS)
            m["code"] += min(code, cap)
            m["tests"] += min(sum(c["_cats"].get("test", [0, 0])), cap)
            m["docs"] += min(sum(c["_cats"].get("docs", [0, 0])), cap)
        else:
            m["unclassified"] += 1

    # Rework: code written, and how much of it was deleted again within REWORK_WINDOW_DAYS.
    for (d, proj), (written, reworked) in rework_by_day(cfg, work, files, classify, tz).items():
        m = days[d].setdefault(proj, dict(EMPTY_DAY))
        m["written"] += written
        m["reworked"] += reworked

    # Change sets: one repo's commits within one working session, roughly what a person would ship as one PR.
    # This is the unit the senior-hours judge scores. Written to the collector host only (subjects are private).
    groups: dict[tuple[int, str], list[dict]] = defaultdict(list)
    for c in work:
        groups[(c["_s"], c["project"])].append(c)
    change_sets = []
    for (_s, proj), cs in sorted(groups.items(), key=lambda kv: kv[1][0]["_t"]):
        cats: dict[str, list[int]] = {}
        for c in cs:
            for k, (a, dl) in (c["_cats"] or {}).items():
                cats.setdefault(k, [0, 0])
                cats[k][0] += a
                cats[k][1] += dl
        local = cs[0]["_t"].astimezone(tz).date()
        change_sets.append({
            "id": f"{proj}@{cs[0]['oid'][:10]}", "project": proj, "date": local.isoformat(),
            "week": monday(local).isoformat(), "start": cs[0]["t"], "end": cs[-1]["t"],
            "commits": [c["oid"] for c in cs], "claude": sum(1 for c in cs if c["claude"]),
            "lines": cats, "complete": all(c["_cats"] is not None for c in cs),
            "subjects": [c["subj"] for c in cs],
        })
        days[local.isoformat()].setdefault(proj, dict(EMPTY_DAY))["sets"] += 1
    _write_jsonl(cfg.state_dir / "velocity" / "change_sets.jsonl", change_sets)
    classified = sum(1 for c in work if c["_cats"] is not None)

    # Senior-engineer-equivalent hours from the judge (collector/judge.py), for sets judged under the current
    # prompt version and with the same commits as now. Unjudged sets add nothing; "judged" shows coverage.
    judge_meta = None
    jpath = cfg.state_dir / "velocity" / "judgments.jsonl"
    if jpath.exists() and vcfg["publish_senior"]:
        if str(HERE) not in sys.path:  # judge.py sits next to this file; python -I leaves it off the path
            sys.path.insert(0, str(HERE))
        import judge as _judge  # imported lazily so the collector runs without it
        by_id = {cs["id"]: cs for cs in change_sets}
        judged = _judge.current(_read_jsonl(jpath), by_id)
        for cs_id, j in judged.items():
            m = days[by_id[cs_id]["date"]].setdefault(by_id[cs_id]["project"], dict(EMPTY_DAY))
            m["senior"] += j["hours_likely"]
            m["senior_low"] += j["hours_low"]
            m["senior_high"] += j["hours_high"]
            m["judged"] += 1
        eligible = [cs for cs in change_sets if cs["complete"]]
        judge_meta = {
            "prompt_version": _judge.PROMPT_VERSION,
            "models": sorted({mdl for j in judged.values() for mdl in j.get("models", [])}),
            "judged_sets": len(judged), "total_sets": len(eligible),
            "first_judged_date": min((by_id[i]["date"] for i in judged), default=None),
            # From `judge.py calibration-report`, only if it was run against this scoring guide.
            "calibration": (lambda c: c if c and c.get("prompt_version") == _judge.PROMPT_VERSION else None)(
                read_json(cfg.state_dir / "velocity" / "calibration_summary.json")),
        }

    active_orgs = sorted({r["org"] for r in repos})
    if work:
        first_day = work[0]["_t"].astimezone(tz).date()
        tracked = {r["id"] for r in repos}
        for (proj, d), n in merged_pr_days(cfg, active_orgs, first_day, tz).items():
            if proj in tracked:
                days[d].setdefault(proj, dict(EMPTY_DAY))["prs"] += n
    for by in days.values():
        for m in by.values():
            for k in ("hours", "senior", "senior_low", "senior_high"):
                m[k] = round(m[k], 2)

    with_work = {p for by in days.values() for p in by}  # commits or merged PRs
    org_cfg = {o["id"]: o for o in cfg.orgs}
    orgs_out = []
    for i, org in enumerate(active_orgs):
        o = org_cfg.get(org, {})
        orgs_out.append({"id": org, "name": o.get("name", org), "color": o.get("color", ORG_PALETTE[i % len(ORG_PALETTE)]),
                         **({"description": o["description"]} if o.get("description") else {})})
    prev = read_json(cfg.data_dir / "velocity.json", {}) or {}
    return {
        "schema_version": VELOCITY_SCHEMA_VERSION,
        "generated_at": iso(now_utc()),
        "collector": collector_meta(cfg, started),
        "method": {
            "timezone": vcfg["timezone"],
            "your_hours": (f"Session-based: commits less than {vcfg['session_gap_minutes']} min apart form one working session; "
                           f"a session counts its span plus {vcfg['session_lead_minutes']} min of lead-in. One timeline for "
                           "everything, since one person directs every agent."),
            "lines": f"Lines added and deleted per commit, capped at {cap:,} each so generated or vendored commits can't swamp the totals.",
            "code_lines": ("Code lines count source, tests and config (added + deleted), from per-file stats. Lockfiles, generated "
                           "and vendored files, data, fixtures and binaries are left out, as is any JSON/HTML/XML file changing by "
                           f"{DATA_FILE_LINES:,}+ lines or any file changing by {GENERATED_FILE_LINES:,}+ lines in one commit; "
                           "docs are counted separately."),
            "change_sets": "A change set is one repo's commits within one working session: the unit the engineering-hours judge scores.",
            "rework": (f"Rework: of the non-trivial code, test and config lines written on a day, the share deleted again from the "
                       f"same file within {REWORK_WINDOW_DAYS} days (matched line by line in the diffs). Days younger than "
                       f"{REWORK_WINDOW_DAYS} days are still open and left out of the rate. Lower is better: code that stays."),
            "rework_window_days": REWORK_WINDOW_DAYS,
            "senior_hours": ("Engineering hours delivered: how much engineering work the shipped code represents. For each change "
                             "set, Claude reads the commit messages, file list and code diff and estimates how long one senior "
                             "engineer, familiar with the codebase, would have needed before AI coding tools (design, code, tests, "
                             "debugging; not meetings or waiting). The median is shown with an 80% range. AI verbosity is credited "
                             "at a senior's speed, not per line."),
            "sources": "Default-branch history of every repo the Watchtower GitHub App can read; merge, bot and automated "
                       "data commits excluded; merged PRs from GitHub search.",
        },
        "file_coverage": round(classified / len(work), 4) if work else 1.0,
        "judge": judge_meta,
        "excluded": {**{k: excluded.get(k, 0) for k in ("merge_commits", "bot_commits", "automated_commits")},
                     "repos": sorted(vcfg["exclude_repos"])},
        "orgs": orgs_out,
        "projects": [r for r in repos if r["id"] in with_work],
        "days": [{"date": d, "by_project": days[d]} for d in sorted(days)],
        # Sprints are planned by hand: from the config, or kept from the last real (non-mock) file.
        "sprints": cfg.targets.get("sprints") or ([] if (prev.get("collector") or {}).get("mock") else prev.get("sprints", [])),
    }


CHANGE_TYPES = {"feature", "fix", "perf", "infra", "security", "docs", "breaking"}


def classify_release(rel: dict) -> str:
    text = f"{rel.get('name') or ''} {rel.get('body') or ''}".lower()
    for t, words in [("breaking", ["breaking"]), ("security", ["security", "cve", "rotate"]), ("fix", ["fix", "bug"]),
                     ("perf", ["perf", "faster", "speed"]), ("infra", ["infra", "terraform", "deploy"]), ("docs", ["docs", "readme"])]:
        if any(w in text for w in words):
            return t
    return "feature"


def collect_changelog(cfg: Config, started: float) -> dict:
    gh = GitHub(cfg)
    entries = []
    for p in cfg.projects:
        if not p.get("publish_releases", True):
            continue  # private repo whose notes shouldn't be public
        org, repo = p["repo"].split("/", 1)
        for r in gh.releases(org, repo):
            if r.get("draft"):
                continue
            body = (r.get("body") or "").strip()
            entries.append({
                "id": f"{p['id']}-{r['tag_name']}",
                "date": (r.get("published_at") or r["created_at"])[:10],
                "project": p["id"], "org": org, "repo": p["repo"], "version": r["tag_name"],
                "type": classify_release(r),
                "title": r.get("name") or r["tag_name"],
                "body": body.splitlines()[0][:280] if body else None,
                "url": r.get("html_url"),
            })
    entries.sort(key=lambda e: e["date"], reverse=True)
    return {"schema_version": SCHEMA_VERSION, "generated_at": iso(now_utc()), "collector": collector_meta(cfg, started),
            "orgs": cfg.orgs, "entries": entries[:200]}


def collect_roadmap(cfg: Config, started: float) -> dict:
    """Roadmap items are opt-in: only issues with the publish label appear (default `watchtower:roadmap`).

    Status comes from labels `status:in-progress` / `status:planned`; closed issues are shipped.
    Priority from `P0`..`P3` labels; progress from a `progress:NN` label.
    """
    gh = GitHub(cfg)
    label = cfg.targets.get("roadmap_label", "watchtower:roadmap")
    items = []
    milestones: dict[str, dict] = {}
    for p in cfg.projects:
        org, repo = p["repo"].split("/", 1)
        for i in gh.roadmap_issues(org, repo, label):
            if "pull_request" in i:
                continue
            labels = {lb["name"] for lb in i.get("labels", [])}
            status = "shipped" if i["state"] == "closed" else "in_progress" if "status:in-progress" in labels else "planned"
            prio = next((x for x in ("P0", "P1", "P2", "P3") if x in labels), "P2")
            prog = next((int(x.split(":")[1]) for x in labels if re.fullmatch(r"progress:\d{1,3}", x)), 100 if status == "shipped" else 0)
            ms = i.get("milestone") or {}
            ms_id = f"{org}/{ms['title']}" if ms else "unscheduled"
            if ms:
                milestones.setdefault(ms_id, {"id": ms_id, "title": ms["title"], "target": (ms.get("due_on") or "")[:10]})
            target = ((i.get("closed_at") if status == "shipped" else ms.get("due_on")) or i["updated_at"])[:10]
            items.append({
                "id": f"{p['id']}#{i['number']}", "title": i["title"], "project": p["id"], "org": org,
                "status": status, "milestone": ms_id, "priority": prio, "target": target, "progress": prog,
                "tags": sorted(x for x in labels if not re.match(r"^(P\d|status:|progress:|watchtower:)", x)),
                "url": i["html_url"],
            })
    if any(i["milestone"] == "unscheduled" for i in items):
        milestones["unscheduled"] = {"id": "unscheduled", "title": "Unscheduled", "target": ""}
    return {"schema_version": SCHEMA_VERSION, "generated_at": iso(now_utc()), "collector": collector_meta(cfg, started),
            "orgs": cfg.orgs, "milestones": sorted(milestones.values(), key=lambda m: m["target"] or "9999"), "items": items}


# ---------------------------------------------------------------------------------------------
# Health checks (HTTP / TCP / ping / heartbeat file) + Proxmox node stats
# ---------------------------------------------------------------------------------------------


def check_http(target: str, timeout: float, expect: int | None = None) -> tuple[bool, float | None, str]:
    t0 = time.monotonic()
    try:
        req = urllib.request.Request(target, headers={"User-Agent": f"fgl-watchtower-healthcheck/{VERSION}"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except Exception as e:  # noqa: BLE001 - any failure means down
        return False, None, type(e).__name__
    ms = (time.monotonic() - t0) * 1000
    ok = code == expect if expect else 200 <= code < 400
    return ok, ms, f"HTTP {code}"


def check_tcp(target: str, timeout: float) -> tuple[bool, float | None, str]:
    host, port = target.rsplit(":", 1)
    t0 = time.monotonic()
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True, (time.monotonic() - t0) * 1000, "connected"
    except OSError as e:
        return False, None, type(e).__name__


def check_ping(target: str, timeout: float) -> tuple[bool, float | None, str]:
    try:
        out = subprocess.run(["ping", "-c", "1", "-W", str(int(timeout)), target], capture_output=True, text=True, timeout=timeout + 2)
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        return False, None, type(e).__name__
    m = re.search(r"time=([\d.]+) ms", out.stdout)
    return out.returncode == 0, float(m.group(1)) if m else None, "icmp"


def check_heartbeat(target: str, max_age_min: float) -> tuple[bool, float | None, str]:
    """A cron job touches a file when it finishes; down if the file is older than max_age_min."""
    try:
        age = (time.time() - os.path.getmtime(target)) / 60
    except OSError:
        return False, None, "missing"
    return age <= max_age_min, 0.0, f"{age:.0f} min old"


def run_check(cfg: Config, svc: dict) -> tuple[str, float | None, str]:
    kind, target = svc["check"], svc["target"]
    if kind == "http":
        ok, ms, detail = check_http(target, cfg.http_timeout, svc.get("expect_status"))
    elif kind == "tcp":
        ok, ms, detail = check_tcp(target, cfg.http_timeout)
    elif kind == "ping":
        ok, ms, detail = check_ping(target, cfg.http_timeout)
    elif kind == "heartbeat":
        ok, ms, detail = check_heartbeat(target, svc.get("max_age_minutes", 180))
    else:
        raise ValueError(f"unknown check type {kind!r} for {svc['id']}")
    if not ok:
        return "OFFLINE", None, detail
    threshold = svc.get("degraded_ms", cfg.degraded_ms)
    status = "DEGRADED" if ms is not None and ms > threshold else "ONLINE"
    return status, round(ms) if ms is not None else None, detail


def pve_nodes(cfg: Config) -> list[dict]:
    """Node stats from the Proxmox API token if configured, else from `pvesh` on this host."""
    raw: list[dict] = []
    if cfg.pve_api_url and cfg.pve_token_id:
        ctx = None if cfg.pve_verify_tls else ssl._create_unverified_context()  # self-signed PVE cert
        hdr = {"Authorization": f"PVEAPIToken={cfg.pve_token_id}={cfg.pve_token_secret}"}
        base = cfg.pve_api_url.rstrip("/")
        nodes = http_json(f"{base}/nodes", headers=hdr, context=ctx)["data"]
        version = http_json(f"{base}/version", headers=hdr, context=ctx)["data"].get("release", "")
        for n in nodes:
            guests = []
            for kind in ("lxc", "qemu"):
                try:
                    guests += http_json(f"{base}/nodes/{n['node']}/{kind}", headers=hdr, context=ctx)["data"]
                except Exception:  # noqa: BLE001
                    pass
            raw.append({**n, "_guests": guests, "_version": version})
    else:
        try:
            nodes = json.loads(subprocess.run(["pvesh", "get", "/nodes", "--output-format", "json"],
                                              capture_output=True, text=True, check=True, timeout=30).stdout)
            version = json.loads(subprocess.run(["pvesh", "get", "/version", "--output-format", "json"],
                                                capture_output=True, text=True, check=True, timeout=30).stdout).get("release", "")
        except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            log.warning("proxmox: no API token and pvesh unavailable (%s); node stats skipped", type(e).__name__)
            return []
        for n in nodes:
            guests = []
            for kind in ("lxc", "qemu"):
                try:
                    guests += json.loads(subprocess.run(["pvesh", "get", f"/nodes/{n['node']}/{kind}", "--output-format", "json"],
                                                        capture_output=True, text=True, check=True, timeout=30).stdout)
                except Exception:  # noqa: BLE001
                    pass
            raw.append({**n, "_guests": guests, "_version": version})

    meta = {m["id"]: m for m in cfg.targets.get("nodes", [])}
    out = []
    for n in raw:
        m = meta.get(n["node"], {})
        gb, tb = 1024 ** 3, 1024 ** 4
        out.append({
            "id": n["node"], "name": n["node"], "role": m.get("role", ""), "cpu": m.get("cpu", f"{n.get('maxcpu', '?')} vCPU"),
            "cpu_pct": round(n.get("cpu", 0) * 100, 1),
            "mem_used_gb": round(n.get("mem", 0) / gb, 1), "mem_total_gb": round(n.get("maxmem", 0) / gb),
            "disk_used_tb": round(n.get("disk", 0) / tb, 2), "disk_total_tb": round(n.get("maxdisk", 0) / tb, 2),
            "uptime_days": int(n.get("uptime", 0) // 86400),
            "guests_running": sum(1 for g in n["_guests"] if g.get("status") == "running"),
            "guests_total": len(n["_guests"]), "pve_version": n["_version"],
        })
    return sorted(out, key=lambda x: x["id"])


# ---------------------------------------------------------------------------------------------
# Infrastructure health: Proxmox API, node telemetry, app hosts, backups, alerts
# ---------------------------------------------------------------------------------------------

HEALTH_DEFAULTS = {
    "telemetry_dir": "~/.local/state/fgl-watchtower/nodes",  # where receive-telemetry.sh stores each node's JSON
    "telemetry_stale_minutes": 15,
    "thin_data_warn": 80, "thin_data_crit": 90, "thin_meta_warn": 70, "thin_meta_crit": 90, "overcommit_warn": 1.2,
    "storage_warn": 80, "storage_crit": 90,
    "root_warn": 80, "root_crit": 90, "trim_gap_warn": 25,
    "guest_mem_warn": 95, "node_mem_warn": 90, "node_swap_warn": 50, "node_cpu_warn": 90, "node_root_warn": 85,
    "docker_reclaimable_warn_gb": 10, "wal_warn_gb": 4,
    "event_hours": 24,  # OOM kills and unexpected restarts stay flagged this long
    # [{"id": "fg-collect-db", "name": "fg-collect databases", "path": "/mnt/.../last-run.json", "max_age_hours": 48}]
    "backups": [],
}
PRIVATE_IP = re.compile(r"\b(10\.\d{1,3}|192\.168|172\.(1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b")
EMAILISH = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+")


def scrub(text: Any, limit: int = 300) -> str:
    """Free text that may end up in public data/: no private addresses or emails."""
    return EMAILISH.sub("<redacted>", PRIVATE_IP.sub("<lan>", str(text or "")))[:limit]


def pve_resources(cfg: Config) -> list[dict]:
    """/cluster/resources (nodes, guests, storage) from the API token, else pvesh. [] when neither works."""
    if cfg.pve_api_url and cfg.pve_token_id:
        ctx = None if cfg.pve_verify_tls else ssl._create_unverified_context()
        hdr = {"Authorization": f"PVEAPIToken={cfg.pve_token_id}={cfg.pve_token_secret}"}
        return http_json(f"{cfg.pve_api_url.rstrip('/')}/cluster/resources", headers=hdr, context=ctx)["data"]
    try:
        return json.loads(subprocess.run(["pvesh", "get", "/cluster/resources", "--output-format", "json"],
                                         capture_output=True, text=True, check=True, timeout=30).stdout)
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return []


def read_backup(b: dict, now: dt.datetime) -> dict:
    out = {"id": b["id"], "name": b.get("name", b["id"]), "max_age_hours": b.get("max_age_hours", 48),
           "ok": None, "at": None, "age_hours": None, "error": None, "files": [], "problem": None}
    try:
        d = json.loads(Path(os.path.expanduser(b["path"])).read_text())
    except FileNotFoundError:
        out["problem"] = "result file is missing"
        return out
    except (OSError, ValueError) as e:
        out["problem"] = f"result file unreadable: {type(e).__name__}"
        return out
    out.update(ok=bool(d.get("ok")), at=d.get("at"), error=scrub(d.get("error")) if d.get("error") else None,
               files=[{"name": scrub(f.get("name"), 40), "bytes": f.get("bytes")} for f in d.get("files") or []])
    try:
        age_h = (now - parse_iso(d["at"])).total_seconds() / 3600
    except (KeyError, TypeError, ValueError):
        age_h = None
    out["age_hours"] = round(age_h, 1) if age_h is not None else None
    if not out["ok"]:
        out["problem"] = f"last run failed: {out['error'] or 'no error given'}"
    elif age_h is None or age_h > out["max_age_hours"]:
        out["problem"] = f"last successful run is {age_h:.0f} h old" if age_h is not None else "no run time recorded"
    return out


def infra_health(cfg: Config, now: dt.datetime, extra_alerts: list[dict] | None = None) -> dict:
    """Storage, guests, app hosts and backups, with alerts by the thresholds in HEALTH_DEFAULTS."""
    h = {**HEALTH_DEFAULTS, **cfg.targets.get("health", {})}
    state_path = cfg.state_dir / "health_infra_state.json"
    st = read_json(state_path, {}) or {}
    alerts: list[dict] = list(extra_alerts or [])

    def alert(aid, level, title, detail=""):
        alerts.append({"id": aid, "level": level, "title": title, "detail": detail})

    # Proxmox API: nodes, guests, storage.
    try:
        res = pve_resources(cfg)
        api_ok = bool(res)
    except Exception as e:  # noqa: BLE001
        log.warning("health: proxmox API failed: %s", e)
        res, api_ok = [], False
    gb = 1024 ** 3
    nodes, guests, storage = [], [], []
    for r in res:
        if r.get("type") == "node":
            mem = r.get("mem", 0) / max(1, r.get("maxmem", 1))
            nodes.append({"node": r["node"], "status": r.get("status"), "cpu_pct": round(r.get("cpu", 0) * 100, 1),
                          "maxcpu": r.get("maxcpu"), "mem_pct": round(mem * 100, 1), "mem_total_gb": round(r.get("maxmem", 0) / gb),
                          "root_pct": round(100 * r.get("disk", 0) / max(1, r.get("maxdisk", 1)), 1),
                          "uptime_days": int(r.get("uptime", 0) // 86400)})
        elif r.get("type") in ("lxc", "qemu"):
            guests.append({"vmid": str(r.get("vmid")), "name": r.get("name"), "kind": r["type"], "node": r.get("node"),
                           "status": r.get("status"), "uptime": r.get("uptime", 0), "cpu_pct": round(r.get("cpu", 0) * 100, 1),
                           "cores": r.get("maxcpu"), "mem_pct": round(100 * r.get("mem", 0) / max(1, r.get("maxmem", 1)), 1),
                           "mem_gb": round(r.get("maxmem", 0) / gb, 1)})
        elif r.get("type") == "storage":
            storage.append({"node": r.get("node"), "storage": r.get("storage"), "type": r.get("plugintype"),
                            "status": r.get("status"), "shared": bool(r.get("shared")),
                            "used_pct": round(100 * r.get("disk", 0) / r["maxdisk"], 1) if r.get("maxdisk") else None,
                            "total_gb": round(r.get("maxdisk", 0) / gb)})
    if not api_ok:
        alert("pve-api", "warn", "Proxmox API not reachable", "Node, guest and storage stats are missing; set PVE_API_URL and a PVEAuditor token.")
    for n in nodes:
        alloc = sum(g["mem_gb"] for g in guests if g["node"] == n["node"] and g["status"] == "running")
        n["guest_mem_alloc_pct"] = round(100 * alloc / max(1, n["mem_total_gb"]), 0)
        n["guest_cores_alloc"] = sum(g["cores"] or 0 for g in guests if g["node"] == n["node"] and g["status"] == "running")
        if n["status"] != "online":
            alert(f"node-{n['node']}", "critical", f"{n['node']} is {n['status']}")
            continue
        if n["mem_pct"] >= h["node_mem_warn"]:
            alert(f"node-mem-{n['node']}", "warn", f"{n['node']} memory at {n['mem_pct']:.0f}%")
        if n["cpu_pct"] >= h["node_cpu_warn"]:
            alert(f"node-cpu-{n['node']}", "warn", f"{n['node']} CPU at {n['cpu_pct']:.0f}%")
        if n["root_pct"] >= h["node_root_warn"]:
            alert(f"node-root-{n['node']}", "warn", f"{n['node']} root filesystem at {n['root_pct']:.0f}%")
    for s_ in storage:
        sid = f"storage-{s_['node']}-{s_['storage']}"
        if s_["status"] != "available":
            alert(sid, "critical", f"{s_['storage']} on {s_['node']} is {s_['status'] or 'unavailable'}",
                  "Shared storage (NFS) not mounted or unreachable." if s_["shared"] else "")
        elif s_["used_pct"] is not None and s_["type"] != "lvmthin":  # thin pools are judged by Data% below
            lvl = "critical" if s_["used_pct"] >= h["storage_crit"] else "warn" if s_["used_pct"] >= h["storage_warn"] else None
            if lvl:
                alert(sid, lvl, f"{s_['storage']} on {s_['node']} at {s_['used_pct']:.0f}%")

    # Guests: unexpected restarts and stops, memory at the limit (events stay flagged for event_hours).
    events = [e for e in st.get("events", []) if (now - parse_iso(e["t"])).total_seconds() < h["event_hours"] * 3600]
    prev = st.get("guests", {})
    for g in guests:
        p_ = prev.get(g["vmid"])
        if p_ and p_["status"] == "running" and g["status"] == "running" and g["uptime"] < p_["uptime"]:
            events.append({"t": iso(now), "vmid": g["vmid"], "kind": "restart", "name": g["name"]})
        if p_ and p_["status"] == "running" and g["status"] != "running":
            events.append({"t": iso(now), "vmid": g["vmid"], "kind": "stopped", "name": g["name"]})
        if g["status"] == "running" and g["mem_pct"] >= h["guest_mem_warn"]:
            alert(f"guest-mem-{g['vmid']}", "warn", f"CT {g['vmid']} {g['name']} memory at {g['mem_pct']:.0f}% of its limit")
    if guests:
        st["guests"] = {g["vmid"]: {"status": g["status"], "uptime": g["uptime"]} for g in guests}

    # Node telemetry (thin pools, VG free, per-CT root state, OOM kills, Docker, Postgres).
    tdir = Path(os.path.expanduser(h["telemetry_dir"]))
    telemetry, pools, cts, docker_hosts = [], [], [], []
    for f in sorted(tdir.glob("*.json")) if tdir.is_dir() else []:
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        age_min = (now.timestamp() - (d.get("ts") or 0)) / 60
        telemetry.append({"node": f.stem, "age_minutes": round(age_min, 1), "last_fstrim": d.get("last_fstrim"),
                          "volume_groups": [{"vg": v["vg"], "free_gb": round((v.get("free") or 0) / gb, 1),
                                             "size_gb": round((v.get("size") or 0) / gb, 1)} for v in d.get("volume_groups", [])]})
        if age_min > h["telemetry_stale_minutes"]:
            alert(f"telemetry-{f.stem}", "warn", f"{f.stem} hasn't sent telemetry for {age_min:.0f} min",
                  "Its storage and container checks are out of date. Check fgl-node-telemetry.timer on the node.")
        for tp in d.get("thin_pools", []):
            pool = {"node": f.stem, "pool": f"{tp['vg']}/{tp['pool']}", "size_gb": round((tp.get("size") or 0) / gb, 1),
                    "data_pct": tp.get("data_pct"), "meta_pct": tp.get("meta_pct"), "overcommit": tp.get("overcommit")}
            pools.append(pool)
            pid = f"thin-{f.stem}-{tp['vg']}-{tp['pool']}"
            dp, mp = pool["data_pct"] or 0, pool["meta_pct"] or 0
            if dp >= h["thin_data_crit"] or mp >= h["thin_meta_crit"]:
                alert(pid, "critical", f"Thin pool {pool['pool']} on {f.stem}: data {dp:.0f}%, meta {mp:.0f}%",
                      "When it reaches 100%, every container on it gets write errors.")
            elif dp >= h["thin_data_warn"] or mp >= h["thin_meta_warn"]:
                alert(pid, "warn", f"Thin pool {pool['pool']} on {f.stem}: data {dp:.0f}%, meta {mp:.0f}%")
            if (pool["overcommit"] or 0) > h["overcommit_warn"]:
                alert(pid + "-overcommit", "warn", f"Thin pool {pool['pool']} on {f.stem} is overcommitted {pool['overcommit']:.2f}×",
                      "Its volumes can grow past the pool. Move a disk or grow the pool, and trim regularly.")
        for ct in d.get("containers", []):
            vmid, name = ct["vmid"], next((g["name"] for g in guests if g["vmid"] == ct["vmid"]), "")
            vols = ct.get("volumes") or []
            thin = max((v.get("data_pct") or 0) for v in vols) if vols else None
            row = {"node": f.stem, "vmid": vmid, "name": name, "status": ct.get("status"), "root_ro": ct.get("root_ro"),
                   "root_used_pct": ct.get("root_used_pct"), "thin_pct": thin, "oom_kills": ct.get("oom_kills", 0)}
            cts.append(row)
            label = f"CT {vmid} {name}".strip()
            if ct.get("root_ro"):
                alert(f"ro-{vmid}", "critical", f"{label}: root filesystem is read-only", "Writes fail; check the thin pool and run fsck.")
            ru = ct.get("root_used_pct")
            if ru is not None:
                lvl = "critical" if ru >= h["root_crit"] else "warn" if ru >= h["root_warn"] else None
                if lvl:
                    alert(f"root-{vmid}", lvl, f"{label}: root filesystem at {ru:.0f}%")
                if thin is not None and thin - ru >= h["trim_gap_warn"]:
                    alert(f"trim-{vmid}", "warn", f"{label} needs a trim",
                          f"It uses {ru:.0f}% inside, but holds {thin:.0f}% of its thin volume: deleted space hasn't been returned.")
            if ct.get("oom_kills"):
                events.append({"t": iso(now), "vmid": vmid, "kind": "oom", "name": name, "count": ct["oom_kills"]})
            dk = ct.get("docker")
            if dk:
                bad = [c for c in dk.get("containers", []) if c.get("state") == "restarting" or "unhealthy" in str(c.get("status"))]
                rec = dk.get("df", {}).get("Images", {}).get("reclaimable") or ""
                host = {"vmid": vmid, "name": name, "containers": len(dk.get("containers", [])), "problems":
                        [{"name": scrub(c.get("name"), 60), "status": scrub(c.get("status"), 60)} for c in bad],
                        "images_reclaimable": scrub(rec, 30), "dangling_images": dk.get("dangling_images"),
                        "dangling_volumes": dk.get("dangling_volumes"),
                        "postgres": [{k: x.get(k) for k in ("name", "running", "ready", "core_files", "wal_bytes", "db_bytes")}
                                     for x in dk.get("postgres", [])]}
                docker_hosts.append(host)
                for c in bad:
                    alert(f"docker-{vmid}-{c.get('name')}", "critical", f"{label}: container {c.get('name')} is {c.get('state')}",
                          scrub(c.get("status")))
                m = re.match(r"([\d.]+)\s*([KMGT]?B)", rec)
                rec_gb = float(m.group(1)) * {"B": 1e-9, "KB": 1e-6, "MB": 1e-3, "GB": 1, "TB": 1e3}[m.group(2)] if m else 0
                if rec_gb >= h["docker_reclaimable_warn_gb"]:
                    alert(f"docker-images-{vmid}", "warn", f"{label}: {rec_gb:.0f} GB of reclaimable Docker images",
                          "Prune old images after each deploy.")
                for pg in host["postgres"]:
                    pid = f"pg-{vmid}-{pg['name']}"
                    if not pg.get("running") or pg.get("ready") is False:
                        alert(pid, "critical", f"{label}: Postgres {pg['name']} is not accepting connections")
                    if pg.get("core_files"):
                        alert(pid + "-core", "critical", f"{label}: {pg['core_files']} core dump(s) in Postgres {pg['name']}'s data",
                              "Postgres has been crashing; each dump fills the disk further.")
                    if (pg.get("wal_bytes") or 0) >= h["wal_warn_gb"] * 1e9:
                        alert(pid + "-wal", "warn", f"{label}: Postgres {pg['name']} WAL at {pg['wal_bytes'] / 1e9:.1f} GB")
    for e in events:
        what = {"restart": "restarted unexpectedly", "stopped": "stopped", "oom": f"had {e.get('count', 1)} OOM kill(s)"}[e["kind"]]
        alert(f"event-{e['kind']}-{e['vmid']}", "warn", f"CT {e['vmid']} {e.get('name') or ''} {what}".replace("  ", " "),
              f"At {e['t']}; flagged for {h['event_hours']} h.")
    st["events"] = events

    backups = [read_backup(b, now) for b in h["backups"]]
    for b in backups:
        if b["problem"]:
            alert(f"backup-{b['id']}", "critical", f"Backup {b['name']}: {b['problem']}")

    # One alert per id (events can repeat), worst first.
    seen, uniq = set(), []
    for a in alerts:
        if a["id"] not in seen:
            seen.add(a["id"])
            uniq.append(a)
    uniq.sort(key=lambda a: (a["level"] != "critical", a["id"]))
    notify_changes(cfg, st, uniq, now)
    write_json_atomic(state_path, st)
    return {"api": api_ok, "alerts": uniq, "nodes": nodes, "storage": storage, "thin_pools": pools,
            "telemetry": telemetry, "containers": cts, "guests": guests, "docker_hosts": docker_hosts, "backups": backups}


def notify_changes(cfg: Config, st: dict, alerts: list[dict], now: dt.datetime) -> None:
    """Post new, changed and resolved alerts to Discord (DISCORD_WEBHOOK_URL), once per change."""
    before = st.get("alerts", {})
    current = {a["id"]: a["level"] for a in alerts}
    lines = []
    for a in alerts:
        if before.get(a["id"]) != a["level"]:
            icon = "🔴" if a["level"] == "critical" else "🟡"
            lines.append(f"{icon} **{a['level'].upper()}** {a['title']}" + (f"\n  {a['detail']}" if a["detail"] else ""))
    for aid in before:
        if aid not in current:
            lines.append(f"✅ resolved: {st.get('titles', {}).get(aid, aid)}")
    st["alerts"], st["titles"] = current, {a["id"]: a["title"] for a in alerts}
    url = os.environ.get("DISCORD_WEBHOOK_URL", "")
    if not lines or not url:
        return
    msg = "**Watchtower**\n" + "\n".join(lines)
    for chunk in [msg[i:i + 1900] for i in range(0, len(msg), 1900)]:
        req = urllib.request.Request(url, data=json.dumps({"content": chunk}).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "DiscordBot (fgl-watchtower, 1)"})
        try:
            urllib.request.urlopen(req, timeout=15).read()
        except Exception as e:  # noqa: BLE001 - alerts must never break the collector
            log.warning("health: Discord post failed: %s", e)


def collect_health(cfg: Config, started: float) -> dict:
    """Run every check and fold the result into rolling state (streaks, 30-day uptime, recent history).

    Check targets (LAN IPs, internal hostnames) stay in the config and state file and are never
    written to data/health.json, which is public.
    """
    state_path = cfg.state_dir / "health_state.json"
    state: dict[str, dict] = read_json(state_path, {}) or {}
    t = now_utc()
    cutoff = t - dt.timedelta(days=30)
    services = []
    for svc in cfg.targets.get("services", []):
        status, ms, detail = run_check(cfg, svc)
        st = state.setdefault(svc["id"], {"samples": [], "last_change": iso(t), "last_status": status, "online_since": None})
        st["samples"] = [s for s in st["samples"] if parse_iso(s[0]) >= cutoff] + [[iso(t), status]]
        if st["last_status"] != status:
            st["last_change"] = iso(t)
        st["last_status"] = status
        if status == "ONLINE":
            st["online_since"] = st["online_since"] or iso(t)
        else:
            st["online_since"] = None
        up = sum(1 for _, s in st["samples"] if s != "OFFLINE") / len(st["samples"])
        streak_h = int((t - parse_iso(st["online_since"])).total_seconds() // 3600) if st["online_since"] else 0
        services.append({
            "id": svc["id"], "name": svc["name"], "org": svc["org"], "project": svc.get("project"),
            "kind": svc["kind"], "host": svc.get("host_label", ""), "public_url": svc.get("public_url"),
            "check": svc["check"], "status": status, "latency_ms": ms,
            "uptime_streak_hours": streak_h, "uptime_30d_pct": round(up * 100, 2),
            "last_checked": iso(t), "last_change": st["last_change"],
            "history": [s for _, s in st["samples"][-cfg.history_len:]],
            "notes": svc.get("notes") if status == "ONLINE" else (svc.get("notes") or detail),
        })
        log.info("health: %-24s %-8s %s", svc["id"], status, detail)
    write_json_atomic(state_path, state)

    try:
        nodes = pve_nodes(cfg)
    except Exception as e:  # noqa: BLE001
        log.warning("proxmox node stats failed: %s", e)
        nodes = []
    if not nodes:  # keep the last known node cards rather than blanking them
        nodes = (read_json(cfg.data_dir / "health.json", {}) or {}).get("nodes", [])
    svc_alerts = [{"id": f"svc-{x['id']}", "level": "critical", "title": f"{x['name']} is offline", "detail": ""}
                  for x in services if x["status"] == "OFFLINE"]
    try:
        infra = infra_health(cfg, t, svc_alerts)
    except Exception as e:  # noqa: BLE001 - keep the service checks publishing if the infra part breaks
        log.exception("health: infrastructure checks failed")
        infra = {"error": scrub(e), "alerts": svc_alerts}
    return {"schema_version": SCHEMA_VERSION, "generated_at": iso(t), "collector": collector_meta(cfg, started),
            "orgs": cfg.orgs, "nodes": nodes, "services": services, "infra": infra}


# ---------------------------------------------------------------------------------------------
# AI usage log parser
# ---------------------------------------------------------------------------------------------

TASK_RULES = [
    ("tests", r"\b(tests?|pytest|vitest|coverage)\b"),
    ("pr review", r"\b(review|pr #?\d+|pull request)\b"),
    ("docs + diagrams", r"\b(docs?|readme|diagram|mermaid|changelog)\b"),
    ("ops / deploy", r"\b(deploy|docker|compose|ci|workflow|terraform|systemd|lxc)\b"),
    ("debugging", r"\b(fix|bug|error|broken|fails?|traceback|crash)\b"),
    ("refactor", r"\b(refactor|rename|clean ?up|simplify)\b"),
]


def classify_task(prompt: str) -> str:
    p = prompt.lower()
    for cat, rx in TASK_RULES:
        if re.search(rx, p):
            return cat
    return "code generation"


def parse_worker_logs(pattern: str, since: dt.datetime) -> list[dict]:
    """Worker-pool job logs, one JSON object per line:

    {"ts": "...Z", "project": "polyedge", "model": "claude-sonnet-5-5", "provider": "...",
     "tokens_in": 1234, "tokens_out": 210, "status": "ok"|"error", "job": "market summarization"}
    """
    rows = []
    for f in sorted(glob.glob(os.path.expanduser(pattern))):
        with open(f, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                    if parse_iso(r["ts"]) >= since:
                        rows.append(r)
                except (json.JSONDecodeError, KeyError, ValueError):
                    continue
    return rows


def parse_agent_sessions(label: str, root: str, since: dt.datetime, project_map: dict[str, str]) -> list[dict]:
    """Claude Code transcripts (~/.claude/projects/*/*.jsonl). One file is one session.

    Reads only timestamps, cwd, token usage and the first user prompt (for a rough task category).
    Prompt text is never written out.
    """
    sessions = []
    for f in glob.glob(os.path.join(os.path.expanduser(root), "*", "*.jsonl")):
        if os.path.getmtime(f) < since.timestamp():
            continue
        first_ts = last_ts = None
        tokens = 0
        cwd = ""
        first_prompt = ""
        with open(f, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ts = r.get("timestamp")
                if ts:
                    first_ts = first_ts or ts
                    last_ts = ts
                cwd = cwd or r.get("cwd", "")
                msg = r.get("message") or {}
                usage = msg.get("usage") or {}
                tokens += sum(usage.get(k, 0) or 0 for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens"))
                if not first_prompt and r.get("type") == "user":
                    c = msg.get("content")
                    first_prompt = c if isinstance(c, str) else " ".join(x.get("text", "") for x in c or [] if isinstance(x, dict))
        if not first_ts or parse_iso(first_ts) < since:
            continue
        hours = (parse_iso(last_ts) - parse_iso(first_ts)).total_seconds() / 3600
        project = next((pid for key, pid in project_map.items() if key in cwd), "other")
        sessions.append({"agent": label, "start": first_ts, "hours": min(hours, 12), "tokens": tokens,
                         "project": project, "category": classify_task(first_prompt)})
    return sessions


def collect_ai_usage(cfg: Config, started: float) -> dict:
    t = now_utc()
    since = t - dt.timedelta(days=30)
    ai_cfg = cfg.targets.get("ai", {})
    prev = read_json(cfg.data_dir / "ai_usage.json", {}) or {}

    # In-app / production
    jobs = []
    for pattern in ai_cfg.get("worker_log_globs", []):
        jobs += parse_worker_logs(pattern, since)
    daily: dict[str, dict] = {}
    for i in range(30):
        d = (since + dt.timedelta(days=i + 1)).date().isoformat()
        daily[d] = {"date": d, "api_calls": 0, "tokens_in": 0, "tokens_out": 0, "pipeline_runs": 0}
    by_model: dict[str, dict] = {}
    by_app: dict[str, dict] = {}
    failed = 0
    for j in jobs:
        d = j["ts"][:10]
        row = daily.setdefault(d, {"date": d, "api_calls": 0, "tokens_in": 0, "tokens_out": 0, "pipeline_runs": 0})
        ti, to = int(j.get("tokens_in", 0)), int(j.get("tokens_out", 0))
        row["api_calls"] += 1
        row["tokens_in"] += ti
        row["tokens_out"] += to
        row["pipeline_runs"] += 1 if j.get("pipeline_run") else 0
        failed += 1 if j.get("status") == "error" else 0
        m = by_model.setdefault(j.get("model", "unknown"), {"model": j.get("model", "unknown"), "provider": j.get("provider", ""),
                                                             "api_calls": 0, "tokens_in": 0, "tokens_out": 0})
        m["api_calls"] += 1
        m["tokens_in"] += ti
        m["tokens_out"] += to
        a = by_app.setdefault(j.get("project", "unknown"), {"project": j.get("project", "unknown"), "api_calls": 0, "tokens": 0,
                                                             "pipeline_runs": 0, "_jobs": defaultdict(int)})
        a["api_calls"] += 1
        a["tokens"] += ti + to
        a["pipeline_runs"] += 1 if j.get("pipeline_run") else 0
        a["_jobs"][j.get("job", "job")] += 1
    apps = []
    for a in sorted(by_app.values(), key=lambda x: -x["api_calls"]):
        top = [k for k, _ in sorted(a.pop("_jobs").items(), key=lambda kv: -kv[1])[:3]]
        apps.append({**a, "top_jobs": top})
    days = sorted(daily.values(), key=lambda r: r["date"])[-30:]
    cost_per_mtok = ai_cfg.get("metered_cost_per_mtok", {})  # only metered providers; subscriptions are $0 marginal
    est_cost = sum((m["tokens_in"] + m["tokens_out"]) / 1e6 * cost_per_mtok.get(m["model"], 0) for m in by_model.values())

    production = {
        "note": ai_cfg.get("production_note", "Apps queue jobs on the shared worker pool; no app server holds an LLM key."),
        "totals": {"api_calls": len(jobs), "tokens_in": sum(r["tokens_in"] for r in days), "tokens_out": sum(r["tokens_out"] for r in days),
                   "pipeline_runs": sum(r["pipeline_runs"] for r in days), "failed_runs": failed, "est_cost_usd": round(est_cost, 2)},
        "by_model": sorted(by_model.values(), key=lambda m: -m["api_calls"]),
        "by_app": apps,
        "daily": days,
    } if jobs else prev.get("production")

    # Engineering / coding agents
    sessions = []
    project_map = ai_cfg.get("cwd_project_map", {})
    for src in ai_cfg.get("agent_transcript_dirs", []):
        sessions += parse_agent_sessions(src["label"], src["path"], t - dt.timedelta(weeks=12), project_map)
    if sessions:
        recent = [s for s in sessions if parse_iso(s["start"]) >= since]
        agents: dict[str, dict] = {}
        for s in recent:
            a = agents.setdefault(s["agent"], {"agent": s["agent"], "kind": "cloud", "sessions": 0, "hours": 0.0, "tokens": 0})
            a["sessions"] += 1
            a["hours"] = round(a["hours"] + s["hours"], 1)
            a["tokens"] += s["tokens"]
        for src in ai_cfg.get("agent_transcript_dirs", []):
            if src.get("kind") == "local" and src["label"] in agents:
                agents[src["label"]]["kind"] = "local"
        proj = defaultdict(int)
        for s in recent:
            proj[s["project"]] += 1
        cats = ["code generation"] + [c for c, _ in TASK_RULES]
        weekly: dict[str, dict] = {}
        for s in sessions:
            wk = monday(parse_iso(s["start"]).date()).isoformat()
            w = weekly.setdefault(wk, {"week_start": wk, "sessions": 0, "by_category": {c: 0 for c in cats}})
            w["sessions"] += 1
            w["by_category"][s["category"]] += 1
        manual = ai_cfg.get("engineering_manual_totals", {})  # PR / commit counts you track elsewhere
        engineering = {
            "note": "Sessions counted from coding-agent transcripts on each host; hours are wall-clock session time.",
            "totals": {"sessions": len(recent), "hours": round(sum(s["hours"] for s in recent), 1),
                       "prs_opened_with_ai": manual.get("prs_opened_with_ai", 0), "prs_reviewed_by_ai": manual.get("prs_reviewed_by_ai", 0),
                       "commits_co_authored": manual.get("commits_co_authored", 0)},
            "by_agent": sorted(agents.values(), key=lambda a: -a["sessions"]),
            "by_project": [{"project": k, "share": round(v / len(recent), 3)} for k, v in sorted(proj.items(), key=lambda kv: -kv[1])] if recent else [],
            "weekly": [weekly[k] for k in sorted(weekly)][-12:],
            "highlights": ai_cfg.get("highlights", []),
        }
    else:
        engineering = prev.get("engineering")

    if production is None or engineering is None:
        raise RuntimeError("no AI sources configured or found, and no previous ai_usage.json to keep")
    return {"schema_version": SCHEMA_VERSION, "generated_at": iso(t), "collector": collector_meta(cfg, started),
            "period": {"from": days[0]["date"] if jobs else prev.get("period", {}).get("from"), "to": t.date().isoformat()},
            "production": production, "engineering": engineering}


# ---------------------------------------------------------------------------------------------
# Agent sessions: Claude Code transcripts on each coding/worker host (collector/agents_scan.py runs there)
# ---------------------------------------------------------------------------------------------

AGENTS_DEFAULTS: dict[str, Any] = {
    "hosts": [{"name": "agent1", "ssh": ""}],  # ssh: "" = this host, else an ssh alias
    "idle_minutes": 15,
    "attention_cap_minutes": 10,
    "project_aliases": {},  # scanner label -> project id, e.g. "local:FGL-Watchtower" -> "Org/repo"
}


def scan_agent_host(cfg: Config, acfg: dict, tz: str, host: dict) -> dict:
    """Run agents_scan.py on one host; fall back to that host's last good result if it can't be reached."""
    cache = cfg.state_dir / "agents" / f"{host['name']}.json"
    args = ["--tz", tz, "--host", host["name"], "--idle-min", str(acfg["idle_minutes"]),
            "--attention-cap-min", str(acfg["attention_cap_minutes"])]
    script = HERE / "agents_scan.py"
    if host.get("ssh"):
        cmd, stdin = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host["ssh"], "python3", "-", *args], script.read_text()
    else:
        cmd, stdin = [sys.executable, "-I", str(script), *args], None
    try:
        p = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=900)
        if p.returncode != 0:
            raise RuntimeError(p.stderr.strip()[-300:])
        res = json.loads(p.stdout)
        write_json_atomic(cache, res)
        return res
    except Exception as e:  # noqa: BLE001
        log.warning("agents: %s unreachable, using its last scan: %s", host["name"], e)
        return read_json(cache, {}) or {}


def collect_agents(cfg: Config, started: float) -> dict:
    acfg = {**AGENTS_DEFAULTS, **cfg.targets.get("agents", {})}
    vcfg = {**VELOCITY_DEFAULTS, **cfg.targets.get("velocity", {})}
    tz_name = vcfg["timezone"]
    tz = ZoneInfo(tz_name)
    alias = acfg["project_aliases"]
    hosts, days = [], defaultdict(lambda: {"interactive": {}, "automated": {}, "models": Counter()})
    intervals: list[tuple[int, int]] = []
    attention: list[tuple[int, int]] = []
    for h in acfg["hosts"]:
        res = scan_agent_host(cfg, acfg, tz_name, h)
        if not res:
            continue
        hosts.append({"name": h["name"], "scanned_at": res.get("scanned_at"), "files": res.get("files", 0)})
        for day, modes in res.get("days", {}).items():
            for mode, by in modes.items():
                for proj, m in by.items():
                    proj = alias.get(proj, proj)
                    agg = days[day][mode].setdefault(proj, {})
                    for k, v in m.items():
                        if k.startswith("model:"):
                            days[day]["models"][k[6:]] += v
                        else:
                            agg[k] = agg.get(k, 0) + v
        intervals += [(int(s), int(e)) for s, e, *_ in res.get("intervals", []) if e > s]
        attention += [(int(s), int(e)) for s, e in res.get("attention", []) if e > s]

    # Parallelism: overlay every interactive busy span (all hosts, subagents included) and sweep through time.
    par = defaultdict(lambda: {"any_s": 0.0, "sum_s": 0.0, "peak": 0})
    events = sorted([(s, 1) for s, _ in intervals] + [(e, -1) for _, e in intervals])
    running, last = 0, None
    for t, step in events:
        if last is not None and running > 0 and t > last:
            d = dt.datetime.fromtimestamp(last, tz).date().isoformat()
            par[d]["any_s"] += t - last
            par[d]["sum_s"] += (t - last) * running
        running += step
        last = t
        if running > 0:
            d = dt.datetime.fromtimestamp(t, tz).date().isoformat()
            par[d]["peak"] = max(par[d]["peak"], running)

    # Your attention, counted once: you can't read three waiting sessions at the same moment, so overlapping
    # attention spans across sessions and hosts collapse into one timeline (the per-project numbers are summed).
    you = defaultdict(float)
    cur_s = cur_e = None
    for s, e in sorted(attention):
        if cur_e is not None and s <= cur_e:
            cur_e = max(cur_e, e)
            continue
        if cur_e is not None:
            you[dt.datetime.fromtimestamp(cur_s, tz).date().isoformat()] += cur_e - cur_s
        cur_s, cur_e = s, e
    if cur_e is not None:
        you[dt.datetime.fromtimestamp(cur_s, tz).date().isoformat()] += cur_e - cur_s

    def tidy(by: dict) -> dict:
        out = {}
        for proj, m in by.items():
            out[proj] = {"sessions": m.get("sessions", 0), "prompts": m.get("prompts", 0), "responses": m.get("responses", 0),
                         "attention_h": round(m.get("attention_s", 0) / 3600, 2), "busy_h": round(m.get("busy_s", 0) / 3600, 2),
                         "tokens_in": m.get("tokens_in", 0), "cache_read": m.get("cache_read", 0), "tokens_out": m.get("tokens_out", 0)}
        return out

    out_days = []
    for d in sorted(days):
        p = par.get(d)
        out_days.append({
            "date": d, "interactive": tidy(days[d]["interactive"]), "automated": tidy(days[d]["automated"]),
            "attention_h": round(you.get(d, 0) / 3600, 2),
            "parallel": {"any_busy_h": round(p["any_s"] / 3600, 2), "agent_busy_h": round(p["sum_s"] / 3600, 2), "peak": p["peak"]}
            if p else {"any_busy_h": 0, "agent_busy_h": 0, "peak": 0},
            "models": dict(days[d]["models"]),
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": iso(now_utc()),
        "collector": collector_meta(cfg, started),
        "method": {
            "timezone": tz_name,
            "sources": ("Claude Code session transcripts on each agent host, read in place by collector/agents_scan.py. Only "
                        "timings, counts and token totals leave the host, never prompt text. Daily totals are kept, so history "
                        "outlives Claude Code deleting transcripts after 30 days."),
            "attention": (f"Your attention: time from an agent finishing to your next prompt, capped at {acfg['attention_cap_minutes']} "
                          "min per prompt (beyond that you were away), counted once across sessions and hosts: overlapping waits "
                          "are one stretch of your time. Per-project figures are per session, so they add up to more."),
            "busy": (f"Agent working time: from your prompt through the agent's last activity, with gaps over {acfg['idle_minutes']} "
                     "min cut out. Subagents count as their own agents."),
            "parallel": "Parallel agents: the average number of agents working at once while at least one was, across all hosts.",
            "automated": "Automated: sessions started by apps through `claude -p` / the SDK (worker jobs), not by you.",
        },
        "hosts": hosts,
        "days": out_days,
    }


# ---------------------------------------------------------------------------------------------
# Factory ledgers: what each suite's software factory delivered and spent (read-only git fetch)
# ---------------------------------------------------------------------------------------------

FACTORY_DEFAULTS: dict[str, Any] = {
    "ref": "main",
    "path": "factory/ledger/ledger.json",
    "titles": False,   # only a JSON true publishes request titles, urls, PRs and rework_of
    "ssh_key": "",     # a read-only deploy key on this host, used alone (overrides GIT_SSH_COMMAND)
    "account": "?",    # subscription label for the AI view
    "project": "",     # AI-view project; default Org/repo from the remote
}
FACTORY_FETCH_TIMEOUT = 45  # fetch + show stay under 60 s per suite
FACTORY_SHOW_TIMEOUT = 10
FACTORY_TITLE_KEYS = ("title", "url", "prs", "rework_of")
_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class LedgerError(Exception):
    """A fetch or parse failure. The message is a fixed, public-safe string: never git's stderr."""


def project_from_remote(remote: str) -> str:
    """Org/repo from git@host:Org/repo.git, ssh://host/Org/repo.git, https://host/Org/repo or a local path."""
    tail = re.split(r"[:/]", remote.rstrip("/"))
    parts = [p for p in tail if p]
    if len(parts) < 2:
        return ""
    repo = parts[-1].removesuffix(".git")
    return f"{parts[-2]}/{repo}" if repo else ""


def suite_slug(suite: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", suite)[:64] or "_"


def factory_entries(cfg: Config) -> list[dict]:
    out, seen = [], set()
    for e in cfg.targets.get("factory_ledgers") or []:
        if not isinstance(e, dict):
            continue
        if not e.get("suite"):
            if not all(str(k).startswith("_") for k in e):
                log.warning("factory: skipping a factory_ledgers entry without a suite name")
            continue
        suite = str(e["suite"])
        if suite in seen:
            log.warning("factory: duplicate suite %s ignored", suite)
            continue
        seen.add(suite)
        ent = {**FACTORY_DEFAULTS, **{k: v for k, v in e.items() if not str(k).startswith("_")}}
        ent["suite"] = suite
        ent["remote"] = str(ent.get("remote") or "")
        ent["titles"] = ent.get("titles") is True
        ent["account"] = str(ent.get("account") or "?")
        ent["project"] = str(ent.get("project") or "") or project_from_remote(ent["remote"]) or suite
        out.append(ent)
    return out


def factory_git_env(entry: dict) -> dict:
    """The env for this entry's git: its own key alone, or plain ssh (and ~/.ssh/config) when it has none.

    The systemd unit's GIT_SSH_COMMAND (the Watchtower deploy key) is never used for a factory remote.
    """
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_SSH_COMMAND", "GIT_SSH")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    if entry.get("ssh_key"):
        key = os.path.expanduser(str(entry["ssh_key"]))
        env["GIT_SSH_COMMAND"] = (f"ssh -i {shlex.quote(key)} -o IdentitiesOnly=yes -o BatchMode=yes "
                                  "-o ConnectTimeout=15")
    return env


def _factory_git(bare: Path, args: list[str], env: dict, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(["git", f"--git-dir={bare}", *args], capture_output=True, text=True, env=env, timeout=timeout)


def fetch_factory_ledger(cfg: Config, entry: dict) -> dict:
    """Read <ref>:<path> from the entry's remote into a private bare repo under the state dir. Read-only."""
    remote, ref, path = entry.get("remote", ""), str(entry.get("ref") or ""), str(entry.get("path") or "")
    if not remote or not ref or not path or any(x.startswith("-") for x in (remote, ref, path)):
        raise LedgerError("bad config entry")
    bare = cfg.state_dir / "factory" / "git" / f"{suite_slug(entry['suite'])}.git"
    env = factory_git_env(entry)
    try:
        if not (bare / "HEAD").exists():
            bare.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "--bare", "-q", str(bare)], capture_output=True, text=True, env=env,
                           timeout=FACTORY_SHOW_TIMEOUT, check=True)
        # The remote is passed on the command line only: it is never written to git config.
        p = _factory_git(bare, ["fetch", "--depth=1", "--no-tags", "--quiet", remote, f"+{ref}:refs/watchtower/ledger"],
                         env, FACTORY_FETCH_TIMEOUT)
        if p.returncode != 0:
            log.debug("factory: %s: git fetch: %s", entry["suite"], scrub(p.stderr))
            raise LedgerError(f"fetch failed (git exit {p.returncode})")
        p = _factory_git(bare, ["show", f"refs/watchtower/ledger:{path}"], env, FACTORY_SHOW_TIMEOUT)
        if p.returncode != 0:
            log.debug("factory: %s: git show: %s", entry["suite"], scrub(p.stderr))
            raise LedgerError("ledger file not found at ref")
    except subprocess.TimeoutExpired:
        raise LedgerError("fetch timed out") from None
    except FileNotFoundError:
        raise LedgerError("git not available") from None
    except subprocess.CalledProcessError as e:
        raise LedgerError(f"fetch failed (git exit {e.returncode})") from None
    try:
        raw = json.loads(p.stdout)
    except ValueError:
        raise LedgerError("ledger is not valid JSON") from None
    if not isinstance(raw, dict):
        raise LedgerError("ledger is not valid JSON")
    sv = raw.get("schema_version")
    if sv != 1 or isinstance(sv, bool):
        raise LedgerError(f"unsupported schema_version {sv if isinstance(sv, int) and not isinstance(sv, bool) else '?'}")
    try:
        parse_iso(str(raw.get("generated_at")))
        if not isinstance(raw.get("generated_at"), str):
            raise ValueError
    except (ValueError, TypeError):
        raise LedgerError("ledger has no valid generated_at") from None
    return raw


def _s(v: Any, limit: int = 300) -> str | None:
    return scrub(v, limit) if isinstance(v, str) else None


def _n(v: Any) -> float | int | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None


def _i(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _tokens(v: Any) -> dict:
    v = v if isinstance(v, dict) else {}
    return {k: _i(v.get(k)) or 0 for k in ("input", "output", "cache_write", "cache_read")}


def _spend(v: Any) -> dict:
    v = v if isinstance(v, dict) else {}
    return {"runs": _i(v.get("runs")) or 0, "errors": _i(v.get("errors")) or 0, "tokens": _tokens(v.get("tokens")),
            "api_usd": _n(v.get("api_usd")) or 0, "model_minutes": _n(v.get("model_minutes")) or 0}


def _spend_map(v: Any) -> dict:
    if not isinstance(v, dict):
        return {}
    return {scrub(k, 60): _spend(x) for k, x in list(v.items())[:20] if isinstance(k, str)}


def _https(v: Any) -> str | None:
    return scrub(v, 500) if isinstance(v, str) and v.startswith("https://") else None


def _norm_request(r: dict, titles: bool) -> dict:
    out = {
        "issue_repo": _s(r.get("issue_repo")), "issue": _i(r.get("issue")), "app": _s(r.get("app")),
        "kind": _s(r.get("kind")), "status": _s(r.get("status")),
        **{k: _s(r.get(k)) for k in ("created_at", "approved_at", "first_pr_at", "merged_at")},
        "estimate_hours_upfront": _n(r.get("estimate_hours_upfront")),
        "estimate_hours_final": _n(r.get("estimate_hours_final")),
        "delivered_hours": _n(r.get("delivered_hours")) or 0, "estimate_source": _s(r.get("estimate_source")),
        "spend": _spend(r.get("spend")), "by_phase": _spend_map(r.get("by_phase")), "by_role": _spend_map(r.get("by_role")),
        "fix_rounds": _i(r.get("fix_rounds")) or 0, "revisions": _i(r.get("revisions")) or 0,
        "first_pass": r.get("first_pass") is True, "owner_touches": _i(r.get("owner_touches")),
        "retries": _i(r.get("retries")) or 0,
        **{k: _n(r.get(k)) for k in ("lead_hours", "approval_wait_hours", "review_wait_hours")},
    }
    if titles:  # R8: the four title fields exist only for suites whose titles may be public
        if (t := _s(r.get("title"))) is not None:
            out["title"] = t
        if (t := _s(r.get("rework_of"))) is not None:
            out["rework_of"] = t
        if (u := _https(r.get("url"))) is not None:
            out["url"] = u
        if isinstance(r.get("prs"), list):
            prs = [u for u in map(_https, r["prs"]) if u]
            if prs:
                out["prs"] = prs
    return out


def _norm_month(m: dict) -> dict | None:
    if not isinstance(m.get("month"), str) or not _MONTH_RE.match(m["month"]):
        return None
    return {"month": m["month"], "merged": _i(m.get("merged")) or 0, "delivered_hours": _n(m.get("delivered_hours")) or 0,
            "spend": _spend(m.get("spend")), "rework_api_usd": _n(m.get("rework_api_usd")) or 0,
            "rework_share": _n(m.get("rework_share")) or 0,
            "api_usd_per_delivered_hour": _n(m.get("api_usd_per_delivered_hour")),
            "first_pass_rate": _n(m.get("first_pass_rate")), "median_lead_hours": _n(m.get("median_lead_hours")),
            "owner_touches": _i(m.get("owner_touches"))}


def _norm_day(d: dict) -> dict | None:
    if not isinstance(d.get("date"), str) or not _DAY_RE.match(d["date"]):
        return None
    return {"date": d["date"], "app": _s(d.get("app"), 60) or "?", "role": _s(d.get("role"), 60) or "?", **_spend(d)}


def normalize_ledger(raw: dict, titles: bool) -> tuple[dict, dict]:
    """Rebuild a fetched ledger from known fields only (R9); title fields only when titles (R8)."""
    def rows(key: str, fn: Callable[[dict], dict | None]) -> list[dict]:
        v = raw.get(key)
        return [x for x in (fn(r) for r in v if isinstance(r, dict)) if x is not None] if isinstance(v, list) else []

    section = {
        "generated_at": raw.get("generated_at"),
        "engine": _s(raw.get("engine"), 120),
        "months": rows("months", _norm_month),
        "days": rows("days", _norm_day),
        "requests": rows("requests", lambda r: _norm_request(r, titles)),
    }
    m = raw.get("method")
    method = ({scrub(k, 60): scrub(v, 600) for k, v in list(m.items())[:20] if isinstance(k, str) and isinstance(v, str)}
              if isinstance(m, dict) else {})
    return section, method


def collect_factory(cfg: Config, started: float) -> dict:
    suites, method = [], None
    for e in factory_entries(cfg):
        base = {"suite": e["suite"], "titles": e["titles"]}
        try:
            section, m = normalize_ledger(fetch_factory_ledger(cfg, e), e["titles"])
        except Exception as ex:  # noqa: BLE001 - one suite failing never stops the others
            msg = str(ex) if isinstance(ex, LedgerError) else "fetch failed"
            log.warning("factory: %s: %s", e["suite"], msg)
            suites.append({**base, "status": "missing", "error": msg, "generated_at": None, "engine": None,
                           "months": [], "days": [], "requests": []})
            continue
        if method is None:
            method = m
        write_json_atomic(cfg.state_dir / "factory" / f"{suite_slug(e['suite'])}.json",
                          {**base, "project": e["project"], "account": e["account"], "fetched_at": iso(now_utc()), **section})
        suites.append({**base, "status": "ok", "error": None, **section})
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": iso(now_utc()),
        "collector": collector_meta(cfg, started),
        "method": method or {},
        "suites": suites,
    }


# ---------------------------------------------------------------------------------------------
# Subscriptions: how much of each Claude subscription is used, and by which project for what
# ---------------------------------------------------------------------------------------------

SUBS_DEFAULTS: dict[str, Any] = {
    # One entry per subscription. probe_host: a host logged into that account only (a worker container), used to
    # read the account's own usage meter. role is free text shown on the site.
    "accounts": [],
    "ledger_hosts": [],          # hosts whose ~/.local/state/fgl-ai-jobs/*.jsonl the collector reads (worker containers)
    "probe_minutes": 55,         # probe an account's meter when no sample is newer than this
    "meter_days": 30,            # meter history published
    "maintenance_projects": r"(^|/)([\w.-]*infra[\w.-]*|homelab|ops)$",  # coding sessions in these repos count as maintenance
    "source_projects": {},       # worker source name -> project, for ledger lines that leave project out
    "efficiency_days": 7,        # window the Suggestions tab reviews
    # "<source>/<purpose>": jobs a day the app said to expect (from the worker REGISTRY). Volume well above it is flagged.
    "expected_per_day": {},
}
# Bump when the fields kept from worker ledgers change: the stored copy is then rebuilt from the containers' ledgers.
LEDGER_KEEP_VERSION = 3
LEDGER_KEEP = ("ts", "account", "source", "project", "category", "purpose", "model", "model_requested", "effort", "provider",
               "tokens", "cost_usd", "duration_s", "turns", "images", "status", "input_hash")
CATEGORIES = ("development", "workflow", "maintenance")

# Runs on a worker container: reads its account's usage meter with one tiny Haiku call. Returns the account's
# fingerprint (never the email) and the meter. About 4k tokens, mostly cached.
PROBE_SCRIPT = r"""
import json, os, subprocess, hashlib
p = os.path.expanduser("~/.claude.json")
email = ((json.load(open(p)).get("oauthAccount") or {}).get("emailAddress") or "") if os.path.exists(p) else ""
fp = hashlib.sha256(email.encode()).hexdigest()[:10] if email else ""
cmd = [os.path.expanduser("~/.local/bin/claude"), "-p", "--output-format", "stream-json", "--verbose", "--model", "haiku",
       "--tools", "", "--no-session-persistence", "--strict-mcp-config", "Reply with exactly: OK"]
out = subprocess.run(cmd, capture_output=True, text=True, timeout=120, cwd="/tmp").stdout
meter = None
for line in out.splitlines():
    try:
        d = json.loads(line)
    except ValueError:
        continue
    if d.get("type") == "rate_limit_event":
        info = d.get("rate_limit_info") or {}
        w = info.get("unifiedWindows") or {}
        meter = {"status": info.get("status"), "five_hour": (w.get("five_hour") or {}).get("utilization"),
                 "seven_day": (w.get("seven_day") or {}).get("utilization"),
                 "five_hour_resets": (w.get("five_hour") or {}).get("resetsAt"),
                 "seven_day_resets": (w.get("seven_day") or {}).get("resetsAt")}
print(json.dumps({"fp": fp, "meter": meter}))
"""

# Runs on a worker container: returns ledger lines past the given byte offsets (argv[1] = JSON {file: offset}).
LEDGER_SCRIPT = r"""
import json, os, sys, glob
offsets = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
out, new = [], {}
for f in sorted(glob.glob(os.path.expanduser("~/.local/state/fgl-ai-jobs/*.jsonl"))):
    name = os.path.basename(f)
    off = offsets.get(name, 0)
    size = os.path.getsize(f)
    if size < off:
        off = 0
    with open(f, "rb") as fh:
        fh.seek(off)
        data = fh.read()
    cut = data.rfind(b"\n") + 1
    out += [l for l in data[:cut].decode(errors="replace").splitlines() if l.strip()]
    new[name] = off + cut
print(json.dumps({"lines": out, "offsets": new}))
"""


def _ssh_python(host: str, script: str, *args: str, timeout: int = 180) -> dict:
    # ssh joins its arguments into one remote shell command, so each one is shell-quoted: unquoted, the JSON offsets
    # lost their double quotes and every ledger read after the first failed (2026-12-07 to 2026-12-12).
    p = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host, "python3", "-", *map(shlex.quote, args)],
                       input=script, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip()[-300:])
    return json.loads(p.stdout)


def _norm_util(u: Any) -> float | None:
    if u is None:
        return None
    u = float(u)
    return round(u / 100 if u > 1.5 else u, 4)


# How heavily usage counts against a subscription limit, relative to one Haiku input token. Anthropic doesn't publish
# limits per token, so these are API price ratios: an estimate of relative weight, not a measurement.
LOAD_TOKEN_WEIGHTS = {"input": 1.0, "cache_write": 1.25, "cache_read": 0.1, "output": 5.0}


def model_weight(r: dict) -> float:
    if str(r.get("provider") or "").startswith("open-weight") or r.get("model_requested") in ("open-weight", "cheap"):
        return 0.0  # never touches a subscription
    m = f"{r.get('model') or ''} {r.get('model_requested') or ''}".lower()
    return 5.0 if "opus" in m else 3.0 if "sonnet" in m else 1.0


def job_load(r: dict) -> float:
    t = r.get("tokens") or {}
    return model_weight(r) * sum(w * (t.get(k) or 0) for k, w in LOAD_TOKEN_WEIGHTS.items())


def efficiency_report(ledger: list[dict], samples: list[dict], scfg: dict, tz: ZoneInfo, now: dt.datetime) -> dict:
    """The Suggestions tab: per-purpose job stats over the last N days, and rule-based suggestions to use fewer
    subscription tokens. Every suggestion carries its evidence and, where it can be estimated, the share of the
    window's weighted load it would save."""
    win = int(scfg["efficiency_days"])
    today = now.astimezone(tz).date()
    start, prev_start = today - dt.timedelta(days=win - 1), today - dt.timedelta(days=2 * win - 1)
    cur: dict[tuple, list] = defaultdict(list)
    prev: Counter = Counter()
    for r in ledger:
        try:
            day = parse_iso(r["ts"]).astimezone(tz).date()
        except (KeyError, ValueError, TypeError):
            continue
        key = (r.get("source") or "?", r.get("purpose") or "job")
        if day >= start:
            cur[key].append({**r, "_day": day.isoformat()})
        elif day >= prev_start:
            prev[key] += 1

    def avg(rs, f):
        vals = [f(r) for r in rs]
        vals = [v for v in vals if isinstance(v, (int, float))]
        return sum(vals) / len(vals) if vals else 0.0

    tok = lambda k: (lambda r: (r.get("tokens") or {}).get(k) or 0)
    total_load = sum(job_load(r) for rs in cur.values() for r in rs) or 1.0
    total_out = sum(tok("output")(r) for rs in cur.values() for r in rs) or 1
    purposes = []
    for (src, purpose), rs in cur.items():
        per_day = Counter(r["_day"] for r in rs)
        status = Counter(r.get("status") or "?" for r in rs)
        hashed = [r["input_hash"] for r in rs if r.get("input_hash") and r.get("status") == "ok"]
        dupes = len(hashed) - len(set(hashed))
        models = Counter(str(r.get("model_requested") or "?") for r in rs)
        load = sum(job_load(r) for r in rs)
        purposes.append({
            "source": src, "purpose": purpose,
            "project": Counter(r.get("project") or src for r in rs).most_common(1)[0][0],
            "jobs": len(rs), "per_day": round(len(rs) / win, 1), "peak_day": max(per_day.values()),
            "prev_jobs": prev.get((src, purpose), 0),
            "expected_per_day": scfg["expected_per_day"].get(f"{src}/{purpose}"),
            "ok": status.get("ok", 0), "released": status.get("released", 0), "paused": status.get("paused", 0),
            "failed": sum(v for k, v in status.items() if k not in ("ok", "released", "paused")),
            "hashed": len(hashed), "duplicates": dupes,
            "model": models.most_common(1)[0][0], "effort": Counter(str(r.get("effort") or "") for r in rs).most_common(1)[0][0],
            "open_weight_share": round(sum(model_weight(r) == 0 for r in rs) / len(rs), 3),
            "avg_turns": round(avg(rs, lambda r: r.get("turns")), 1), "avg_images": round(avg(rs, lambda r: r.get("images")), 1),
            "avg_input": round(avg(rs, tok("input"))), "avg_output": round(avg(rs, tok("output"))),
            "avg_cache_read": round(avg(rs, tok("cache_read"))), "avg_cache_write": round(avg(rs, tok("cache_write"))),
            "avg_duration_s": round(avg(rs, lambda r: r.get("duration_s")), 1),
            "load": round(load), "load_share": round(load / total_load, 4),
            "output_share": round(sum(tok("output")(r) for r in rs) / total_out, 4),
        })
    purposes.sort(key=lambda p: -p["load"])

    sugg = []

    def add(rule, sev, p, title, detail, action, saving=None):
        sugg.append({"rule": rule, "severity": sev, "source": p["source"] if p else None, "purpose": p["purpose"] if p else None,
                     "project": p["project"] if p else None, "title": title, "detail": detail, "action": action,
                     "saving_share": round(min(saving, total_load) / total_load, 4) if saving else None})

    for p in purposes:
        n, w = p["jobs"], (3.0 if "sonnet" in p["model"] else 5.0 if "opus" in p["model"] else 1.0)
        claude_jobs = n * (1 - p["open_weight_share"])
        name = f"{p['source']} · {p['purpose']}"
        exp = p["expected_per_day"]
        if exp and p["peak_day"] > 2 * exp:
            over = max(0.0, p["per_day"] - exp) * win
            add("over_expected", "high", p, f"{name} runs {p['peak_day'] / exp:.0f}× the volume its app declared",
                f"Up to {p['peak_day']} jobs a day (average {p['per_day']}) against an expected {exp}.",
                "Check the app for re-queued or duplicate jobs and enforce the daily cap it declared; if the estimate "
                "was wrong, update it in the worker REGISTRY.", over * p["load"] / n)
        elif not exp and p["prev_jobs"] >= 20 and n >= 2 * p["prev_jobs"]:
            add("growth", "low", p, f"{name} doubled week over week", f"{n} jobs, up from {p['prev_jobs']} the week before.",
                "Confirm the growth is intended, and record an expected daily volume for it.")
        if claude_jobs and p["avg_output"] >= 2000 and p["load_share"] >= 0.02:
            target = 1000
            add("output_heavy", "high" if p["output_share"] >= 0.2 else "medium", p, f"Trim the output of {name}",
                f"Averages {p['avg_output']:,} output tokens a job, {p['output_share']:.0%} of all job output. Output "
                "weighs about 5× input against limits.",
                "Ask for a compact JSON answer: drop free-text reasons, cap list lengths and string sizes in the schema, "
                "and say 'answer only, no explanation' in the prompt.",
                (p["avg_output"] - target) * 5 * w * claude_jobs)
        if claude_jobs and p["avg_images"] >= 1.5 and p["avg_turns"] >= p["avg_images"] + 2:
            add("image_turns", "medium", p, f"Read all images of {name} in one turn",
                f"{p['avg_images']} images take {p['avg_turns']} turns on average, and every turn re-reads the whole "
                f"context ({p['avg_cache_read']:,} cache-read tokens a job).",
                "Tell the model to open every image with parallel Read calls in its first turn, and send images no "
                "larger than the task needs (about 1000 px on the long side is plenty for most checks).",
                p["avg_cache_read"] * 0.1 * w * (1 - 3 / p["avg_turns"]) * claude_jobs)
        if claude_jobs and p["avg_input"] >= 30000:
            add("fresh_input", "high" if p["load_share"] >= 0.05 else "medium", p, f"Pre-digest the input of {name}",
                f"Each run reads {p['avg_input']:,} uncached input tokens over {p['avg_turns']} turns, most likely web "
                "pages or tool output.",
                "Fetch and summarise the data in the app and pass a compact table in the prompt; allow only the tools "
                "the job needs; keep fixed instructions at the start of the prompt so they cache.",
                (p["avg_input"] - 10000) * w * claude_jobs)
        if n >= 10 and p["released"] / n >= 0.1:
            add("released", "medium", p, f"{name} keeps running into usage limits",
                f"{p['released']} of {n} jobs were handed back because the account hit a limit.",
                "Schedule it away from the busiest hours, lower its volume, or move it to the cheap path.")
        if n >= 10 and p["failed"] / n >= 0.05:
            wasted = sum(job_load(r) for r in cur[(p["source"], p["purpose"])] if r.get("status") not in ("ok", "released", "paused"))
            add("failures", "medium", p, f"{name} fails {p['failed'] / n:.0%} of the time",
                f"{p['failed']} of {n} jobs failed or timed out after using tokens.",
                "Look at the failures in the worker log; fix the prompt, schema or timeout so the tokens aren't wasted.",
                wasted)
        if p["hashed"] >= 20 and p["duplicates"] / p["hashed"] >= 0.05:
            add("duplicates", "high" if p["duplicates"] / p["hashed"] >= 0.2 else "medium", p,
                f"{name} repeats identical jobs",
                f"{p['duplicates']} of {p['hashed']} fingerprinted jobs had exactly the same input (prompt, schema, model "
                "and images) as an earlier one.",
                "Find what re-queues them (retries, re-checks, page reloads) and reuse the earlier answer in the app; "
                "or ask for a worker-side result cache for this purpose.",
                p["duplicates"] * p["load"] / n)
        if claude_jobs >= 50 and w == 1.0 and p["avg_images"] == 0 and p["ok"] / n >= 0.95:
            add("cheap_candidate", "medium", p, f"Try {name} on the open-weight path",
                f"{n} text-only Haiku jobs with a {p['ok'] / n:.0%} success rate: a good fit for a free or cheap model.",
                "Run a sample with model \"open-weight\" (or \"cheap\") next to Haiku and compare the answers before switching.",
                p["load"] * 0.9)
        if claude_jobs >= 5 and w >= 3 and p["avg_output"] < 1500 and p["avg_turns"] <= 3 and p["avg_images"] == 0:
            add("smaller_model", "low", p, f"Try Haiku for {name}",
                f"Short answers ({p['avg_output']:,} output tokens) in {p['avg_turns']} turns on {p['model']}.",
                "Compare a sample on Haiku; if the answers hold up, switch.", p["load"] * (1 - 1 / w))

    # Accounts that ran out of their weekly limit in the window.
    win_start = iso(dt.datetime.combine(start, dt.time(), tz).astimezone(dt.timezone.utc))
    for label in sorted({x["account"] for x in samples}):
        mine = sorted((x for x in samples if x["account"] == label and (x.get("t") or "") >= win_start
                       and x.get("seven_day") is not None), key=lambda x: x["t"])
        episodes, cur_ep = [], None  # [first full sample, last full sample, first sample below again or None]
        for x in mine:
            if x["seven_day"] >= 0.95:
                if cur_ep is None:
                    cur_ep = [x, x, None]
                    episodes.append(cur_ep)
                cur_ep[1] = x
            elif cur_ep is not None:
                cur_ep[2], cur_ep = x, None
        if not episodes:
            continue
        fmt = lambda t: parse_iso(t).astimezone(tz).strftime("%a %b %-d %H:%M")

        def span(ep):
            first, last, below = ep
            if below:
                return f"from {fmt(first['t'])} until {fmt(below['t'])}"
            resets = max((y.get("seven_day_resets") or 0) for y in mine if y["t"] >= first["t"])
            end = dt.datetime.fromtimestamp(resets, tz) if resets else None
            return f"from {fmt(first['t'])}" + (f", still full; resets about {end:%a %b %-d %H:%M}" if end and end > now
                                                 else f" until about {end:%a %b %-d %H:%M}" if end else ", still full")
        top = ", ".join(f"{p['source']} · {p['purpose']} {p['load_share']:.0%}" for p in purposes[:3])
        add("weekly_limit", "high", None,
            f"Account {label} ran out of its weekly limit" + (f" {len(episodes)} times" if len(episodes) > 1 else ""),
            "At 95% or more " + "; and ".join(span(e) for e in episodes) + ". While an account is full, its jobs move to "
            "the other accounts, and coding on it stops too.",
            f"The biggest job loads in this window: {top}. Cap per-purpose daily volume on Claude, or move volume to "
            "cheaper models.")

    # Drop suggestions whose estimated saving is negligible; keep the ones that have no estimate (limits, growth).
    sugg = [x for x in sugg if x["saving_share"] is None or x["saving_share"] >= 0.002]
    rank = {"high": 0, "medium": 1, "low": 2}
    sugg.sort(key=lambda x: (rank[x["severity"]], -(x["saving_share"] or 0)))
    return {
        "window_days": win, "from": start.isoformat(), "to": today.isoformat(),
        "totals": {"jobs": sum(p["jobs"] for p in purposes), "load": round(total_load if purposes else 0),
                   "output": total_out if purposes else 0,
                   "open_weight_share": round(sum(p["jobs"] * p["open_weight_share"] for p in purposes)
                                              / max(1, sum(p["jobs"] for p in purposes)), 3)},
        "method": ("Weighted load estimates how heavily jobs count against subscription limits, in Haiku-input-token "
                   "equivalents: output 5×, cache writes 1.25×, cache reads 0.1×; Sonnet 3× and Opus 5× Haiku; "
                   "open-weight jobs 0. Anthropic doesn't publish limits per token, so these are API price ratios and "
                   "every saving is an estimate. Suggestions come from fixed rules over the worker job ledgers."),
        "purposes": purposes,
        "suggestions": sugg,
    }


def collect_subscriptions(cfg: Config, started: float) -> dict:
    scfg = {**SUBS_DEFAULTS, **cfg.targets.get("subscriptions", {})}
    vcfg = {**VELOCITY_DEFAULTS, **cfg.targets.get("velocity", {})}
    tz = ZoneInfo(vcfg["timezone"])
    store = cfg.state_dir / "subscriptions"
    store.mkdir(parents=True, exist_ok=True)
    fp_label: dict[str, str] = read_json(store / "accounts.json", {}) or {}  # fingerprint -> label, learned from probes
    meter_path, ledger_path = store / "meter.jsonl", store / "ledger.jsonl"
    samples = _read_jsonl(meter_path)
    now = now_utc()

    # 1. Job ledgers from the worker containers (new lines only), which also carry meter samples.
    offsets = read_json(store / "ledger_offsets.json", {}) or {}
    if (read_json(store / "ledger_keep_version.json", {}) or {}).get("v") != LEDGER_KEEP_VERSION:
        # The kept fields changed: re-read every ledger from the start. Meter samples are de-duplicated below.
        log.info("subscriptions: rebuilding the stored worker ledger (kept fields v%d)", LEDGER_KEEP_VERSION)
        offsets = {}
        ledger_path.write_text("")
        write_json_atomic(store / "ledger_keep_version.json", {"v": LEDGER_KEEP_VERSION})
    new_lines = []
    for host in scfg["ledger_hosts"]:
        try:
            res = _ssh_python(host, LEDGER_SCRIPT, json.dumps(offsets.get(host, {})))
        except Exception as e:  # noqa: BLE001
            log.warning("subscriptions: ledger on %s unreadable: %s", host, e)
            continue
        offsets[host] = res["offsets"]
        for line in res["lines"]:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            # Keep only the fields we publish from; nothing else from the line is stored.
            keep = {k: r.get(k) for k in LEDGER_KEEP}
            keep["host"] = host
            new_lines.append(keep)
            m = r.get("meter") or {}
            if r.get("account") and m.get("five_hour") is not None:
                samples.append({"t": r.get("ts"), "account": r["account"], "five_hour": _norm_util(m.get("five_hour")),
                                "seven_day": _norm_util(m.get("seven_day")), "src": "ledger"})
    if new_lines:
        with ledger_path.open("a") as fh:
            fh.write("".join(json.dumps(x, separators=(",", ":")) + "\n" for x in new_lines))
    write_json_atomic(store / "ledger_offsets.json", offsets)

    # 2. Probe each account whose newest meter sample is stale.
    latest: dict[str, str] = {}
    for smp in samples:
        latest[smp["account"]] = max(latest.get(smp["account"], ""), smp.get("t") or "")
    for acct in scfg["accounts"]:
        label, host = acct["label"], acct.get("probe_host")
        if not host:
            continue
        last = latest.get(label)
        if last and (now - parse_iso(last)).total_seconds() < scfg["probe_minutes"] * 60:
            continue
        try:
            res = _ssh_python(host, PROBE_SCRIPT)
        except Exception as e:  # noqa: BLE001
            log.warning("subscriptions: probe on %s failed: %s", host, e)
            continue
        if res.get("fp"):
            fp_label[res["fp"]] = label
        m = res.get("meter") or {}
        if m.get("five_hour") is not None or m.get("seven_day") is not None:
            samples.append({"t": iso(now), "account": label, "five_hour": _norm_util(m.get("five_hour")),
                            "seven_day": _norm_util(m.get("seven_day")), "status": m.get("status"),
                            "five_hour_resets": m.get("five_hour_resets"), "seven_day_resets": m.get("seven_day_resets"),
                            "src": "probe"})
    write_json_atomic(store / "accounts.json", fp_label)
    cutoff = iso(now - dt.timedelta(days=max(scfg["meter_days"], 35)))
    seen: set = set()
    samples = sorted((x for x in samples if (x.get("t") or "") >= cutoff
                      and not ((k := (x["t"], x["account"], x.get("src"))) in seen or seen.add(k))), key=lambda x: x["t"])
    _write_jsonl(meter_path, samples)

    # 3. Usage by day x account x project x category x source.
    maint = re.compile(scfg["maintenance_projects"], re.I)
    usage: dict[tuple, dict] = defaultdict(lambda: {"tokens_in": 0, "tokens_out": 0, "cache_read": 0, "cache_write": 0,
                                                    "jobs": 0, "sessions": 0, "cost_usd": 0.0})

    def add(day: str, account: str, project: str, category: str, source: str, purpose: str, **v: float) -> None:
        u = usage[(day, account, project, category, source, purpose)]
        for k, x in v.items():
            u[k] += x or 0

    # Coding sessions (interactive) and app runs that kept transcripts (automated), from the agents scans.
    for h in ({**AGENTS_DEFAULTS, **cfg.targets.get("agents", {})})["hosts"]:
        res = read_json(cfg.state_dir / "agents" / f"{h['name']}.json", {}) or {}
        alias = ({**AGENTS_DEFAULTS, **cfg.targets.get("agents", {})})["project_aliases"]
        for day, modes in res.get("days", {}).items():
            for mode, by in modes.items():
                for proj, m in by.items():
                    proj = alias.get(proj, proj)
                    if mode == "automated":
                        cat, src, purpose = "workflow", "jobs (transcripts)", proj.split(":", 1)[-1]
                        proj = proj.split(":", 1)[0]
                    else:
                        cat = "maintenance" if maint.search(proj) else "development"
                        src, purpose = "coding sessions", "coding"
                    fps = {k.split(":")[1] for k in m if k.startswith("acct:")}
                    if not fps:
                        add(day, "?", proj, cat, src, purpose, tokens_in=m.get("tokens_in", 0), tokens_out=m.get("tokens_out", 0),
                            cache_read=m.get("cache_read", 0), sessions=m.get("sessions", 0))
                    for i, fp in enumerate(sorted(fps)):
                        add(day, fp_label.get(fp, "?"), proj, cat, src, purpose,
                            tokens_in=m.get(f"acct:{fp}:in", 0), tokens_out=m.get(f"acct:{fp}:out", 0),
                            cache_read=m.get(f"acct:{fp}:cache_read", 0), cache_write=m.get(f"acct:{fp}:cache_write", 0),
                            sessions=m.get("sessions", 0) if i == 0 else 0)

    # Worker jobs, from the ledger.
    for r in _read_jsonl(ledger_path):
        try:
            day = parse_iso(r["ts"]).astimezone(tz).date().isoformat()
        except (KeyError, ValueError, TypeError):
            continue
        t = r.get("tokens") or {}
        proj = r.get("project") or scfg["source_projects"].get(r.get("source") or "", r.get("source") or "?")
        cat = r.get("category") if r.get("category") in CATEGORIES else "workflow"
        add(day, r.get("account") or "?", proj, cat, "worker jobs", r.get("purpose") or "job",
            tokens_in=t.get("input", 0), tokens_out=t.get("output", 0), cache_read=t.get("cache_read", 0),
            cache_write=t.get("cache_write", 0), jobs=1, cost_usd=r.get("cost_usd") or 0)

    # Software factories: each suite's role runs by app and role, from the last good copy of its ledger (UTC days, as
    # published). A suite whose fetch failed this run keeps its history from that cache.
    for e in factory_entries(cfg):
        led = read_json(cfg.state_dir / "factory" / f"{suite_slug(e['suite'])}.json")
        if not isinstance(led, dict):
            continue
        for d in led.get("days") or []:
            t = d.get("tokens") or {}
            add(d["date"], e["account"] or "?", e["project"], "development", "factory", f"{d.get('app')}/{d.get('role')}",
                tokens_in=t.get("input", 0), tokens_out=t.get("output", 0), cache_read=t.get("cache_read", 0),
                cache_write=t.get("cache_write", 0), jobs=d.get("runs", 0), cost_usd=d.get("api_usd") or 0)

    # Watchtower's own judge: maintenance for Watchtower, on whichever account its host was logged into.
    host_fp = {h["name"]: (read_json(cfg.state_dir / "agents" / f"{h['name']}.json", {}) or {}).get("account_fp", "")
               for h in ({**AGENTS_DEFAULTS, **cfg.targets.get("agents", {})})["hosts"]}
    for j in _read_jsonl(cfg.state_dir / "velocity" / "judgments.jsonl"):
        try:
            day = parse_iso(j["judged_at"]).astimezone(tz).date().isoformat()
        except (KeyError, ValueError, TypeError):
            continue
        # Only judgments run on a named host map to an account (that host's login, as last scanned); the earliest ones
        # ran locally under a login that has since changed, so they stay unattributed rather than guessed.
        acct = fp_label.get(host_fp.get(j.get("host") or "", ""), "?") if j.get("host") not in (None, "local") else "?"
        t = j.get("tokens")
        split = ({"tokens_in": t.get("input", 0), "tokens_out": t.get("output", 0), "cache_read": t.get("cache_read", 0),
                  "cache_write": t.get("cache_write", 0)} if t else
                 # Older judgments lumped cache traffic into tokens_in; count it as cache reads, which most of it was.
                 {"tokens_out": j.get("tokens_out", 0), "cache_read": j.get("tokens_in", 0)})
        add(day, acct, "FutureGadgetLabs-Watchtower/futuregadgetlabs-watchtower.github.io", "maintenance", "watchtower judge",
            "engineering_hours_judge", jobs=1, cost_usd=j.get("cost_usd") or 0, **split)

    days: dict[str, list] = defaultdict(list)
    for (day, account, project, category, source, purpose), u in usage.items():
        if not any(u.values()):
            continue
        # Cost centre: runtime = the apps running (their own jobs, except automated engineering); R&D = building and
        # maintaining (coding sessions, development jobs, Watchtower's judge). Runtime never enters productivity ratios.
        cost_center = "runtime" if source in ("worker jobs", "jobs (transcripts)") and category != "development" else "rnd"
        days[day].append({"account": account, "project": project, "category": category, "cost_center": cost_center,
                          "source": source, "purpose": purpose,
                          **{k: (round(v, 4) if isinstance(v, float) else v) for k, v in u.items()}})

    meter_cut = iso(now - dt.timedelta(days=scfg["meter_days"]))
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": iso(now),
        "collector": collector_meta(cfg, started),
        "method": {
            "timezone": vcfg["timezone"],
            "meter": ("Utilization is each subscription's own usage meter: the share of its 5-hour and 7-day limits used, "
                      "read from Claude after every worker job, or by a tiny hourly probe from the account's worker "
                      "container. It counts all use of that account, including chat and anything Watchtower can't see."),
            "tokens": ("Token breakdowns come from what Watchtower can see: coding-session transcripts on the agent hosts "
                       "(attributed to the host's login at scan time), worker-job ledgers, the software factories' published "
                       "ledgers (role runs by app and role, in UTC days; their cost is the API-equivalent yardstick, not a "
                       "bill), and Watchtower's own judge. "
                       "Fresh tokens = input + output + cache writes; cache reads are shown apart. Judgments before Dec 7, "
                       "2026 didn't record the split, so their input counts as cache reads."),
            "categories": ("development = building (coding sessions, automated engineering); workflow = running (the apps' own "
                           "AI jobs); maintenance = keeping things healthy (infra repos, data repair, monitoring, the judge)."),
            "cost_centers": ("R&D = building and maintaining the projects: coding sessions, development jobs and Watchtower's "
                             "judge. Runtime = the apps doing their job: worker jobs in the workflow and maintenance categories. "
                             "Runtime is an operating cost and never enters the productivity ratios."),
            "cache_hit": ("Cache hit rate = cache reads / (cache reads + fresh input + cache writes): the share of input "
                          "served from the prompt cache. High rates are why raw token totals look so large."),
        },
        "accounts": [{"label": a["label"], "role": a.get("role", ""), "probe_host": a.get("probe_host", "")} for a in scfg["accounts"]],
        "meter": [{k: x.get(k) for k in ("t", "account", "five_hour", "seven_day", "status", "five_hour_resets", "seven_day_resets")}
                  for x in samples if x["t"] >= meter_cut],
        "days": [{"date": d, "rows": days[d]} for d in sorted(days)],
        "efficiency": efficiency_report(_read_jsonl(ledger_path), samples, scfg, tz, now),
    }


# ---------------------------------------------------------------------------------------------
# Git publish
# ---------------------------------------------------------------------------------------------


def git(cfg: Config, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(cfg.repo_dir), *args], capture_output=True, text=True, check=check)


def strip_volatile(obj: Any) -> Any:
    """Fields that change every run. Used to tell a real change from a timestamp bump."""
    if isinstance(obj, dict):
        return {k: strip_volatile(v) for k, v in obj.items()
                if k not in {"generated_at", "collector", "last_checked", "latency_ms", "duration_ms", "uptime_streak_hours",
                             "uptime_30d_pct", "history", "cpu_pct", "mem_used_gb", "uptime_days"}}
    if isinstance(obj, list):
        return [strip_volatile(x) for x in obj]
    return obj


# Same rules as scripts/validate-data.mjs. data/ is public and so is its git history, so this runs before every
# commit: a file that trips it is never committed, and the site keeps serving the last good push.
PRIVATE_PATTERNS = [
    (re.compile(r"\b(10\.\d{1,3}|192\.168|172\.(1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b"), "a private IP address"),
    (re.compile(r"[A-Za-z0-9._%+-]+@(?!users\.noreply\.github\.com)[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "an email address"),
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9-]{20,}|AKIA[0-9A-Z]{16})\b"), "a token or key"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "a private key"),
]


def privacy_problems(data_dir: Path) -> list[str]:
    out = []
    for f in sorted(data_dir.iterdir()):
        if f.is_file():
            text = f.read_text(errors="replace")
            out += [f"{f.name}: contains {what}" for rx, what in PRIVATE_PATTERNS if rx.search(text)]
    return out


def publish(cfg: Config, changed: list[str], significant: bool, push: bool) -> None:
    """Commit data/ and push. Skips the commit when only volatile fields moved and the last data
    commit is newer than SYNC_HEARTBEAT_MINUTES, so a healthy lab doesn't spam a deploy every run.
    """
    if not changed:
        log.info("publish: nothing changed")
        return
    if not significant:
        last = git(cfg, "log", "-1", "--format=%ct", "--", "data/", check=False).stdout.strip()
        age_min = (time.time() - int(last)) / 60 if last else 1e9
        if age_min < cfg.heartbeat_minutes:
            log.info("publish: only volatile fields changed, last data commit %.0f min ago; skipping commit", age_min)
            git(cfg, "checkout", "--", *[f"data/{f}" for f in changed], check=False)
            return
    problems = privacy_problems(cfg.data_dir)
    if problems:
        git(cfg, "checkout", "--", *[f"data/{f}" for f in changed], check=False)
        raise RuntimeError("refusing to publish: " + "; ".join(problems))
    name, email = re.match(r"(.*)<(.*)>", cfg.git_author).groups()  # type: ignore[union-attr]
    git(cfg, "add", "--", *[f"data/{f}" for f in changed])
    msg = f"data: sync {', '.join(f.removesuffix('.json') for f in changed)} from {cfg.node_name}"
    git(cfg, "-c", f"user.name={name.strip()}", "-c", f"user.email={email.strip()}", "commit", "-m", msg)
    log.info("publish: committed %s", msg)
    if push:
        git(cfg, "pull", "--rebase", "--autostash", cfg.git_remote, cfg.git_branch)
        git(cfg, "push", cfg.git_remote, f"HEAD:{cfg.git_branch}")
        log.info("publish: pushed to %s/%s", cfg.git_remote, cfg.git_branch)


# ---------------------------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------------------------

MODULES: dict[str, tuple[str, Callable[[Config, float], dict]]] = {
    "health": ("health.json", collect_health),
    "velocity": ("velocity.json", collect_velocity),
    "changelog": ("changelog.json", collect_changelog),
    "roadmap": ("roadmap.json", collect_roadmap),
    "ai": ("ai_usage.json", collect_ai_usage),
    "agents": ("agents.json", collect_agents),
    "factory": ("factory.json", collect_factory),
    "subscriptions": ("subscriptions.json", collect_subscriptions),
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", help="comma list of modules: " + ",".join(MODULES))
    ap.add_argument("--dry-run", action="store_true", help="collect and print a summary; write nothing")
    ap.add_argument("--no-push", action="store_true", help="commit locally but do not push")
    ap.add_argument("--no-git", action="store_true", help="write data files only")
    ap.add_argument("--full-resync", action="store_true", help="velocity: re-read every repo's history from scratch")
    ap.add_argument("--backfill-files", action="store_true", help="velocity: fetch per-file stats for every commit (no per-run cap)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    cfg = Config()
    wanted = args.only.split(",") if args.only else list(MODULES)
    # subscriptions builds on the agents scan, so it runs right after it whenever subscriptions are configured
    # (the cron line names only velocity,agents).
    if "agents" in wanted and "subscriptions" not in wanted and cfg.targets.get("subscriptions", {}).get("accounts"):
        wanted.insert(wanted.index("agents") + 1, "subscriptions")
    # subscriptions reads the factory ledgers' cache, so the factory fetch runs just before it.
    if "subscriptions" in wanted and "factory" not in wanted:
        wanted.insert(wanted.index("subscriptions"), "factory")
    changed, significant, failures = [], False, []
    for name in wanted:
        if name not in MODULES:
            log.error("unknown module %s", name)
            return 2
        fname, fn = MODULES[name]
        started = time.monotonic()
        try:
            if name == "velocity":
                new = collect_velocity(cfg, started, full=args.full_resync, backfill_files=args.backfill_files)
            else:
                new = fn(cfg, started)
        except Exception as e:  # noqa: BLE001 - keep the old file, carry on with the rest
            log.error("%s failed, keeping previous %s: %s", name, fname, e)
            failures.append(name)
            continue
        path = cfg.data_dir / fname
        old = read_json(path)
        if old == new:
            continue
        if strip_volatile(old) != strip_volatile(new) or (old or {}).get("collector", {}).get("mock"):
            significant = True
        if args.dry_run:
            log.info("dry-run: %s would change (significant=%s)", fname, strip_volatile(old) != strip_volatile(new))
            continue
        write_json_atomic(path, new)
        changed.append(fname)

    if not args.dry_run and not args.no_git:
        try:
            publish(cfg, changed, significant, push=not args.no_push)
        except subprocess.CalledProcessError as e:
            log.error("git failed: %s %s", e.cmd, e.stderr.strip())
            return 1
    return 1 if failures and len(failures) == len(wanted) else 0


if __name__ == "__main__":
    sys.exit(main())
