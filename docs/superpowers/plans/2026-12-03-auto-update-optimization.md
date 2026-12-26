# nursing-coursetw-lin 自動化更新優化方案

日期：2026-12-03
狀態：待 Claude CLI 實作
執行位置：Mac（專案目錄 `~/Projects/nursing-coursetw-lin`，實作前先確認實際路徑；雲端連不上 twna 站，實作與驗收必須在 Mac 上做）
來源：2026-12-03 專案盤點＋社群工具調研（IG／Threads／FB 推薦）；星數為 2026-12-03 以 GitHub API 實測

## 1. 目標（完成條件）

- twna 恢復自動更新，watchdog 轉綠，頁面重新出現 twna 課程。
- critical、psy、tnma、hospice 四個長期 0 筆來源逐一判定原因（改版／選擇器失效／真的沒課），修復或記錄。
- 任一來源 empty 連續超過 7 天會告警，不再靜默數月。
- 暫時性請求失敗有重試，不再等隔天；筆數驟降有偵測。
- `LOCAL_SOURCES` 不再三處寫死；文件與 plist 路徑和實際一致。

## 2. 現況摘要（2026-12-03 盤點）

- 三條排程：雲端每日 15:17（GitHub Actions，9 家 cloud 來源）、Mac 每日 16:00（launchd，補爬 jct／tnpa、匯入 twna 另存頁）、watchdog 每日 09:13（離線檢查 jct／tnpa／twna 是否逾期）。
- 12 個來源：cloud 9 家、local 2 家（jct、tnpa）、manual 1 家（twna）；demo 停用。
- 關鍵問題：
  - twna：2026-12-03 規格已改為允許本機自動抓取（設計文件修訂記錄＋§14），但程式完全沒動。`status.json` 顯示 twna ok、52 筆，`events.json` 裡 twna 實際是 0 筆（全過了 7 天保留期被濾掉）。`manual_imported_at`／`manual_checked_at` 停在 2026-08-16。
  - 四個來源長期 0 筆（皆為 HTTP 200、解析出 0 筆，原因未驗證）：psy 約 4 個月、tnma 約 3.5 個月、hospice 約 2.5 週、critical 約 2 週。
  - partial 永不告警：`status.py --check` 只在 overall=down（全部 error）時 exit 1；watchdog 只覆蓋 jct／tnpa／twna。
  - 無重試：`base.download()` 單次請求；無筆數趨勢記錄（status.json 只有快照）；測試 fixture 是 2026-07-10 快照，live 改版測不出來。
  - `LOCAL_SOURCES` 在 `local_update.py` 與 `check_freshness.py` 各寫死一次（`("jct", "tnpa")`），不吃 config。
  - plist 路徑漂移：提醒 plist 指向 `/Volumes/MAC SSD/...`，本機更新與監看 plist 指向 `~/Projects/...`；`twna-watch` 的 `WatchPaths` 仍是舊路徑；註解寫「每週日 16:00」，實際是每天 16:00。
  - 其餘：ni、ahqroc 只抓第一頁；critical 詳情頁最多 12 筆，截斷只印 stderr；`last_success` 語意有漏洞（重建舊資料也會刷新）。

## 3. 工具評估

### 3.1 採用

| 工具 | 用途 | 關鍵數據（2026-12-03 實測） | 來源 |
|---|---|---|---|
| GitHub Actions＋Python（現況基線） | 排程抓取、建站、部署 Pages | 公開 repo 免費 | 專案現況；Threads 實作例 https://www.threads.com/@seolemi/post/DUygnndEyuU |
| changedetection.io（自架） | 監測 11 個來源列表頁變化，變化時 webhook 觸發更新 | 36,210 stars／2,301 forks；開源免費（Apache-2.0） | https://github.com/dgtlmoon/changedetection.io |
| Scrapling（Python 套件） | 重寫 4 個 0 筆來源的抓取，adaptive selectors 適應改版 | 107,804 stars／11,357 forks；BSD-3-Clause | https://github.com/D4Vinci/Scrapling；FB https://www.facebook.com/reel/1028741903602293/ |
| Firecrawl（備援） | 直抓失敗的來源備援抓取層 | 免費版每月 1,000 credits（1 credit＝1 頁），免綁卡 | https://www.firecrawl.dev/pricing；IG https://www.instagram.com/reel/DM2u8clo3Wy/ |
| n8n 自架（可選升級） | 編排＋失敗通知＋重試＋AI 摘要一次到位 | 自架 Community Edition 免費不限次數；使用者本來就在用 n8n | https://n8n.io/；IG https://www.instagram.com/reel/DKp26bgSKKm/ |

