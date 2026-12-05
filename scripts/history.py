"""Purpose: per-source trend log (data/status-history.json), count-baseline drop detection,
           and consecutive-empty-day computation for the watchdog.
Input:  本次 outcomes（update.py）；既有 status-history.json；status.json（watchdog）。
Output: data/status-history.json（每個執行日 × 來源一筆 {date, source, status, count}）。

設計（優化方案 P1-4／P1-5）：
- 只追加「本次實際有跑的來源」；同一天同來源重跑（如 local --force）覆寫當天那筆，不重複。
- 只保留近 RETENTION_DAYS 天，檔案不會無限增長（基線只需 30 天，留 60 天看趨勢）。
- 筆數驟降：與該來源近 BASELINE_DAYS 天（不含今天）ok／empty 紀錄的筆數中位數比較，
  本次筆數 ≤ 中位數 × (1 − DROP_RATIO)（含歸零）就在 status message 註明 DROP_TAG。
  不改 status：活動季節性變少是常態，改成 error 會誤擋 last_success；可見性由
  status.attention_items() → update.yml 自動開 issue 負責。
- 紀錄是程式寫入的事實；不要手動補造歷史資料。
"""
from __future__ import annotations

import datetime as dt
import json
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HISTORY_PATH = ROOT / "data" / "status-history.json"

RETENTION_DAYS = 60
BASELINE_DAYS = 30
BASELINE_MIN_SAMPLES = 5  # 樣本太少時中位數沒有意義，不判定
DROP_RATIO = 0.8          # 掉 80% 以上（含歸零）算驟降
DROP_TAG = "筆數驟降"
EMPTY_STREAK_ALERT_DAYS = 7  # 連續 empty「超過」7 天告警


def load(path: Path | None = None) -> list[dict]:
    path = path or HISTORY_PATH
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    records = raw.get("records", []) if isinstance(raw, dict) else []
    return [r for r in records if isinstance(r, dict) and {"date", "source", "status", "count"} <= r.keys()]


def save(records: list[dict], path: Path | None = None) -> None:
    """一筆一行輸出：git diff 每天只多幾行，好讀也好合併。"""
    path = path or HISTORY_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(r, ensure_ascii=False, sort_keys=True) for r in records]
    body = ",\n  ".join(lines)
    text = '{\n "records": [\n  ' + body + "\n ]\n}\n" if lines else '{\n "records": []\n}\n'
    path.write_text(text, encoding="utf-8")


def record(records: list[dict], outcomes: dict[str, dict], today: dt.date) -> list[dict]:
    """把本次 outcomes 併進紀錄（同日同來源覆寫），並剔除超過保留期的舊紀錄。回傳新 list。"""
    day = today.isoformat()
    cutoff = (today - dt.timedelta(days=RETENTION_DAYS)).isoformat()
    kept = [
        r for r in records
        if r["date"] > cutoff and not (r["date"] == day and r["source"] in outcomes)
    ]
    for code, oc in outcomes.items():
        kept.append({
            "date": day,
            "source": code,
            "status": str(oc.get("status", "error")),
            "count": int(oc.get("count", 0)),
        })
    kept.sort(key=lambda r: (r["date"], r["source"]))
    return kept


def baseline_median(records: list[dict], code: str, today: dt.date) -> float | None:
    """該來源近 BASELINE_DAYS 天（不含今天）的筆數中位數；error 紀錄不計（0 筆不代表真實筆數）。"""
    start = (today - dt.timedelta(days=BASELINE_DAYS)).isoformat()
    day = today.isoformat()
    counts = [
        int(r["count"]) for r in records
        if r["source"] == code and start <= r["date"] < day and r["status"] in ("ok", "empty")
    ]
    if len(counts) < BASELINE_MIN_SAMPLES:
        return None
    return float(statistics.median(counts))


def annotate_drops(outcomes: dict[str, dict], records: list[dict], today: dt.date) -> dict[str, dict]:
    """本次筆數相對基線驟降（≤ 中位數×20%，含歸零）時在 message 前註明 DROP_TAG。回傳新 dict。"""
    result: dict[str, dict] = {}
    for code, oc in outcomes.items():
        oc = dict(oc)
        if oc.get("status") in ("ok", "empty"):
            median = baseline_median(records, code, today)
            count = int(oc.get("count", 0))
            if median and round(1 - count / median, 6) >= DROP_RATIO:
                kind = "歸零" if count == 0 else f"掉 {round((1 - count / median) * 100)}%"
                note = f"{DROP_TAG}：本次 {count} 筆，近 {BASELINE_DAYS} 天中位數 {median:g} 筆（{kind}）"
                oc["message"] = f"{note}；{oc['message']}" if oc.get("message") else note
        result[code] = oc
    return result


def empty_streak_days(
    records: list[dict],
    code: str,
    current_status: str,
    last_success: str,
    today: dt.date,
) -> int:
    """目前已連續 empty 幾天（含今天的日曆天數；0＝目前不是 empty）。

    以 status.json 的目前狀態為準；起點取歷史紀錄中「最後一段連續 empty」的第一天。
    若這段 empty 一路延伸到紀錄開頭（紀錄不夠長），改用 last_success 的隔天當起點
    （last_success 只在 ok 時刷新），讓上線前就已長期 0 筆的來源也能立刻被抓出來。
    """
    if current_status != "empty":
        return 0
    rows = sorted((r for r in records if r["source"] == code), key=lambda r: r["date"])
    start: dt.date | None = None
    reached_beginning = True
    for r in reversed(rows):
        if r["status"] != "empty":
            reached_beginning = False
            break
        start = dt.date.fromisoformat(r["date"])
    if reached_beginning:
        try:
            after_success = dt.date.fromisoformat(last_success) + dt.timedelta(days=1)
        except (TypeError, ValueError):
            after_success = None
        if after_success is not None and (start is None or after_success < start):
            start = after_success
    if start is None:
        start = today  # 無歷史、也從未成功：從今天起算
    return max(1, (today - start).days + 1)
