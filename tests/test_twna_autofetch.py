"""twna 本機自動抓取（2026-12-03 設計文件 §14、優化方案 P0）；全部離線。

base.download 一律 monkeypatch 成讀 fixture 或丟例外，測試不對 twna 站發出任何請求。
fixture tests/fixtures/twna_saved_page.html 是 2026-07-10 偵察期快取頁裁剪；live 頁是否同構
須在 Mac 上首次實跑確認，這裡只驗證程式邏輯。
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from config import site as cfg
from scripts import local_update, normalize, status
from scripts.sources import base, run_all, select_source_codes, twna

FIXTURE = Path(__file__).parent / "fixtures" / "twna_saved_page.html"
NOW = dt.datetime(2026, 12, 6, 16, 0, tzinfo=dt.timezone(dt.timedelta(hours=8)))
PREV_LAST_SUCCESS = "2026-11-29"

EMPTY_GRID_PAGE = (
    '<html><body><table id="ctl00_ContentPlaceHolder1_GridView1">'
    "<tr><th>辦理日期</th><th>活動名稱</th><th>活動場地</th></tr>"
    "</table></body></html>"
)


@pytest.fixture(autouse=True)
def _local_auto_env(monkeypatch):
    """預設模擬 Mac 本機自動模式：無 TWNA_FETCH_MODE、非 GitHub Actions。"""
    monkeypatch.delenv(twna.FETCH_MODE_ENV, raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)


@pytest.fixture
def downloads(monkeypatch):
    """記錄 download 呼叫；回應由各測試指定（str 回傳 HTML、Exception 則 raise）。"""
    calls: list[str] = []
    response: dict = {"value": FIXTURE.read_text(encoding="utf-8")}

    def fake_download(url: str) -> str:
        calls.append(url)
        if isinstance(response["value"], Exception):
            raise response["value"]
        return response["value"]

    monkeypatch.setattr(base, "download", fake_download)
    return calls, response


def _prev_status() -> dict:
    return {
        "sources": {
            "twna": {"status": "ok", "count": 40, "last_success": PREV_LAST_SUCCESS, "message": ""},
        }
    }


def _run_twna_pipeline(previous_events: list[dict]):
    """模擬 update.py 對 twna 單一來源的資料流：run_all → normalize → finalize → merge → compute。"""
    fresh_raw, outcomes = run_all(only=["twna"])
    fresh = [n for n in (normalize.normalize_event(ev) for ev in fresh_raw) if n is not None]
    outcomes = status.finalize_outcomes(outcomes, {"twna": len(fresh)} if fresh else {})
    merged = normalize.merge(previous_events, fresh)
    snapshot = status.compute(outcomes, _prev_status(), now=NOW)
    return fresh, merged, snapshot["sources"]["twna"]


class TestFetchSuccess:
    def test_fetch_downloads_list_url_once_and_reuses_saved_page_parser(self, downloads):
        calls, _ = downloads
        events = twna.fetch()

        assert calls == [twna.LIST_URL]
        assert events == twna.parse_saved_page(FIXTURE.read_text(encoding="utf-8"))
        assert len(events) > 0
        assert all(ev["url"] == twna.LIST_URL for ev in events)

    def test_successful_fetch_marks_ok_and_refreshes_last_success(self, downloads):
        fresh, _, src_status = _run_twna_pipeline([])

        assert src_status["status"] == "ok"
        assert src_status["count"] == len(fresh) > 0
        assert src_status["last_success"] == NOW.date().isoformat()

    def test_auto_mode_does_not_read_manual_json(self, downloads, monkeypatch, tmp_path):
        # 自動模式不依賴 manual_twna.json：檔案不存在也照樣成功
        monkeypatch.setattr(twna, "DATA_PATH", tmp_path / "missing.json")
        assert len(twna.fetch()) > 0


class TestFetchEmpty:
    def test_empty_grid_returns_no_events_and_marks_empty(self, downloads):
        _, response = downloads
        response["value"] = EMPTY_GRID_PAGE

        assert twna.fetch() == []
        _, _, src_status = _run_twna_pipeline([])
        assert src_status["status"] == "empty"
        assert src_status["count"] == 0
        assert src_status["last_success"] == PREV_LAST_SUCCESS  # 0 筆不刷新

    def test_missing_grid_is_empty_but_logged(self, downloads, capsys):
        _, response = downloads
        response["value"] = "<html><body><p>系統維護中</p></body></html>"

        assert twna.fetch() == []
        assert "找不到 GridView" in capsys.readouterr().err


class TestFetchFailure:
    def test_download_error_marks_error_and_keeps_old_data(self, downloads):
        _, response = downloads
        response["value"] = ConnectionError("HTTPS 連線逾時")
        old_event = normalize.normalize_event(
            dict(
                base.make_event(date="2026-12-20", title="既有 twna 課程", url=twna.LIST_URL),
                src="twna",
            )
        )

        fresh, merged, src_status = _run_twna_pipeline([old_event])

        assert fresh == []
        assert merged == [old_event]  # 舊資料原樣保留
        assert src_status["status"] == "error"
        assert "ConnectionError" in src_status["message"]
        assert src_status["last_success"] == PREV_LAST_SUCCESS  # 失敗不刷新

    def test_download_error_propagates_from_fetch(self, downloads):
        _, response = downloads
        response["value"] = RuntimeError("HTTP 503")
        with pytest.raises(RuntimeError, match="503"):
            twna.fetch()


class TestCloudRefusal:
    def test_github_actions_env_refuses_without_network_request(self, downloads, monkeypatch):
        calls, _ = downloads
        monkeypatch.setenv("GITHUB_ACTIONS", "true")

        with pytest.raises(twna.CloudFetchRefused):
            twna.fetch()
        assert calls == []

    def test_cloud_refusal_is_error_outcome_and_keeps_last_success(self, downloads, monkeypatch):
        calls, _ = downloads
        monkeypatch.setenv("GITHUB_ACTIONS", "true")

        _, _, src_status = _run_twna_pipeline([])

        assert calls == []
        assert src_status["status"] == "error"
        assert "CloudFetchRefused" in src_status["message"]
        assert src_status["last_success"] == PREV_LAST_SUCCESS

    def test_cloud_profile_never_selects_twna(self):
        assert "twna" not in select_source_codes(profile="cloud")


class TestFetchModes:
    def test_manual_mode_reads_json_without_network(self, downloads, monkeypatch, tmp_path):
        calls, _ = downloads
        data_path = tmp_path / "manual_twna.json"
        data_path.write_text(
            '{"events": [{"date": "2026-12-20", "title": "備援匯入課程", "url": "https://example.org/"}]}',
            encoding="utf-8",
        )
        monkeypatch.setattr(twna, "DATA_PATH", data_path)
        monkeypatch.setenv(twna.FETCH_MODE_ENV, "manual")

        events = twna.fetch()

        assert calls == []
        assert [ev["title"] for ev in events] == ["備援匯入課程"]

    def test_unknown_mode_raises(self, downloads, monkeypatch):
        calls, _ = downloads
        monkeypatch.setenv(twna.FETCH_MODE_ENV, "proxy")
        with pytest.raises(ValueError, match="TWNA_FETCH_MODE"):
            twna.fetch()
        assert calls == []


class TestConfig:
    def test_twna_execution_is_local(self):
        assert cfg.SOURCES["twna"]["execution"] == "local"
        assert cfg.SOURCES["twna"]["enabled"] is True

    def test_local_profile_selects_twna_with_jct_and_tnpa(self):
        assert {"jct", "tnpa", "twna"} <= set(select_source_codes(profile="local"))

    def test_no_source_left_in_manual_execution(self):
        assert select_source_codes(profile="manual") == []

    def test_watchdog_covers_twna_via_last_success(self):
        from scripts import check_freshness

        assert "twna" in check_freshness.local_sources()
        assert check_freshness.source_max_age_days()["twna"] == 8


class TestLocalUpdateWiring:
    TODAY = dt.date(2026, 12, 6)

    @staticmethod
    def snap(last_success):
        return {"sources": {"twna": {"last_success": last_success}}}

    def test_twna_due_after_interval(self):
        assert local_update.twna_fetch_due(self.snap("2026-11-29"), self.TODAY) is True

    def test_twna_not_due_within_interval(self):
        assert local_update.twna_fetch_due(self.snap("2026-11-30"), self.TODAY) is False
        assert local_update.twna_fetch_due(self.snap("2026-12-06"), self.TODAY) is False

    def test_twna_due_when_missing_invalid_or_future(self):
        assert local_update.twna_fetch_due({}, self.TODAY) is True
        assert local_update.twna_fetch_due(self.snap(""), self.TODAY) is True
        assert local_update.twna_fetch_due(self.snap("bad"), self.TODAY) is True
        assert local_update.twna_fetch_due(self.snap("2026-12-07"), self.TODAY) is True

    def test_due_twna_is_fetched_even_when_jct_tnpa_fresh(self):
        assert local_update.sources_to_rebuild(True, False, True) == ["twna"]
        assert local_update.sources_to_rebuild(False, False, True) == ["jct", "tnpa", "twna"]

    def test_backup_import_switches_to_manual_mode(self):
        assert local_update.twna_fetch_mode(True) == "manual"
        assert local_update.twna_fetch_mode(False) == "auto"
