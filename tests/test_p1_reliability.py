"""P1（優化方案 2026-12-03）離線測試：重試、config 集中化、趨勢紀錄、連續 empty 告警、筆數驟降。

全部離線：網路呼叫一律以 monkeypatch 假物件取代，sleep 改為記錄不等待。
"""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys

import pytest

from config import site as cfg
from scripts import check_freshness, history, local_update, status, update
from scripts.sources import base

TZ = dt.timezone(dt.timedelta(hours=8))
TODAY = dt.date(2026, 12, 20)
NOW = dt.datetime(2026, 12, 20, 9, 0, tzinfo=TZ)


# ---------------------------------------------------------------- 重試 ----


@pytest.fixture
def sleeps(monkeypatch):
    waits: list[float] = []
    monkeypatch.setattr(base, "polite_delay", lambda: None)
    monkeypatch.setattr(base.time, "sleep", waits.append)
    return waits


class FakeResponse:
    def __init__(self, code: int, text: str = "<html>ok</html>"):
        import requests

        self.status_code = code
        self.text = text
        self.encoding = "utf-8"
        self.apparent_encoding = "utf-8"
        self._requests = requests

    def raise_for_status(self):
        if self.status_code >= 400:
            raise self._requests.HTTPError(f"{self.status_code} error", response=self)


def _fake_get(monkeypatch, script):
    """script: 依序回傳的 FakeResponse 或要 raise 的例外。"""
    import requests

    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        item = script[len(calls) - 1]
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(requests, "get", fake_get)
    return calls


class TestDownloadRetry:
    def test_5xx_then_success_returns_page_with_exponential_backoff(self, monkeypatch, sleeps):
        calls = _fake_get(monkeypatch, [FakeResponse(503), FakeResponse(502), FakeResponse(200)])
        assert base.download("https://example.test/") == "<html>ok</html>"
        assert len(calls) == 3
        backoff = cfg.SCRAPE["retry_backoff_s"]
        assert sleeps == [backoff, backoff * 2]

    def test_timeout_is_retried(self, monkeypatch, sleeps):
        import requests

        calls = _fake_get(monkeypatch, [requests.Timeout("slow"), FakeResponse(200)])
        assert base.download("https://example.test/") == "<html>ok</html>"
        assert len(calls) == 2

    def test_4xx_is_not_retried(self, monkeypatch, sleeps):
        import requests

        calls = _fake_get(monkeypatch, [FakeResponse(404), FakeResponse(200)])
        with pytest.raises(requests.HTTPError):
            base.download("https://example.test/")
        assert len(calls) == 1
        assert sleeps == []

    def test_gives_up_after_configured_retries_and_raises(self, monkeypatch, sleeps):
        import requests

        attempts = cfg.SCRAPE["retries"] + 1
        calls = _fake_get(monkeypatch, [requests.ConnectionError("down")] * (attempts + 1))
        with pytest.raises(requests.ConnectionError):
            base.download("https://example.test/")
        assert len(calls) == attempts
        assert len(sleeps) == attempts - 1


def _fake_curl(monkeypatch, script):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        rc, err = script[len(calls) - 1]
        return subprocess.CompletedProcess(cmd, rc, stdout=b"<html>curl ok</html>" if rc == 0 else b"",
                                           stderr=err.encode())

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


class TestDownloadCurlRetry:
    def test_curl_5xx_is_retried(self, monkeypatch, sleeps):
        calls = _fake_curl(monkeypatch, [
            (22, "curl: (22) The requested URL returned error: 503"),
            (0, ""),
        ])
        assert base.download_curl("https://example.test/") == "<html>curl ok</html>"
        assert len(calls) == 2
        assert len(sleeps) == 1

    def test_curl_timeout_is_retried(self, monkeypatch, sleeps):
        calls = _fake_curl(monkeypatch, [(28, "curl: (28) Operation timed out"), (0, "")])
        assert base.download_curl("https://example.test/") == "<html>curl ok</html>"
        assert len(calls) == 2

    def test_curl_4xx_and_cert_errors_are_not_retried(self, monkeypatch, sleeps):
        calls = _fake_curl(monkeypatch, [(22, "curl: (22) The requested URL returned error: 403")])
        with pytest.raises(RuntimeError, match="curl failed"):
            base.download_curl("https://example.test/")
        assert len(calls) == 1

        calls = _fake_curl(monkeypatch, [(60, "curl: (60) SSL certificate problem")])
        with pytest.raises(base.CurlError):
            base.download_curl("https://example.test/")
        assert len(calls) == 1
        assert sleeps == []

    def test_subprocess_timeout_is_transient(self):
        assert base.is_transient_error(subprocess.TimeoutExpired(["curl"], 40))


