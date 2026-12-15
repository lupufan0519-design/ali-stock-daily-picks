import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import daily_market_data as daily
import secondary_daily as backup


def payload(**overrides):
    return {"rc": 0, "data": {
        "market": 0, "code": "000006", "name": "深振业Ａ",
        "klines": ["2026-12-14,5.16,5.10,5.21,5.04,112544,57818118.73",
                   "2026-12-15,5.08,5.06,5.10,5.00,101493,51308724.01"],
        **overrides,
    }}


class SecondaryDailyTests(unittest.TestCase):
    def setUp(self):
        sleep = patch.object(backup.time, "sleep")
        self.addCleanup(sleep.stop)
        self.sleep = sleep.start()
        fetch = patch.object(daily, "_get_json", return_value=payload())
        self.addCleanup(fetch.stop)
        self.fetch = fetch.start()

    def test_qfq_daily_request_and_exact_last_trade(self):
        result = backup.fetch_secondary_daily("sz000006", 180, "2026-12-15")
        url = urlparse(self.fetch.call_args.args[0])
        self.assertEqual((url.scheme, url.hostname), ("https", "push2his.eastmoney.com"))
        self.assertEqual(parse_qs(url.query), {
            "secid": ["0.000006"], "end": ["20261215"], "klt": ["101"],
            "lmt": ["180"], "fqt": ["1"], "fields1": ["f1,f2,f3,f4,f5,f6"],
            "fields2": ["f51,f52,f53,f54,f55,f56,f57"],
        })
        self.assertEqual(result["adjustment"], "qfq")
        self.assertTrue(daily.validate_freshness(result, "2026-12-15"))
        self.assertEqual(result["quote_name"], "深振业Ａ")
        self.assertEqual(result["bars"][-1], dict(
            date="2026-12-15", open=5.08, close=5.06, high=5.10, low=5.0,
            volume=101493.0, amount=51308724.01))

    def test_transient_failure_retries_same_adjustment_and_market(self):
        self.fetch.side_effect = [TimeoutError(), payload(market=1, code="600000", name="*ST样例")]
        result = backup.fetch_secondary_daily("sh600000", 180, "2026-12-15")
        self.assertEqual(result["quote_name"], "*ST样例")
        self.sleep.assert_called_once()
        self.assertEqual(self.fetch.call_count, 2)
        for call in self.fetch.call_args_list:
            self.assertIn("secid=1.600000", call.args[0])
            self.assertIn("fqt=1", call.args[0])

    def test_stale_series_never_becomes_current_or_suspension(self):
        self.fetch.return_value = payload(klines=payload()["data"]["klines"][:1])
        with self.assertRaises(daily.StaleDailyData):
            backup.fetch_secondary_daily("sz000006", 180, "2026-12-15")
        self.assertEqual(self.fetch.call_count, 2)

    def test_rejects_mismatched_malformed_and_invalid_prices(self):
        rows = payload()["data"]["klines"]
        for response in (
            None, {"rc": 1, "data": payload()["data"]}, payload(code="000009"),
            payload(market=1), payload(name=" "), payload(klines=[]),
            payload(klines=rows[::-1]), payload(klines=rows + rows[-1:]),
            payload(klines=["2026-12-15,1,1"]), payload(klines=[{}]),
            payload(klines=["2026-12-16,5,5,5,5,10,50"]),
            payload(klines=["2026-12-15,5,5,4,3,10,50"]),
            payload(klines=["2026-12-15,5,5,5,5,0,0"]),
            payload(klines=["2026-12-15,5,5,5,5,10,nan"]),
            payload(klines=["2026-12-15,5,5,5,5,-1,50"]),
        ):
            with self.subTest(response=response), self.assertRaises(daily.DailyDataError):
                self.fetch.return_value = response
                backup.fetch_secondary_daily("sz000006", 180, "2026-12-15")

    def test_invalid_request_never_reaches_endpoint(self):
        for args in (("sh123", 180, "2026-12-15"), ("sz000006", 0, "2026-12-15"),
                     ("sz000006", 180, "2026-12-32")):
            with self.assertRaises(ValueError):
                backup.fetch_secondary_daily(*args)
        self.fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
