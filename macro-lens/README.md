# 宏觀透鏡：財經觀察面板

靜態網頁儀表板，數據來自 FRED（聖路易聯邦準備銀行經濟資料庫）、臺灣證券交易所與 Yahoo Finance，不需建置工具，可直接部署到 GitHub Pages、Netlify 或 Vercel。

## 檔案

| 檔案 | 用途 |
| --- | --- |
| `index.html` | 儀表板頁面 |
| `data/fred.js` | 由腳本產生的 FRED 資料（`window.FRED_DATA`） |
| `scripts/fetch_fred.py` | 下載 FRED、證交所、Yahoo 資料並計算指標，只用 Python 標準函式庫 |
| `../.github/workflows/update-fred.yml` | 平日每天 22:17 UTC 自動更新資料並提交 |

## 更新資料

```bash
python3 macro-lens/scripts/fetch_fred.py
```

使用 FRED 公開的 CSV 下載端點（`fred.stlouisfed.org/graph/fredgraph.csv`），不需要 API key。FRED 的 JSON API 不允許瀏覽器跨網域呼叫，所以改成先由腳本抓好資料，網頁再讀取產生的檔案。用 `<script>` 載入，直接開啟本機檔案也能顯示。

## 各區塊資料來源

| 區塊 | FRED 數列 |
| --- | --- |
| 行情列 | 台股加權（證交所）、黃金（Yahoo：GC=F）、SP500、NASDAQCOM、DJIA、NIKKEI225、DTWEXBGS、DGS10、DGS2、VIXCLS、DCOILWTICO、CBBTCUSD、DEXTAUS、DEXJPUS、DEXUSEU |
| 關鍵指標 | CPIAUCSL、PCEPILFE、DFEDTARU、UNRATE、T10Y2Y、VIXCLS |
| 政策利率與通膨 | DFEDTARU、CPIAUCSL（近 10 年月資料） |
| 殖利率曲線 | DGS3MO、DGS6MO、DGS1、DGS2、DGS3、DGS5、DGS7、DGS10、DGS20、DGS30 |
| 資產表現 | 行情列的指數、商品與匯率數列（含台股、黃金） |
| 風險溫度計 | VIX、高收益債利差、S&P 500 相對 125 日均線、美元 1 個月變動，各取過去 5 年百分位 |
| 美國經濟數據 | PAYEMS、UNRATE、ICSA、CPIAUCSL、CPILFESL、PCEPILFE、A191RL1Q225SBEA、RSAFS、INDPRO、UMCSENT、MORTGAGE30US、BAMLH0A0HYM2 |

標題、導言與「本週觀察重點」由數據自動產生。

**美股類股熱度：** 以 11 檔 SPDR 類股 ETF 收盤價計算前一交易日、近 1 個月、今年以來報酬（Yahoo Finance）。

**台股與黃金：** 台股加權指數取自證交所每月成交資訊（FMTQIK），黃金為 COMEX 黃金期貨收盤價（Yahoo Finance 非官方 API）。

台股、黃金、類股這三項若當天抓取失敗，會沿用上一次的數值，不影響其他資料更新。

**仍為示範內容：** 即將公布的行事曆，日期為預估。

## 注意

- FRED 上部分數列（如 S&P 500、道瓊、日經）有版權限制，公開轉載前請確認 FRED 的使用條款。
- 各數列更新頻率不同（日、週、月、季），頁面上每個數字都標示其資料期間。
- 2025 年 10 月美國政府停擺期間 CPI 未公布，因此 2026 年 10 月沒有 CPI 年增率，圖表上該月會空缺。

## 本機預覽

```bash
cd macro-lens && python3 -m http.server 8000
# 開啟 http://localhost:8000
```

## 部署（GitHub Pages）

`.github/workflows/deploy-pages.yml` 會把 `macro-lens/` 發布到 GitHub Pages，在三種情況下觸發：推送網頁變更、FRED 資料更新完成、手動執行。

第一次使用前，到 repo 的 **Settings → Pages → Build and deployment → Source** 選 **GitHub Actions**。

網址：https://hunk520-commits.github.io/claude-video-plugins/