# ---------------------------------------------------------------- 集中化 ----


class TestConfigCentralized:
    def test_default_local_sources_follow_config(self):
        expected = {c for c, s in cfg.SOURCES.items() if s.get("enabled") and s["execution"] == "local"}
        assert set(check_freshness.local_sources()) == expected
        assert set(local_update.local_sources()) == expected
        assert "twna" not in local_update.daily_local_sources()
        assert {"jct", "tnpa"} <= set(local_update.daily_local_sources())

    def test_switching_execution_in_config_updates_both_scripts(self, monkeypatch):
        monkeypatch.setitem(cfg.SOURCES["itri"], "execution", "local")

        assert "itri" in check_freshness.local_sources()
        assert check_freshness.source_max_age_days()["itri"] == check_freshness.DEFAULT_MAX_AGE_DAYS
        assert "itri" in local_update.daily_local_sources()
        assert "itri" in local_update.sources_to_rebuild(False, False)

        snap = {"sources": {c: {"last_success": "2026-12-19"} for c in ("jct", "tnpa", "twna")}}
        failures = check_freshness.evaluate(snap, NOW)
        assert [f.split(":", 1)[0] for f in failures] == ["itri"]

        today = "2026-12-20"
        fresh = {"sources": {c: {"last_success": today} for c in ("jct", "tnpa")}}
        assert not local_update.sources_fresh_today(fresh, today)
        fresh["sources"]["itri"] = {"last_success": today}
        assert local_update.sources_fresh_today(fresh, today)

    def test_disabling_a_local_source_removes_it_everywhere(self, monkeypatch):
        monkeypatch.setitem(cfg.SOURCES["tnpa"], "enabled", False)
        assert "tnpa" not in check_freshness.local_sources()
        assert "tnpa" not in local_update.sources_to_rebuild(False, False)

    def test_freshness_window_is_read_from_config(self, monkeypatch):
        monkeypatch.setitem(cfg.SOURCES["twna"], "freshness_max_age_days", 3)
        assert check_freshness.source_max_age_days()["twna"] == 3

    def test_no_hardcoded_local_source_tuple_left(self):
        assert not hasattr(local_update, "LOCAL_SOURCES")
        assert not hasattr(check_freshness, "LOCAL_SOURCES")


# ---------------------------------------------------------------- 趨勢紀錄 ----


def rec(date, source, state="ok", count=10):
    return {"date": date, "source": source, "status": state, "count": count}


def daily(source, start: dt.date, days: int, state="ok", count=10):
    return [rec((start + dt.timedelta(days=i)).isoformat(), source, state, count) for i in range(days)]


class TestHistoryRecord:
    def test_appends_and_overwrites_same_day_same_source(self):
        records = [rec("2026-12-20", "jct", "error", 0), rec("2026-12-20", "nuna", "ok", 5)]
        out = history.record(records, {"jct": {"status": "ok", "count": 12}}, TODAY)
        assert rec("2026-12-20", "jct", "ok", 12) in out
        assert rec("2026-12-20", "nuna", "ok", 5) in out
        assert len(out) == 2

    def test_prunes_records_beyond_retention(self):
        old = (TODAY - dt.timedelta(days=history.RETENTION_DAYS)).isoformat()
        recent = (TODAY - dt.timedelta(days=history.RETENTION_DAYS - 1)).isoformat()
        out = history.record([rec(old, "nuna"), rec(recent, "nuna")], {}, TODAY)
        assert [r["date"] for r in out] == [recent]

    def test_bounded_size_after_many_daily_runs(self):
        records: list[dict] = []
        start = dt.date(2026, 1, 1)
        for i in range(365):
            records = history.record(records, {"nuna": {"status": "ok", "count": 3}}, start + dt.timedelta(days=i))
        assert len(records) == history.RETENTION_DAYS

    def test_save_load_round_trip(self, tmp_path):
        path = tmp_path / "status-history.json"
        records = [rec("2026-12-19", "nuna"), rec("2026-12-20", "jct", "empty", 0)]
        history.save(records, path)
        assert history.load(path) == records
        assert json.loads(path.read_text(encoding="utf-8"))["records"] == records

    def test_load_missing_or_corrupt_is_empty(self, tmp_path):
        assert history.load(tmp_path / "missing.json") == []
        bad = tmp_path / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        assert history.load(bad) == []


