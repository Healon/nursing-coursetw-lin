"""Purpose: update.yml 的同日護欄（P2-1）——changedetection.io 觸發與每日排程合計「每天最多一次」雲端完整更新。
Input:  --event（github.event_name）、--trigger（workflow_dispatch 的 trigger input）；
        data/status-history.json（update.py 每次執行寫入的趨勢紀錄）。
Output: stdout 印 run=true|false（workflow 以 >> "$GITHUB_OUTPUT" 接住）與理由；恆 exit 0。

規則（純離線判斷，不發網路請求）：
- 人工 workflow_dispatch（trigger 空或 manual）：一律執行（維護者明確要求）。
- schedule、或 trigger=changedetection 的 dispatch：今天（與 update.py 相同的 dt.date.today()，
  GitHub runner 為 UTC）所有 enabled cloud 來源都已有趨勢紀錄 → 今天已跑過雲端完整更新 → 跳過。
  如此 changedetection 偵測到變化時可以提早更新，但同一天的排程（或第二次變化通知）不會再抓一輪，
  維持 README 爬蟲禮貌守則「排程每天最多一次」。
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import history
from scripts.sources import select_source_codes

GUARDED_TRIGGERS = {"changedetection"}


def cloud_ran_today(records: list[dict], cloud_codes: list[str], today: dt.date) -> bool:
    day = today.isoformat()
    ran = {r["source"] for r in records if r.get("date") == day}
    return bool(cloud_codes) and all(code in ran for code in cloud_codes)


def decide(event: str, trigger: str, records: list[dict], cloud_codes: list[str], today: dt.date) -> tuple[bool, str]:
    """回傳 (是否執行, 理由)；純函式。"""
    trigger = (trigger or "").strip().lower()
    guarded = event == "schedule" or (event == "workflow_dispatch" and trigger in GUARDED_TRIGGERS)
    if not guarded:
        return True, f"{event or 'unknown'}（trigger={trigger or 'manual'}）不受同日護欄限制"
    if cloud_ran_today(records, cloud_codes, today):
        return False, f"今天（{today.isoformat()}）雲端來源已完整更新過，{event}／{trigger or '-'} 觸發略過（每天最多一次）"
    return True, f"今天尚未完整更新，{event}／{trigger or '-'} 觸發照常執行"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="update.yml 同日護欄")
    parser.add_argument("--event", required=True)
    parser.add_argument("--trigger", default="")
    args = parser.parse_args(argv)
    run, reason = decide(
        args.event, args.trigger, history.load(), select_source_codes(profile="cloud"), dt.date.today()
    )
    print(f"run={'true' if run else 'false'}")
    print(reason, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
