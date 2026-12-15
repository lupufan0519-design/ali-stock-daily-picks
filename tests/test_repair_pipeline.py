import json
import os
import tempfile
import textwrap
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import cloud_daily
import cloud_gate
from audit_signal_history import repair_history
from cloud_gate import should_screen
from rebuild_ui import rebuild_ui


class RepairPipelineTests(unittest.TestCase):
    def test_before_open_can_repair_completed_session_not_current_intraday(self):
        self.assertTrue(should_screen(datetime(2026, 9, 23, 8, 44), "2026-09-09", "2026-09-22")[0])
        self.assertFalse(should_screen(datetime(2026, 9, 23, 8, 44), "2026-09-22", "2026-09-22")[0])
        self.assertFalse(should_screen(datetime(2026, 9, 23, 8, 45), "2026-09-09", "2026-09-22")[0])
        self.assertFalse(should_screen(datetime(2026, 9, 23, 10), "2026-09-09", "2026-09-22")[0])
        self.assertFalse(should_screen(datetime(2026, 9, 23, 9), "2026-09-09", "2026-09-23")[0])
        self.assertFalse(should_screen(datetime(2026, 9, 26, 9), "2026-09-09", "2026-09-25")[0])

    def test_daily_retries_run_on_shanghai_weekdays_with_a_full_job_budget(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "17 12 * * 1-5"', workflow)
        self.assertIn('cron: "17 16,19,22 * * 0-4"', workflow)
        self.assertIn('ref: ${{ github.ref }}', workflow)
        self.assertIn("timeout-minutes: 45", workflow)
        for hour in (16, 19, 22):
            with self.subTest(hour=hour):
                monday = datetime(2026, 12, 13, hour, 17, tzinfo=timezone.utc)
                saturday = datetime(2026, 12, 11, hour, 17, tzinfo=timezone.utc)
                self.assertTrue(should_screen(monday, "2026-12-10", "2026-12-11")[0])
                self.assertFalse(should_screen(monday, "2026-12-11", "2026-12-11")[0])
                self.assertFalse(should_screen(saturday, "2026-12-10", "2026-12-11")[0])

    def test_bad_or_absent_reference_dates_do_not_trigger_a_scan(self):
        for quote in ("", "2026-12-13", "2026-11-31", "2026-12-16"):
            for hour in (3, 16):
                with self.subTest(quote=quote, hour=hour):
                    self.assertFalse(should_screen(datetime(2026, 12, 15, hour), "2026-10-19", quote)[0])

    def test_daily_cache_only_resumes_trusted_same_day_failed_scans(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
        scope = workflow.split("id: resume_scope", 1)[1].split("      - name:", 1)[0]
        self.assertIn("steps.gate.outputs.run == 'true'", scope)
        self.assertIn("!inputs.ui_only", scope)
        self.assertIn("github.ref == 'refs/heads/main'", scope)
        self.assertIn("github.repository == 'lupufan0519-design/ali-stock-daily-picks'", scope)
        self.assertLess(workflow.index("actions/cache/restore@"), workflow.index("id: screening"))
        self.assertLess(workflow.index("id: screening"), workflow.index("actions/cache/save@"))
        path = "path: cache/daily_bars/tencent_qfq/${{ steps.resume_scope.outputs.day }}/*.json"
        self.assertEqual(workflow.count(path), 2)
        self.assertIn("restore-keys: daily-qfq-v1-${{ steps.resume_scope.outputs.day }}-", workflow)
        self.assertIn("${{ github.run_id }}-${{ github.run_attempt }}", workflow)
        self.assertIn("DAILY_CACHE_RESUME:", workflow)
        self.assertIn("failure() && steps.screening.outcome == 'failure'", workflow)
        self.assertIn("steps.cache_growth.outputs.grew == 'true'", workflow)
        self.assertNotIn("cache/daily_bars", next(line for line in workflow.splitlines() if "git add" in line))

    def test_daily_cache_scope_uses_actual_completed_day_not_dispatch_day(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
        code = workflow.split("id: resume_scope", 1)[1].split("python - <<'PY'\n", 1)[1].split("\n          PY", 1)[0]
        for bootstrap, requested, expected in (
            ("false", "", "2025-12-15"),
            ("true", "", "2025-12-12"),
            ("true", "2025-12-11", "2025-12-11"),
            ("true", "2025-12-13", ""),
            ("true", "../../cache", ""),
            ("true", "2099-01-01", ""),
        ):
            outputs = {}
            with self.subTest(bootstrap=bootstrap, requested=requested), \
                 patch.dict(os.environ, CLOSE_DATE="2025-12-15", BOOTSTRAP_LIVE=bootstrap, BOOTSTRAP_DATE=requested), \
                 patch.object(cloud_daily, "read_bootstrap_trade_date", return_value="2025-12-12"), \
                 patch.object(cloud_gate, "write_github_output", side_effect=outputs.__setitem__):
                exec(textwrap.dedent(code), {})
                self.assertEqual(outputs.get("day", ""), expected)

    def test_midnight_retry_passes_last_completed_date_even_when_quote_endpoint_fails(self):
        outputs = {}
        with patch("sys.argv", ["cloud_gate.py"]), \
             patch.object(cloud_gate, "datetime", wraps=datetime) as clock, \
             patch.object(cloud_gate, "read_last_trade_date", return_value="2026-10-19"), \
             patch.object(cloud_gate, "fetch_tencent_trade_date", side_effect=TimeoutError), \
             patch("daily_market_data.fetch_market_sessions", return_value={"latest_session": "2026-12-15"}), \
             patch.object(cloud_gate, "write_github_output", side_effect=outputs.__setitem__):
            clock.now.return_value = datetime(2026, 12, 16, 0, 17, tzinfo=cloud_gate.SHANGHAI)
            self.assertEqual(cloud_gate.main(), 0)
        self.assertEqual(outputs["run"], "true")
        self.assertEqual(outputs["trade_date"], "2026-12-15")

    def test_close_cutoff_is_forwarded_to_actual_scan(self):
        today = datetime.now().astimezone().strftime("%Y-%m-%d")
        with patch.object(cloud_daily, "read_last_trade_date", return_value="2026-09-09"), \
             patch.object(cloud_daily.screener, "main", return_value=4) as scan:
            self.assertEqual(cloud_daily.main(["--close-as-of", today]), 4)
            scan.assert_called_once_with(["--as-of", today])

    def test_next_morning_recovery_never_backfills_recommendations(self):
        with patch.object(cloud_daily, "bootstrap_live_snapshot", return_value=0) as recover, \
             patch.object(cloud_daily.screener, "main") as scan:
            self.assertEqual(cloud_daily.main(["--close-as-of", "2020-01-02"]), 0)
            recover.assert_called_once_with("2020-01-02")
            scan.assert_not_called()

    def test_bootstrap_does_not_regress_a_repaired_snapshot(self):
        with patch.object(cloud_daily, "read_json_trade_date", side_effect=["2026-09-09", "2026-09-22"]):
            self.assertEqual(cloud_daily.read_bootstrap_trade_date(), "2026-09-22")

    def test_history_dry_run_backup_and_idempotence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "results" / "history.json"
            path.parent.mkdir()
            original = json.dumps({"dates": [{"trade_date": "2026-09-22", "first": [
                {"code": "002132", "bottom_date": "2026-09-07", "selected_price": 4.21}],
                "second": [], "third": [], "live_active_codes": ["002132"]}]})
            path.write_text(original, encoding="utf-8")
            sessions = ["2026-09-07", "2026-09-17", "2026-09-18", "2026-09-21", "2026-09-22"]
            self.assertEqual(repair_history(path, sessions)["counts"]["moved_count"], 1)
            self.assertEqual(path.read_text(encoding="utf-8"), original)
            report = repair_history(path, sessions, apply=True)
            self.assertEqual(Path(report["backup"]).read_text(encoding="utf-8"), original)
            repaired = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(repaired["dates"][0]["first"], [])
            self.assertEqual(repaired["dates"][0]["removed"][0]["original_record"]["selected_price"], 4.21)
            self.assertEqual(repair_history(path, sessions)["counts"]["moved_count"], 0)

    def test_rebuild_preserves_blocked_state_and_true_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "results").mkdir()
            (root / "cloud_snapshot.json").write_text(json.dumps({"trade_date": "2026-09-09", "config": {}}), encoding="utf-8")
            live = {"live_trade_date": "2026-09-22", "selection_status": "blocked", "available": False,
                    "signal_base_date": "2026-09-09", "selection_note": "stale baseline", "live_pools": {"available": False}}
            (root / "results" / "live.json").write_text(json.dumps(live), encoding="utf-8")
            with patch("rebuild_ui.render_report", return_value="ok") as render:
                rebuild_ui(root)
            self.assertEqual(render.call_args.kwargs["live_state"], live)


if __name__ == "__main__":
    unittest.main()