# ---------------------------------------------------------------- 連續 empty ----


class TestEmptyStreak:
    def test_not_empty_now_is_zero(self):
        records = daily("psy", TODAY - dt.timedelta(days=20), 20, "empty", 0)
        assert history.empty_streak_days(records, "psy", "ok", "2026-12-20", TODAY) == 0

    def test_streak_starts_after_last_non_empty_record(self):
        records = daily("psy", dt.date(2026, 12, 1), 11, "ok") + daily("psy", dt.date(2026, 12, 12), 9, "empty", 0)
        # 12-12 起 empty，今天 12-20 → 含頭尾 9 天
        assert history.empty_streak_days(records, "psy", "empty", "2026-12-11", TODAY) == 9

    def test_error_day_breaks_the_empty_run(self):
        records = daily("psy", dt.date(2026, 12, 1), 10, "empty", 0) + [rec("2026-12-11", "psy", "error", 0)] \
            + daily("psy", dt.date(2026, 12, 12), 9, "empty", 0)
        assert history.empty_streak_days(records, "psy", "empty", "2026-08-01", TODAY) == 9

    def test_short_history_falls_back_to_last_success(self):
        records = daily("psy", dt.date(2026, 12, 18), 3, "empty", 0)
        # 歷史只有 3 天，但 last_success 停在 08-01：實際已 empty 數月，立刻抓出
        assert history.empty_streak_days(records, "psy", "empty", "2026-08-01", TODAY) == 141  # 08-02～12-20

    def test_never_succeeded_and_no_history_counts_from_today(self):
        assert history.empty_streak_days([], "psy", "empty", "", TODAY) == 1


class TestWatchdogEmptyAlert:
    @staticmethod
    def snap(extra: dict) -> dict:
        sources = {c: {"status": "ok", "last_success": "2026-12-19"} for c in ("jct", "tnpa", "twna")}
        sources.update(extra)
        return {"sources": sources}

    def test_cloud_source_empty_more_than_7_days_fails(self):
        snap = self.snap({"psy": {"status": "empty", "last_success": "2026-12-12"}})
        failures = check_freshness.evaluate(snap, NOW, [])
        assert [f.split(":", 1)[0] for f in failures] == ["psy"]
        assert "連續 7 天" not in failures[0] and "連續 8 天" in failures[0]

    def test_exactly_7_days_empty_is_not_yet_alert(self):
        snap = self.snap({"psy": {"status": "empty", "last_success": "2026-12-13"}})
        assert check_freshness.evaluate(snap, NOW, []) == []

    def test_history_shows_recent_ok_so_no_alert(self):
        snap = self.snap({"psy": {"status": "empty", "last_success": "2026-08-01"}})
        records = [rec("2026-12-15", "psy", "ok", 2)] + daily("psy", dt.date(2026, 12, 16), 5, "empty", 0)
        # 有 ok 紀錄的話 last_success 也會是 12-15；這裡刻意不一致，驗證歷史中斷點優先
        assert check_freshness.evaluate(snap, NOW, records) == []

    def test_disabled_source_is_not_alerted(self, monkeypatch):
        monkeypatch.setitem(cfg.SOURCES["psy"], "enabled", False)
        snap = self.snap({"psy": {"status": "empty", "last_success": "2026-08-01"}})
        assert check_freshness.evaluate(snap, NOW, []) == []

    def test_local_sources_reported_once_by_freshness_only(self):
        snap = self.snap({"jct": {"status": "empty", "last_success": "2026-12-01"}})
        failures = check_freshness.evaluate(snap, NOW, [])
        assert len([f for f in failures if f.startswith("jct:")]) == 1

    def test_cli_reads_history_file_and_exits_one(self, tmp_path, capsys):
        status_path = tmp_path / "status.json"
        status_path.write_text(json.dumps(self.snap({"tnma": {"status": "empty", "last_success": ""}})),
                               encoding="utf-8")
        history_path = tmp_path / "status-history.json"
        history.save(daily("tnma", dt.date(2026, 12, 1), 20, "empty", 0), history_path)

        assert check_freshness.main([], now=NOW, status_path=status_path, history_path=history_path) == 1
        assert capsys.readouterr().out.startswith("tnma: 已連續 20 天")


# ---------------------------------------------------------------- 筆數驟降 ----