### 3.2 不採用（現階段）

- Zapier：免費版每月 100 個任務，對 11 個來源週更太少，且無原生爬蟲能力。
- Browse AI：免費版只能監測 2 個網站；Visualping：免費 5 頁，且只能監測不能抓取。
- Make：使用者已在用 n8n，沒理由多養一套；免費額度對 11 個來源週更偏緊。
- Apify、Decodo、Scrappey：備援抓取層擇一即可（先用 Firecrawl 免費額度），現階段不需要多一個外部依賴與按量計費。
- ScrapeGraphAI：prompt 式擷取可避開選擇器，列為 Scrapling 的替代方案（約 32,955 stars，數據為調研當下公開資訊，實作前再確認）。

### 3.3 建議組合

基線不動（GitHub Actions 週排程＋Python 爬蟲）＋ changedetection.io 監測變化（只在有變動時觸發完整更新）＋ Scrapling 修復 4 個 0 筆來源；Firecrawl 免費額度當備援；n8n 自架做編排與通知升級（可選，不急著一次做完）。

## 4. 實作範圍（依 P0→P3 順序）

### P0：twna 自動抓取（設計文件 §14，先做）

1. 前置驗證（Mac 上做）：直接 `download(LIST_URL)` 看回傳是否為完整 GridView、有幾筆、分頁是否需要 POST／ViewState。若需 POST，評估 `requests.post` 帶 ViewState，或退回「瀏覽器開頁另存」備援。
2. `scripts/sources/twna.py`：實作 `fetch()`，用 `base.download()` 抓 `LIST_URL`，沿用 `parse_saved_page()` 解析。
3. `config/site.py`：twna `execution` 由 `manual` 改為 `local`，更新 `note`。
4. 新鮮度：twna 改用 `last_success`；`manual_imported_at`／`manual_checked_at` 保留歷史，不再作為 watchdog 判定。`last_success` 只在「真實下載＋解析成功」時刷新；定義 twna 抓到 0 筆時算 empty 還是 ok（列表真的沒課時不應誤判為故障）。
5. 退役 twna reminder（`scripts/twna_reminder.py` 與對應 launchd plist）及 14:00／15:00 提醒排程；`scripts/import_twna_page.py` 保留為備援工具。

### P1：告警、重試、集中化（核心可靠性）

1. 告警：擴大 watchdog 或新增每日檢查，任一來源 empty 連續超過 7 天就讓 workflow 失敗亮紅，或自動開 GitHub issue；`update.yml` 在 overall=partial 時也發通知。
2. 重試：`base.download()`／`download_curl()` 加重試（timeout、5xx 重試 2–3 次、指數退避）；或 `update.py` 對 error 來源在同次執行內重跑一次。
3. 集中化：`local_update.py` 與 `check_freshness.py` 改為集中讀 config，以 `execution` 欄位為唯一依據，不再各寫一份 `LOCAL_SOURCES`；itri 的 note 警告同步更新。twna 加入後兩處 tuple 都要含 twna。
4. 趨勢記錄：每次執行把（日期，來源，status，count）append 到 `data/status-history.json`，定期檢查連續 empty 天數與筆數趨勢。
5. 筆數基線偵測：與該來源近 30 天筆數中位數比較，驟降（歸零或掉 80% 以上）就標 error 或在 status message 註明。

### P2：監測與 0 筆修復

1. 自架 changedetection.io（Mac 或雲端），監測 11 個來源列表頁；變化時以 webhook 觸發 GitHub Actions `workflow_dispatch`，只在有變動時跑完整更新。
2. 修 4 個 0 筆來源：先逐站抓 live 頁面判定原因（改版／選擇器失效／真的沒課），再用 Scrapling（或 ScrapeGraphAI）重寫 parser；每站修完以 live 頁面驗證。
3. Live smoke test：每月（或每次修 parser 後）用 live 頁面跑一次 parser 煙霧測試（只跑 parse、不寫資料），失敗時標示「fixture 過期」；或定期刷新 fixture。
4. critical 截斷可見化：超過 `MAX_DETAIL_PAGES` 時把被捨棄筆數寫進 `status.json` 的 message。

