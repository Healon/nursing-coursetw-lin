"""Purpose: critical（台灣急重症護理學會 TACCN）來源 parser —— 活動列表頁＋詳情頁二段式。
Input:  base.download() 取得的列表頁與各詳情頁 HTML（皆公開免登入）。
Output: fetch() -> list[dict]；parse_list()／parse_detail() 為純函式，
        供 tests/fixtures/critical_list.html 與 critical_detail.html 離線測試使用。

頁面結構（2026-07-10 實測）：
- 列表頁 https://www.taccn.org.tw/activity/list/2：每筆活動為一個
  <a href="https://www.taccn.org.tw/activity/detail/<id>?category_id=2">標題</a>，
  但只列出「日期＋標題」，沒有積分，需進入詳情頁才有。
- 詳情頁 https://www.taccn.org.tw/activity/detail/<id>：頁首有結構化資訊區塊，
  依序為「時間 YYYY-MM-DD」「地點 ...」「費用 ...」「對象 ...」
  「護理人員積分 X.0」「專科護理師積分 Y.0」，日期已是西元 YYYY-MM-DD（非民國），
  故不需 ROC 轉換。標題採用列表頁的錨點文字（詳情頁標題會與課程簡介文字混在一起，
  不易乾淨切出），url 採用不含 query string 的正規化網址（實測可直接存取）。

2026-12-03 P2 診斷與改寫（live 偵察 1 次）：自 2026-11-20 起長期 0 筆的原因是「真的沒課」——
列表頁仍為伺服器渲染、版型未變，月曆表格 table.act_month 與「報名中活動」容器 div.actlist-news
都在，但 12 月月曆沒有任何活動、報名中活動容器是空的。parser 改用 Scrapling（lxml）解析，
並加結構錨點檢查：
- 錨點（月曆表格或報名中活動容器）都在但沒有活動連結 → base.confirm_empty()，status 為
  empty 且 message 註明「結構正常無資料」，不再誤報「可能改版」。
- 錨點都不在 → raise base.SourceStructureError（status=error），改版不再被靜默成 0 筆。
- 超過 MAX_DETAIL_PAGES 的候選被捨棄時以 base.note() 寫進 status.json 的 message（P2-4）。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.sources import base

LIST_URL = "https://www.taccn.org.tw/activity/list/2"
DETAIL_URL_TMPL = "https://www.taccn.org.tw/activity/detail/{id}"

# 詳情頁最多抓取頁數（禮貌上限，見任務規格）
MAX_DETAIL_PAGES = 12

# 列表頁結構錨點：月曆表格、報名中活動容器（2026-12-03 live）、活動卡片容器（2026-07-10 fixture）
_STRUCTURE_ANCHORS = ("table.act_month", "div.actlist-news", "div.act-list", "div.actlistbox")
_DETAIL_ID_RE = re.compile(r"/activity/detail/(\d+)")
_DATE_RE = re.compile(r"時間\s*(\d{4}-\d{2}-\d{2})")
_LOCATION_RE = re.compile(r"地點\s*(.+?)\s*費用")
_NURSE_CREDIT_RE = re.compile(r"護理人員積分\s*([\d.]+)")
_NP_CREDIT_RE = re.compile(r"專科護理師積分\s*([\d.]+)")
_ONLINE_RE = re.compile(r"線上|直播|視訊|遠距|webinar", re.IGNORECASE)


def _is_online(text: str) -> bool:
    """依標題＋地點文字關鍵字判斷是否為線上／視訊活動（純字面判斷，非語意理解）。"""
    return bool(_ONLINE_RE.search(text))


def has_list_structure(html: str) -> bool:
    """列表頁的結構錨點（月曆表格或報名中活動容器）是否存在；純函式。"""
    page = base.selector(html, LIST_URL)
    return any(page.css(sel) for sel in _STRUCTURE_ANCHORS)


def parse_list(html: str) -> list[dict]:
    """從活動列表頁解析候選活動的 (id, title, url)；純函式、不連網。

    只認得含 /activity/detail/<id> 的連結；標題長度 < 6 的一律濾掉
    （濾掉導覽列／麵包屑等短詞連結，例如「更多」）。同一 id 若有多個連結
    （版面重複渲染同一張卡片，或月曆格與報名中列表各一個），只保留第一次出現的標題。
    """
    page = base.selector(html, LIST_URL)
    seen: dict[str, dict] = {}
    for a in page.css('a[href*="/activity/detail/"]'):
        m = _DETAIL_ID_RE.search(str(a.attrib.get("href", "")))
        if not m:
            continue
        aid = m.group(1)
        if aid in seen:
            continue
        title = base.node_text(a)
        if len(title) < 6:
            continue
        seen[aid] = {"id": aid, "title": title, "url": DETAIL_URL_TMPL.format(id=aid)}
    return list(seen.values())


def parse_detail(html: str) -> dict | None:
    """從活動詳情頁解析 (date, location, credits)；純函式、不連網。

    找不到日期視為此頁無法使用（例如頁面結構改版或活動已下架），回傳 None，
    由呼叫端（fetch）決定如何處理，不在此拋例外中斷整體抓取。
    """
    page = base.selector(html, LIST_URL)
    body = page.css("body")
    body_text = base.node_text(body[0] if body else page)

    date_m = _DATE_RE.search(body_text)
    if not date_m:
        return None

    loc_m = _LOCATION_RE.search(body_text)
    location = loc_m.group(1).strip() if loc_m else ""

    credits: dict[str, float] = {}
    nurse_m = _NURSE_CREDIT_RE.search(body_text)
    if nurse_m and float(nurse_m.group(1)) > 0:
        credits["pro"] = float(nurse_m.group(1))
    np_m = _NP_CREDIT_RE.search(body_text)
    if np_m and float(np_m.group(1)) > 0:
        credits["np"] = float(np_m.group(1))

    return {"date": date_m.group(1), "location": location, "credits": credits}


def select_candidates(all_candidates: list[dict]) -> list[dict]:
    """套用詳情頁禮貌上限；有捨棄時用 base.note() 寫進 status message（不可只印 stderr）。"""
    candidates = all_candidates[:MAX_DETAIL_PAGES]
    dropped = len(all_candidates) - len(candidates)
    if dropped > 0:
        msg = (
            f"列表 {len(all_candidates)} 筆，禮貌上限只取前 {MAX_DETAIL_PAGES} 筆詳情頁，"
            f"捨棄 {dropped} 筆"
        )
        print(f"[critical] {msg}", file=sys.stderr)
        base.note(msg)
    return candidates


def fetch() -> list[dict]:
    list_html = base.download(LIST_URL)
    all_candidates = parse_list(list_html)
    if not all_candidates:
        if not has_list_structure(list_html):
            raise base.SourceStructureError(
                "列表頁找不到月曆表格（table.act_month）與報名中活動容器（div.actlist-news），可能網站改版"
            )
        base.confirm_empty("月曆與報名中活動容器都在，但目前沒有教育訓練課程")
        return []
    candidates = select_candidates(all_candidates)

    events: list[dict] = []
    failed = 0
    for cand in candidates:
        detail_html = base.download(cand["url"])
        detail = parse_detail(detail_html)
        if detail is None:
            # 單筆詳情解析失敗不可無聲丟棄（與 normalize 每次丟棄都 _warn 的一致性原則相同）
            failed += 1
            print(f"[critical] id={cand['id']} 詳情頁無法解析，已跳過：{cand['url']}", file=sys.stderr)
            continue
        online = _is_online(f"{cand['title']} {detail['location']}")
        events.append(
            base.make_event(
                date=detail["date"],
                title=cand["title"],
                url=cand["url"],
                location=detail["location"],
                credits=detail["credits"],
                online=online,
            )
        )
    if failed:
        print(f"[critical] 共 {failed} 筆詳情頁解析失敗（列表 {len(candidates)} 筆）", file=sys.stderr)
        base.note(f"{failed} 筆詳情頁無法解析已跳過")
    return events
