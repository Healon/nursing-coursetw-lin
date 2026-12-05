"""Purpose: shared helpers for source parsers — polite download, region/category inference,
           ROC-date conversion, event factory.
Input:  config/site.py settings.
Output: functions used by scripts/sources/<code>.py parser modules.
"""
from __future__ import annotations

import datetime as dt
import random
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from config import site as cfg

_last_request_ts = 0.0


# ---- 來源附註（P2）：parser 執行期留下的說明，由 registry 併進 status.json 的 message ----
# 用途：①「列表結構正常、站方目前真的沒課」與「選擇器失效」要能區分（confirm_empty）；
# ②截斷等「抓到但不完整」的情況要寫進 status，而不只是 stderr（note）。
CONFIRMED_EMPTY_TAG = "結構正常無資料"
_notes: list[str] = []


class SourceStructureError(RuntimeError):
    """列表頁的結構錨點（表格／容器）找不到：多半是網站改版或選擇器失效，應記 error 而非 empty。"""


def note(message: str) -> None:
    """記一則本次抓取的附註（例如截斷筆數）；registry 會把它寫進該來源的 status message。"""
    _notes.append(message)


def confirm_empty(reason: str) -> None:
    """parser 確認「頁面結構錨點都在、只是目前沒有資料列」時呼叫，讓 0 筆不被誤讀成選擇器失效。"""
    _notes.append(f"{CONFIRMED_EMPTY_TAG}：{reason}")


def reset_notes() -> None:
    _notes.clear()


def drain_notes() -> list[str]:
    """取出並清空目前累積的附註（registry 每跑完一個來源呼叫一次）。"""
    out = list(_notes)
    _notes.clear()
    return out


def is_confirmed_empty(notes: list[str]) -> bool:
    return any(n.startswith(CONFIRMED_EMPTY_TAG) for n in notes)


def selector(html: str, url: str = ""):
    """把 HTML 包成 Scrapling Selector（lxml 底層，CSS／XPath／文字搜尋）。

    只用 Scrapling 的「解析」能力；下載一律仍走本模組 download()／download_curl()：
    Scrapling 的 Fetcher／StealthyFetcher 會偽裝瀏覽器指紋與 UA，違反合規邊界（方案 §6），
    本專案不使用。adaptive（自動重新定位）需要跨執行保存元素指紋的 sqlite，雲端每次都是乾淨
    環境存不住，故不開；改以「結構錨點＋表頭文字對欄」的多重策略承受改版（見各 parser）。
    """
    from scrapling.parser import Selector  # 延遲載入：demo 與不需解析的測試不必安裝

    return Selector(html, url=url)


def node_text(node) -> str:
    """Scrapling 元素（含子孫）的純文字，空白壓成單一空格。"""
    if node is None:
        return ""
    return " ".join(str(node.get_all_text(separator=" ")).split())


def polite_delay() -> None:
    """對外請求之間的隨機延遲（爬蟲禮貌：不對來源網站造成壓力）。"""
    global _last_request_ts
    lo, hi = cfg.SCRAPE["delay_s"]
    wait = random.uniform(float(lo), float(hi)) - (time.time() - _last_request_ts)
    if wait > 0:
        time.sleep(wait)
    _last_request_ts = time.time()


class CurlError(RuntimeError):
    """download_curl 的失敗；保留 curl exit code 與 HTTP 狀態碼供重試判斷。"""

    def __init__(self, message: str, *, returncode: int | None = None, http_status: int | None = None):
        super().__init__(message)
        self.returncode = returncode
        self.http_status = http_status


# curl exit code 中屬「暫時性」者：7 連線失敗、28 逾時、35 TLS 交握失敗、52 空回應、55/56 收發中斷。
# 6（DNS 解析失敗）與 60（憑證驗證失敗）不重試：前者多半是網址錯，後者重試也不會過。
_CURL_TRANSIENT_EXIT = {7, 28, 35, 52, 55, 56}
_CURL_HTTP_STATUS_RE = re.compile(r"error:\s*(\d{3})")


def is_transient_error(exc: BaseException) -> bool:
    """判斷例外是否值得重試：timeout／連線失敗／HTTP 5xx 才重試，4xx 與其他錯誤不重試。"""
    import subprocess

    if isinstance(exc, subprocess.TimeoutExpired):
        return True
    if isinstance(exc, CurlError):
        if exc.http_status is not None:
            return exc.http_status >= 500
        return exc.returncode in _CURL_TRANSIENT_EXIT
    try:
        import requests
    except ImportError:  # pragma: no cover - requests 未安裝時不可能有 requests 例外
        return False
    if isinstance(exc, requests.HTTPError):
        resp = exc.response
        return resp is not None and resp.status_code >= 500
    return isinstance(exc, (requests.Timeout, requests.ConnectionError))