class TestCountDrop:
    BASE = daily("nuna", TODAY - dt.timedelta(days=10), 10, "ok", 20)

    def test_drop_to_zero_is_annotated(self):
        out = history.annotate_drops({"nuna": {"status": "empty", "count": 0, "message": "抓取成功但 0 筆"}},
                                     self.BASE, TODAY)
        assert out["nuna"]["status"] == "empty"
        assert out["nuna"]["message"].startswith(history.DROP_TAG)
        assert "歸零" in out["nuna"]["message"] and "抓取成功但 0 筆" in out["nuna"]["message"]

    def test_drop_of_80_percent_is_annotated_but_stays_ok(self):
        out = history.annotate_drops({"nuna": {"status": "ok", "count": 4, "message": ""}}, self.BASE, TODAY)
        assert out["nuna"]["status"] == "ok"
        assert "掉 80%" in out["nuna"]["message"]

    def test_smaller_drop_is_not_annotated(self):
        out = history.annotate_drops({"nuna": {"status": "ok", "count": 5, "message": ""}}, self.BASE, TODAY)
        assert out["nuna"]["message"] == ""

    def test_insufficient_samples_no_judgement(self):
        few = self.BASE[: history.BASELINE_MIN_SAMPLES - 1]
        out = history.annotate_drops({"nuna": {"status": "empty", "count": 0, "message": ""}}, few, TODAY)
        assert out["nuna"]["message"] == ""

    def test_baseline_ignores_errors_today_and_old_records(self):
        records = (
            daily("nuna", TODAY - dt.timedelta(days=60), 20, "ok", 100)  # 超過 30 天
            + daily("nuna", TODAY - dt.timedelta(days=10), 10, "error", 0)
            + daily("nuna", TODAY - dt.timedelta(days=5), 5, "ok", 10)
            + [rec(TODAY.isoformat(), "nuna", "ok", 999)]
        )
        assert history.baseline_median(records, "nuna", TODAY) == 10

    def test_error_outcome_untouched(self):
        oc = {"nuna": {"status": "error", "count": 0, "message": "Timeout"}}
        assert history.annotate_drops(oc, self.BASE, TODAY) == oc


class TestAttentionReport:
    def test_all_ok_no_report(self):
        snap = {"overall": "ok", "sources": {"nuna": {"status": "ok", "count": 3, "message": ""}}}
        assert status.attention_report(snap) == ""

    def test_partial_lists_non_ok_sources(self):
        snap = {"overall": "partial", "generated": "x", "sources": {
            "nuna": {"status": "ok", "count": 3, "message": ""},
            "psy": {"status": "empty", "count": 0, "last_success": "2026-08-01", "message": "0 筆"},
        }}
        report = status.attention_report(snap)
        assert "overall=partial" in report
        assert "`psy`" in report and "`nuna`" not in report

    def test_ok_with_count_drop_is_reported(self):
        snap = {"overall": "ok", "sources": {
            "nuna": {"status": "ok", "count": 2, "message": f"{history.DROP_TAG}：本次 2 筆"},
        }}
        assert "`nuna`" in status.attention_report(snap)

    def test_cli_attention_always_exits_zero(self):
        result = subprocess.run([sys.executable, "scripts/status.py", "--attention"],
                                cwd=update.ROOT, capture_output=True, text=True)
        assert result.returncode == 0


# ---------------------------------------------------------------- update.py 串接 ----


def test_update_writes_history_and_annotates_drop(monkeypatch, tmp_path):
    today = dt.date.today()
    hist_path = tmp_path / "status-history.json"
    history.save(daily("nuna", today - dt.timedelta(days=10), 10, "ok", 20), hist_path)

    monkeypatch.setattr(history, "HISTORY_PATH", hist_path)
    monkeypatch.setattr(status, "STATUS_PATH", tmp_path / "status.json")
    monkeypatch.setattr(update, "EVENTS_PATH", tmp_path / "events.json")
    monkeypatch.setattr(update.build, "main", lambda: None)
    monkeypatch.setattr(update, "run_all", lambda only=None, profile=None: (
        [], {"nuna": {"status": "empty", "count": 0, "message": "抓取成功但 0 筆"},
             "demo": {"status": "ok", "count": 1, "message": ""}}))
    monkeypatch.setattr(sys, "argv", ["update.py", "--sources", "nuna,demo"])

    update.main()

    records = history.load(hist_path)
    assert rec(today.isoformat(), "nuna", "empty", 0) in records
    assert all(r["source"] != "demo" for r in records)  # 停用來源不入紀錄
    assert len(records) == 11
    snap = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert snap["sources"]["nuna"]["message"].startswith(history.DROP_TAG)
