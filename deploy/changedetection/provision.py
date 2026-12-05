"""Purpose: 依 watches.json 在自架 changedetection.io 建立 11 個來源列表頁監測（P2-1），只用標準函式庫。
Input:  deploy/changedetection/watches.json；環境變數或同目錄 .env：
        CDIO_URL、CDIO_API_KEY、GITHUB_DISPATCH_TOKEN、GITHUB_REPO、GITHUB_REF。
Output: 預設 dry-run：只印出將建立的監測設定（token 遮罩），不發任何請求。
        --apply：呼叫 changedetection.io API（POST /api/v1/watch）建立尚未存在的監測；
        已存在（同 URL）的略過，--update 時改以 PUT 覆寫設定。

每個監測：
- fetch_backend=html_requests（不開瀏覽器），User-Agent＝config SCRAPE["user_agent"]（表明身分，
  合規邊界禁止偽裝 UA），每 24 小時檢查一次（不用全域預設）。
- group=cloud：變化時以 Apprise 自訂 POST（posts://）呼叫 GitHub REST
  `POST /repos/{repo}/actions/workflows/update.yml/dispatches`，body 為
  {"ref": ref, "inputs": {"trigger": "changedetection", "changed_url": 網址}}；
  update.yml 的同日護欄（scripts/dispatch_guard.py）保證每天最多完整更新一次。
- group=local（jct／tnpa）：不設通知 URL（雲端不可抓），只在 changedetection UI 留變化紀錄。
- include_filters 只看列表區塊；filter_failure_notification_send=True 讓選擇器失效（改版）也發通知。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from config import site as cfg  # noqa: E402

WATCHES_PATH = HERE / "watches.json"
WORKFLOW_FILE = "update.yml"
NOTIFICATION_BODY_TMPL = (
    '{{"ref": "{ref}", "inputs": {{"trigger": "changedetection", "changed_url": "{{{{watch_url}}}}"}}}}'
)


def load_watches(path: Path = WATCHES_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_env(path: Path = HERE / ".env") -> dict[str, str]:
    """讀 KEY=VALUE 格式的 .env（不存在就空）；真正的環境變數優先。"""
    env: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    for key in ("CDIO_URL", "CDIO_API_KEY", "GITHUB_DISPATCH_TOKEN", "GITHUB_REPO", "GITHUB_REF"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    return env


def dispatch_url(repo: str, token: str) -> str:
    """Apprise 自訂 POST 通知網址：posts:// = HTTPS POST；?+Header=值 會變成 HTTP header。"""
    return (
        f"posts://api.github.com/repos/{repo}/actions/workflows/{WORKFLOW_FILE}/dispatches"
        f"?+Authorization={quote('Bearer ' + token)}"
        f"&+Accept={quote('application/vnd.github+json', safe='/')}"
        f"&+X-GitHub-Api-Version=2022-11-28"
    )


def build_payload(watch: dict, *, hours: int, repo: str, token: str, ref: str) -> dict:
    """單一監測的 API payload（純函式，供離線測試）。"""
    source = watch["source"]
    label = cfg.SOURCES.get(source, {}).get("label", source)
    payload: dict = {
        "url": watch["url"],
        "title": f"[{source}] {label}",
        "tag": f"nursing-{watch['group']}",
        "fetch_backend": "html_requests",
        "headers": {"User-Agent": cfg.SCRAPE["user_agent"]},
        "time_between_check": {"hours": hours},
        "time_between_check_use_default": False,
        "include_filters": list(watch.get("include_filters", [])),
        "filter_failure_notification_send": True,
    }
    if watch["group"] == "cloud":
        payload.update({
            "notification_urls": [dispatch_url(repo, token)],
            "notification_title": f"nursing-coursetw-lin: {source} 列表頁有變化",
            "notification_body": NOTIFICATION_BODY_TMPL.format(ref=ref),
            "notification_format": "text",
        })
    else:
        payload["notification_urls"] = []
    return payload


def redact(payload: dict, token: str) -> dict:
    text = json.dumps(payload, ensure_ascii=False)
    if token:
        text = text.replace(quote("Bearer " + token), "Bearer%20***").replace(token, "***")
    return json.loads(text)


def _api(base_url: str, api_key: str, method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/v1{path}",
        method=method,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"x-api-key": api_key, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode("utf-8") or "{}"
        return json.loads(raw)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="建立 changedetection.io 監測（預設 dry-run）")
    parser.add_argument("--apply", action="store_true", help="真的呼叫 changedetection API")
    parser.add_argument("--update", action="store_true", help="已存在的監測以 PUT 覆寫設定")
    args = parser.parse_args(argv)

    env = load_env()
    spec = load_watches()
    repo = env.get("GITHUB_REPO", "Healon/nursing-coursetw-lin")
    ref = env.get("GITHUB_REF", "main")
    token = env.get("GITHUB_DISPATCH_TOKEN", "")
    hours = int(spec.get("check_interval_hours", 24))
    payloads = [build_payload(w, hours=hours, repo=repo, token=token, ref=ref) for w in spec["watches"]]

    if not args.apply:
        for p in payloads:
            print(json.dumps(redact(p, token), ensure_ascii=False, indent=1))
        print(f"[dry-run] {len(payloads)} 個監測；加 --apply 才會呼叫 API", file=sys.stderr)
        return 0

    missing = [k for k in ("CDIO_URL", "CDIO_API_KEY", "GITHUB_DISPATCH_TOKEN") if not env.get(k)]
    if missing:
        print(f"缺少設定：{', '.join(missing)}（見 .env.example）", file=sys.stderr)
        return 2

    existing = _api(env["CDIO_URL"], env["CDIO_API_KEY"], "GET", "/watch")
    by_url = {w.get("url"): uuid for uuid, w in (existing or {}).items() if isinstance(w, dict)}
    for p in payloads:
        uuid = by_url.get(p["url"])
        try:
            if uuid and args.update:
                _api(env["CDIO_URL"], env["CDIO_API_KEY"], "PUT", f"/watch/{uuid}", p)
                print(f"updated  {p['title']}")
            elif uuid:
                print(f"exists   {p['title']}（略過；要覆寫加 --update）")
            else:
                _api(env["CDIO_URL"], env["CDIO_API_KEY"], "POST", "/watch", p)
                print(f"created  {p['title']}")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            print(f"FAILED   {p['title']}: HTTP {exc.code} {detail}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
