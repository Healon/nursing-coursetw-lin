"""Purpose: live parser smoke test（P2-3）——用 live 頁面跑一次各來源 fetch()＋parse，只讀不寫。
Input:  --sources code1,code2 或 --profile cloud|local（預設 cloud）；網路（經 base.download 禮貌層）。
Output: stdout 的 Markdown 摘要（有 GITHUB_STEP_SUMMARY 時一併寫入）；exit code：
        0＝全部通過（含「結構正常無資料」與純網路失敗）；1＝有來源判定「fixture 過期」；
        --strict 時網路失敗也算 1。

不寫資料：不呼叫 update.py、不碰 data/events.json／status.json／status-history.json，
只跑各來源模組的 fetch()（內部就是 download＋parse）再用 normalize.normalize_event 驗欄位。

判定（classify）：
- ok：抓到 N 筆且至少一筆通過 normalize。
- empty_confirmed：0 筆，但 parser 以 base.confirm_empty() 確認結構錨點都在（站方真的沒資料）。
- fetch_error：網路／HTTP 失敗（逾時、4xx/5xx、curl 錯）——不是 parser 的問題，不算 fixture 過期。
- structure_error：parser raise base.SourceStructureError（結構錨點不見）→ fixture 過期。
- empty_unconfirmed：0 筆且 parser 沒確認結構（無錨點檢查的 parser）→ 可能選擇器失效 → fixture 過期。
- invalid：抓到 N 筆但全部無法通過 normalize（解析錯位）→ fixture 過期。
「fixture 過期」＝離線測試用的 tests/fixtures/<code>_*.html 已不代表 live 頁面：離線測試綠燈
不再能保證 live 正常，應以 live 頁面刷新 fixture 並修 parser。

合規：雲端（GITHUB_ACTIONS）拒絕跑 execution≠cloud 的來源（jct／tnpa／twna 不從雲端抓）；
每次實跑每來源只抓一輪（與 update 相同的請求量），請勿排成每日（見 README 爬蟲禮貌守則）。
"""
from __future__ import annotations

import argparse
import importlib
import os
import sys
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import site as cfg
from scripts import normalize
from scripts.sources import base, select_source_codes

STALE_STATES = {"structure_error", "empty_unconfirmed", "invalid"}
STATE_LABELS = {
    "ok": "通過",
    "empty_confirmed": "通過（結構正常無資料）",
    "fetch_error": "抓取失敗（網路／HTTP，非 parser 問題）",
    "structure_error": "fixture 過期：結構錨點不見",
    "empty_unconfirmed": "fixture 過期：0 筆且無法確認結構",
    "invalid": "fixture 過期：解析結果全部無效",
}


def stale_hint(code: str) -> str:
    return (
        f"live 解析失敗但離線測試仍以 tests/fixtures/{code}_*.html 通過 → fixture 過期："
        f"請以 live 頁面刷新 fixture、修 scripts/sources/{code}.py 並補測試"
    )


def classify(code: str, fetch_fn: Callable[[], list[dict]]) -> dict:
    """跑一個來源的 fetch 並分類（純邏輯，fetch_fn 可注入假函式做離線測試）。"""
    base.reset_notes()
    try:
        events = fetch_fn()
    except base.SourceStructureError as exc:
        return _result(code, "structure_error", 0, 0, str(exc))
    except Exception as exc:  # noqa: BLE001 — 網路／HTTP 等錯誤逐來源隔離
        return _result(code, "fetch_error", 0, 0, f"{type(exc).__name__}: {exc}")
    notes = base.drain_notes()
    detail = "；".join(notes)
    if not events:
        state = "empty_confirmed" if base.is_confirmed_empty(notes) else "empty_unconfirmed"
        return _result(code, state, 0, 0, detail)
    valid = sum(1 for ev in events if normalize.normalize_event(dict(ev, src=code)) is not None)
    if valid == 0:
        return _result(code, "invalid", len(events), 0, detail)
    return _result(code, "ok", len(events), valid, detail)


def _result(code: str, state: str, raw: int, valid: int, detail: str) -> dict:
    stale = state in STALE_STATES
    return {
        "source": code,
        "state": state,
        "raw": raw,
        "valid": valid,
        "detail": detail,
        "fixture_stale": stale,
        "hint": stale_hint(code) if stale else "",
    }


def check_cloud_guard(codes: list[str], *, in_actions: bool) -> list[str]:
    """雲端環境下 execution≠cloud 的來源一律不跑（合規邊界 §6），回傳被擋下的代碼。"""
    if not in_actions:
        return []
    return [c for c in codes if cfg.SOURCES.get(c, {}).get("execution") != "cloud"]


def render(results: list[dict]) -> str:
    lines = [
        "## Live parser smoke test",
        "",
        "| 來源 | 結果 | 抓取 | 通過驗證 | 說明 |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        detail = (r["hint"] + ("；" if r["hint"] and r["detail"] else "") + r["detail"]).replace("|", "／")
        lines.append(
            f"| `{r['source']}` | {STATE_LABELS[r['state']]} | {r['raw']} | {r['valid']} | {detail} |"
        )
    stale = [r["source"] for r in results if r["fixture_stale"]]
    lines += ["", f"fixture 過期：{', '.join(stale) if stale else '無'}"]
    return "\n".join(lines)


def exit_code(results: list[dict], *, strict: bool = False) -> int:
    if any(r["fixture_stale"] for r in results):
        return 1
    if strict and any(r["state"] == "fetch_error" for r in results):
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Live parser smoke test（只 parse、不寫資料）")
    sel = parser.add_mutually_exclusive_group()
    sel.add_argument("--sources", help="逗號分隔的來源代碼")
    sel.add_argument("--profile", choices=["cloud", "local"], help="依 execution 選來源（預設 cloud）")
    parser.add_argument("--strict", action="store_true", help="網路失敗也讓 exit code 為 1")
    args = parser.parse_args(argv)

    if args.sources:
        codes = [c.strip() for c in args.sources.split(",") if c.strip()]
        unknown = [c for c in codes if c not in cfg.SOURCES]
        if unknown:
            parser.error(f"未知來源代碼：{', '.join(unknown)}")
    else:
        codes = select_source_codes(profile=args.profile or "cloud")

    blocked = check_cloud_guard(codes, in_actions=bool(os.environ.get("GITHUB_ACTIONS")))
    if blocked:
        parser.error(f"雲端不可抓 execution≠cloud 的來源（合規邊界）：{', '.join(blocked)}")

    results = []
    for code in codes:
        module = importlib.import_module(f"scripts.sources.{code}")
        results.append(classify(code, module.fetch))

    report = render(results)
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(report + "\n")
    return exit_code(results, strict=args.strict)


if __name__ == "__main__":
    sys.exit(main())
