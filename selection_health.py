"""Report a paused selection after publishing its user-visible status."""
import argparse
import json
import os
from pathlib import Path

from signal_freshness import valid_trade_date


def check_status(payload: dict, expected: str = "") -> int:
    status = payload.get("selection_status")
    base = valid_trade_date(payload.get("signal_base_date"))
    trade_date = valid_trade_date(payload.get("live_trade_date"))
    evaluated = int(payload.get("evaluated_count") or 0)
    active = (
        status in ("ready", "partial") and evaluated > 0
        and payload.get("live_pools", {}).get("available") is True
        and base and trade_date and base <= trade_date
        and not payload.get("strategy_is_stale")
        and (not expected or trade_date == expected)
    )
    label = "暂停或日期异常" if not active else ("部分可用" if status == "partial" else "正常")
    message = (f"选股{label} · 行情日 {trade_date or '未知'} · 策略基准 {base or '未知'}"
               f" · 重算 {evaluated} 只")
    if not active:
        print(f"::error title=选股未恢复::{message}。请检查日线补跑和行情来源。")
    elif status == "partial":
        print(f"::warning title=部分行情不可用::{message}")
    else:
        print(message)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write(f"### {message}\n")
    return 0 if active else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--expected", default="")
    args = parser.parse_args()
    report = json.loads(Path("_site/live.json").read_text(encoding="utf-8"))
    raise SystemExit(check_status(report, args.expected))
