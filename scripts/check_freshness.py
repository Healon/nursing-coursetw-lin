"""Offline watchdog: local-source freshness + consecutive-empty alert for every enabled source.

The checker reads repository JSON only.  It never imports a source scraper and
never issues a network request.

2026-12-03 修訂（設計文件 §9、§14）：twna 改為本機自動抓取，新鮮度改看 status.json 的
last_success（與 jct/tnpa 同一套判定，只是窗不同）。data/manual_twna.json 的
manual_imported_at／manual_checked_at 保留為歷史欄位，不再作為 watchdog 判定依據。

2026-12-03 P1 修訂：
- 監看清單改由 config.SOURCES 的 execution 推導（enabled 且 execution=local），不再寫死；
  各來源新鮮窗讀 config 的 freshness_max_age_days，未設用每日預設 DEFAULT_MAX_AGE_DAYS。
- 新增：任一 enabled 來源 status.json 目前為 empty 且連續超過 7 天（見
  scripts/history.empty_streak_days）也算失敗，讓 workflow 亮紅，不再靜默數月。
  local 來源已由新鮮窗涵蓋（empty 不刷新 last_success），不重複回報。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import site as cfg
from scripts import history
from scripts.sources import select_source_codes

ROOT = Path(__file__).resolve().parents[1]

STATUS_PATH = ROOT / "data" / "status.json"
HISTORY_PATH = history.HISTORY_PATH
TAIPEI = ZoneInfo("Asia/Taipei")
# 每日預設新鮮窗（天數，以 last_success 日期計）：
# - jct/tnpa 等 local 來源由本機每天 16:00 補抓，watchdog 每天 09:13 跑在當日更新之前，健康
#   常態的 last_success 是「昨天」；窗留 2 天＝再容忍一次 Mac 沒開機，第 3 天起亮紅。
# - 每週抓一次的來源（twna）在 config 設 freshness_max_age_days=8（週節奏加一天寬限）。
#   抓到 0 筆（empty）或失敗（error）都不刷新 last_success，連續超過窗就亮紅。
DEFAULT_MAX_AGE_DAYS = 2


def local_sources() -> tuple[str, ...]:
    """watchdog 監看的本機來源：config 中 enabled 且 execution=local（唯一依據）。"""
    return tuple(select_source_codes(profile="local"))


def source_max_age_days() -> dict[str, int]:
    """各本機來源的新鮮窗天數（呼叫時讀 config，改 config 即生效）；窗短的（每日）排前面。"""
    windows = {
        code: int(cfg.SOURCES[code].get("freshness_max_age_days", DEFAULT_MAX_AGE_DAYS))
        for code in local_sources()
    }
    return dict(sorted(windows.items(), key=lambda item: item[1]))


def _aware_now(now: dt.datetime) -> dt.datetime:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now 必須包含時區")
    return now.astimezone(TAIPEI)


def _local_source_failure(
    status_snapshot: dict,
    code: str,
    today: dt.date,
    max_age_days: int,
) -> str | None:
    try:
        value = status_snapshot["sources"][code]["last_success"]
        last_success = dt.date.fromisoformat(value)
    except (KeyError, TypeError, ValueError):
        return f"{code}: 缺少或無效的 last_success"

    if last_success > today:
        return f"{code}: last_success 位於未來（{last_success.isoformat()}）"
    age_days = (today - last_success).days
    if age_days > max_age_days:
        return f"{code}: 已 {age_days} 天未成功更新（最近 {last_success.isoformat()}，上限 {max_age_days} 天）"
    return None


def empty_streak_failures(
    status_snapshot: dict,
    records: list[dict],
    today: dt.date,
    *,
    skip: tuple[str, ...] = (),
) -> list[str]:
    """目前 empty 且連續超過 EMPTY_STREAK_ALERT_DAYS 天的 enabled 來源，各回一行。"""
    failures: list[str] = []
    sources = status_snapshot.get("sources") or {}
    for code, src in cfg.SOURCES.items():
        if code in skip or not src.get("enabled", False):
            continue
        current = sources.get(code) or {}
        days = history.empty_streak_days(
            records, code, current.get("status", ""), current.get("last_success", ""), today
        )
        if days > history.EMPTY_STREAK_ALERT_DAYS:
            last = current.get("last_success") or "從未"
            failures.append(
                f"{code}: 已連續 {days} 天抓到 0 筆（empty，最近成功 {last}，上限 "
                f"{history.EMPTY_STREAK_ALERT_DAYS} 天），可能網站改版或選擇器失效"
            )
    return failures


def evaluate(status_snapshot: dict, now: dt.datetime, records: list[dict] | None = None) -> list[str]:
    """Return one failure per stale local source, then one per source empty for > 7 days."""
    today = _aware_now(now).date()
    windows = source_max_age_days()
    failures: list[str] = []
    for code, max_age_days in windows.items():
        failure = _local_source_failure(status_snapshot, code, today, max_age_days)
        if failure:
            failures.append(failure)
    failures.extend(empty_streak_failures(status_snapshot, records or [], today, skip=tuple(windows)))
    return failures


def _load_dict(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def main(
    argv: list[str] | None = None,
    *,
    now: dt.datetime | None = None,
    status_path: Path | None = None,
    history_path: Path | None = None,
) -> int:
    parser = argparse.ArgumentParser(description="檢查本機來源是否過期、任一來源是否連續 empty（完全離線）")
    parser.parse_args(argv)

    failures = evaluate(
        _load_dict(status_path or STATUS_PATH),
        now or dt.datetime.now(TAIPEI),
        history.load(history_path or HISTORY_PATH),
    )
    if failures:
        for failure in failures:
            print(failure)
        return 1

    windows = "、".join(f"{code}（{days} 天內）" for code, days in source_max_age_days().items())
    print(
        f"fresh: {windows or '（無本機來源）'} 的 last_success 皆在新鮮窗內；"
        f"無來源連續 empty 超過 {history.EMPTY_STREAK_ALERT_DAYS} 天"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
