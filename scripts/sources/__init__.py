"""Purpose: source registry — dynamically load parser modules and run them with per-source error isolation.
Input:  config.site.SOURCES；scripts/sources/<code>.py 模組（各自實作 fetch() -> list[dict]）。
Output: select_source_codes() 決定執行來源；run_all() -> (events, outcomes)。
每個被執行的來源都有明確 outcome，失敗不中斷其他來源。
"""
from __future__ import annotations

import importlib
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from config import site as cfg
from scripts.sources import base

VALID_EXECUTIONS = {"cloud", "local", "manual"}
EMPTY_UNCONFIRMED_MESSAGE = "抓取成功但 0 筆，可能網站改版或選擇器失效"


def select_source_codes(
    only: list[str] | None = None,
    profile: str | None = None,
) -> list[str]:
    """Return source codes selected explicitly or by execution profile."""
    if only is not None and profile is not None:
        raise ValueError("only and profile are mutually exclusive")
    if profile is not None and profile not in VALID_EXECUTIONS:
        raise ValueError(f"unknown execution profile: {profile}")
    if only is not None:
        return list(only)
    for code, src in cfg.SOURCES.items():
        execution = src.get("execution") if isinstance(src, dict) else None
        if execution not in VALID_EXECUTIONS:
            raise ValueError(f"{code} has invalid execution metadata: {execution!r}")
    return [
        code
        for code, src in cfg.SOURCES.items()
        if src.get("enabled", False)
        and (profile is None or src["execution"] == profile)
    ]


def run_all(
    only: list[str] | None = None,
    profile: str | None = None,
) -> tuple[list[dict], dict[str, dict]]:
    """Run source parsers.

    only/profile 只能擇一。兩者皆未指定時跑所有 enabled 來源；指定 only 時無視
    enabled 與 execution（方便單獨測一個來源）；指定 profile 時只跑該執行環境的 enabled 來源。
    單一來源的任何例外都被隔離成該來源的 error outcome，不影響其他來源繼續執行；
    例外訊息會進 status.json 與頁尾警示，絕不靜默吞掉。
    parser 以 base.note()／base.confirm_empty() 留下的附註存在 outcome["notes"]，
    由 status.finalize_outcomes 併進 message（例如 critical 截斷筆數、「結構正常無資料」）。
    """
    events: list[dict] = []
    outcomes: dict[str, dict] = {}
    for code in select_source_codes(only=only, profile=profile):
        if code not in cfg.SOURCES:
            continue
        base.reset_notes()
        try:
            module = importlib.import_module(f"scripts.sources.{code}")
            fetched = module.fetch()
            for ev in fetched:
                ev["src"] = code
            events.extend(fetched)
            notes = base.drain_notes()
            if fetched:
                message = ""
            elif base.is_confirmed_empty(notes):
                # parser 已確認結構錨點都在、只是目前沒資料：附註本身就是說明，不再套「可能改版」
                message = ""
            else:
                message = EMPTY_UNCONFIRMED_MESSAGE
            outcomes[code] = {
                "status": "ok" if fetched else "empty",
                "count": len(fetched),
                "message": message,
                "notes": notes,
            }
        except Exception as exc:  # noqa: BLE001 — 逐來源隔離，錯誤透過 status 呈現
            outcomes[code] = {
                "status": "error",
                "count": 0,
                "message": f"{type(exc).__name__}: {exc}",
                "notes": base.drain_notes(),
            }
            print(f"[scrape] {code} FAILED: {exc}", file=sys.stderr)
            traceback.print_exc()
    if only is not None:
        unknown = [code for code in only if code not in cfg.SOURCES]
        for code in unknown:
            outcomes[code] = {
                "status": "error",
                "count": 0,
                "message": "來源代碼不存在於 config/site.py 的 SOURCES",
            }
            print(f"[scrape] unknown source code: {code}", file=sys.stderr)
    return events, outcomes
