"""Independent, single-provider fallback for a complete adjusted daily series."""
from __future__ import annotations

from datetime import datetime
from http.client import HTTPException
import re
import time
from urllib.parse import urlencode

import daily_market_data as daily


_ENDPOINT = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
_INDEX_QUOTE = "https://push2.eastmoney.com/api/qt/stock/get?secid=1.000001&fields=f43,f57,f58,f86,f107"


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


def _series(symbol: str, count: int, expected: str, end: str) -> dict:
    market = 1 if symbol.startswith("sh") else 0
    url = _ENDPOINT + "?" + urlencode({
        "secid": f"{market}.{symbol[2:]}", "klt": 101, "fqt": 1,
        "end": end, "lmt": count,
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


def fetch_secondary_daily(symbol: str, count: int, expected: str) -> dict:
    """Request only forward-adjusted daily bars; never splice or use unadjusted prices."""
    if not re.fullmatch(r"(?:sh|sz)[0-9]{6}", symbol) or not 1 <= count <= 640:
        raise ValueError("Invalid Eastmoney security or daily history length")
    expected = daily._date(expected)
    return _series(symbol, count, expected, expected.replace("-", ""))


def _index_quote_date() -> str:
    for attempt in range(2):
        try:
            payload = daily._get_json(_INDEX_QUOTE)
            data = payload.get("data") if isinstance(payload, dict) and payload.get("rc") == 0 else None
            if (not isinstance(data, dict) or data.get("f57") != "000001" or data.get("f107") != 1
                    or data.get("f58") != "上证指数" or daily._number(data.get("f43")) <= 0):
                raise daily.DailyDataError("Missing or mismatched Eastmoney Shanghai Composite quote")
            stamp = str(data.get("f86", ""))
            if not re.fullmatch(r"[1-9][0-9]{9}", stamp):
                raise daily.DailyDataError("Missing Eastmoney index quote timestamp")
            quote = datetime.fromtimestamp(int(stamp), daily.CHINA)
            if quote.weekday() >= 5 or quote.date() > datetime.now(daily.CHINA).date():
                raise daily.DailyDataError("Invalid Eastmoney index quote date")
            return quote.date().isoformat()
        except (OSError, HTTPException, ValueError) as exc:
            if attempt:
                raise daily.DailyDataError(f"Eastmoney index quote failed: {exc}") from exc
            time.sleep(0.4)


def fetch_secondary_sessions(count: int = 240) -> dict:
    """Compare the Shanghai Composite real-time quote with its independent daily history."""
    if not 1 <= count <= 640:
        raise ValueError("Invalid Eastmoney index history length")
    quote_date = _index_quote_date()
    # An end tied to the quote date could hide newer candles when quotes lag.
    data = _series("sh000001", count, quote_date, "20500101")
    sessions = [bar["date"] for bar in data["bars"]]
    if (data["quote_name"] != "上证指数" or len(sessions) != count
            or any(datetime.fromisoformat(day).weekday() >= 5 for day in sessions)):
        raise daily.DailyDataError("Invalid or incomplete Eastmoney Shanghai Composite history")
    return {"sessions": sessions, "latest_session": sessions[-1], "quote_date": quote_date,
            "fetched_at": data["fetched_at"], "source": "Eastmoney Shanghai Composite quote and daily sessions"}
