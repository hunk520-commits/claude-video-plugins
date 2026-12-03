# 台股籌碼追蹤 (tw-chip-tracker)

這個工具回答四個問題：

| 問題 | 指令 |
|---|---|
| 外資、投信的買盤目前放在哪些產業？ | `sectors` |
| 哪些股票被外資或投信連續買超？ | `streak` |
| 某一檔股票的法人買賣情況如何？ | `stock 2330` |
| 哪些股票的 400 張以上大戶持股連續增加？ | `bigholders` |

另外，`report` 會把上面的結果整理成一個可以互動的 HTML 頁面，有四個分頁，個股可以點擊或搜尋。

只需要 Python 3.9 以上版本，不用安裝其他套件。

## 快速開始

```bash
cd tw-chip-tracker

# 1. 抓最近 20 個交易日的三大法人買賣超和收盤價（每次請求間隔 3.5 秒，約 3 分鐘）
python3 chip_tracker.py update --days 20

# 2. 抓集保股權分散表（每週一次，用來看 400 張以上大戶）
python3 chip_tracker.py tdcc-update

# 3. 查詢
python3 chip_tracker.py sectors --days 5            # 近 5 日各產業外資／投信買賣超（億元）
python3 chip_tracker.py streak --min-days 3         # 外資、投信連續買超 3 天以上
python3 chip_tracker.py streak --who trust --min-days 5
python3 chip_tracker.py stock 2330                  # 個股法人明細、連買天數、大戶變化
python3 chip_tracker.py bigholders --weeks 3        # 400 張以上大戶持股連續 3 週增加
python3 chip_tracker.py bigholders --weeks 0 --min-pct 80   # 大戶持股比例 80% 以上

# 4. 產生儀表板
python3 chip_tracker.py report --out chip_report.html
```

建議每天收盤後（約 16:30 之後）執行 `update --days 1` 和 `report`，每週六執行一次 `tdcc-update`。

## 名詞與計算方式

- **外資**：外陸資（不含外資自營商）加上外資自營商的買賣超。
- **投信**和**自營商**：直接使用證交所 T86 報表的欄位。
- **類股金額**：每天的買賣超股數乘以當天收盤價，再按產業加總，單位是億元。不同股價的股票用股數沒辦法直接比較，所以換算成金額。
- **連續買超天數**：從最新交易日往回數，連續買超（或賣超）的天數。正數代表連續買超，負數代表連續賣超。
- **400 張以上大戶**：集保持股分級第 12 到 15 級，也就是持有 400,001 股以上的股東，加總他們的持股比例。
- **連增週數**：400 張以上大戶持股比例連續上升的週數。

## 資料來源

| 資料 | 來源 |
|---|---|
| 三大法人買賣超 | 證交所 T86 `twse.com.tw/rwd/zh/fund/T86` |
| 收盤價 | 證交所 MI_INDEX |
| 集保股權分散表 | `opendata.tdcc.com.tw/getOD.ashx?id=1-5` |
| 產業分類 | `data/industry_map.csv`（上市加上櫃，共 1,925 檔）。可以用 `industry-refresh` 從證交所 openapi 更新上市公司的分類 |

## 限制（請先讀）

1. **「主力」指的是三大法人。** 真正的「主力」通常是看券商分點的進出，但證交所的分點資料有驗證碼，沒辦法自動抓取。這個工具改用外資、投信、自營商，再加上集保的 400 張大戶，當作主力的代理指標。
2. **法人買賣資料目前只有上市股票。** 上櫃股票的分類已經放在對照表裡，但還沒有抓櫃買中心的法人資料。
3. **集保網站只提供最新一週的資料。** 要算「連續 N 週」，必須每週執行一次 `tdcc-update` 累積歷史資料。如果只有一週的資料，`bigholders` 會改成依照持股比例排序。
4. **證交所會封鎖短時間內大量的請求。** 如果出現「因為安全性考量」的錯誤，請等幾分鐘再試，或設定 `CHIP_REQUEST_GAP=5` 拉長間隔。
5. 本工具僅供研究參考，不構成投資建議。