def with_retry(fn, url: str):
    """執行 fn()；暫時性失敗時以指數退避重試（次數與秒數見 cfg.SCRAPE），最後一次仍失敗就 raise。

    每次嘗試都會經過 fn 內的 polite_delay，重試不會繞過禮貌延遲；非暫時性錯誤立即 raise。
    """
    retries = max(0, int(cfg.SCRAPE.get("retries", 2)))
    backoff = float(cfg.SCRAPE.get("retry_backoff_s", 5.0))
    for attempt in range(retries + 1):
        try:
            return fn()
        except Exception as exc:
            if attempt >= retries or not is_transient_error(exc):
                raise
            wait = backoff * (2 ** attempt)
            print(
                f"[download] 暫時性失敗（第 {attempt + 1} 次）{type(exc).__name__}: {exc}；"
                f"{wait:.0f} 秒後重試 {url}",
                file=sys.stderr,
            )
            time.sleep(wait)
    raise AssertionError("unreachable")  # pragma: no cover


def download(url: str) -> str:
    """抓取公開頁面。任何網路或 HTTP 錯誤一律 raise，禁止吞例外。

    timeout／連線失敗／5xx 會先依 cfg.SCRAPE 重試（with_retry），仍失敗才 raise。
    例外由 registry（scripts/sources/__init__.py）統一接住並記進 status，
    parser 模組內不要自行 try/except 網路錯誤。
    """
    import requests  # 延遲載入：離線的 demo 來源與測試不需要安裝 requests

    def attempt() -> str:
        polite_delay()
        resp = requests.get(
            url,
            timeout=int(cfg.SCRAPE["timeout_s"]),
            headers={"User-Agent": cfg.SCRAPE["user_agent"]},
        )
        resp.raise_for_status()
        if resp.encoding is None or resp.encoding.lower() == "iso-8859-1":
            # 部分老站不回 charset，requests 會誤設 iso-8859-1 造成中文亂碼
            resp.encoding = resp.apparent_encoding
        return resp.text

    return with_retry(attempt, url)