P2 實作紀錄（2026-12-03，雲端 VM）：
- 0 筆判定：critical、hospice live 偵察＋驗收皆為「真的沒課」（版型未變，列表容器空／`totalNum=0`）；psy、tnma 自雲端 VM 連不上（proxy 斷線／逾時），改以 status 歷史推定——psy 為研習公告辦完即撤下、沒有新公告；tnma 為 2026-08-20 一夜 50→0（疑似改版）。兩站待 Mac 跑 `scripts/smoke_test.py --sources psy,tnma` 驗收。
- 四站 parser 改 Scrapling（只用 parser，下載仍走 `base.download`）＋結構錨點：真空 `confirm_empty`、錨點不見 `SourceStructureError`。
- changedetection.io：只交付 `deploy/changedetection/` 設定與文件，尚未部署（待 Mac）。
- Live smoke test：`scripts/smoke_test.py`＋`live-smoke.yml`（手動觸發）。

### P3：可選升級

1. n8n 自架編排：把排程、抓取、比對差異、失敗通知接成一條工作流（取代零散的 launchd＋桌面通知）。
2. ni、ahqroc 分頁評估：若列表經常超過一頁，實作分頁（GET 分頁優先；postback 分頁評估成本）。
3. 通知渠道：失敗時自動開 GitHub issue 並指派，或寄信；讓「連續 N 天 partial」有持久可追蹤的記錄。

### P4：文件與 plist 整理（可與 P0–P1 併做）

1. 先確認 Mac 上三支 plist 實際安裝位置與版本，統一專案路徑為現行 `~/Projects`；修正 `twna-watch` 的 `WatchPaths`、註解與設計文件 §4／§14 的「週日」字樣（實際為每日）。
2. README 執行模式表補上 twna→local；設計文件 §4 時間表同步更新。

## 5. 驗收標準

- [ ] twna：Mac 16:00 實跑成功，`last_success` 刷新，watchdog 轉綠，頁面出現 twna 課程。
- [ ] 4 個 0 筆來源：逐一判定原因，修復或記錄；修復後以 live 頁面驗證。
- [ ] 告警：任一來源 empty 連續 7 天 → workflow 失敗或自動開 issue（以測試或人為構造驗證）。
- [ ] 重試：模擬一次 timeout／5xx，來源不直接記 error。
- [ ] 集中化：config 改 execution 一處，local_update 與 check_freshness 同步生效（測試覆蓋）。
- [ ] 雲端 log 不出現 jct／tnpa／twna 的來源請求。
- [ ] pytest 全綠（含新增測試：profile 選擇、雲端排除、同日護欄、抓取失敗保留舊資料）。

## 6. 合規邊界（不可違反）

- 雲端不抓 jct／tnpa／twna；twna 只在 Mac 住宅 IP 抓。
- 不使用 proxy、住宅代理、輪替 IP、偽裝 User-Agent、cookie 重放、header 欺騙。
- 禁止 `verify=False`；老憑證站用 `download_curl()` 完整驗證。
- 各站 robots.txt 與使用條款逐一遵守；twna robots.txt 上次實測 2026-07-10 為全站 `Disallow: /`，2026-12-03 自雲端無法重新驗證，自動抓取為維護者決策（已記錄在設計文件修訂記錄）。
- 來源失敗不讓 `update.py` 非零退出；閘門是 `status.py --check` 在 commit 之後，只擋全滅。
- 不改 merge 語意（舊資料只靠時間窗淘汰）；不刪 `demo` 來源。
- 爬蟲禮貌：請求間隔 1–2.5 秒、UA 表明身分、開發實跑每來源上限 2 次；排程每天最多一次。

## 7. 不做什麼

- 不換整套架構；不導入 Apify／Make／Zapier 等新平台（除非 P2 驗證需要）。
- 不把 jct／tnpa／twna 移回雲端。
- 不改排程頻率（每日一次）。

## 8. 參考來源

- 專案盤點（2026-12-03）：`data/status.json`（2026-12-03 生成，90 筆事件）、設計文件 `docs/superpowers/specs/2026-07-13-nursing-update-automation-design.md`（含 2026-12-03 修訂記錄與 §14）。
- 社群推薦：IG https://www.instagram.com/reel/DKp26bgSKKm/（n8n＋Scrappey）、https://www.instagram.com/reel/DM2u8clo3Wy/（Firecrawl＋n8n）、https://www.instagram.com/reel/Dd82DAGsWsQ/（Decodo＋Claude＋Slack）；Threads https://www.threads.com/@seolemi/post/DUygnndEyuU（GitHub Actions workflow_dispatch）；FB https://www.facebook.com/reel/1028741903602293/（Scrapling）。
- 工具官網：https://n8n.io/、https://github.com/dgtlmoon/changedetection.io、https://github.com/D4Vinci/Scrapling、https://www.firecrawl.dev/pricing。
