import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

from scripts import check_freshness

TZ = dt.timezone(dt.timedelta(hours=8))
NOW = dt.datetime(2026, 7, 20, 9, 0, tzinfo=TZ)
ROOT = Path(__file__).resolve().parents[1]


def snapshot(local="2026-07-19", twna="2026-07-19"):
    return {
        "sources": {
            "jct": {"last_success": local},
            "tnpa": {"last_success": local},
            "twna": {"last_success": twna},
        }
    }


def codes(failures):
    return [failure.split(":", 1)[0] for failure in failures]


# NOW＝2026-07-20（一）09:00 台北。天數窗語意：jct/tnpa 允許 2 天（昨天更新是健康常態，容忍一次
# 沒開機）；twna 2026-12-03 起改本機每週自動抓取，看 last_success，允許 8 天（週節奏＋1 天寬限）。


def test_yesterday_update_is_fresh():
    assert check_freshness.evaluate(snapshot(), NOW) == []


def test_all_sources_stale_beyond_windows_report_each():
    failures = check_freshness.evaluate(snapshot("2026-07-12", "2026-07-11"), NOW)
    assert codes(failures) == ["jct", "tnpa", "twna"]


def test_local_source_window_boundary_two_days_fresh_three_days_stale():
    assert check_freshness.evaluate(snapshot("2026-07-18"), NOW) == []

    failures = check_freshness.evaluate(snapshot("2026-07-17"), NOW)
    assert codes(failures) == ["jct", "tnpa"]


def test_twna_window_boundary_eight_days_fresh_nine_days_stale():
    assert check_freshness.evaluate(snapshot(twna="2026-07-12"), NOW) == []

    failures = check_freshness.evaluate(snapshot(twna="2026-07-11"), NOW)
    assert codes(failures) == ["twna"]


def test_twna_uses_last_success_not_manual_history_fields():
    # manual_imported_at／manual_checked_at 只是歷史欄位：status 缺 twna last_success 就算失敗，
    # 即使 manual_twna.json 有很新的人工時間也一樣（watchdog 不再讀它）。
    snap = snapshot()
    del snap["sources"]["twna"]
    failures = check_freshness.evaluate(snap, NOW)
    assert codes(failures) == ["twna"]
    assert "last_success" in failures[0]


def test_missing_or_invalid_state_fails_closed():
    assert len(check_freshness.evaluate({}, NOW)) == 3


def test_invalid_dates_fail_closed_with_source_names():
    failures = check_freshness.evaluate(snapshot("not-a-date", "also-bad"), NOW)
    assert codes(failures) == ["jct", "tnpa", "twna"]


def test_future_dates_fail_closed():
    failures = check_freshness.evaluate(snapshot("2026-07-21", "2026-07-21"), NOW)
    assert len(failures) == 3


def test_cli_reads_injected_status_file_and_returns_zero(tmp_path, capsys):
    status_path = tmp_path / "status.json"
    status_path.write_text(json.dumps(snapshot()), encoding="utf-8")

    exit_code = check_freshness.main([], now=NOW, status_path=status_path)

    assert exit_code == 0
    assert "fresh" in capsys.readouterr().out.lower()


def test_cli_returns_one_and_prints_one_line_per_failure(tmp_path, capsys):
    exit_code = check_freshness.main([], now=NOW, status_path=tmp_path / "missing-status.json")

    output_lines = capsys.readouterr().out.splitlines()
    assert exit_code == 1
    assert codes(output_lines) == ["jct", "tnpa", "twna"]


def test_script_entrypoint_runs_from_repository_root():
    result = subprocess.run(
        [sys.executable, "scripts/check_freshness.py", "--help"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
