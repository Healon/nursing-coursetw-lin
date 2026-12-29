"""P2 離線測試：0 筆來源 parser 改寫（critical／psy／tnma／hospice）、parser 附註進 status、
critical 截斷可見化、live smoke test 判定邏輯、update.yml 同日護欄、changedetection 監測設定。
全部離線：網路一律以 monkeypatch 假的 base.download／download_curl 取代。
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import site as cfg
from scripts import dispatch_guard, smoke_test, status
from scripts.sources import EMPTY_UNCONFIRMED_MESSAGE, base, critical, hospice, psy, run_all, tnma

FIXTURES = ROOT / "tests" / "fixtures"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _clean_notes():
    base.reset_notes()
    yield
    base.reset_notes()


# ---------------------------------------------------------------- critical


class TestCriticalP2:
    def test_live_empty_fixture_has_structure_and_no_candidates(self):
        html = _fixture("critical_list_empty.html")
        assert critical.has_list_structure(html)
        assert critical.parse_list(html) == []

    def test_fetch_confirms_empty_when_structure_present(self, monkeypatch):
        monkeypatch.setattr(base, "download", lambda url: _fixture("critical_list_empty.html"))
        assert critical.fetch() == []
        notes = base.drain_notes()
        assert base.is_confirmed_empty(notes)

    def test_fetch_raises_structure_error_when_anchors_missing(self, monkeypatch):
        monkeypatch.setattr(base, "download", lambda url: "<html><body><p>維護中</p></body></html>")
        with pytest.raises(base.SourceStructureError):
            critical.fetch()

    def test_truncation_writes_dropped_count_note(self, monkeypatch):
        monkeypatch.setattr(critical, "MAX_DETAIL_PAGES", 2)
        cands = [{"id": str(i), "title": f"課程標題第{i}場", "url": f"u{i}"} for i in range(5)]
        assert len(critical.select_candidates(cands)) == 2
        notes = base.drain_notes()
        assert any("捨棄 3 筆" in n and "前 2 筆" in n for n in notes)

    def test_no_truncation_note_within_limit(self):
        critical.select_candidates([{"id": "1", "title": "課程標題第一場", "url": "u"}])
        assert base.drain_notes() == []

    def test_truncation_reaches_status_message_via_registry(self, monkeypatch):
        # 列表有 MAX+2 筆候選，詳情頁都用真實 fixture：status message 必須寫出捨棄筆數（P2-4）
        cards = "".join(
            f'<a href="https://www.taccn.org.tw/activity/detail/{900 + i}?category_id=2">急重症護理研習會第{i}場</a>'
            for i in range(critical.MAX_DETAIL_PAGES + 2)
        )
        list_html = f'<html><body><div class="actlist-news">{cards}</div></body></html>'
        detail_html = _fixture("critical_detail.html")
        monkeypatch.setattr(base, "download", lambda url: list_html if "list" in url else detail_html)
        _, outcomes = run_all(["critical"])
        final = status.finalize_outcomes(outcomes, {"critical": critical.MAX_DETAIL_PAGES})
        assert final["critical"]["status"] == "ok"
        assert final["critical"]["count"] == critical.MAX_DETAIL_PAGES
        assert "捨棄 2 筆" in final["critical"]["message"]


# ---------------------------------------------------------------- hospice


class TestHospiceP2:
    def test_live_empty_fixture_is_confirmed_empty(self):
        html = _fixture("hospice_list_empty.html")
        info = hospice.inspect_page(html)
        assert info == {"has_table": True, "no_data_row": True, "total_num": 0}
        assert hospice.evaluate(html) == []
        assert base.is_confirmed_empty(base.drain_notes())

    def test_no_data_row_is_skipped_silently(self, capsys):
        assert hospice.parse(_fixture("hospice_list_empty.html")) == []
        assert "缺日期或名稱欄" not in capsys.readouterr().err

    def test_missing_table_raises_structure_error(self):
        with pytest.raises(base.SourceStructureError):
            hospice.evaluate("<html><body><div>找不到頁面</div></body></html>")

    def test_total_num_larger_than_parsed_rows_is_noted(self):
        html = _fixture("hospice_list.html").replace("var totalNum = 5;", "var totalNum = 13;")
        events = hospice.evaluate(html)
        assert len(events) == 5
        notes = base.drain_notes()
        assert any("共 13 筆" in n and "5 筆" in n for n in notes)
        assert not base.is_confirmed_empty(notes)

    def test_original_fixture_unchanged_behaviour(self):
        events = hospice.evaluate(_fixture("hospice_list.html"))
        assert len(events) == 5
        assert base.drain_notes() == []


# ---------------------------------------------------------------- tnma


_TNMA_REORDERED = """<html><body><table>
<tr><th>活動日期</th><th>序號</th><th>活動名稱</th><th>報名截止日</th><th>活動地點</th><th>簡章</th></tr>
<tr><td>2027/1/15 09:00-16:00</td><td>A-001</td><td>護理主管領導力工作坊</td><td>2027/1/5</td>
<td>北區-臺大醫院 註：線上匯款</td><td><a href="/manager/upload/abc.pdf">簡章</a></td></tr>
<tr><td>2027/2/3～2027/2/4</td><td></td><td>視訊-護理品質指標研習</td><td>2027/1/20</td><td>線上</td><td></td></tr>
</table></body></html>"""


class TestTnmaP2:
    def test_header_driven_columns_survive_reorder_and_new_code_format(self):
        events = tnma.parse(_TNMA_REORDERED)
        assert [e["date"] for e in events] == ["2027-01-15", "2027-02-03"]
        first, second = events
        assert first["title"] == "護理主管領導力工作坊"
        assert first["location"] == "北區-臺大醫院"  # 「註：」備註截掉
        assert first["url"] == "https://www.tnma100.org.tw/manager/upload/abc.pdf"
        assert first["online"] is False
        assert second["url"] == tnma.URL and second["online"] is True

    def test_missing_header_raises_structure_error(self):
        with pytest.raises(base.SourceStructureError):
            tnma.evaluate("<html><body><table><tr><td>公告</td></tr></table></body></html>")

    def test_header_without_rows_is_confirmed_empty(self):
        html = "<table><tr><td>編號</td><td>活動名稱</td><td>辦理日期</td><td>活動地點</td></tr></table>"
        assert tnma.evaluate(html) == []
        assert base.is_confirmed_empty(base.drain_notes())

    def test_lxml_handles_unclosed_td_fixture(self):
        info = tnma.inspect_page(_fixture("tnma_list.html"))
        assert info["has_header"]
        assert info["columns"]["title"] == 1 and info["columns"]["date"] == 2


# ---------------------------------------------------------------- psy


class TestPsyP2:
    def test_entries_without_seminar_are_confirmed_empty(self):
        # 把兩則研習公告的標題文字改成一般公告：公告連結還在（結構正常），只是沒有研習
        html = _fixture("psy_list.html").replace("【本會研習會訊息】", "【公告】").replace("研習會", "說明會")
        assert psy.evaluate(html) == []
        notes = base.drain_notes()
        assert base.is_confirmed_empty(notes)
        assert any("10 則" in n for n in notes)

    def test_no_news_entries_raises_structure_error(self):
        with pytest.raises(base.SourceStructureError):
            psy.evaluate("<html><body><p>系統維護中</p></body></html>")

    def test_seminar_keyword_variants(self):
        html = (
            '<a href="news1.aspx?entry=1">115年12月20日精神護理研討會</a>'
            '<a href="news1.aspx?entry=2">116年1月8日 個案管理工作坊</a>'
            '<a href="news1.aspx?entry=3">115年12月1日理監事會議紀錄</a>'
        )
        events = psy.evaluate(html)
        assert [e["date"] for e in events] == ["2026-12-20", "2027-01-08"]

    def test_original_fixture_still_two_events(self):
        assert len(psy.evaluate(_fixture("psy_list.html"))) == 2


# ---------------------------------------------------------------- registry / status


class TestNotesInStatus:
    def test_confirmed_empty_replaces_generic_message(self, monkeypatch):
        monkeypatch.setattr(base, "download_curl", lambda url: _fixture("hospice_list_empty.html"))
        _, outcomes = run_all(["hospice"])
        final = status.finalize_outcomes(outcomes, {})
        assert final["hospice"]["status"] == "empty"
        assert EMPTY_UNCONFIRMED_MESSAGE not in final["hospice"]["message"]
        assert final["hospice"]["message"].startswith(base.CONFIRMED_EMPTY_TAG)

    def test_structure_error_becomes_error_status(self, monkeypatch):
        monkeypatch.setattr(base, "download", lambda url: "<html><body></body></html>")
        _, outcomes = run_all(["critical"])
        assert outcomes["critical"]["status"] == "error"
        assert "SourceStructureError" in outcomes["critical"]["message"]

    def test_finalize_joins_notes_and_drops_notes_key(self):
        outcomes = {
            "a": {"status": "ok", "count": 3, "message": "", "notes": ["截斷 1 筆"]},
            "b": {"status": "error", "count": 0, "message": "Boom", "notes": ["附註"]},
            "c": {"status": "empty", "count": 0, "message": "", "notes": []},
        }
        final = status.finalize_outcomes(outcomes, {"a": 2})
        assert final["a"]["message"] == "抓取 3 筆，2 筆通過驗證（1 筆格式不符已丟棄）；截斷 1 筆"
        assert final["b"]["message"] == "Boom；附註" and "notes" not in final["b"]
        assert final["c"]["message"] == ""

    def test_notes_do_not_leak_between_sources(self, monkeypatch):
        base.note("上一個來源的附註")
        _, outcomes = run_all(["demo"])
        assert outcomes["demo"]["notes"] == []


# ---------------------------------------------------------------- smoke test


class TestSmokeTest:
    def test_classify_states(self):
        ok_event = base.make_event(date="2027-01-01", title="護理研習", url="https://e.org/1")
        assert smoke_test.classify("x", lambda: [ok_event])["state"] == "ok"

        def confirmed():
            base.confirm_empty("沒課")
            return []

        r = smoke_test.classify("x", confirmed)
        assert r["state"] == "empty_confirmed" and not r["fixture_stale"]
        r = smoke_test.classify("x", lambda: [])
        assert r["state"] == "empty_unconfirmed" and r["fixture_stale"]
        assert "tests/fixtures/x_*.html" in r["hint"] and "fixture 過期" in r["hint"]

        def structure():
            raise base.SourceStructureError("錨點不見")

        assert smoke_test.classify("x", structure)["fixture_stale"]

        def network():
            raise TimeoutError("timed out")

        r = smoke_test.classify("x", network)
        assert r["state"] == "fetch_error" and not r["fixture_stale"]
        bad = dict(ok_event, date="not-a-date")
        assert smoke_test.classify("x", lambda: [bad])["state"] == "invalid"

    def test_exit_code_and_render(self):
        ok = smoke_test._result("a", "ok", 3, 3, "")
        net = smoke_test._result("b", "fetch_error", 0, 0, "Timeout")
        stale = smoke_test._result("c", "structure_error", 0, 0, "x|y")
        assert smoke_test.exit_code([ok, net]) == 0
        assert smoke_test.exit_code([ok, net], strict=True) == 1
        assert smoke_test.exit_code([ok, stale]) == 1
        text = smoke_test.render([ok, stale])
        assert "fixture 過期：c" in text and "x／y" in text

    def test_cloud_guard_blocks_local_sources_in_actions(self):
        assert smoke_test.check_cloud_guard(["nuna", "jct", "twna"], in_actions=True) == ["jct", "twna"]
        assert smoke_test.check_cloud_guard(["jct"], in_actions=False) == []

    def test_main_refuses_local_sources_in_actions(self, monkeypatch):
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
        with pytest.raises(SystemExit):
            smoke_test.main(["--sources", "tnpa"])

    def test_main_is_read_only_and_writes_step_summary(self, monkeypatch, tmp_path):
        monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
        summary = tmp_path / "summary.md"
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
        monkeypatch.setattr(base, "download_curl", lambda url: _fixture("hospice_list_empty.html"))
        monkeypatch.setattr(base, "download", lambda url: _fixture("psy_list.html"))
        data_files = sorted((ROOT / "data").glob("*.json"))
        before = {p: p.stat().st_mtime_ns for p in data_files}
        code = smoke_test.main(["--sources", "hospice,psy"])
        assert code == 0
        assert {p: p.stat().st_mtime_ns for p in data_files} == before
        assert "結構正常無資料" in summary.read_text(encoding="utf-8")


# ---------------------------------------------------------------- dispatch guard


class TestDispatchGuard:
    TODAY = dt.date(2026, 12, 3)
    CLOUD = ["nuna", "critical"]

    def _records(self, *codes, day="2026-12-03"):
        return [{"date": day, "source": c, "status": "ok", "count": 1} for c in codes]

    def test_manual_dispatch_always_runs(self):
        run, _ = dispatch_guard.decide("workflow_dispatch", "", self._records(*self.CLOUD), self.CLOUD, self.TODAY)
        assert run

    def test_changedetection_skips_when_already_updated_today(self):
        run, reason = dispatch_guard.decide(
            "workflow_dispatch", "changedetection", self._records(*self.CLOUD), self.CLOUD, self.TODAY
        )
        assert not run and "每天最多一次" in reason

    def test_schedule_skips_after_changedetection_run_today(self):
        assert not dispatch_guard.decide("schedule", "", self._records(*self.CLOUD), self.CLOUD, self.TODAY)[0]

    def test_runs_when_not_all_cloud_sources_ran_today(self):
        records = self._records("nuna") + self._records("critical", day="2026-12-02")
        assert dispatch_guard.decide("schedule", "", records, self.CLOUD, self.TODAY)[0]
        assert dispatch_guard.decide("workflow_dispatch", "changedetection", [], self.CLOUD, self.TODAY)[0]

    def test_main_prints_github_output_line(self, capsys):
        assert dispatch_guard.main(["--event", "workflow_dispatch"]) == 0
        assert capsys.readouterr().out.strip() == "run=true"


# ---------------------------------------------------------------- changedetection 設定


def _load_provision():
    path = ROOT / "deploy" / "changedetection" / "provision.py"
    spec = importlib.util.spec_from_file_location("cdio_provision", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestChangedetectionConfig:
    def test_watches_cover_eleven_enabled_sources_except_twna(self):
        spec = json.loads((ROOT / "deploy" / "changedetection" / "watches.json").read_text(encoding="utf-8"))
        watches = spec["watches"]
        assert len(watches) == 11
        enabled = {c for c, s in cfg.SOURCES.items() if s.get("enabled")}
        assert {w["source"] for w in watches} == enabled - {"twna"}
        for w in watches:
            assert w["url"] == cfg.SOURCES[w["source"]]["url"]
            expected = "cloud" if cfg.SOURCES[w["source"]]["execution"] == "cloud" else "local"
            assert w["group"] == expected
            assert w["include_filters"]
        assert spec["check_interval_hours"] >= 24  # 禮貌：每天最多一次

    def test_payload_cloud_dispatches_and_local_does_not(self):
        prov = _load_provision()
        cloud = prov.build_payload(
            {"source": "nuna", "group": "cloud", "url": "https://x", "include_filters": ["table"]},
            hours=24, repo="o/r", token="tok123", ref="main",
        )
        assert cloud["headers"]["User-Agent"] == cfg.SCRAPE["user_agent"]
        assert cloud["fetch_backend"] == "html_requests"
        url = cloud["notification_urls"][0]
        assert url.startswith("posts://api.github.com/repos/o/r/actions/workflows/update.yml/dispatches?")
        assert "+Authorization=Bearer%20tok123" in url
        body = json.loads(cloud["notification_body"].replace("{{watch_url}}", "https://x"))
        assert body == {"ref": "main", "inputs": {"trigger": "changedetection", "changed_url": "https://x"}}
        assert cloud["notification_format"] == "text"
        local = prov.build_payload(
            {"source": "jct", "group": "local", "url": "https://y"}, hours=24, repo="o/r", token="t", ref="main"
        )
        assert local["notification_urls"] == []

    def test_redact_hides_token(self):
        prov = _load_provision()
        p = prov.build_payload(
            {"source": "nuna", "group": "cloud", "url": "https://x"}, hours=24, repo="o/r", token="secret-tok", ref="main"
        )
        assert "secret-tok" not in json.dumps(prov.redact(p, "secret-tok"))

    def test_update_workflow_accepts_changedetection_inputs(self):
        text = (ROOT / ".github" / "workflows" / "update.yml").read_text(encoding="utf-8")
        assert "trigger:" in text and "changed_url:" in text
        assert "scripts/dispatch_guard.py" in text
        assert "concurrency:" in text
