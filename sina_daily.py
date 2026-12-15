"""Sina close recovery using unadjusted daily bars and explicit qfq factors."""
from __future__ import annotations

import json
import re
import time
from bisect import bisect_right
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from http.client import HTTPException
from threading import Lock
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

import daily_market_data as daily

_BARS = "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData"
_FACTORS = "https://finance.sina.com.cn/realstock/company/{}/qfq.js"
_locks = {urlsplit(url).hostname: Lock() for url in (_BARS, _FACTORS)}
_last = {}


def _read(url: str) -> str:
    host = urlsplit(url).hostname
    request = Request(url, headers={"Referer": "https://finance.sina.com.cn/",
                                    "User-Agent": "Mozilla/5.0 ali-stock-daily-picks/1.0"})
    with _locks[host]:
        wait = _last.get(host, -1) + 0.255 - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last[host] = time.monotonic()
    with urlopen(request, timeout=8) as response:
        return response.read(512 * 1024).decode("utf-8-sig")


def _factor_table(raw: str, symbol: str) -> tuple[list[str], list[Decimal]]:
    # Only decode the JSON literal. Never execute the provider's JavaScript.
    prefix = re.match(r"\s*var\s+" + re.escape(symbol) + r"qfq\s*=\s*", raw)
    if not prefix:
        raise daily.DailyDataError(f"{symbol}: wrong or missing qfq variable")
    table, _ = json.JSONDecoder().raw_decode(raw, prefix.end())
    rows = table.get("data") if isinstance(table, dict) else None
    if not isinstance(rows, list) or not rows or table.get("total") != len(rows):
        raise daily.DailyDataError(f"{symbol}: incomplete qfq factors")
    dates, factors = [], []
    for row in reversed(rows):
        if not isinstance(row, dict):
            raise daily.DailyDataError("Bad qfq factor")
        day = daily._date(row.get("d"))
        if (dates and dates[-1] >= day) or daily._number(row.get("f")) <= 0:
            raise daily.DailyDataError("Invalid qfq dates or factor")
        dates.append(day)
        factors.append(Decimal(str(row["f"])))
    if factors[-1] != 1:
        raise daily.DailyDataError(f"{symbol}: missing qfq normalization")
    return dates, factors


def _check_quote(symbol: str, expected: str, quote: dict) -> str:
    if (not isinstance(quote, dict) or quote.get("code") != symbol[2:]
            or quote.get("market") != int(symbol.startswith("sh"))
            or not isinstance(quote.get("name"), str) or not quote["name"].strip()
            or daily._number(quote.get("volume")) <= 0):
        raise daily.DailyDataError(f"{symbol}: missing or mismatched current quote")
    stamp = datetime.fromisoformat(str(quote.get("server_time", "")))
    if stamp.tzinfo is None:
        raise daily.StaleDailyData(f"{symbol}: missing quote timezone")
    stamp = stamp.astimezone(daily.CHINA)
    if stamp.date().isoformat() != expected or stamp.hour < 15 or stamp > datetime.now(daily.CHINA):
        raise daily.StaleDailyData(f"{symbol}: missing closing quote for {expected}")
    return quote["name"].strip()


def fetch_sina_daily(symbol: str, count: int, expected: str, quote: dict) -> dict:
    """Accept one series only with matching current identity, prices and adjustment evidence."""
    if not re.fullmatch(r"(?:sh(?:60|68)|sz(?:00|30))[0-9]{4}", symbol) or not 1 <= count <= 640:
        raise ValueError("Invalid stock or history length")
    expected = daily._date(expected)
    try:
        name = _check_quote(symbol, expected, quote)
        params = urlencode({"symbol": symbol, "scale": 240, "ma": "no", "datalen": count})
        rows = json.loads(_read(_BARS + "?" + params))
        if not isinstance(rows, list) or not 0 < len(rows) <= count or not isinstance(rows[-1], dict):
            raise daily.DailyDataError(f"{symbol}: no valid Sina price series")
        if rows[-1].get("day") != expected:
            raise daily.StaleDailyData(f"{symbol}: Sina missing close on {expected}")
        for field in ("open", "high", "low", "close"):
            value = daily._number(rows[-1].get(field))
            if value != daily._number(quote.get("price" if field == "close" else field)):
                raise daily.DailyDataError(f"{symbol}: closing {field} disagrees with quote")
        dates, factors = _factor_table(_read(_FACTORS.format(symbol)), symbol)
        # Anchor at the requested day even if a subsequent adjustment is already posted.
        base = bisect_right(dates, expected) - 1
        bars = []
        for row in rows:
            if not isinstance(row, dict):
                raise daily.DailyDataError("Invalid Sina daily row")
            day = daily._date(row.get("day"))
            slot = bisect_right(dates, day) - 1
            if slot < 0 or day > expected or (bars and day <= bars[-1]["date"]):
                raise daily.DailyDataError(f"{symbol}: invalid or uncovered date {day}")
            opening, high, low, close, volume = (
                daily._number(row.get(k)) for k in ("open", "high", "low", "close", "volume"))
            if not (0 < low <= min(opening, close) <= max(opening, close) <= high and volume > 0):
                raise daily.DailyDataError(f"{symbol}: invalid OHLC or volume on {day}")
            adjusted = [float((Decimal(str(p)) * factors[base] / factors[slot]).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP)) for p in (opening, high, low, close)]
            if min(adjusted) <= 0:
                raise daily.DailyDataError("Invalid adjusted price")
            op, hi, lo, cl = adjusted
            bars.append(dict(date=day, open=op, high=hi, low=lo, close=cl, volume=volume / 100, amount=0.0))
        return dict(schema=1, symbol=symbol, source="Sina HTTPS daily", adjustment="qfq",
                    response_series="CN_MarketData.getKLineData + qfq.js",
                    adjustment_evidence=f"Sina {symbol}qfq, {len(dates)} factors, base {dates[base]}",
                    volume_unit="lots", amount_available=False, requested_end=expected,
                    bars_end_date=expected, bars=bars, quote_name=name, quote_date=expected,
                    quote_volume=daily._number(quote["volume"]), quote_source="Tencent closing quote",
                    fetched_at=datetime.now(daily.CHINA).isoformat(timespec="seconds"))
    except daily.DailyDataError:
        raise
    except (OSError, HTTPException, ValueError, ArithmeticError, TypeError) as exc:
        raise daily.DailyDataError(f"{symbol}: Sina daily failed: {exc}") from exc
