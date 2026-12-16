# XAU Yahoo 1m / 5m 採集（GitHub Actions 版）

用 Yahoo Finance 抓黃金 1 分鐘與 5 分鐘 K 線，**按月分檔**放在 repo 的 `data/`，
每天自動跑一次並 commit 回 repo。用途：補 OANDA HF 上游停更造成的缺口，並作為長期備援源。

## 為什麼搬到 GitHub 跑

- 雲主機（VM）出口是白名單制，Yahoo / Binance / Dukascopy / Bitfinex 一律 503；
  **GitHub Actions runner 出口正常**，所以抓取搬到 GitHub。
- 免 key、免註冊，`v8/finance/chart` 直接回 JSON。

## 代碼選擇（2026-12-16 實測結論，重要）

| 代碼 | 品種 | 實測 |
|---|---|---|
| `GC=F` | COMEX 期金（連續主力） | ✅ 1m 回 8 天共 9,977 根、5m 回 30 天共 6,955 根 |
| `XAUUSD=X` | 現貨黃金 | ❌ **404**，Yahoo 已下架此代碼 |
| `XAU=X` | 現貨 | ❌ 404 |
| `GLD` | 黃金 ETF | ⚠️ 只有美股 RTH 時段（每日 390 根），不適合做 24h 回測 |

所以本專案默認抓 **`GC=F`**。這代表資料是**期金**而非現貨，與你現有 `XAUUSD`（OANDA 現貨、中價）
不是同一序列：期金有 basis（實測 2026-12-16 期金 3,708 vs 現貨 3,722，約 -0.4%），
且每逢轉倉月會有跳價。**要併進回測必須另立品種或做 basis 調整，不可直接與現檔拼接。**

已驗證缺口覆蓋：`GC=F` 1m 在 2026-12-14、12-15 各 **1,439 根**（約 23.98 小時/日），
兩天都完整，補抓沒有問題。

## 檔案結構

```
fetch_xau_yahoo.py          # 主腳本（純標準庫，無 pandas）
tests/verify_offline.py     # 離線自檢：假 JSON 驗證解析/分月/去重/補缺口/range 映射
.github/workflows/xau_yahoo.yml
requirements.txt            # 只有 --xlsx 需要 openpyxl
data/                       # 落地：GC_1m_YYYY-MM.csv、GC_5m_YYYY-MM.csv
```

## 輸出格式

檔名：`{品種}_{粒度}_{YYYY-MM}.csv`，例 `GC_1m_2026-12.csv`

| 欄位 | 說明 |
|---|---|
| 時間(UTC) | `YYYY-MM-DD HH:MM:SS`，UTC，bar 起始時間 |
| 開盤 / 最高 / 最低 / 收盤 | 該 bar 的 OHLC |
| 成交量 | 期金有量；Yahoo 對部分低活躍分鐘回 `null`，此處留空（不補 0） |
| 來源 | 實際抓到的代碼（`GC=F`），避免與 OANDA 檔混淆 |

編碼 `utf-8-sig`（Excel 直開不亂碼），時間升序，同一時間戳只留最新一筆（冪等）。

## 排程與手動跑

- 自動：每天 **21:30 UTC（05:30 HKT）**，`--days 30` →
  1m 實際取 7 天（Yahoo 上限）、5m 取 1 個月。每日重抓有自我修復效果，漏跑一兩天會自動補回。
- 手動補缺口：Actions → 該 workflow → **Run workflow**，可改 `days`（例如 `7`）或 `symbol`。

## 本地跑

```bash
pip install -r requirements.txt
python tests/verify_offline.py                 # 先驗邏輯（不碰網路）
python fetch_xau_yahoo.py --probe              # 探測代碼/連通性，不落地
python fetch_xau_yahoo.py --days 30            # 日常（1m→7d，5m→1mo）
python fetch_xau_yahoo.py --range 1mo          # 直接指定 range
python fetch_xau_yahoo.py --stats-only         # 只看月檔統計
```

`--xlsx` 會額外輸出同名 `.xlsx`（需 openpyxl）。**建議 repo 只留 CSV**：xlsx 是二進位，
每次寫入整檔變動，git 歷史會膨脹。

## Yahoo 的硬限制（踩過才知道）

1. **1m 只能用 `range=`**：帶 `period1/period2` 會回 **422**，所以不能像其他源那樣分頁回補。
2. **1m 回看上限約 7 天**：再早抓不到，只能靠每日跑累積（本專案的每日 7 天窗口就是為此）。
3. **5m 上限約 1 個月**：`range=1mo` 實測可用，更早需 `3mo/6mo`（未逐一驗證）。
4. **GC=F 是期金**：basis 與轉倉跳價見上。
5. **repo 會長大**：1m 每月約 3 萬根（~2–3 MB），一年 25–35 MB；嫌大可把舊年壓 `.csv.gz` 或放 Release。

## 部署到 GitHub

```bash
# 在目標 repo 根目錄
mkdir -p .github/workflows data
cp -r xau-yahoo/* .
git add .
git commit -m "feat: XAU Yahoo 1m/5m 採集（按月分檔 + Actions 每日增量）"
git push
```

Settings → Actions → Workflow permissions 需為 **Read and write permissions**
（workflow 已宣告 `permissions: contents: write`，但 repo 層級若設唯讀仍會被拒）。
首次部署後手動跑一次（`days=30`）即可把這幾天的缺口一次補齊。

## 驗收自檢（本機已跑過）

- range 映射：1m 30 天 → 夾成 7d；5m 99 天 → 夾成 1mo
- 跨月分檔：11 月 / 12 月各自成檔，邊界不串月
- 缺口日 2026-12-14 / 12-15 有資料
- `close=null` 佔位 bar 被丟棄
- 月檔內時間升序、無重複鍵
- 重複執行行數不變（冪等）
- 不同品種、不同粒度不會串檔
