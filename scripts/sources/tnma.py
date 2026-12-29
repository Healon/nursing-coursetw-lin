"""Purpose: tnma（臺灣護理管理學會）來源 parser —— 研習會活動報名表格單頁解析（不解析 PDF 內容）。
Input:  base.download(URL) 取得的 HTML（傳統 ASP 表格頁，免登入）。
Output: fetch() -> list[dict]；parse(html) 為純函式，供 tests/fixtures/tnma_list.html 離線測試使用。

頁面結構（2026-07-10 實測 https://www.tnma100.org.tw/training/training02.asp）：
表格逐列 8 個邏輯欄位：編號／活動名稱／辦理日期／活動地點／報名截止日／課程表／報名狀態／
可報名人數。這是老式 ASP 產生的表格，「課程表」欄的 <td> 沒有正確閉合（缺 </td>），導致其後
「報名狀態」「可報名人數」兩欄被解析器容錯地巢狀掛在課程表欄底下，而非同一 <tr> 的直接子節點；
因此逐列必須用 tr.find_all("td", recursive=False)（只取直接子節點）取得穩定的 6 個直接子欄位
（[0]編號 [1]活動名稱 [2]辦理日期 [3]活動地點 [4]報名截止日 [5]課程表，[5] 內巢狀含報名狀態／
可報名人數，本站不需要這兩欄的資料），實測全部 50 列皆穩定得到這個直接子欄位數；若改回預設的
recursive=True 遞迴搜尋，會把巢狀報名連結誤判成同一列的內容重複計入，實測筆數從 50 暴增到 99。

辦理日期欄可能是單一日期「2026/9/23」或區間「2026/9/2～2026/9/9」，一律取區間起始日；
欄位常在日期後方以 <br> 接續上課時段文字（如「11:50-13:10」），一併併入純文字後靠正則只挑
YYYY/M/D 樣式即可自然略過時間字串，不需特別切割。

課程表欄底下常見一或多個 manager/upload/ 路徑下的附件連結，實測格式不限 PDF（也有 .xls／
.docx 案例），一律視為「簡章附件」不分格式，取第一個出現的附件連結當 url；完全無附件的列
（如純視訊課程）則 url 退回列表頁本身。任務範圍明確排除本 parser 解析附件內容（PDF/XLS/DOCX
一律不開），故 credits 恆為空字典。ctext 依有無附件用不同措辭（審查判斷 2026-07-10）：
有附件寫「積分與細節詳見簡章附件」（不寫死 PDF，因為附件格式不一），無附件寫「積分與細節
請洽官方公告」──避免 url 指向列表頁時卻叫使用者去看不存在的簡章連結。

2026-12-03 P2 改寫（Scrapling／lxml，表頭對欄）：status 歷史顯示本站 2026-08-19 還是 50 筆、
08-20 起 HTTP 200 卻驟降為 0 筆（非逐日遞減），型態像改版／選擇器失效而非沒課；但本機
（雲端 VM）連 tnma100.org.tw 逾時，live 偵察未取得頁面，原因待 Mac 上以
scripts/smoke_test.py --sources tnma 驗收確認。為此改寫成不依賴舊假設的解析：
- 改用 lxml 解析：未閉合的「課程表」<td> 會被 lxml 正確補閉合，每列得到 8 個直接 <td>，
  不再需要 html.parser 的 recursive=False 技巧（舊 fixture 仍保留該缺陷以回歸測試）。
- 欄位以「表頭文字」對位（活動名稱／辦理日期／活動地點／課程表…），不寫死欄序；
  欄序調整或增刪欄位都還能解析。編號欄不再強制 T＋數字（改版若換編號格式不會整批消失），
  只要有標題＋可解析日期即收錄，以編號（無編號時以 日期＋標題）去重。
- 找不到含「活動名稱」「辦理日期」的表頭 → raise base.SourceStructureError（status=error），
  表頭在但沒有資料列 → base.confirm_empty()；不再一律顯示成「抓取成功但 0 筆」。
"""
from __future__ import annotations

import datetime as dt
import re
import sys
from pathlib import Path
from urllib.parse import urljoin

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.sources import base

URL = "https://www.tnma100.org.tw/training/training02.asp"

_DATE_RE = re.compile(r"(\d{4})/(\d{1,2})/(\d{1,2})")
_ONLINE_RE = re.compile(r"線上|直播|視訊|遠距|webinar", re.IGNORECASE)
_CTEXT_WITH_ATTACHMENT = "積分與細節詳見簡章附件"
_CTEXT_NO_ATTACHMENT = "積分與細節請洽官方公告"

# 表頭文字 → 欄位鍵（以「包含」比對，容許「活動名稱(主題)」之類的小改字）
_HEADER_KEYS = {
    "code": ("編號",),
    "title": ("活動名稱", "課程名稱"),
    "date": ("辦理日期", "活動日期", "上課日期"),
    "location": ("活動地點", "上課地點", "地點"),
    "attachments": ("課程表", "簡章", "附件"),
}
_REQUIRED_KEYS = ("title", "date")


