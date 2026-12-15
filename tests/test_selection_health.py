import unittest
from pathlib import Path

from selection_health import check_status


class PublicationHealthTests(unittest.TestCase):
    def setUp(self):
        self.payload = {
            "quote_count": 4989, "evaluated_count": 4989, "selection_status": "ready",
            "signal_base_date": "2026-12-14", "live_trade_date": "2026-12-15",
            "live_pools": {"available": True, "first": [], "second": [], "third": []},
        }

    def test_blocked_even_with_complete_prices_fails_after_publish(self):
        self.payload.update(selection_status="blocked", signal_base_date="2026-10-19", evaluated_count=0)
        self.assertNotEqual(check_status(self.payload), 0)

    def test_ready_without_any_picks_is_valid_but_no_evaluation_is_not(self):
        self.assertEqual(check_status(self.payload), 0)
        self.payload["evaluated_count"] = 0
        self.assertNotEqual(check_status(self.payload), 0)

    def test_partial_warns_but_wrong_session_and_empty_payload_fail(self):
        self.payload.update(selection_status="partial", evaluated_count=4988)
        self.assertEqual(check_status(self.payload, expected="2026-12-15"), 0)
        self.assertNotEqual(check_status(self.payload, expected="2026-12-16"), 0)
        self.payload["live_pools"]["available"] = False
        self.assertNotEqual(check_status(self.payload), 0)
        self.assertNotEqual(check_status({}), 0)

    def test_automatic_checks_are_after_deploy_and_only_if_published(self):
        for name in ("daily.yml", "intraday.yml"):
            workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / name).read_text(encoding="utf-8")
            tail = workflow.split("uses: actions/deploy-pages@v5")[-1]
            self.assertIn("steps.deployment.outcome == 'success'", tail)
            self.assertIn("python selection_health.py", tail)
