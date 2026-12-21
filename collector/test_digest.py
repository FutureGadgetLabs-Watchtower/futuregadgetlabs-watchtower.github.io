"""Tests for collector/digest.py (daily digest + alerts). Stdlib unittest; nothing is posted.

    python3 -m unittest discover -s collector -p 'test_*.py'
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import digest  # noqa: E402

NOW = datetime(2026, 12, 22, 13, 0, tzinfo=timezone.utc)
DAY = date(2026, 12, 21)
CFG = {"channel": "CDIGEST", "alerts_channel": "CALERT", "suite_channels": {"Polylabs": "CPOLY"},
       "org_channels": {"OrgShop": "CSHOP"},
       "meter_alert": 0.9, "ledger_stale_hours": 36, "collector_stale_hours": 2}
LIVE = {"mock": False, "host": "agent1"}


def data(**over) -> dict:
    d = {
        "factory": {"generated_at": "2026-12-22T12:30:00Z", "collector": LIVE, "suites": [
            {"suite": "Collectibles", "status": "ok", "error": None, "generated_at": "2026-12-22T05:10:00Z",
             "requests": [
                 {"status": "merged", "created_at": "2026-12-20T10:00:00Z", "merged_at": "2026-12-21T09:00:00Z"},
                 {"status": "open", "created_at": "2026-12-21T11:00:00Z", "merged_at": None},
                 {"status": "open", "created_at": "2026-12-19T11:00:00Z", "merged_at": None}],
             "days": [{"date": "2026-12-21", "runs": 5, "errors": 2, "api_usd": 12.5},
                      {"date": "2026-12-21", "runs": 1, "errors": 0, "api_usd": 0.5},
                      {"date": "2026-12-20", "runs": 9, "errors": 0, "api_usd": 99}],
             "months": [{"month": "2026-12", "merged": 7, "delivered_hours": 86.5, "spend": {"api_usd": 159.1},
                         "api_usd_per_delivered_hour": 1.84, "first_pass_rate": 0.71}]},
            {"suite": "Polylabs", "status": "ok", "error": None, "generated_at": "2026-12-17T23:00:00Z",
             "requests": [], "days": [], "months": []},
            {"suite": "GameJam", "status": "error", "error": "fetch timed out", "requests": []}]},
        "subscriptions": {"generated_at": "2026-12-22T12:45:00Z", "collector": LIVE,
                          "accounts": [{"label": "B", "role": "coding"}],
                          "meter": [{"account": "B", "five_hour": 0.5, "seven_day": 0.2},
                                    {"account": "B", "five_hour": 0.95, "seven_day": 0.3, "status": "allowed_warning",
                                     "five_hour_resets": 1797883800}]},
        "velocity": {"generated_at": "2026-12-22T12:45:00Z", "collector": LIVE, "days": [
            {"date": "2026-12-21", "by_project": {"OrgA/x": {"commits": 3, "prs": 1, "claude": 2},
                                                  "OrgA/y": {"commits": 1, "prs": 0, "claude": 0}}}]},
        "health": {"collector": {"mock": True}},
        "ai_usage": {"collector": {"mock": True}},
    }
    d.update(over)
    return d


class Daily(unittest.TestCase):
    def test_factory_counts_for_the_day(self):
        text = digest.build_daily(data(), DAY, NOW, CFG)
        self.assertIn("*Collectibles*: 1 merged · 1 new · 2 open · 6 runs (2 failed) · $13.00 API-equiv.", text)
        self.assertIn("2026-12: 7 merged · 86.5 h delivered · $159 · $1.84/h · 71% first pass", text)

    def test_unreadable_and_stale_ledgers_are_flagged(self):
        text = digest.build_daily(data(), DAY, NOW, CFG)
        self.assertIn("*GameJam*: ledger unreadable (fetch timed out)", text)
        self.assertIn("ledger is 110 h old", text)

    def test_latest_meter_reading_per_account(self):
        text = digest.build_daily(data(), DAY, NOW, CFG)
        self.assertIn("*B* (coding): 5-hour 95% · week 30% :warning:", text)

    def test_velocity_by_org_and_plurals(self):
        text = digest.build_daily(data(), DAY, NOW, CFG)
        self.assertIn("*OrgA*: 4 commits (2 with Claude) · 1 PR · 2 repos", text)

    def test_mock_files_are_named_not_reported(self):
        text = digest.build_daily(data(), DAY, NOW, CFG)
        self.assertIn("*Health* (now)\n_Not collected yet._", text)
        self.assertIn("Not collected yet: ai usage.", text)

    def test_missing_data_says_so(self):
        text = digest.build_daily(data(factory={}, subscriptions={}, velocity={}), DAY, NOW, CFG)
        self.assertIn("No factory ledgers collected yet.", text)
        self.assertIn("No usage meter readings yet.", text)
        self.assertIn("No commits recorded.", text)

    def test_stale_collector_is_flagged(self):
        d = data()
        d["velocity"]["generated_at"] = "2026-12-22T06:00:00Z"
        self.assertIn("collector data is stale: velocity", digest.build_daily(d, DAY, NOW, CFG))


class Alerts(unittest.TestCase):
    def test_conditions_and_routing(self):
        cur = digest.current_alerts(data(), NOW, CFG)
        by_prefix = {k.split(":")[0]: v for k, v in cur.items()}
        self.assertEqual(by_prefix["meter"][0], "CALERT")
        self.assertIn("account *B* is at 95% of its 5-hour limit", by_prefix["meter"][1])
        self.assertEqual(by_prefix["ledger-stale"][0], "CPOLY")       # suite channel
        self.assertEqual(by_prefix["ledger-error"][0], "CALERT")      # no suite channel: alerts
        self.assertNotIn("collector-stale", by_prefix)

    def test_posts_once_then_again_after_clearing(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "alerts.json"
            cur = digest.current_alerts(data(), NOW, CFG)
            first = digest.new_alerts(cur, state)
            self.assertEqual(len(first), len(cur))
            digest.save_active(set(cur), state)
            self.assertEqual(digest.new_alerts(cur, state), [])         # still active: silent
            digest.save_active(set(), state)                             # cleared
            self.assertEqual(len(digest.new_alerts(cur, state)), len(cur))

    def test_failed_post_is_retried_next_run(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict("os.environ", {"WATCHTOWER_STATE_DIR": tmp, "SLACK_BOT_TOKEN": "xoxb-test"}), \
                mock.patch.object(digest, "load_config", return_value=CFG), \
                mock.patch.object(digest, "load_data", return_value=data()), \
                mock.patch.object(digest, "datetime") as dt:
            dt.now.return_value = NOW
            dt.fromisoformat = datetime.fromisoformat
            dt.fromtimestamp = datetime.fromtimestamp
            sent = []
            with mock.patch.object(digest, "post", side_effect=RuntimeError("boom")):
                digest.main(["alerts"])
            with mock.patch.object(digest, "post", side_effect=lambda t, ch, x: sent.append(ch)):
                digest.main(["alerts"])
                n = len(sent)
                digest.main(["alerts"])
            self.assertGreater(n, 0)
            self.assertEqual(len(sent), n)                              # third run posts nothing new


HEALTH = {"generated_at": "2026-12-22T12:50:00Z", "collector": LIVE,
          "services": [{"id": "core", "name": "Core API", "org": "OrgShop", "host": "CT 114", "status": "ONLINE"},
                       {"id": "pg", "name": "Pregrader", "org": "OrgShop", "host": "CT 109", "status": "OFFLINE"},
                       {"id": "w", "name": "Weather", "org": "OrgOther", "status": "DEGRADED"}],
          "infra": {"nodes": [{"node": "p1", "status": "online"}, {"node": "p2", "status": "offline"}],
                    "backups": [{"id": "db", "name": "core db", "ok": True, "age_hours": 15.4},
                                {"id": "db2", "name": "shop db", "ok": False, "problem": "48 h old"}],
                    "alerts": [{"id": "node-p2", "level": "critical", "title": "p2 is offline"},
                               {"id": "x", "level": "info", "title": "ignored"}]}}


class Health(unittest.TestCase):
    def test_daily_section(self):
        text = digest.build_daily(data(health=HEALTH), DAY, NOW, CFG)
        self.assertIn("• Services: 1/3 online · slow: Weather · down: Pregrader", text)
        self.assertIn("• Proxmox nodes: 1/2 online", text)
        self.assertIn("• Backup core db: 15 h old", text)
        self.assertIn("• :warning: Backup shop db: 48 h old", text)
        self.assertIn("• :rotating_light: p2 is offline", text)
        self.assertNotIn("ignored", text)

    def test_service_down_routes_by_org_and_infra_alerts_go_to_alerts(self):
        cur = digest.current_alerts(data(health=HEALTH), NOW, CFG)
        self.assertEqual(cur["svc:pg"][:2], ("CSHOP", ":red_circle: *Pregrader* (CT 109) is down."))
        self.assertNotIn("svc:w", cur)                                   # slow isn't an outage
        self.assertEqual(cur["infra:node-p2"][0], "CALERT")
        self.assertNotIn("infra:x", cur)

    def test_recovery_posts_once_when_it_clears(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict("os.environ", {"WATCHTOWER_STATE_DIR": tmp, "SLACK_BOT_TOKEN": "xoxb-test"}), \
                mock.patch.object(digest, "load_config", return_value=CFG), \
                mock.patch.object(digest, "datetime") as dt:
            dt.now.return_value = NOW
            dt.fromisoformat = datetime.fromisoformat
            dt.fromtimestamp = datetime.fromtimestamp
            sent = []
            healthy = json.loads(json.dumps(HEALTH))
            healthy["services"][1]["status"] = "ONLINE"
            with mock.patch.object(digest, "post", side_effect=lambda t, ch, x: sent.append((ch, x))):
                with mock.patch.object(digest, "load_data", return_value=data(health=HEALTH)):
                    digest.main(["alerts"])
                sent.clear()
                with mock.patch.object(digest, "load_data", return_value=data(health=healthy)):
                    digest.main(["alerts"])
                    digest.main(["alerts"])
            self.assertEqual(sent, [("CSHOP", ":large_green_circle: *Pregrader* is back up.")])

    def test_old_state_format_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "alerts.json"
            p.write_text(json.dumps({"active": ["meter:B:five_hour:1"]}))
            self.assertEqual(digest.load_active(p), {"meter:B:five_hour:1": {"channel": "", "recovery": None}})


if __name__ == "__main__":
    unittest.main()
