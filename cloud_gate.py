from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from signal_freshness import valid_trade_date


ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "strategy" / "state.json"
SNAPSHOT_PATH = ROOT / "cloud_snapshot.json"
HISTORY_PATH = ROOT / "results" / "history.json"
SHANGHAI = ZoneInfo("Asia/Shanghai")
SCREENING_START = "15:35"
# Keep the full 45-minute job timeout clear of the 09:30 intraday publisher.
CATCHUP_BEFORE = "08:45"


def read_json_trade_date(path: Path, key: str) -> str:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return ""
    if not isinstance(payload, dict):
        return ""
    value = payload.get(key)
    if not isinstance(value, str):
        return ""
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return ""
    return value if parsed.strftime("%Y-%m-%d") == value else ""


def read_last_trade_date(path: Path | None = None) -> str:
    if path is not None:
        return read_json_trade_date(path, "last_trade_date")
    if SNAPSHOT_PATH.exists():
        # A present but invalid published snapshot must trigger a repair run.
        # Falling through to history/state could otherwise hide the damage.
        return read_json_trade_date(SNAPSHOT_PATH, "trade_date")
    for candidate, key in (
        (HISTORY_PATH, "last_close_trade_date"),
        (STATE_PATH, "last_trade_date"),
    ):
        trade_date = read_json_trade_date(candidate, key)
        if trade_date:
            return trade_date
    return ""


def parse_tencent_trade_date(raw: str) -> str:
    match = re.search(r'v_sh000001="([^"]*)";', raw)
    if not match:
        return ""
    fields = match.group(1).split("~")
    timestamp = fields[30] if len(fields) > 30 else ""
    if len(timestamp) < 8 or not timestamp[:8].isdigit():
        return ""
    return datetime.strptime(timestamp[:8], "%Y%m%d").strftime("%Y-%m-%d")


def fetch_tencent_trade_date() -> str:
    request = Request(
        "https://qt.gtimg.cn/q=sh000001",
        headers={
            "Referer": "https://finance.qq.com/",
            "User-Agent": "Mozilla/5.0 (compatible; ali-stock-daily-picks/1.0)",
        },
    )
    with urlopen(request, timeout=10) as response:
        raw = response.read().decode("gbk", errors="replace")
    return parse_tencent_trade_date(raw)


def fetch_completed_reference_date() -> str:
    """Require a real exchange date even if the quick quote endpoint is down."""
    try:
        quoted = fetch_tencent_trade_date()
        if valid_trade_date(quoted):
            return quoted
    except Exception as exc:
        print(f"Trade-date preflight unavailable: {type(exc).__name__}: {exc}")
    from daily_market_data import fetch_market_sessions

    # The daily endpoint cross-checks the latest bar against the index quote.
    # Let an outage of both sources fail this attempt, rather than guessing.
    return fetch_market_sessions()["latest_session"]


def should_screen(
    now: datetime,
    last_trade_date: str,
    quote_trade_date: str,
    force: bool = False,
) -> tuple[bool, str]:
    local_now = (
        now.replace(tzinfo=SHANGHAI)
        if now.tzinfo is None
        else now.astimezone(SHANGHAI)
    )
    today = local_now.strftime("%Y-%m-%d")
    if force:
        return True, "manual force"
    if local_now.weekday() >= 5:
        return False, "weekend"
    hhmm = local_now.strftime("%H:%M")
    if CATCHUP_BEFORE <= hhmm < SCREENING_START:
        return False, f"outside close/recovery window before {SCREENING_START} Asia/Shanghai"
    if last_trade_date >= today:
        return False, f"{today} already published"
    if not valid_trade_date(quote_trade_date) or date.fromisoformat(quote_trade_date).weekday() >= 5:
        return False, "no valid trading-day reference"
    if hhmm < CATCHUP_BEFORE:
        # After midnight only recover a completed session. cloud_daily.py
        # rebuilds the baseline without backdating recommendations.
        if last_trade_date < quote_trade_date < today:
            return True, f"catch up completed trading day {quote_trade_date}"
        return False, "no missing completed trading day"
    if quote_trade_date != today:
        return False, f"market quote date is {quote_trade_date}, not {today}"
    return True, "new completed trading day"


def write_github_output(name: str, value: str) -> None:
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with Path(output).open("a", encoding="utf-8") as stream:
            stream.write(f"{name}={value}\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="Gate cloud close screening")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    now = datetime.now(SHANGHAI)
    last_trade_date = read_last_trade_date()
    quote_trade_date = ""
    hhmm = now.strftime("%H:%M")
    if (
        not args.force
        and now.weekday() < 5
        and last_trade_date < now.strftime("%Y-%m-%d")
        and (hhmm < CATCHUP_BEFORE or hhmm >= SCREENING_START)
    ):
        quote_trade_date = fetch_completed_reference_date()

    run, reason = should_screen(
        now,
        last_trade_date,
        quote_trade_date,
        force=args.force,
    )
    write_github_output("run", "true" if run else "false")
    write_github_output("reason", reason)
    target_date = (
        quote_trade_date
        if run and quote_trade_date and quote_trade_date < now.strftime("%Y-%m-%d")
        else now.strftime("%Y-%m-%d")
    )
    write_github_output("trade_date", target_date)
    print(
        f"Close-screening gate: run={run}; reason={reason}; "
        f"last={last_trade_date or '-'}; quote={quote_trade_date or '-'}; "
        f"now={now:%Y-%m-%d %H:%M:%S}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
