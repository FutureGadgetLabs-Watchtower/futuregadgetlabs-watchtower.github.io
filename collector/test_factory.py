"""Acceptance tests for the `factory` collector module (factory ledgers -> data/factory.json + AI-view rows).

Stdlib unittest only. Remotes are local git repos made in a temp dir, so nothing touches the network.

    python3 -m unittest discover -s collector -p 'test_*.py'

Requirement numbers (R1..R14) refer to the change's requirements.md.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import sync_watchtower as sw  # noqa: E402

REAL_RUN = subprocess.run
TITLE_KEYS = ("title", "url", "prs", "rework_of")

GIT_ENV = {
    "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}

METHOD = {
    "api_usd": "API-equivalent dollars: a yardstick, not a bill.",
    "delivered_hours": "The final estimate of merged requests.",
    "rework": "Spend on requests that redo earlier work.",
}


def spend(runs=1, api=1.0):
    return {"runs": runs, "errors": 0, "tokens": {"input": 10, "output": 20, "cache_write": 30, "cache_read": 40},
            "api_usd": api, "model_minutes": 2.5}


def request(issue=1, **extra):
    r = {
        "issue_repo": "example-org/widget", "issue": issue, "app": "web", "kind": "feature", "status": "merged",
        "created_at": "2026-12-01T10:00:00Z", "approved_at": "2026-12-01T11:00:00Z",
        "first_pr_at": "2026-12-01T12:00:00Z", "merged_at": "2026-12-02T09:00:00Z",
        "estimate_hours_upfront": 3.0, "estimate_hours_final": 4.0, "delivered_hours": 4.0,
        "estimate_source": "tester", "spend": spend(5, 3.25),
        "by_phase": {"build": spend(3, 2.0)}, "by_role": {"engineer": spend(3, 2.0)},
        "fix_rounds": 1, "revisions": 0, "first_pass": False, "owner_touches": None, "retries": 0,
        "lead_hours": 23.0, "approval_wait_hours": 1.0, "review_wait_hours": None,
    }
    r.update(extra)
    return r


def month(m="2026-12", **extra):
    r = {"month": m, "merged": 2, "delivered_hours": 8.0, "spend": spend(10, 6.5), "rework_api_usd": 1.0,
         "rework_share": 0.15, "api_usd_per_delivered_hour": 0.81, "first_pass_rate": None,
         "median_lead_hours": 20.0, "owner_touches": 1}
    r.update(extra)
    return r


def day(date="2026-12-01", app="cm", role="engineer", runs=3, tokens=(1, 2, 3, 4), api=1.5, **extra):
    r = {"date": date, "app": app, "role": role, "runs": runs, "errors": 0,
         "tokens": {"input": tokens[0], "output": tokens[1], "cache_write": tokens[2], "cache_read": tokens[3]},
         "api_usd": api, "model_minutes": 1.0}
    r.update(extra)
    return r


def ledger(generated_at="2026-12-15T03:00:00Z", **extra):
    led = {
        "schema_version": 1, "generated_at": generated_at, "engine": "software-factory v1.2.3",
        "method": METHOD, "months": [month()], "days": [day()],
        "requests": [request(1, title="Add a thing", url="https://example.com/issues/1",
                             prs=["https://example.com/pull/2"], rework_of="https://example.com/issues/0")],
    }
    led.update(extra)
    return led


def walk_keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from walk_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk_keys(v)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wt-factory-test-"))
        self.repo_dir = self.tmp / "watchtower"
        (self.repo_dir / "data").mkdir(parents=True)
        self.state_dir = self.tmp / "state"
        self.state_dir.mkdir()
        self.cfg_path = self.tmp / "watchtower.config.json"
        env = {"WATCHTOWER_REPO_DIR": str(self.repo_dir), "WATCHTOWER_STATE_DIR": str(self.state_dir),
               "WATCHTOWER_CONFIG": str(self.cfg_path), "WATCHTOWER_NODE_NAME": "test-node", **GIT_ENV}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("GIT_SSH_COMMAND", None)
        os.environ.pop("GIT_SSH", None)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.write_config({})

    # -- fixtures --------------------------------------------------------------------------------
    def write_config(self, targets: dict) -> None:
        self.cfg_path.write_text(json.dumps(targets))

    def make_remote(self, name: str, content, path="factory/ledger/ledger.json", branch="main") -> str:
        """A local git repo holding `content` (dict -> JSON, str -> raw) at `path` on `branch`."""
        repo = self.tmp / "remotes" / name
        repo.mkdir(parents=True)
        REAL_RUN(["git", "init", "-q", "-b", branch, str(repo)], check=True, capture_output=True)
        f = repo / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content if isinstance(content, str) else json.dumps(content))
        REAL_RUN(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
        REAL_RUN(["git", "-C", str(repo), "commit", "-q", "-m", "ledger"], check=True, capture_output=True)
        return str(repo)

    def run_main(self, *argv: str) -> int:
        return sw.main(list(argv))

    def data(self, fname="factory.json"):
        return json.loads((self.repo_dir / "data" / fname).read_text())

    def run_factory(self, entries, extra_targets=None):
        self.write_config({"factory_ledgers": entries, **(extra_targets or {})})
        rc = self.run_main("--only", "factory", "--no-git")
        self.assertEqual(rc, 0)
        return self.data()

    def suite(self, data, name):
        found = [s for s in data["suites"] if s["suite"] == name]
        self.assertEqual(len(found), 1, f"suite {name!r} in {[s['suite'] for s in data['suites']]}")
        return found[0]


# ------------------------------------------------------------------------------------------------
# R1 / R2: configuration and the module itself
# ------------------------------------------------------------------------------------------------


class TestConfigAndModule(Base):
    def test_r2_factory_module_is_registered_before_subscriptions(self):
        self.assertIn("factory", sw.MODULES)
        self.assertEqual(sw.MODULES["factory"][0], "factory.json")
        names = list(sw.MODULES)
        self.assertLess(names.index("factory"), names.index("subscriptions"))

    def test_r1_no_factory_ledgers_writes_empty_valid_file(self):
        self.write_config({})
        rc = self.run_main("--only", "factory", "--no-git")
        self.assertEqual(rc, 0)
        d = self.data()
        self.assertEqual(d["schema_version"], 1)
        self.assertIsInstance(d["generated_at"], str)
        sw.parse_iso(d["generated_at"])
        self.assertIn("collector", d)
        self.assertIs(d["collector"]["mock"], False)
        self.assertEqual(d["suites"], [])
        self.assertIn("method", d)

    def test_r1_empty_list_writes_empty_valid_file(self):
        d = self.run_factory([])
        self.assertEqual(d["suites"], [])
        self.assertEqual(d["schema_version"], 1)

    def test_r1_no_factory_ledgers_changes_no_other_data_file(self):
        (self.repo_dir / "data" / "velocity.json").write_text('{"fixed": "bytes"}\n')
        self.write_config({})
        self.assertEqual(self.run_main("--only", "factory", "--no-git"), 0)
        self.assertEqual(sorted(p.name for p in (self.repo_dir / "data").iterdir()), ["factory.json", "velocity.json"])
        self.assertEqual((self.repo_dir / "data" / "velocity.json").read_text(), '{"fixed": "bytes"}\n')

    def test_r1_comment_only_element_is_skipped(self):
        good = self.make_remote("good", ledger())
        d = self.run_factory([{"_comment": "docs only"}, {"suite": "alpha", "remote": good}])
        self.assertEqual([s["suite"] for s in d["suites"]], ["alpha"])

    def test_r1_defaults_ref_main_path_default_titles_off(self):
        # Only suite + remote given: ref defaults to main, path to factory/ledger/ledger.json, titles to false.
        good = self.make_remote("good", ledger())
        s = self.suite(self.run_factory([{"suite": "alpha", "remote": good}]), "alpha")
        self.assertEqual(s["status"], "ok")
        self.assertIs(s["titles"], False)
        for r in s["requests"]:
            for k in TITLE_KEYS:
                self.assertNotIn(k, r)

    def test_r1_custom_ref_and_path(self):
        good = self.make_remote("good", ledger(), path="pub/l.json", branch="ledger-branch")
        s = self.suite(self.run_factory([{"suite": "alpha", "remote": good, "ref": "ledger-branch",
                                          "path": "pub/l.json"}]), "alpha")
        self.assertEqual(s["status"], "ok")

    def test_r1_example_config_has_factory_ledgers_with_two_placeholder_suites(self):
        ex = json.loads((HERE / "watchtower.config.example.json").read_text())
        fl = ex.get("factory_ledgers")
        self.assertIsInstance(fl, list)
        self.assertTrue(any("_comment" in e for e in fl), "factory_ledgers needs a _comment element")
        suites = [e for e in fl if "suite" in e]
        self.assertEqual(len(suites), 2)
        for e in suites:
            self.assertTrue(e.get("remote"))
        text = json.dumps(fl)
        for real in ("FG-CollectLabs", "collectibles-hq", "collectibles"):
            self.assertNotIn(real, text, "example remotes must be placeholders")


# ------------------------------------------------------------------------------------------------
# R2 / R4 / R5 / R7: fetching, failures, cache, output shape
# ------------------------------------------------------------------------------------------------


class TestFetch(Base):
    def test_r2_r4_missing_first_remote_ok_second(self):
        bogus = str(self.tmp / "remotes" / "does-not-exist")
        good = self.make_remote("good", ledger(generated_at="2026-12-15T03:00:00Z"))
        d = self.run_factory([{"suite": "one", "remote": bogus}, {"suite": "two", "remote": good}])
        self.assertEqual([s["suite"] for s in d["suites"]], ["one", "two"])
        one, two = d["suites"]
        self.assertEqual(one["status"], "missing")
        self.assertIsNone(one["generated_at"])
        self.assertEqual((one["months"], one["days"], one["requests"]), ([], [], []))
        self.assertIsInstance(one["error"], str)
        self.assertTrue(one["error"])
        self.assertLessEqual(len(one["error"]), 300)
        self.assertNotIn(bogus, one["error"])
        self.assertNotIn("does-not-exist", one["error"])
        self.assertNotIn("/", one["error"])
        self.assertEqual(two["status"], "ok")
        self.assertIsNone(two["error"])
        self.assertEqual(two["generated_at"], "2026-12-15T03:00:00Z")

    def test_r4_error_never_leaks_remote_key_path_ip_or_token(self):
        token = "ghp_" + "A" * 36
        bogus = str(self.tmp / "remotes" / token / "10.1.2.3" / "nope.git")
        d = self.run_factory([{"suite": "one", "remote": bogus, "ssh_key": "/secret/keys/id_hq"}])
        err = self.suite(d, "one")["error"]
        for bad in (token, "10.1.2.3", "/secret/keys", "id_hq", "nope.git", str(self.tmp)):
            self.assertNotIn(bad, err)
        self.assertEqual(sw.privacy_problems(self.repo_dir / "data"), [])

    def test_r4_invalid_json_is_missing(self):
        bad = self.make_remote("bad", "{not json")
        s = self.suite(self.run_factory([{"suite": "bad", "remote": bad}]), "bad")
        self.assertEqual(s["status"], "missing")
        self.assertEqual(s["requests"], [])

    def test_r4_schema_version_2_is_missing(self):
        v2 = self.make_remote("v2", ledger(schema_version=2))
        s = self.suite(self.run_factory([{"suite": "v2", "remote": v2}]), "v2")
        self.assertEqual(s["status"], "missing")
        self.assertIsNone(s["generated_at"])

    def test_r4_non_object_json_is_missing(self):
        arr = self.make_remote("arr", "[1, 2, 3]")
        self.assertEqual(self.suite(self.run_factory([{"suite": "arr", "remote": arr}]), "arr")["status"], "missing")

    def test_r4_file_absent_at_path_is_missing(self):
        other = self.make_remote("other", ledger(), path="somewhere/else.json")
        self.assertEqual(self.suite(self.run_factory([{"suite": "x", "remote": other}]), "x")["status"], "missing")

    def test_r4_unknown_ref_is_missing(self):
        good = self.make_remote("good", ledger())
        s = self.suite(self.run_factory([{"suite": "x", "remote": good, "ref": "no-such-branch"}]), "x")
        self.assertEqual(s["status"], "missing")

    def test_r4_option_like_config_values_are_rejected_not_run(self):
        calls = []

        def rec(*a, **kw):
            calls.append(list(a[0]) if a else list(kw.get("args", [])))
            return REAL_RUN(*a, **kw)

        with mock.patch.object(subprocess, "run", side_effect=rec):
            d = self.run_factory([{"suite": "x", "remote": "--upload-pack=touch /tmp/pwned"},
                                  {"suite": "y", "remote": str(self.tmp), "ref": "--foo"}])
        self.assertEqual([s["status"] for s in d["suites"]], ["missing", "missing"])
        for argv in calls:
            self.assertFalse(any(a.startswith("--upload-pack") for a in argv), argv)

    def test_r4_fetch_timeout_is_set_and_at_most_60s(self):
        good = self.make_remote("good", ledger())
        calls = []

        def rec(*a, **kw):
            calls.append((list(a[0]) if a else list(kw.get("args", [])), kw.get("timeout")))
            return REAL_RUN(*a, **kw)

        with mock.patch.object(subprocess, "run", side_effect=rec):
            self.run_factory([{"suite": "x", "remote": good}])
        fetches = [(argv, t) for argv, t in calls if "fetch" in argv]
        self.assertTrue(fetches, f"no git fetch seen in {calls}")
        for argv, t in fetches:
            self.assertIsNotNone(t, f"fetch without a timeout: {argv}")
            self.assertLessEqual(t, 60)
        total = sum(t or 0 for argv, t in calls if "fetch" in argv or "show" in argv)
        self.assertLessEqual(total, 60, "fetch + show for one entry must fit in 60 s")

    def test_r4_fetch_timeout_makes_suite_missing_and_run_continues(self):
        good = self.make_remote("good", ledger())

        def rec(*a, **kw):
            argv = list(a[0]) if a else list(kw.get("args", []))
            if "fetch" in argv and any("slow" in x for x in argv):
                raise subprocess.TimeoutExpired(argv, kw.get("timeout") or 1)
            return REAL_RUN(*a, **kw)

        slow = self.make_remote("slow", ledger())
        with mock.patch.object(subprocess, "run", side_effect=rec):
            d = self.run_factory([{"suite": "slow", "remote": slow}, {"suite": "fast", "remote": good}])
        s = self.suite(d, "slow")
        self.assertEqual(s["status"], "missing")
        self.assertIn("time", s["error"].lower())
        self.assertNotIn(slow, s["error"])
        self.assertEqual(self.suite(d, "fast")["status"], "ok")

    def test_r4_missing_suite_does_not_stop_other_modules_or_change_exit_code(self):
        bogus = str(self.tmp / "remotes" / "nope")
        self.write_config({"factory_ledgers": [{"suite": "one", "remote": bogus}]})
        rc = self.run_main("--only", "factory,subscriptions", "--no-git")
        self.assertEqual(rc, 0)
        self.assertTrue((self.repo_dir / "data" / "subscriptions.json").exists())
        self.assertEqual(self.data()["suites"][0]["status"], "missing")

    def test_r4_missing_suite_logs_a_warning(self):
        bogus = str(self.tmp / "remotes" / "nope")
        self.write_config({"factory_ledgers": [{"suite": "one", "remote": bogus}]})
        with self.assertLogs("watchtower", level="WARNING") as cm:
            self.run_main("--only", "factory", "--no-git")
        self.assertTrue(any("one" in m for m in cm.output), cm.output)

    def test_r5_good_fetch_is_cached_in_state_not_data(self):
        good = self.make_remote("good", ledger())
        self.run_factory([{"suite": "alpha", "remote": good}])
        cache = self.state_dir / "factory" / "alpha.json"
        self.assertTrue(cache.exists(), f"expected {cache}")
        cached = json.loads(cache.read_text())
        self.assertEqual(cached["generated_at"], "2026-12-15T03:00:00Z")
        self.assertEqual(len(cached["days"]), 1)
        self.assertEqual(sorted(p.name for p in (self.repo_dir / "data").iterdir()), ["factory.json"])

    def test_r5_failed_fetch_keeps_previous_cache(self):
        good = self.make_remote("good", ledger())
        self.run_factory([{"suite": "alpha", "remote": good}])
        before = (self.state_dir / "factory" / "alpha.json").read_text()
        shutil.rmtree(good)
        d = self.run_factory([{"suite": "alpha", "remote": good}])
        self.assertEqual(self.suite(d, "alpha")["status"], "missing")
        self.assertEqual(json.loads((self.state_dir / "factory" / "alpha.json").read_text())["days"],
                         json.loads(before)["days"])

    def test_r7_output_shape_order_method_engine(self):
        a = self.make_remote("a", ledger(generated_at="2026-12-14T03:00:00Z"))
        b = self.make_remote("b", ledger(generated_at="2026-12-15T03:00:00Z",
                                         method={"api_usd": "other text"}, engine="engine-b"))
        d = self.run_factory([{"suite": "zeta", "remote": a}, {"suite": "alpha", "remote": b, "titles": True}])
        for k in ("schema_version", "generated_at", "collector", "method", "suites"):
            self.assertIn(k, d)
        self.assertEqual(d["schema_version"], 1)
        self.assertEqual([s["suite"] for s in d["suites"]], ["zeta", "alpha"], "config order")
        self.assertEqual(d["method"], METHOD, "method comes from the first ok ledger")
        want = {"suite", "status", "titles", "error", "generated_at", "engine", "months", "days", "requests"}
        for s in d["suites"]:
            self.assertEqual(set(s), want)
        zeta, alpha = d["suites"]
        self.assertEqual(zeta["engine"], "software-factory v1.2.3")
        self.assertEqual(alpha["engine"], "engine-b")
        self.assertIs(zeta["titles"], False)
        self.assertIs(alpha["titles"], True)
        self.assertEqual(zeta["months"][0]["month"], "2026-12")
        self.assertEqual(zeta["months"][0]["merged"], 2)
        self.assertIsNone(zeta["months"][0]["first_pass_rate"])
        self.assertEqual(zeta["days"][0], day())

    def test_r7_method_from_first_ok_suite_when_first_is_missing(self):
        b = self.make_remote("b", ledger())
        d = self.run_factory([{"suite": "gone", "remote": str(self.tmp / "nope")}, {"suite": "b", "remote": b}])
        self.assertEqual(d["method"], METHOD)

    def test_r7_missing_suite_engine_is_null(self):
        d = self.run_factory([{"suite": "gone", "remote": str(self.tmp / "nope")}])
        s = d["suites"][0]
        self.assertIsNone(s["engine"])
        self.assertIs(s["titles"], False)


# ------------------------------------------------------------------------------------------------
# R3: ssh key handling
# ------------------------------------------------------------------------------------------------


class TestSshKey(Base):
    def capture_fetch_env(self, entry):
        calls = []

        def rec(*a, **kw):
            argv = list(a[0]) if a else list(kw.get("args", []))
            calls.append((argv, kw.get("env")))
            return REAL_RUN(*a, **kw)

        with mock.patch.object(subprocess, "run", side_effect=rec):
            self.run_factory([entry])
        envs = [env for argv, env in calls if "fetch" in argv]
        self.assertTrue(envs, f"no git fetch seen in {[c[0] for c in calls]}")
        return envs

    def test_r3_ssh_key_overrides_global_git_ssh_command(self):
        os.environ["GIT_SSH_COMMAND"] = "ssh -i /home/x/.ssh/watchtower_deploy -o IdentitiesOnly=yes"
        good = self.make_remote("good", ledger())
        for env in self.capture_fetch_env({"suite": "a", "remote": good, "ssh_key": "/k"}):
            self.assertIsNotNone(env, "fetch must pass an explicit env")
            cmd = env.get("GIT_SSH_COMMAND", "")
            self.assertIn("-i /k", cmd)
            self.assertIn("IdentitiesOnly=yes", cmd)
            self.assertNotIn("watchtower_deploy", cmd)
            self.assertNotIn("GIT_SSH", env)

    def test_r3_ssh_key_tilde_is_expanded(self):
        good = self.make_remote("good", ledger())
        home = os.path.expanduser("~")
        for env in self.capture_fetch_env({"suite": "a", "remote": good, "ssh_key": "~/.ssh/hq_ro"}):
            self.assertIn(os.path.join(home, ".ssh", "hq_ro"), env.get("GIT_SSH_COMMAND", ""))

    def test_r3_no_ssh_key_drops_global_git_ssh_command(self):
        os.environ["GIT_SSH_COMMAND"] = "ssh -i /home/x/.ssh/watchtower_deploy"
        os.environ["GIT_SSH"] = "/usr/bin/ssh-wrapper"
        good = self.make_remote("good", ledger())
        for env in self.capture_fetch_env({"suite": "a", "remote": good}):
            self.assertIsNotNone(env, "fetch must pass an explicit env, not inherit GIT_SSH_COMMAND")
            self.assertNotIn("GIT_SSH_COMMAND", env)
            self.assertNotIn("GIT_SSH", env)

    def test_r3_global_git_ssh_command_untouched_for_the_process(self):
        os.environ["GIT_SSH_COMMAND"] = "ssh -i /home/x/.ssh/watchtower_deploy"
        good = self.make_remote("good", ledger())
        self.run_factory([{"suite": "a", "remote": good, "ssh_key": "/k"}])
        self.assertEqual(os.environ["GIT_SSH_COMMAND"], "ssh -i /home/x/.ssh/watchtower_deploy")


# ------------------------------------------------------------------------------------------------
# R2: read-only, never touches the Watchtower clone
# ------------------------------------------------------------------------------------------------


class TestReadOnly(Base):
    FORBIDDEN = {"push", "remote", "tag", "branch", "config", "commit", "checkout", "reset", "clone",
                 "send-pack", "receive-pack", "add", "pull", "merge", "rebase"}

    def git_subcommand(self, argv):
        """First non-option argument after `git`, skipping -C/--git-dir/-c values."""
        it = iter(argv[1:])
        for a in it:
            if a in ("-C", "-c", "--git-dir", "--work-tree"):
                next(it, None)
                continue
            if a.startswith("-"):
                continue
            return a
        return None

    def test_r2_only_reads_and_leaves_clone_and_remote_unchanged(self):
        # The Watchtower clone is a real git repo with its own remote and config.
        REAL_RUN(["git", "init", "-q", "-b", "main", str(self.repo_dir)], check=True, capture_output=True)
        REAL_RUN(["git", "-C", str(self.repo_dir), "remote", "add", "origin", "git@example.invalid:o/r.git"],
                 check=True, capture_output=True)
        (self.repo_dir / "data" / ".keep").write_text("")
        REAL_RUN(["git", "-C", str(self.repo_dir), "add", "-A"], check=True, capture_output=True)
        REAL_RUN(["git", "-C", str(self.repo_dir), "commit", "-q", "-m", "init"], check=True, capture_output=True)

        def snap(repo):
            return [REAL_RUN(["git", "-C", repo, *a], capture_output=True, text=True).stdout
                    for a in (["config", "--local", "--list"], ["remote", "-v"], ["show-ref"],
                              ["for-each-ref", "--format=%(refname) %(objectname)"])]

        good = self.make_remote("good", ledger())
        clone_before, remote_before = snap(str(self.repo_dir)), snap(good)

        calls = []

        def rec(*a, **kw):
            calls.append(list(a[0]) if a else list(kw.get("args", [])))
            return REAL_RUN(*a, **kw)

        with mock.patch.object(subprocess, "run", side_effect=rec):
            d = self.run_factory([{"suite": "a", "remote": good}, {"suite": "b", "remote": str(self.tmp / "nope")}])
        self.assertEqual(d["suites"][0]["status"], "ok")

        git_calls = [c for c in calls if c and os.path.basename(c[0]) == "git"]
        self.assertTrue(git_calls)
        for argv in git_calls:
            sub = self.git_subcommand(argv)
            self.assertNotIn(sub, self.FORBIDDEN, argv)
            joined = " ".join(argv)
            self.assertNotIn(f"-C {self.repo_dir}", joined, "must never run git in the Watchtower clone")
            self.assertNotIn(f"--git-dir={self.repo_dir}", joined)
            self.assertNotIn(f"--git-dir {self.repo_dir}", joined)
            if "--git-dir" in joined:
                self.assertIn(str(self.state_dir), joined, "the bare repo lives under the state dir")
        self.assertEqual(snap(str(self.repo_dir)), clone_before)
        self.assertEqual(snap(good), remote_before)

    def test_r2_remote_url_is_not_stored_in_any_git_config(self):
        good = self.make_remote("good", ledger())
        self.run_factory([{"suite": "a", "remote": good}])
        for cfg in (self.state_dir).rglob("config"):
            self.assertNotIn(good, cfg.read_text(errors="replace"), cfg)


# ------------------------------------------------------------------------------------------------
# R8 / R9: privacy of titles, and rebuilding from known fields only
# ------------------------------------------------------------------------------------------------


class TestPrivacy(Base):
    def test_r8_titles_false_strips_title_url_prs_rework_of_everywhere(self):
        good = self.make_remote("good", ledger())
        s = self.suite(self.run_factory([{"suite": "priv", "remote": good, "titles": False}]), "priv")
        keys = set(walk_keys(s))
        for k in TITLE_KEYS:
            self.assertNotIn(k, keys)
        text = json.dumps(s)
        self.assertNotIn("Add a thing", text)
        self.assertNotIn("example.com", text)

    def test_r8_titles_default_is_false(self):
        good = self.make_remote("good", ledger())
        s = self.suite(self.run_factory([{"suite": "priv", "remote": good}]), "priv")
        for k in TITLE_KEYS:
            self.assertNotIn(k, set(walk_keys(s)))

    def test_r8_titles_only_json_true_turns_it_on(self):
        good = self.make_remote("good", ledger())
        s = self.suite(self.run_factory([{"suite": "priv", "remote": good, "titles": "true"}]), "priv")
        self.assertIs(s["titles"], False)
        for k in TITLE_KEYS:
            self.assertNotIn(k, set(walk_keys(s)))

    def test_r8_titles_false_keeps_all_other_request_fields(self):
        good = self.make_remote("good", ledger())
        r = self.suite(self.run_factory([{"suite": "priv", "remote": good}]), "priv")["requests"][0]
        src = request(1)
        for k, v in src.items():
            self.assertIn(k, r)
            self.assertEqual(r[k], v, k)

    def test_r8_titles_true_passes_the_four_fields_unchanged(self):
        good = self.make_remote("good", ledger())
        s = self.suite(self.run_factory([{"suite": "pub", "remote": good, "titles": True}]), "pub")
        r = s["requests"][0]
        self.assertEqual(r["title"], "Add a thing")
        self.assertEqual(r["url"], "https://example.com/issues/1")
        self.assertEqual(r["prs"], ["https://example.com/pull/2"])
        self.assertEqual(r["rework_of"], "https://example.com/issues/0")

    def test_r8_titles_true_drops_non_https_links(self):
        led = ledger(requests=[request(1, title="t", url="javascript:alert(1)", prs=["http://x.example/1"])])
        good = self.make_remote("good", led)
        r = self.suite(self.run_factory([{"suite": "pub", "remote": good, "titles": True}]), "pub")["requests"][0]
        self.assertNotIn("javascript", json.dumps(r))
        self.assertNotIn("http://", json.dumps(r))

    def test_r9_unknown_fields_are_dropped(self):
        led = ledger(
            secret_top="x",
            requests=[request(1, secret="x", spend={**spend(), "secret": "x"})],
            months=[month(secret="x")],
            days=[day(secret="x")],
        )
        good = self.make_remote("good", led)
        for titles in (False, True):
            d = self.run_factory([{"suite": "s", "remote": good, "titles": titles}])
            self.assertNotIn("secret", set(walk_keys(d)))
            self.assertNotIn("secret_top", set(walk_keys(d)))

    def test_r9_bad_rows_are_dropped_and_wrong_types_nulled(self):
        led = ledger(
            months=[month("2026-12"), month("Dec 2026"), month("<script>")],
            days=[day("2026-12-01"), day("12/01/2026")],
            requests=[request(1, lead_hours="lots", kind={"x": 1})],
        )
        good = self.make_remote("good", led)
        s = self.suite(self.run_factory([{"suite": "s", "remote": good}]), "s")
        self.assertEqual([m["month"] for m in s["months"]], ["2026-12"])
        self.assertEqual([x["date"] for x in s["days"]], ["2026-12-01"])
        self.assertIsNone(s["requests"][0]["lead_hours"])
        self.assertIsNone(s["requests"][0]["kind"])

    def test_r9_non_list_sections_become_empty(self):
        good = self.make_remote("good", ledger(requests={"a": 1}, months="no", days=None))
        s = self.suite(self.run_factory([{"suite": "s", "remote": good}]), "s")
        self.assertEqual(s["status"], "ok")
        self.assertEqual((s["requests"], s["months"], s["days"]), ([], [], []))

    def test_r9_strings_are_scrubbed(self):
        led = ledger(requests=[request(1, app="ops-someone@example.org", estimate_source="host 192.168.1.20")])
        good = self.make_remote("good", led)
        self.run_factory([{"suite": "s", "remote": good}])
        self.assertEqual(sw.privacy_problems(self.repo_dir / "data"), [])

    def test_r9_privacy_check_still_blocks_publish(self):
        # Existing behaviour: privacy_problems runs before every commit and catches leaks.
        (self.repo_dir / "data" / "x.json").write_text('{"a": "someone@example.org"}')
        self.assertTrue(sw.privacy_problems(self.repo_dir / "data"))


# ------------------------------------------------------------------------------------------------
# R6: module ordering
# ------------------------------------------------------------------------------------------------


class TestOrdering(Base):
    def run_recorded(self, *argv, targets):
        self.write_config(targets)
        order = []

        def recorder(name):
            def fn(cfg, started, **kw):
                order.append(name)
                return {"schema_version": 1, "module": name}
            return fn

        patched = {name: (fname, recorder(name)) for name, (fname, _) in sw.MODULES.items()}
        with mock.patch.dict(sw.MODULES, patched), mock.patch.object(sw, "collect_velocity", recorder("velocity")):
            rc = self.run_main(*argv)
        return rc, order

    def test_r6_cron_line_runs_factory_just_before_subscriptions(self):
        rc, order = self.run_recorded("--only", "velocity,agents", "--no-git",
                                      targets={"subscriptions": {"accounts": [{"label": "A"}]}})
        self.assertEqual(rc, 0)
        self.assertEqual(order, ["velocity", "agents", "factory", "subscriptions"])

    def test_r6_only_subscriptions_runs_factory_first(self):
        rc, order = self.run_recorded("--only", "subscriptions", "--no-git", targets={})
        self.assertEqual(order, ["factory", "subscriptions"])

    def test_r6_factory_not_duplicated_when_named(self):
        rc, order = self.run_recorded("--only", "factory,subscriptions", "--no-git", targets={})
        self.assertEqual(order, ["factory", "subscriptions"])

    def test_existing_no_subscriptions_config_keeps_velocity_agents_only(self):
        rc, order = self.run_recorded("--only", "velocity,agents", "--no-git", targets={})
        self.assertEqual(order, ["velocity", "agents"])

    def test_existing_health_only_is_unchanged(self):
        rc, order = self.run_recorded("--only", "health", "--no-git", targets={})
        self.assertEqual(order, ["health"])


# ------------------------------------------------------------------------------------------------
# R13 / R14: AI-view rows in subscriptions.json
# ------------------------------------------------------------------------------------------------


class TestSubscriptions(Base):
    def factory_rows(self, date="2026-12-01"):
        subs = self.data("subscriptions.json")
        for d in subs["days"]:
            if d["date"] == date:
                return [r for r in d["rows"] if r.get("source") == "factory"]
        return []

    def test_r13_factory_day_becomes_a_subscriptions_row_and_survives_a_missing_run(self):
        vel = b'{"schema_version": 2, "seeded": true}\n'
        (self.repo_dir / "data" / "velocity.json").write_bytes(vel)
        good = self.make_remote("good", ledger(days=[day()]))
        entry = {"suite": "cm-suite", "remote": good, "account": "B", "project": "Example-Org/cm-hq"}
        self.write_config({"factory_ledgers": [entry]})
        self.assertEqual(self.run_main("--only", "factory,subscriptions", "--no-git"), 0)
        want = {"source": "factory", "category": "development", "cost_center": "rnd", "account": "B",
                "project": "Example-Org/cm-hq", "purpose": "cm/engineer", "tokens_in": 1, "tokens_out": 2,
                "cache_read": 4, "cache_write": 3, "jobs": 3, "sessions": 0, "cost_usd": 1.5}
        rows = self.factory_rows()
        self.assertEqual(len(rows), 1, rows)
        for k, v in want.items():
            self.assertEqual(rows[0].get(k), v, k)

        # Next run the remote is gone: suite is missing, the row is still there from the cache.
        shutil.rmtree(good)
        self.assertEqual(self.run_main("--only", "factory,subscriptions", "--no-git"), 0)
        self.assertEqual(self.data()["suites"][0]["status"], "missing")
        rows2 = self.factory_rows()
        self.assertEqual(len(rows2), 1)
        for k, v in want.items():
            self.assertEqual(rows2[0].get(k), v, k)
        self.assertEqual((self.repo_dir / "data" / "velocity.json").read_bytes(), vel)

    def test_r13_defaults_account_question_mark_and_project_from_remote(self):
        good = self.make_remote("Org-X/hq-repo.git", ledger(days=[day()]))
        self.write_config({"factory_ledgers": [{"suite": "s", "remote": good}]})
        self.assertEqual(self.run_main("--only", "factory,subscriptions", "--no-git"), 0)
        rows = self.factory_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["account"], "?")
        self.assertEqual(rows[0]["project"], "Org-X/hq-repo")

    def test_r13_utc_dates_used_as_is(self):
        good = self.make_remote("good", ledger(days=[day("2026-12-31", app="a", role="r")]))
        self.write_config({"factory_ledgers": [{"suite": "s", "remote": good}],
                           "velocity": {"timezone": "Pacific/Kiritimati"}})
        self.assertEqual(self.run_main("--only", "factory,subscriptions", "--no-git"), 0)
        self.assertEqual(len(self.factory_rows("2026-12-31")), 1)

    def test_r13_one_row_per_day_app_role(self):
        days = [day("2026-12-01", "cm", "engineer"), day("2026-12-01", "cm", "tester"),
                day("2026-12-02", "api", "engineer")]
        good = self.make_remote("good", ledger(days=days))
        self.write_config({"factory_ledgers": [{"suite": "s", "remote": good}]})
        self.assertEqual(self.run_main("--only", "factory,subscriptions", "--no-git"), 0)
        self.assertEqual(sorted(r["purpose"] for r in self.factory_rows("2026-12-01")), ["cm/engineer", "cm/tester"])
        self.assertEqual([r["purpose"] for r in self.factory_rows("2026-12-02")], ["api/engineer"])

    def test_r13_never_fetched_suite_adds_no_rows(self):
        self.write_config({"factory_ledgers": [{"suite": "s", "remote": str(self.tmp / "nope")}]})
        self.assertEqual(self.run_main("--only", "factory,subscriptions", "--no-git"), 0)
        subs = self.data("subscriptions.json")
        self.assertFalse([r for d in subs["days"] for r in d["rows"] if r.get("source") == "factory"])

    def test_r14_method_tokens_mentions_factory_ledgers(self):
        self.write_config({})
        self.run_main("--only", "subscriptions", "--no-git")
        tokens = self.data("subscriptions.json")["method"]["tokens"]
        self.assertRegex(tokens.lower(), r"factor(y|ies)")

    def test_existing_worker_job_rows_unchanged_without_factory_ledgers(self):
        store = self.state_dir / "subscriptions"
        store.mkdir(parents=True)
        (store / "ledger_keep_version.json").write_text(json.dumps({"v": sw.LEDGER_KEEP_VERSION}))
        job = {"ts": "2026-12-01T12:00:00Z", "account": "A", "source": "pricer", "project": "Example-Org/app",
               "category": "workflow", "purpose": "price", "tokens": {"input": 5, "output": 6}, "cost_usd": 0.5}
        (store / "ledger.jsonl").write_text(json.dumps(job) + "\n")
        self.write_config({"velocity": {"timezone": "UTC"}})
        self.assertEqual(self.run_main("--only", "subscriptions", "--no-git"), 0)
        subs = self.data("subscriptions.json")
        rows = [r for d in subs["days"] for r in d["rows"]]
        self.assertEqual(len(rows), 1, rows)
        r = rows[0]
        self.assertEqual((r["source"], r["cost_center"], r["account"], r["tokens_in"], r["jobs"]),
                         ("worker jobs", "runtime", "A", 5, 1))


if __name__ == "__main__":
    unittest.main()
