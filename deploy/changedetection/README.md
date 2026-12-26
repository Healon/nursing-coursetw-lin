# changedetection.io 自架監測（優化方案 P2-1）

狀態（2026-12-03）：**只交付可部署的設定，尚未部署**。雲端 VM 會休眠、也連不到 jct／tnpa，
正式部署要在 Mac 上做（見文末「部署待辦」）。

## 做什麼

- 監測 11 個來源列表頁（`watches.json`）：config 中 enabled 的 12 個來源扣掉 twna
  （robots.txt 全站 `Disallow: /`，只由 Mac 每週抓一次，不再多加監測請求）。
- `group=cloud`（9 個：nuna、critical、psy、tnna、tnma、ni、ahqroc、hospice、itri）：列表區塊有變化
  （或 include_filters 選擇器失效）時，changedetection 以 Apprise 自訂 POST 呼叫 GitHub
  `workflow_dispatch` 觸發 `.github/workflows/update.yml`（`inputs.trigger=changedetection`）。
- `group=local`（jct、tnpa）：雲端抓不到也不可以抓，所以**不觸發** GitHub；只在 changedetection UI
  留變化紀錄，資料仍由 Mac 每日 16:00 的 `scripts/local_update.py` 補抓。
- 每天最多一次完整更新：`update.yml` 第一步跑 `scripts/dispatch_guard.py`，若今天雲端來源已完整
  更新過，排程與 changedetection 觸發都會略過；人工手動觸發不受限。

## 禮貌與合規（方案 §6）

- 每個監測每 24 小時只 GET 一次列表頁（`check_interval_hours`），`fetch_backend=html_requests`，
  不開瀏覽器、不跑 JS。
- User-Agent 逐筆設成 `config/site.py` 的 `SCRAPE["user_agent"]`（表明身分、附 repo 聯絡網址），
  不偽裝瀏覽器 UA；`docker-compose.yml` 清空 `HTTP(S)_PROXY`，不走任何 proxy。
- **不關閉憑證驗證**。hospice、itri 的老式 TWCA 根憑證可能被容器內 Python/OpenSSL 拒收
  （專案爬蟲因此改用 curl）。若這兩個監測報 SSL 錯誤：把監測暫停、照常靠每日排程更新，
  **不要**在 changedetection 打開「忽略 SSL 錯誤」類選項。
- 監測只是「多一個每日 GET」，被監測頁的 robots.txt 與使用條款照舊遵守；任何站方要求停止就移除該監測。

## 檔案

| 檔案 | 用途 |
|---|---|
| `docker-compose.yml` | changedetection.io 0.71.1，只綁 `127.0.0.1:5050`，資料存 named volume |
| `watches.json` | 11 個監測（網址、cloud/local 分組、include_filters）；網址與 config 一致由測試把關 |
| `provision.py` | 依 `watches.json` 經 changedetection API 建立監測（預設 dry-run，只用標準函式庫） |
| `.env.example` | provision 需要的設定範本；複製成 `.env`（已 gitignore） |

## 需要的 secret

| 名稱 | 放哪裡 | 權限／取得方式 |
|---|---|---|
| `GITHUB_DISPATCH_TOKEN` | Mac 上 `deploy/changedetection/.env`（provision 時寫進 changedetection 的通知網址，存在 changedetection datastore volume） | GitHub → Settings → Developer settings → Fine-grained tokens：Repository access 只選 `Healon/nursing-coursetw-lin`；Repository permissions 只開 **Actions: Read and write**（Metadata: Read 會自動帶上）；設到期日（建議 90 天）並排提醒輪替 |
| `CDIO_API_KEY` | 同上 `.env` | changedetection UI → Settings → API 複製 |

- 不需要新增任何 GitHub Actions secret：`update.yml` 用內建 `github.token`，觸發端的 token 只在 Mac。
- Token 外洩風險：持有者只能觸發本 repo 的 workflow（不能改程式碼）；外洩時到 GitHub 撤銷再重跑
  `provision.py --apply --update` 換新。
- 輪替：在 `.env` 換新 token → `python deploy/changedetection/provision.py --apply --update`。

## 部署步驟（Mac）

```bash
cd ~/Projects/nursing-coursetw-lin/deploy/changedetection
cp .env.example .env            # 填 GITHUB_DISPATCH_TOKEN；CDIO_API_KEY 等容器起來後再填
docker compose up -d            # UI：http://localhost:5050
# UI → Settings → API 複製 key 填進 .env 的 CDIO_API_KEY
python3 provision.py            # dry-run：檢查 11 個監測設定（token 已遮罩）
python3 provision.py --apply    # 建立監測
```

驗證觸發鏈（不等真實變化）：在 UI 任一 cloud 監測 → Notifications → 「Send test notification」，
到 GitHub Actions 看 `update-events` 是否出現一筆 `workflow_dispatch` 執行；若今天已更新過，
該次執行會在 Same-day guard 步驟印出「略過」並結束（這也是預期行為）。

## 部署待辦（尚未做）

- [ ] Mac 安裝 Docker Desktop（或 OrbStack／colima），`docker compose up -d`，設定開機自動啟動。
- [ ] 建 fine-grained token（只給本 repo Actions: Read and write），填 `.env`。
- [ ] `provision.py --apply`，確認 11 個監測都建立、首次檢查成功；記錄 hospice／itri 是否有 SSL 錯誤。
- [ ] 「Send test notification」驗證 GitHub workflow_dispatch 觸發成功（回 204、Actions 出現執行）。
- [ ] 觀察一週：include_filters 是否有雜訊誤報（例如頁面內動態欄位），必要時在 UI 加 ignore text。
- [ ] 穩定後再評估是否把 `update.yml` 的每日 cron 拉長（方案 §7 目前不改排程頻率）。
