"""Purpose: twna（台灣護理學會）來源 —— 2026-12-03 修訂後由 Mac 住宅 IP 自動抓取課程列表頁
         （設計文件 §14）；人工另存頁匯入保留為備援。
Input:  預設（自動模式）：base.download(LIST_URL) 取得的課程列表頁 HTML。
        備援（TWNA_FETCH_MODE=manual）：data/manual_twna.json（由 scripts/import_twna_page.py
        另存頁匯入器或手動編輯填入），不發任何網路請求。
Output: fetch() -> list[dict]；每筆事件經 base.make_event() 補齊 schema 預設值。
        parse_saved_page(html) -> list[dict]：純函式，解析課程列表頁 HTML（自動抓取與另存頁共用）。

robots.txt 背景與決策（2026-07-10 實測 https://act.e-twna.org.tw/robots.txt）：
```
User-agent: *
Disallow: /
```
全站對所有 UA 禁止，課程頁面本身公開（免登入即可瀏覽）。2026-07-10 決策為手動維護。
2026-12-03 修訂（Lin 決策，見設計文件修訂記錄）：改為允許自動抓取，僅由 Mac 住宅 IP 執行，
使用 config 中表明身分的專案 User-Agent、base.polite_delay() 的 1–2.5 秒隨機延遲；
頻率由 scripts/local_update.py 控制（每週一次、同日成功不重抓）。robots.txt 自雲端無法
重新驗證（DNS 可解析，HTTPS 連線逾時）。

執行環境護欄（設計文件 §5、方案 §6 合規邊界）：
- 雲端不抓 twna：偵測到 GitHub Actions（環境變數 GITHUB_ACTIONS=true）時，自動模式直接
  raise CloudFetchRefused，不發出任何請求；registry 記為 error、不刷新 last_success。
  （正常情況雲端 workflow 只跑 cloud profile，根本不會載入本來源；這是第二道防線。）
- 不使用 proxy、偽裝 UA、cookie 重放；不 verify=False。

模式（環境變數 TWNA_FETCH_MODE）：
- 未設定或 auto：自動抓取 LIST_URL → parse_saved_page()。
- manual：備援，只讀 data/manual_twna.json（人工另存頁經 import_twna_page.py 匯入後使用）。
- 其他值：raise ValueError（設定錯誤要可見，不默默退回某一模式）。

錯誤語意（呼應 registry 的「錯誤可見」原則）：
- 自動模式：網路／HTTP 錯誤由 base.download() raise → registry 記 error，status.compute()
  保留舊 last_success，merge 保留舊事件（失敗不刷新、不清資料）。
- 自動模式：頁面下載成功但解析出 0 筆 → 回傳空 list，registry 標 empty（不刷新 last_success）。
  找不到 GridView 表格時另於 stderr 留痕，方便區分「真的沒課」與「頁面結構變了」。
- 備援模式：data/manual_twna.json 不存在 -> FileNotFoundError；JSON 壞掉 -> JSONDecodeError；
  缺 events 欄位 -> KeyError；單筆缺必要欄位 -> ValueError（含第幾筆）；events 為空 -> 空 list。
- parse_saved_page() 單列缺日期或缺標題 -> 該列跳過並印 stderr 留痕（不 raise、不靜默），
  因為列表頁本身就會出現「規劃中、日期只標到月份」的合法但不完整資料列（實測 2 筆）。
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from bs4 import BeautifulSoup

from scripts.sources import base

ROOT = Path(__file__).resolve().parents[2]
DATA_PATH = ROOT / "data" / "manual_twna.json"

# 課程列表頁（自動抓取目標，也是備援另存 HTML 的來源頁面）；GridView 逐列無可用 GET 詳情連結（標題是
# javascript:__doPostBack(...) postback），故每筆事件的 url 一律指回這個公開列表頁。
LIST_URL = "https://www.act.e-twna.org.tw/ActSign/PUB/ActClass_List.aspx"

_GRID_ID = "ctl00_ContentPlaceHolder1_GridView1"
_ONLINE_RE = re.compile(r"線上|直播|視訊|遠距|webinar", re.IGNORECASE)
_NO_CREDIT_CTEXT = "積分請洽學會官網"


def _is_online(text: str) -> bool:
    """依標題＋地點文字關鍵字判斷是否為線上／視訊活動（純字面判斷，非語意理解）。"""
    return bool(_ONLINE_RE.search(text))


def parse_saved_page(html: str) -> list[dict]:
    """解析課程列表頁 HTML（GridView 表格），純函式、不連網。

    輸入可以是 fetch_live() 下載的頁面，也可以是維護者另存的備援檔；本函式本身不發請求。
    頁面結構（2026-07-10 偵察期單次快取實測；2026-12-03 起自動抓取沿用同一解析，
    live 頁是否與另存頁同構須在 Mac 上首次實跑確認）：GridView id="ctl00_ContentPlaceHolder1_
    GridView1"，表頭依序為 辦理日期／活動名稱／活動場地／費用／開放可報名額／報名日期／
    報名／名單。以 <td data-th="..."> 屬性定位儲存格（比用欄位索引更不受版面微調影響）；
    儲存格內另有語意 id（如 ..._A_act_OpenDate、..._A_act_cName）可供人工核對，但不作為
    本函式的定位依據。

    日期為民國格式＋星期文字（如 "115/7/2(四)"），交給 base.roc_date_to_iso 換算——星期
    文字在括號內、緊接數字日期之後為非數字字元，落在該函式邊界規則內可直接解析，不需要
    先自行剝除 "(四)"。

    列表頁本身沒有積分欄位：credits 一律空字典，ctext 固定填「積分請洽學會官網」。標題
    儲存格的連結是 javascript:__doPostBack(...) postback，沒有可用的 GET 詳情頁，因此每筆
    事件的 url 一律填模組層級常數 LIST_URL（公開列表頁本身）。

    單列缺日期或缺標題視為壞資料，該列跳過並於 stderr 留痕（不靜默）。實測頁面即有 2 筆
    「規劃中」活動日期只標到月份（"115/9"，無日），會被此規則自然跳過。
    """
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", id=_GRID_ID)
    events: list[dict] = []
    if table is None:
        return events

    data_rows = [tr for tr in table.find_all("tr") if tr.find("th") is None]
    for i, tr in enumerate(data_rows, start=1):
        date_cell = tr.find("td", attrs={"data-th": "辦理日期"})
        title_cell = tr.find("td", attrs={"data-th": "活動名稱"})
        place_cell = tr.find("td", attrs={"data-th": "活動場地"})

        date_text = date_cell.get_text(" ", strip=True) if date_cell else ""
        date_iso = base.roc_date_to_iso(date_text)

        title_text = ""
        if title_cell is not None:
            title_node = title_cell.find("a") or title_cell
            title_text = " ".join(title_node.get_text(" ", strip=True).split())

        if not date_iso or not title_text:
            print(
                f"[twna] 另存頁第 {i} 列缺日期或標題，已跳過：date={date_text!r} title={title_text!r}",
                file=sys.stderr,
            )
            continue

        location = ""
        if place_cell is not None:
            location = " ".join(place_cell.get_text(" ", strip=True).split())

        events.append(
            base.make_event(
                date=date_iso,
                title=title_text,
                url=LIST_URL,
                location=location,
                credits={},
                online=_is_online(f"{title_text} {location}"),
                ctext=_NO_CREDIT_CTEXT,
            )
        )
    return events


FETCH_MODE_ENV = "TWNA_FETCH_MODE"
FETCH_MODES = ("auto", "manual")


class CloudFetchRefused(RuntimeError):
    """在 GitHub Actions 等雲端環境被要求自動抓取 twna 時 raise（合規邊界：twna 只在 Mac 抓）。"""


def fetch_mode() -> str:
    """讀 TWNA_FETCH_MODE；未設定為 auto。不認得的值 raise，避免設定打錯時默默換模式。"""
    mode = os.environ.get(FETCH_MODE_ENV, "").strip().lower() or "auto"
    if mode not in FETCH_MODES:
        raise ValueError(f"{FETCH_MODE_ENV}={mode!r} 不是有效值（可用：{', '.join(FETCH_MODES)}）")
    return mode


def running_in_cloud() -> bool:
    """是否在 GitHub Actions 上執行（GitHub 對所有 job 設 GITHUB_ACTIONS=true）。"""
    return os.environ.get("GITHUB_ACTIONS", "").strip().lower() == "true"


def fetch() -> list[dict]:
    if fetch_mode() == "manual":
        return fetch_manual()
    return fetch_live()


def fetch_live() -> list[dict]:
    """自動模式：下載公開課程列表頁並解析。只允許在本機（Mac 住宅 IP）執行。"""
    if running_in_cloud():
        raise CloudFetchRefused("twna 僅允許由本機自動抓取，偵測到 GitHub Actions 環境，拒絕發出請求")
    html = base.download(LIST_URL)
    if BeautifulSoup(html, "html.parser").find("table", id=_GRID_ID) is None:
        print(
            f"[twna] 列表頁找不到 GridView（id={_GRID_ID}），解析為 0 筆；"
            "可能是真的沒有課程，也可能是頁面改版或需要 postback",
            file=sys.stderr,
        )
    return parse_saved_page(html)


def fetch_manual() -> list[dict]:
    """備援模式：只讀 data/manual_twna.json，不發任何網路請求。"""
    if not DATA_PATH.exists():
        raise FileNotFoundError(f"手動維護清單不存在，請先建立：{DATA_PATH}")

    raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    items = raw["events"]  # 缺 events 欄位視為 JSON 結構壞掉，直接 raise KeyError

    events: list[dict] = []
    for i, item in enumerate(items):
        try:
            events.append(base.make_event(**item))
        except TypeError as exc:
            raise ValueError(f"{DATA_PATH.name} 第 {i + 1} 筆事件格式錯誤：{exc}") from exc
    return events