def _is_online(text: str) -> bool:
    """依標題＋地點文字關鍵字判斷是否為線上／視訊活動（純字面判斷，非語意理解）。"""
    return bool(_ONLINE_RE.search(text))


def _first_date_iso(cell_text: str) -> str | None:
    """從辦理日期欄純文字取第一組 YYYY/M/D 轉 ISO；區間日期取起始日，找不到或不合法回 None。"""
    m = _DATE_RE.search(cell_text)
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        return dt.date(y, mo, d).isoformat()
    except ValueError:
        return None


def _header_map(cells: list[str]) -> dict[str, int]:
    """一列儲存格文字 → {欄位鍵: 欄位索引}；第一個命中的欄位勝出。"""
    mapping: dict[str, int] = {}
    for idx, text in enumerate(cells):
        for key, words in _HEADER_KEYS.items():
            if key not in mapping and any(w in text for w in words):
                mapping[key] = idx
                break
    return mapping


def _find_table(page) -> tuple[object, dict[str, int]] | None:
    """找出含「活動名稱＋辦理日期」表頭的表格，回傳 (表頭列, 欄位對位)；找不到回 None。"""
    for tr in page.css("tr"):
        cells = [base.node_text(c) for c in tr.xpath("./td|./th")]
        if not cells or len(cells) > 20:
            continue
        mapping = _header_map(cells)
        if all(k in mapping for k in _REQUIRED_KEYS) and not _DATE_RE.search(" ".join(cells)):
            return tr, mapping
    return None


def inspect_page(html: str) -> dict:
    """結構摘要（純函式）：has_header 與欄位對位，供 fetch／smoke test 判定改版或真空。"""
    found = _find_table(base.selector(html, URL))
    return {"has_header": found is not None, "columns": found[1] if found else {}}


def parse(html: str) -> list[dict]:
    """解析研習會活動報名表格；純函式、不連網。找不到表頭時回空清單（判定交給 evaluate）。"""
    page = base.selector(html, URL)
    found = _find_table(page)
    if found is None:
        return []
    header_tr, cols = found
    table = header_tr.find_ancestor(lambda el: el.tag == "table")
    rows = table.css("tr") if table is not None else page.css("tr")

    def cell(tds, key):
        idx = cols.get(key)
        return tds[idx] if idx is not None and idx < len(tds) else None

    events: list[dict] = []
    seen: set[str] = set()
    for tr in rows:
        tds = tr.xpath("./td")
        if not tds or len(tds) <= max(cols[k] for k in _REQUIRED_KEYS):
            continue
        code = base.node_text(cell(tds, "code"))
        title = base.node_text(cell(tds, "title"))
        if any(w == title for w in _HEADER_KEYS["title"]):
            continue  # 表頭列本身
        date_iso = _first_date_iso(base.node_text(cell(tds, "date")))
        if date_iso is None or not title:
            if code or title:
                print(f"[tnma] 編號={code} 缺少可用日期或標題，已跳過：{title[:30]}", file=sys.stderr)
            continue
        key = code or f"{date_iso}|{title}"
        if key in seen:
            continue
        seen.add(key)

        location = base.node_text(cell(tds, "location"))
        # 地點欄常拖一段「註：…」自由文字備註（繳費方式等），截掉：卡片顯示乾淨，
        # 也避免備註裡的「線上（匯款）」等字樣污染地區推斷（審查發現的誤判來源）
        location = re.split(r"\s*註[：:]", location, maxsplit=1)[0].strip()

        url = URL
        attach_cell = cell(tds, "attachments")
        scope = [attach_cell] if attach_cell is not None else tds
        for node in scope:
            hrefs = [str(h) for h in node.css('a[href*="/manager/upload/"]::attr(href)').getall()]
            if hrefs:
                url = urljoin(URL, hrefs[0])
                break

        events.append(
            base.make_event(
                date=date_iso,
                title=title,
                url=url,
                location=location,
                credits={},
                # online 只看標題：本站地點欄常混入自由文字備註（實測有「線下/線上匯款」
                # 付款說明），整欄餵關鍵字會把實體活動誤判成線上（審查發現：廈門實體
                # 論壇因備註含「線上」被誤標）。實測本站真正的視訊課程標題必含「視訊」。
                online=_is_online(title),
                ctext=_CTEXT_WITH_ATTACHMENT if url != URL else _CTEXT_NO_ATTACHMENT,
            )
        )
    return events


def evaluate(html: str) -> list[dict]:
    """parse＋結構判定（fetch 與 live smoke test 共用）：表頭不在 raise，表頭在但無資料列 confirm_empty。"""
    if not inspect_page(html)["has_header"]:
        raise base.SourceStructureError("找不到含「活動名稱／辦理日期」表頭的活動表格，可能網站改版")
    events = parse(html)
    if not events:
        base.confirm_empty("活動表格表頭在，但沒有可解析的活動列")
    return events


def fetch() -> list[dict]:
    html = base.download(URL)
    return evaluate(html)
