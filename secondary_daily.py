"""Independent, single-provider fallback for a complete adjusted daily series."""
from __future__ import annotations

from datetime import datetime
from http.client import HTTPException
import re
import time
from urllib.parse import urlencode

import daily_market_data as daily


_ENDPOINT = "https://push2his.eastmoney.com/api/qt/stock/kline/get"


def _parse(payload: dict, symbol: str, market: int, count: int, expected: str) -> dict:
    data = payload.get("data") if isinstance(payload, dict) and payload.get("rc") == 0 else None
    if not isinstance(data, dict) or data.get("code") != symbol[2:] or data.get("market") != market:
        raise daily.DailyDataError(f"{symbol}: missing or mismatched Eastmoney security")
    name, rows = data.get("name"), data.get("klines")
    if not isinstance(name, str) or not name.strip() or not isinstance(rows, list) or not rows:
        raise daily.DailyDataError(f"{symbol}: missing Eastmoney name or prices")
    if len(rows) > count:
        raise daily.DailyDataError(f"{symbol}: Eastmoney returned too many bars")
    bars = []
    for row in rows:
        fields = row.split(",") if isinstance(row, str) else []
        if len(fields) != 7:
            raise daily.DailyDataError(f"{symbol}: malformed Eastmoney daily bar")
        day = daily._date(fields[0])
        if (bars and day <= bars[-1]["date"]) or day > expected:
            raise daily.DailyDataError(f"{symbol}: invalid Eastmoney bar sequence at {day}")
        opening, close, high, low, volume, amount = map(daily._number, fields[1:])
        if (not 0 < low <= min(opening, close) <= max(opening, close) <= high
                or volume < 0 or amount < 0):
            raise daily.DailyDataError(f"{symbol}: invalid Eastmoney OHLC or volume on {day}")
        bars.append(dict(date=day, open=opening, close=close, high=high, low=low,
                         volume=volume, amount=amount))
    last = bars[-1]
    if last["date"] != expected:
        raise daily.StaleDailyData(f"{symbol}: Eastmoney candles end {last['date']}, expected {expected}")
    if last["volume"] <= 0 or last["amount"] <= 0:
        raise daily.DailyDataError(f"{symbol}: no trades on {expected}")
    return {
        "schema": 1, "symbol": symbol, "source": "Eastmoney HTTPS kline",
        "adjustment": "qfq", "response_series": "klines",
        "adjustment_evidence": "Eastmoney klt=101, fqt=1",
        "volume_unit": "lots", "amount_available": True,
        "requested_end": expected, "bars_end_date": last["date"], "bars": bars,
        "quote_name": name.strip(), "quote_date": last["date"], "quote_volume": last["volume"],
        "quote_source": "Eastmoney daily bar",
        "fetched_at": datetime.now(daily.CHINA).isoformat(timespec="seconds"),
    }


def fetch_secondary_daily(symbol: str, count: int, expected: str) -> dict:
    """Request only forward-adjusted daily bars; never splice or use unadjusted prices."""
    if not re.fullmatch(r"(?:sh|sz)[0-9]{6}", symbol) or not 1 <= count <= 640:
        raise ValueError("Invalid Eastmoney security or daily history length")
    expected = daily._date(expected)
    market = 1 if symbol.startswith("sh") else 0
    url = _ENDPOINT + "?" + urlencode({
        "secid": f"{market}.{symbol[2:]}", "klt": 101, "fqt": 1,
        "end": expected.replace("-", ""), "lmt": count,
        "fields1": "f1,f2,f3,f4,f5,f6", "fields2": "f51,f52,f53,f54,f55,f56,f57",
    })
    # Share the primary provider's global limiter, including the single retry.
    for attempt in range(2):
        try:
            return _parse(daily._get_json(url), symbol, market, count, expected)
        except (OSError, HTTPException, ValueError) as exc:
            if attempt:
                if isinstance(exc, daily.DailyDataError):
                    raise
                raise daily.DailyDataError(f"{symbol} Eastmoney daily failed: {exc}") from exc
            time.sleep(0.4)
