# Repository Instructions (`stock-strategies-only`)

## 1. 說明網頁同步規則（`docs/readme/index.html`）

只要本次修改涉及下列功能、排程、評分邏輯、策略參數、Google Sheet 欄位或架構流程，**完成程式碼修改後必須一併局部更新 [docs/readme/index.html](docs/readme/index.html)**（不要整份重寫，只改受影響的章節與內嵌 JS 資料）。

### 模組與章節對照表

| 修改的檔案／目錄 | 對應章節（錨點） | 需同步檢查的內容 |
|---|---|---|
| `main.py`、`premarket.py`、`stock_strategies/notify.py`、`stock_strategies/presentation.py`、`stock_strategies/report.py` | Ch.01 一天怎麼跑（`#daily-flow`） | 排程時間、執行步驟說明、手機造型 `lineMessages.premarket` / `lineMessages.daily` 範例（確認筆數與清單一致） |
| `stock_strategies/evaluate.py`、`stock_strategies/indicators.py`、`stock_strategies/volume.py`、`stock_strategies/backtest.py`、`stock_strategies/config.py` | Ch.02 選股評分模擬器（`#scoring`） | ETF 自動偵測／免基本面重加權規則、技術與回測門檻、降級邏輯、環形儀表說明 |
| `stock_strategies/night_session.py`、`stock_strategies/night_validation.py`、`scripts/backfill_night_validation.py` | Ch.03 夜盤動態門檻（`#night`） | 動態門檻百分位／視窗天數、五級實測數據 `NIGHT_DATA`、門檻比較條、Hero 統計數字（`#top`） |
| `stock_strategies/holdings.py` | Ch.04 持股出場監控試算器（`#holdings`） | `SELL` / `WARN` / `HOLD` 規則、停損／停利／持有上限／移動回撤／MA20／放量滯漲參數 |
| `stock_strategies/sheet.py`、`stock_strategies/performance.py`、`scripts/sync_tw_stocks.py`、`scripts/sync_strategies.py`、`scripts/migrate_sheet_zh.py` | Ch.05 Google Sheet 設計（`#sheets`） | `SHEETS` 物件各分頁欄位說明、公式欄提醒、`_下拉來源分頁` 數量與清單、Hero 台股／ETF 檔數（`#top`） |
| `strategies/*.json`、`strategies/SCHEMA.md`、`stock_strategies/loader.py` | Ch.06 策略庫比較（`#strategies`）＋ Ch.02（`#scoring`） | 策略卡片參數，以及內嵌 JS 的 `STRATS` 模擬器參數（權重、門檻、大盤均線週期） |
| `worker/stock-cron-trigger.js`、`worker/cloudflare.config.ts`、`.github/workflows/*.yml`、`api/`、`web/` | Ch.07 系統架構（`#arch`） | SVG 架構圖節點、Cron 時間、報告 URL 格式（`/p/YYYY-MM-DD`、`/r/YYYY-MM-DD`）、KV 保存天數 |
| `tests/`（數量大幅增減）、常見使用問題變更 | Hero KPI（`#top`）或 Ch.08 FAQ（`#faq`） | 測試總數、FAQ 問答與日常檢查清單 `CHECKS` |

> 若本次只是純內部重構、型別／註解調整、或測試微調，沒有改變使用者可見行為與數字，可略過更新說明網頁，並在回覆中簡短註明。

### 更新 `docs/readme/index.html` 的原則

1. **維持單檔自包含與離線可用**：不要加入任何外部 CDN、字型、圖片或 `http(s)` `<script>`/`<link>` 資源。
2. **維持口語化正體中文**：說明文字簡明直白，延續既有章節與視覺風格（淺色／深色主題 CSS 變數）。
3. **保持內部數據一致**：例如 `lineMessages.daily` 標題的 `BUY / WATCH / SKIP` 數量要與內文清單相符；`_下拉來源分頁 (N)` 標題數量要與 `SHEETS.lookups.cols` 列數相符；模擬器預設案例分數需與公式計算一致。
4. **改完必做驗證**：
   - 抽出 `<script>...</script>` 內容執行 `node --check`，確認無 JS 語法錯誤。
   - 確認所有 `document.getElementById("...")` 引用的 ID 都存在於 HTML 中，且主要標籤（`section`、`div`、`script`、`style`、`svg`）成對完整。
   - 確認無新增外部 CDN / `http(s)` `src` 或 `href` 引用。

