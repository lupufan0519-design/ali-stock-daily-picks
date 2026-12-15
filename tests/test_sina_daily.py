import json
import unittest
from unittest.mock import patch

import daily_market_data as daily
import sina_daily as sina


DAY = "2025-12-15"
SYMBOL = "sz002559"


def factor_js(rows, symbol=SYMBOL):
    return f"var {symbol}qfq=" + json.dumps({"total": len(rows), "data": rows}) + ";\n/* trailer */"


class SinaTests(unittest.TestCase):
    def setUp(self):
        self.quote = dict(code="002559", market=0, name="亚威股份", price=7.55, open=7.45,
                          high=7.59, low=7.41, volume=88839, server_time=DAY + "T16:14:51+08:00")
        self.rows = [
            dict(day="2025-12-12", open=14.01, close=14.96, high=15.0, low=14.0, volume=8700000),
            dict(day=DAY, open="7.450", close="7.550", high="7.590", low="7.410", volume="8883949"),
        ]
        self.factors = [dict(d=DAY, f="1.0"), dict(d="1900-01-01", f="2.0")]

    def run_fixture(self, *, raw=None, rows=None, quote=None):
        with patch.object(sina, "_read", side_effect=[
            json.dumps(rows if rows is not None else self.rows),
            factor_js(self.factors) if raw is None else raw,
        ]) as reader:
            self.reader = reader
            return sina.fetch_sina_daily(SYMBOL, 180, DAY, self.quote if quote is None else quote)

    def test_factor_on_ex_date_uses_new_ratio_and_lots(self):
        result = self.run_fixture(quote=dict(self.quote, name="*ST新名"))
        self.assertTrue(daily.validate_freshness(result, DAY))
        self.assertEqual(result["quote_name"], "*ST新名")
        self.assertEqual(result["adjustment"], "qfq")
        self.assertEqual(result["bars"][0], dict(date="2025-12-12", open=7.01, high=7.50, low=7.0,
                                                close=7.48, volume=87000.0, amount=0.0))
        self.assertEqual(result["bars"][-1]["close"], 7.55)
        self.assertEqual(result["bars"][-1]["volume"], 88839.49)
        self.assertIn("symbol=sz002559&scale=240&ma=no&datalen=180", self.reader.call_args_list[0].args[0])
        self.assertIn("sz002559/qfq.js", self.reader.call_args_list[1].args[0])

    def test_factor_rebase_uses_only_requested_day(self):
        future = [dict(d="2025-12-16", f="1"), dict(d=DAY, f="2"), dict(d="1900-01-01", f="4")]
        result = self.run_fixture(raw=factor_js(future))
        self.assertEqual([x["close"] for x in result["bars"]], [7.48, 7.55])

    def test_unverified_identity_or_stale_quote_makes_no_network_request(self):
        for change in (dict(code="000006"), dict(market=1), dict(name=" "), dict(volume=0),
                       dict(server_time="2025-12-12T16:00:00+08:00"), dict(server_time=DAY + "T14:57:00+08:00"),
                       dict(server_time=DAY + "T15:00:00"), dict(server_time="invalid")):
            with self.subTest(change=change), self.assertRaises(daily.DailyDataError):
                self.run_fixture(quote=dict(self.quote, **change))
            self.reader.assert_not_called()
        for key in ("open", "high", "low", "price"):
            with self.subTest(key=key), self.assertRaises(daily.DailyDataError):
                self.run_fixture(quote=dict(self.quote, **{key: 10}))
            self.assertEqual(self.reader.call_count, 1)

    def test_missing_malformed_or_wrong_symbol_factors_never_become_raw(self):
        for text in ("", "null", "var sz002559qfq={}", factor_js([], "sz002559"),
                     factor_js(self.factors, "sh600000"), factor_js(self.factors[:1]),
                     factor_js(self.factors[::-1]), factor_js(self.factors * 2),
                     factor_js([dict(d=DAY, f="1.1"), self.factors[-1]]),
                     factor_js([self.factors[0], dict(d="1900-01-01", f="0")]),
                     factor_js([self.factors[0], dict(d="1900-01-01", f="nan")])):
            with self.subTest(text=text), self.assertRaises(daily.DailyDataError):
                self.run_fixture(raw=text)

    def test_incomplete_or_bad_candles_are_rejected(self):
        for rows in ([], self.rows[:1], self.rows[::-1], self.rows * 2,
                     [dict(self.rows[0], volume="nan"), self.rows[-1]],
                     [dict(self.rows[0], low=15.01), self.rows[-1]],
                     [dict(self.rows[0], day="2025-12-16"), self.rows[-1]]):
            with self.subTest(rows=rows), self.assertRaises(daily.DailyDataError):
                self.run_fixture(rows=rows)

    def test_throttle_is_shared_by_domain_not_symbol(self):
        with patch.dict(sina._last, {}, clear=True), patch.object(sina, "urlopen") as opener, \
                patch.object(sina.time, "monotonic", return_value=12.0), patch.object(sina.time, "sleep") as wait:
            opener.return_value.__enter__.return_value.read.return_value = b"{}"
            sina._read(sina._FACTORS.format("sz002559"))
            sina._read(sina._BARS)
            wait.assert_not_called()
            sina._read(sina._FACTORS.format("sh600000"))
            wait.assert_called_once()
            self.assertGreaterEqual(wait.call_args.args[0], 0.25)


if __name__ == "__main__":
    unittest.main()