def download_curl(url: str) -> str:
    """用系統 curl 抓取公開頁面（憑證驗證交給作業系統信任清單），錯誤一律 raise。

    用途限定：極少數網站的憑證鏈含老式根憑證（無 X.509v3 擴充欄位），requests 底下的
    OpenSSL 嚴格驗證會拒收（實例：hospicenurse.org.tw 的 TWCA Global Root CA，
    2026-07-10 診斷），但 curl 用系統信任清單驗證可通過（macOS 本機與 GitHub Actions
    ubuntu 的 curl 皆內建）。curl 一樣做完整憑證驗證，這不是關閉驗證的後門；
    **禁止**為了省事把 verify=False 引進本專案（放棄傳輸層防護）。
    其餘來源一律用 download()；本函式與 download() 共用同一個禮貌延遲節流與重試規則。
    """
    import subprocess

    def attempt() -> str:
        polite_delay()
        proc = subprocess.run(
            [
                "curl", "-sS", "-L", "--fail",
                "--max-time", str(int(cfg.SCRAPE["timeout_s"])),
                "-A", cfg.SCRAPE["user_agent"],
                url,
            ],
            capture_output=True,
            timeout=int(cfg.SCRAPE["timeout_s"]) + 10,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip()[:200]
            http_status = None
            if proc.returncode == 22:  # --fail：HTTP >= 400，狀態碼在 stderr
                m = _CURL_HTTP_STATUS_RE.search(err)
                http_status = int(m.group(1)) if m else None
            raise CurlError(
                f"curl failed (exit {proc.returncode}) for {url}: {err}",
                returncode=proc.returncode,
                http_status=http_status,
            )
        return proc.stdout.decode("utf-8", "replace")

    return with_retry(attempt, url)


_ROC_DATE_RE = re.compile(
    r"(?<!\d)(?P<y>\d{2,3})[年/\-.](?P<m>\d{1,2})[月/\-.](?P<d>\d{1,2})日?(?!\d)"
)


def roc_date_to_iso(text: str) -> str | None:
    r"""從文字中抽出第一個民國日期並轉西元 ISO（YYYY-MM-DD）；辨認不出或日期不合法回傳 None。

    支援分隔樣式："115年9月4日"、"115/09/04"、"115-9-4"、"115.9.4"（月／日可一位或兩位數）。
    民國年 -> 西元年：year + 1911。

    年份前後以 (?<!\d)／(?!\d) 卡住邊界，避免把西元四位數年份（如 "2026/09/04"）的其中
    三碼誤吃成民國年；代價是呼叫端仍須確保傳入文字本身就是民國日期語境（例如已知來源固定用
    民國紀年的公告標題），本函式不負責判斷「這段文字是不是民國年」，只負責格式辨識與換算。
    """
    if not text:
        return None
    m = _ROC_DATE_RE.search(text)
    if not m:
        return None
    try:
        year = int(m.group("y")) + 1911
        month = int(m.group("m"))
        day = int(m.group("d"))
        return dt.date(year, month, day).isoformat()
    except ValueError:
        return None


def infer_region(text: str, *, online: bool = False) -> str:
    """依地點文字推斷地區代碼；線上活動歸 online；比對不到給 tbd（寧標未定，不亂猜）。"""
    lowered = text.lower()
    for code, region in cfg.REGIONS.items():
        if code in ("online", "tbd"):
            continue
        if any(kw and kw.lower() in lowered for kw in region.get("keywords", [])):
            return code
    online_kws = cfg.REGIONS.get("online", {}).get("keywords", [])
    if online or any(kw and kw.lower() in lowered for kw in online_kws):
        return "online"
    return "tbd"


def infer_category(title: str) -> str:
    """依標題關鍵字推斷類別代碼；比對不到落入 other。"""
    for code, category in cfg.CATEGORIES.items():
        if any(kw and kw in title for kw in category.get("keywords", [])):
            return code
    return "other"


_ADDR_LABEL_RE = re.compile(r"\s*地址\s*[:：].*$")
_PAREN_ADDR_RE = re.compile(r"\s*[（(][^（()）]*號[^（()）]*[)）]")
_TRAIL_ADDR_RE = re.compile(r"\s+\S*?[縣市區]\S*?[路街道段巷弄里村鄰]\S*?號\S*$")


def simplify_location(text: str) -> str:
    """只保留場館／機構／地區名稱，移除詳細門牌住址（卡片顯示規則，2026-07-10 Lin 訂）。

    使用者要的是「在哪個單位辦」，門牌屬冗餘細節，去掉讓卡片乾淨。只移除三種可安全辨識
    的門牌形態，其餘一律不動（寧可保留也不亂砍）：
      1. 「地址：…」引導的尾段整段去除。
      2. 括號內含「號」的門牌去除；如「(9F)」「(北棟)」不含號屬樓層／棟別，保留。
      3. 尾端「〔縣市區〕…〔路街道段巷弄〕…號」的完整門牌去除。
    砍完若為空（整段就是純門牌）則退回原文，不製造空地點。
    注意：本函式只管「顯示用」精簡；地區推斷仍用未精簡的原文（見 make_event），
    以免門牌被砍掉後連帶失去唯一的縣市線索。
    """
    if not text:
        return text
    out = _ADDR_LABEL_RE.sub("", text)
    out = _PAREN_ADDR_RE.sub("", out)
    out = _TRAIL_ADDR_RE.sub("", out)
    out = out.strip().rstrip(",，、").strip()
    return out or text.strip()


def make_event(
    *,
    date: str,
    title: str,
    url: str,
    location: str = "",
    credits: dict | None = None,
    cat: str = "",
    online: bool = False,
    ondemand: bool = False,
    region: str = "",
    ctext: str = "",
) -> dict:
    """事件工廠：補預設值；cat／region 留空時自動推斷。src 欄位由 registry 統一補上。

    location 顯示值經 simplify_location 去除門牌住址（只留場館／機構名）；但 region 推斷
    刻意用「未精簡的原文」，以免門牌被砍後失去唯一的縣市線索（如「亞東醫院…地址:新北市…」
    精簡成「亞東醫院…」後就判不出北部，改用原文即可保留該線索）。
    """
    title = " ".join(title.split())
    raw_location = " ".join(location.split())
    display_location = simplify_location(raw_location)
    return {
        "date": date,
        "title": title,
        "location": display_location,
        "credits": credits or {},
        "cat": cat or infer_category(title),
        "online": online,
        "ondemand": ondemand,
        "region": region or infer_region(f"{raw_location} {title}", online=online),
        "ctext": ctext.strip(),
        "url": url,
    }