## 2. 領域契約與高風險規則

- **無前視偏差（Point-in-time）與夜盤對齊**：
  - 動態波動門檻（夜盤 250 日／個股 120 日）計算時必須**嚴格排除當日**，不可使用全期間統計。
  - `TaiwanFuturesDaily` 夜盤與 `TAIEX` 採**同日 `lag=0`** 對齊（排除價差單、取最大量近月）；時區統一台灣 `UTC+8`。
- **一檔一策略與 ETF 特例**：
  - `觀察清單` 每檔可套用不同 `strategies/*.json`。調整濾鏡（如大盤均線 20/60）、評估、績效結算或持股繼承時，必須從該股策略讀取參數，不可退回寫死讀全域 `CONFIG`。
  - ETF（`00` 開頭）須維持自動略過基本面與權重按比例重算。
- **Google Sheet 中英文邊界與公式欄**：
  - 分頁／表頭統一為正體中文，並由 `stock_strategies/sheet.py` 轉回英文內部 key；商業邏輯、API 與前端不要直接綁定中文表頭字串。
  - `觀察清單` 與 `持股監控` 的公式欄（代號、名稱、類股分類）由 `ARRAYFORMULA + VLOOKUP` 展開（Google Sheets 內 `INDEX/MATCH` 在 `ARRAYFORMULA` 不會逐列展開），不可改壞或引導手動覆寫；股票代號須維持純文字以保留 ETF 前導零（如 `0050`、`00981A`）。
- **通知與報告契約**：
  - `08:00` 盤前與 `14:30` 收盤維持各 **1 則重點摘要 + HTML 連結**（`/p/YYYY-MM-DD`、`/r/YYYY-MM-DD`），不要改回多則洗版；`stock_strategies/presentation.py` 維持純 Python（不引入 `numpy` / `pandas`）。

## 3. Repo 陷阱與安全／部署守則

- **不要改錯排程檔**：根目錄的 `daily.yml` 與 `premarket.yml` 為舊的重複檔，**真正生效的是 `.github/workflows/` 底下的檔案**。
- **不要提交機密**：Token、Webhook、憑證檔不可寫入 Git repo 或印在輸出中。
- **不要擅自觸發會發真實通知的排程**：除非使用者明確要求，否則不要手動執行 `daily.yml`、`premarket.yml`、`line-smoke-test.yml`、`telegram-smoke-test.yml`。
- **Cloudflare Worker 部署邊界**：`worker/stock-cron-trigger.js`（設定見 `worker/cloudflare.config.ts`）維持零外部依賴與 Bearer token 常數時間比對；重新部署時不可覆蓋或遺漏既有 `REPORTS_KV` binding、`GITHUB_TOKEN` / `REPORT_UPLOAD_TOKEN` secrets 與 cron triggers。

## 4. 驗證與 CI 指令

對應 `.github/workflows/ci.yml` 的 3 組檢查：
- **後端**：`uv run pytest -q`（`pyproject.toml` 預設 `addopts = "-m 'not live'"`；真實 FinMind API 測試須標記 `@pytest.mark.live`，不可混進預設流程）。
- **Worker**：`node --test worker/stock-cron-trigger.test.mjs`。
- **前端**：`cd web && npm test && npm run check && npm run build`。

> 本機若缺少 `pytest` / `uv` 依賴，請至少做語法檢查，並在回覆中明確註明哪些項目交由 GitHub Actions CI 驗證。
