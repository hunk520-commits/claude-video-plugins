#!/usr/bin/env python3
"""台股籌碼追蹤工具 (TW Chip Tracker)

功能
  update        抓取證交所「三大法人買賣超日報」與收盤價，存入本機 SQLite
  tdcc-update   抓取集保「股權分散表」(每週)，存入本機 SQLite
  sectors       各類股 外資 / 投信 買賣超金額排行 → 看主力資金放在哪個產業
  streak        外資 / 投信 連續買超的個股 (連續性買盤)
  stock CODE    查詢個股的法人買賣明細、連買天數、400 張以上大戶持股變化
  bigholders    400 張以上大戶持股比例「連續 N 週增加」或高於門檻的個股
  report        產生 HTML 儀表板

只用 Python 標準函式庫，不需要安裝套件。
資料單位：張 = 1000 股；金額以「買賣超股數 × 當日收盤價」估算，單位：億元。
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import html
import io
import json
import os
import sqlite3
import sys
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("CHIP_DB", HERE / "data" / "chip.db"))
INDUSTRY_CSV = HERE / "data" / "industry_map.csv"
# 每週集保快照 (只存 400 張以上相關分級與合計)，提交進 git 以累積歷史
TDCC_HISTORY_DIR = Path(os.environ.get("CHIP_TDCC_HISTORY", HERE / "data" / "tdcc_history"))
HISTORY_LEVELS = (12, 13, 14, 15, 17)
# 每日法人買賣超 + 收盤價快照，提交進 git，讓雲端排程每天接續累積
DAILY_DIR = Path(os.environ.get("CHIP_DAILY_DIR", HERE / "data" / "daily"))

TWSE_T86 = "https://www.twse.com.tw/rwd/zh/fund/T86?date={d}&selectType=ALLBUT0999&response=json"
TWSE_PRICE = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={d}&type=ALLBUT0999&response=json"
# 櫃買中心 (上櫃)：新版網站優先，失敗再試舊版
TPEX_INST_URLS = (
    "https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?type=Daily&sect=EW&date={slash}&response=json",
    "https://www.tpex.org.tw/web/stock/3insti/daily_trade/3itrade_hedge_result.php?l=zh-tw&se=EW&t=D&d={roc}&o=json",
)
TPEX_PRICE_URLS = (
    "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date={slash}&type=EW&response=json",
    "https://www.tpex.org.tw/web/stock/aftertrading/daily_close_quotes/stk_quote_result.php?l=zh-tw&d={roc}&se=EW&o=json",
)
TWSE_INDUSTRY_API = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
TDCC_URL = "https://opendata.tdcc.com.tw/getOD.ashx?id=1-5"

# 證交所對短時間大量請求會封鎖 IP，每次請求間隔 (秒)
REQUEST_GAP = float(os.environ.get("CHIP_REQUEST_GAP", "3.5"))
UA = "Mozilla/5.0 (tw-chip-tracker)"

# 集保持股分級：12=400,001-600,000 股 … 15=1,000,001 股以上 → 合計即「400 張以上大戶」
BIG_LEVELS = (12, 13, 14, 15)
# 集保持股分級 15 = 1000 張以上
K_LEVELS = (15,)

# TWSE openapi 產業別代碼 → 名稱
INDUSTRY_CODES = {
    "01": "水泥工業", "02": "食品工業", "03": "塑膠工業", "04": "紡織纖維", "05": "電機機械",
    "06": "電器電纜", "08": "玻璃陶瓷", "09": "造紙工業", "10": "鋼鐵工業", "11": "橡膠工業",
    "12": "汽車工業", "14": "建材營造業", "15": "航運業", "16": "觀光餐旅", "17": "金融保險業",
    "18": "貿易百貨業", "19": "綜合", "20": "其他業", "21": "化學工業", "22": "生技醫療業",
    "23": "油電燃氣業", "24": "半導體業", "25": "電腦及週邊設備業", "26": "光電業",
    "27": "通信網路業", "28": "電子零組件業", "29": "電子通路業", "30": "資訊服務業",
    "31": "其他電子業", "32": "文化創意業", "33": "農業科技業", "35": "綠能環保",
    "36": "數位雲端", "37": "運動休閒", "38": "居家生活",
}

_last_request = 0.0


# ───────────────────────────── 基礎工具 ─────────────────────────────
def http_get(url: str, timeout: int = 30) -> bytes:
    global _last_request
    wait = REQUEST_GAP - (time.time() - _last_request)
    if wait > 0:
        time.sleep(wait)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    finally:
        _last_request = time.time()


def to_int(s) -> int:
    s = str(s).replace(",", "").strip()
    if s in ("", "--", "---", "X"):
        return 0
    try:
        return int(float(s))
    except ValueError:
        return 0


def to_float(s):
    s = str(s).replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS inst (
            date TEXT, code TEXT, name TEXT,
            foreign_net INTEGER, trust_net INTEGER, dealer_net INTEGER, total_net INTEGER,
            PRIMARY KEY (date, code));
        CREATE TABLE IF NOT EXISTS price (
            date TEXT, code TEXT, close REAL, volume INTEGER, PRIMARY KEY (date, code));
        CREATE TABLE IF NOT EXISTS tdcc (
            date TEXT, code TEXT, level INTEGER, holders INTEGER, shares INTEGER, pct REAL,
            PRIMARY KEY (date, code, level));
        CREATE TABLE IF NOT EXISTS fetched (kind TEXT, date TEXT, status TEXT, PRIMARY KEY (kind, date));
        """
    )
    load_tdcc_history(con)
    load_daily_history(con)
    return con


def load_industry() -> dict[str, tuple[str, str]]:
    """code -> (name, industry)"""
    m = {}
    if INDUSTRY_CSV.exists():
        with open(INDUSTRY_CSV, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                m[r["code"]] = (r["name"], r["industry"])
    return m


_MARKET = None


def market_of(code: str) -> str:
    """上市 / 上櫃 / 空字串 (ETF 等)"""
    global _MARKET
    if _MARKET is None:
        _MARKET = {}
        if INDUSTRY_CSV.exists():
            with open(INDUSTRY_CSV, encoding="utf-8") as f:
                _MARKET = {r["code"]: r["market"] for r in csv.DictReader(f)}
    return _MARKET.get(code, "")


def lots(shares: int) -> int:
    return round(shares / 1000)


def fmt_lots(shares: int) -> str:
    return f"{lots(shares):+,}"


def fmt_yi(x: float) -> str:
    return f"{x / 1e8:+,.2f}"


def trading_dates(con, n: int) -> list[str]:
    rows = con.execute("SELECT DISTINCT date FROM inst ORDER BY date DESC LIMIT ?", (n,)).fetchall()
    return [r[0] for r in rows][::-1]


def print_table(headers, rows, aligns=None):
    def w(s):  # 中文字元以 2 格寬計算
        return sum(2 if ord(c) > 0x2E80 else 1 for c in str(s))

    widths = [max(w(h), *(w(r[i]) for r in rows)) if rows else w(h) for i, h in enumerate(headers)]
    aligns = aligns or ["<"] * len(headers)

    def cell(s, i):
        pad = widths[i] - w(s)
        return (" " * pad + str(s)) if aligns[i] == ">" else (str(s) + " " * pad)

    print("  ".join(cell(h, i) for i, h in enumerate(headers)))
    print("  ".join("-" * x for x in widths))
    for r in rows:
        print("  ".join(cell(c, i) for i, c in enumerate(r)))


# ───────────────────────────── 資料抓取 ─────────────────────────────
def parse_t86(payload: dict) -> list[tuple]:
    """回傳 (code, name, foreign, trust, dealer, total)。外資 = 外陸資(不含自營) + 外資自營商。"""
    out = []
    for r in payload.get("data", []):
        code = r[0].strip()
        out.append((code, r[1].strip(), to_int(r[4]) + to_int(r[7]), to_int(r[10]), to_int(r[11]), to_int(r[18])))
    return out


def parse_prices(payload: dict) -> list[tuple]:
    for t in payload.get("tables", []):
        f = t.get("fields") or []
        if "證券代號" in f and "收盤價" in f:
            ic, ip, iv = f.index("證券代號"), f.index("收盤價"), f.index("成交股數")
            return [(r[ic].strip(), to_float(r[ip]), to_int(r[iv])) for r in t["data"]]
    return []


def fetch_day(con, d: str, force=False) -> bool:
    """抓一天；回傳是否為交易日。"""
    if not force:
        row = con.execute("SELECT status FROM fetched WHERE kind='twse' AND date=?", (d,)).fetchone()
        has_price = con.execute("SELECT 1 FROM price WHERE date=? LIMIT 1", (d,)).fetchone()
        if row and (row[0] != "ok" or has_price):
            return row[0] == "ok"
    t86 = json.loads(http_get(TWSE_T86.format(d=d)))
    if t86.get("stat") != "OK" or not t86.get("data"):
        # 只有過去的日期才記為休市；今天/最近兩天可能只是資料還沒公布，下次要再抓
        if dt.datetime.strptime(d, "%Y%m%d").date() < dt.date.today() - dt.timedelta(days=2):
            con.execute("INSERT OR REPLACE INTO fetched VALUES ('twse', ?, 'closed')", (d,))
            con.commit()
        return False
    rows = parse_t86(t86)
    prices = parse_prices(json.loads(http_get(TWSE_PRICE.format(d=d))))
    if not prices:
        raise RuntimeError("收盤價資料抓取失敗")
    con.executemany("INSERT OR REPLACE INTO inst VALUES (?,?,?,?,?,?,?)", [(d, *r) for r in rows])
    con.executemany("INSERT OR REPLACE INTO price VALUES (?,?,?,?)", [(d, *p) for p in prices])
    con.execute("INSERT OR REPLACE INTO fetched VALUES ('twse', ?, 'ok')", (d,))
    con.commit()
    return True


# ───────────────────────────── 上櫃 (櫃買中心) ─────────────────────────────
def _tpex_table(payload: dict):
    """回傳 (fields, rows)。新版格式為 tables[]，舊版為 aaData (沒有欄位名稱)。"""
    for t in payload.get("tables") or []:
        if t.get("data"):
            return [str(f) for f in (t.get("fields") or [])], t["data"]
    if payload.get("aaData"):
        return [], payload["aaData"]
    return [], []


def _find(fields, must, exclude=()):
    for i, f in enumerate(fields):
        f2 = f.replace(" ", "")
        if all(m in f2 for m in must) and not any(x in f2 for x in exclude):
            return i
    return None


def parse_tpex_inst(payload: dict) -> list[tuple]:
    """回傳 (code, name, foreign, trust, dealer, total)，欄位依名稱定位，找不到時用舊版 24 欄位置。"""
    fields, data = _tpex_table(payload)
    idx = None
    if fields:
        # 新版欄位名稱可能是「外資及陸資(不含外資自營商)-買賣超股數」這類組合，依關鍵字找
        f_ex = _find(fields, ("外資", "不含", "買賣超"))
        f_dl = _find(fields, ("外資自營商", "買賣超"), exclude=("不含",))
        f_all = _find(fields, ("外資及陸資", "合計", "買賣超")) or _find(fields, ("外資及陸資", "買賣超"), exclude=("不含",))
        tr = _find(fields, ("投信", "買賣超"))
        dl = _find(fields, ("自營商", "合計", "買賣超"), exclude=("外資",))
        dl_self = _find(fields, ("自營商", "自行", "買賣超"), exclude=("外資",))
        dl_hedge = _find(fields, ("自營商", "避險", "買賣超"), exclude=("外資",))
        tot = _find(fields, ("三大法人", "買賣超"))
        if tr is not None and tot is not None and (f_all is not None or f_ex is not None):
            idx = dict(f_ex=f_ex, f_dl=f_dl, f_all=f_all, tr=tr, dl=dl, dl_self=dl_self, dl_hedge=dl_hedge, tot=tot)
    if idx is None:  # 舊版 24 欄：代號,名稱,外資(不含)買賣超x3,外資自營x3,外資合計x3,投信x3,自營自行x3,自營避險x3,自營合計x3,三大法人
        if not data or len(data[0]) < 24:
            return []
        idx = dict(f_ex=None, f_dl=None, f_all=10, tr=13, dl=22, dl_self=None, dl_hedge=None, tot=23)
    out = []
    for r in data:
        code = str(r[0]).strip()
        if not code:
            continue
        g = lambda k: to_int(r[idx[k]]) if idx[k] is not None else 0  # noqa: E731
        foreign = g("f_all") if idx["f_all"] is not None else g("f_ex") + g("f_dl")
        dealer = g("dl") if idx["dl"] is not None else g("dl_self") + g("dl_hedge")
        out.append((code, str(r[1]).strip(), foreign, g("tr"), dealer, g("tot")))
    return out


def parse_tpex_prices(payload: dict) -> list[tuple]:
    fields, data = _tpex_table(payload)
    ic = _find(fields, ("代號",)) if fields else 0
    ip = _find(fields, ("收盤",)) if fields else 2
    iv = _find(fields, ("成交股數",)) if fields else 7
    if ic is None or ip is None:
        return []
    return [(str(r[ic]).strip(), to_float(r[ip]), to_int(r[iv]) if iv is not None and iv < len(r) else 0) for r in data]


def tpex_dates(d: str) -> dict:
    y, m, dd = int(d[:4]), d[4:6], d[6:]
    return {"slash": f"{y}/{m}/{dd}", "roc": f"{y - 1911}/{m}/{dd}"}


def _tpex_json(urls, d, parser):
    last = None
    for u in urls:
        try:
            rows = parser(json.loads(http_get(u.format(**tpex_dates(d)))))
            if rows:
                return rows
        except Exception as e:  # noqa: BLE001
            last = e
    if last:
        raise last
    return []


def fetch_tpex_day(con, d: str, force=False) -> bool:
    """抓上櫃一天 (需在上市已確認為交易日後呼叫)。失敗不標記，下次 update 會重試。"""
    if not force and con.execute("SELECT 1 FROM fetched WHERE kind='tpex' AND date=? AND status='ok'", (d,)).fetchone():
        return True
    rows = _tpex_json(TPEX_INST_URLS, d, parse_tpex_inst)
    prices = _tpex_json(TPEX_PRICE_URLS, d, parse_tpex_prices)
    if not rows or not prices:
        raise RuntimeError("上櫃法人或收盤價資料為空")
    con.executemany("INSERT OR REPLACE INTO inst VALUES (?,?,?,?,?,?,?)", [(d, *r) for r in rows])
    con.executemany("INSERT OR REPLACE INTO price VALUES (?,?,?,?)", [(d, *p) for p in prices])
    con.execute("INSERT OR REPLACE INTO fetched VALUES ('tpex', ?, 'ok')", (d,))
    con.commit()
    return True


def cmd_update(a):
    con = db()
    day = dt.date.today() if not a.end else dt.datetime.strptime(a.end, "%Y%m%d").date()
    got, tries = 0, 0
    while got < a.days and tries < a.days * 2 + 15:
        tries += 1
        if day.weekday() < 5:
            d = day.strftime("%Y%m%d")
            try:
                ok = fetch_day(con, d, force=a.force and got == 0)
            except Exception as e:  # noqa: BLE001
                print(f"  {d} 失敗：{e}（若連續失敗，可能被證交所暫時封鎖，請稍後再試或加大 CHIP_REQUEST_GAP）")
                ok = False
            otc = ""
            if ok and a.otc:
                try:
                    fetch_tpex_day(con, d, force=a.force and got == 0)
                    otc = " 上櫃✓"
                except Exception as e:  # noqa: BLE001
                    otc = f" 上櫃✗ ({e})"
            if ok:
                got += 1
                save_daily_snapshot(con, d)
                print(f"  {d} 上市✓{otc} ({got}/{a.days})")
        day -= dt.timedelta(days=1)
    print(f"完成，資料庫：{DB_PATH}")


DAILY_FIELDS = ["code", "name", "foreign_net", "trust_net", "dealer_net", "total_net", "close", "volume"]


def save_daily_snapshot(con, d: str):
    """把某一天的法人與收盤價寫成 data/daily/<d>.csv.gz；內容沒變就不改檔，避免 git 出現無意義變更。"""
    srcs = [r[0] for r in con.execute("SELECT kind FROM fetched WHERE date=? AND status='ok' ORDER BY kind", (d,))]
    rows = con.execute(
        """SELECT i.code, i.name, i.foreign_net, i.trust_net, i.dealer_net, i.total_net, p.close, p.volume
           FROM inst i LEFT JOIN price p USING(date, code) WHERE i.date=? ORDER BY i.code""", (d,)).fetchall()
    if not rows or "twse" not in srcs:
        return None
    buf = io.StringIO()
    buf.write(f"#sources={','.join(srcs)}\n")
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(DAILY_FIELDS)
    w.writerows(rows)
    DAILY_DIR.mkdir(parents=True, exist_ok=True)
    path = DAILY_DIR / f"{d}.csv.gz"
    write_gz_if_changed(path, buf.getvalue())
    return path


def load_daily_history(con) -> int:
    """載入 git 裡的每日快照 (資料庫已有完整來源的日期會跳過)。"""
    if not DAILY_DIR.exists():
        return 0
    have = defaultdict(set)
    for k, d in con.execute("SELECT kind, date FROM fetched WHERE status='ok'"):
        have[d].add(k)
    n = 0
    for path in sorted(DAILY_DIR.glob("*.csv.gz")):
        d = path.name[:8]
        lines = gzip.decompress(path.read_bytes()).decode("utf-8").splitlines()
        srcs = set(lines[0].split("=", 1)[1].split(",")) if lines and lines[0].startswith("#sources=") else {"twse"}
        if srcs <= have[d]:
            continue
        rdr = csv.DictReader(lines[1:])
        inst, price = [], []
        for r in rdr:
            inst.append((d, r["code"], r["name"], int(r["foreign_net"]), int(r["trust_net"]), int(r["dealer_net"]),
                         int(r["total_net"])))
            if r["close"] not in ("", "None") or r["volume"] not in ("", "None"):
                close = float(r["close"]) if r["close"] not in ("", "None") else None
                price.append((d, r["code"], close, int(r["volume"]) if r["volume"] not in ("", "None") else None))
        con.executemany("INSERT OR REPLACE INTO inst VALUES (?,?,?,?,?,?,?)", inst)
        con.executemany("INSERT OR REPLACE INTO price VALUES (?,?,?,?)", price)
        con.executemany("INSERT OR REPLACE INTO fetched VALUES (?, ?, 'ok')", [(k, d) for k in srcs])
        n += 1
    con.commit()
    return n


def cmd_export_daily(_a):
    """把資料庫裡已有的每個交易日都輸出成每日快照。"""
    con = db()
    dates = [r[0] for r in con.execute("SELECT DISTINCT date FROM inst ORDER BY date")]
    n = sum(1 for d in dates if save_daily_snapshot(con, d))
    print(f"已輸出 {n} 天的每日快照到 {DAILY_DIR}")


def parse_tdcc_csv(text: str) -> list[tuple]:
    rows = []
    rdr = csv.reader(io.StringIO(text))
    next(rdr, None)
    for r in rdr:
        if len(r) < 6:
            continue
        date, code, level = r[0].strip(), r[1].strip(), to_int(r[2])
        rows.append((date, code, level, to_int(r[3]), to_int(r[4]), to_float(r[5]) or 0.0))
    return rows


def cmd_tdcc_update(a):
    con = db()
    if a.file:
        text = Path(a.file).read_bytes()
    else:
        text = http_get(TDCC_URL, timeout=120)
    for enc in ("utf-8-sig", "big5", "cp950"):
        try:
            text = text.decode(enc)
            break
        except (UnicodeDecodeError, AttributeError):
            continue
    rows = parse_tdcc_csv(text)
    if not rows:
        sys.exit("集保資料為空，未寫入")
    con.executemany("INSERT OR REPLACE INTO tdcc VALUES (?,?,?,?,?,?)", rows)
    con.commit()
    dates = sorted({r[0] for r in rows})
    print(f"集保股權分散表：寫入 {len(rows):,} 筆，資料日期 {', '.join(dates)}")
    for path in save_tdcc_history(rows):
        print(f"已存歷史快照：{path}")
    print("提示：集保每週五後更新一次，請每週執行一次 tdcc-update 累積歷史，才能計算『連續 N 週』。")


def write_gz_if_changed(path: Path, text: str) -> bool:
    """內容相同就不寫檔。比較的是解壓後的內容：不同 Python/zlib 版本壓出的位元組
    (例如 gzip 標頭的 OS 欄位) 可能不同，比對位元組會讓 git 每次都誤判有變更。"""
    raw = text.encode("utf-8")
    if path.exists():
        try:
            if gzip.decompress(path.read_bytes()) == raw:
                return False
        except (OSError, EOFError):
            pass
    path.write_bytes(gzip.compress(raw, mtime=0))
    return True


def save_tdcc_history(rows) -> list[Path]:
    """每個資料日存一個 gzip CSV；已存在則覆寫 (同一週重抓結果相同)。"""
    TDCC_HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    by = defaultdict(list)
    for r in rows:
        if r[2] in HISTORY_LEVELS:
            by[r[0]].append(r)
    out = []
    for d, rs in by.items():
        path = TDCC_HISTORY_DIR / f"{d}.csv.gz"
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(["date", "code", "level", "holders", "shares", "pct"])
        w.writerows(sorted(rs, key=lambda r: (r[1], r[2])))
        write_gz_if_changed(path, buf.getvalue())
        out.append(path)
    return out


def load_tdcc_history(con) -> int:
    """把 git 裡的歷史快照載入資料庫 (只載入資料庫還沒有的日期)。"""
    if not TDCC_HISTORY_DIR.exists():
        return 0
    have = {r[0] for r in con.execute("SELECT DISTINCT date FROM tdcc")}
    n = 0
    for path in sorted(TDCC_HISTORY_DIR.glob("*.csv.gz")):
        if path.name[:8] in have:
            continue
        rdr = csv.reader(io.StringIO(gzip.decompress(path.read_bytes()).decode("utf-8")))
        next(rdr, None)
        rows = [(r[0], r[1], int(r[2]), int(r[3]), int(r[4]), float(r[5])) for r in rdr if len(r) >= 6]
        con.executemany("INSERT OR REPLACE INTO tdcc VALUES (?,?,?,?,?,?)", rows)
        n += 1
    con.commit()
    return n


def cmd_industry_refresh(_a):
    """從證交所 openapi 更新上市公司產業別 (保留原有上櫃資料)。"""
    data = json.loads(http_get(TWSE_INDUSTRY_API))
    m = {}
    if INDUSTRY_CSV.exists():
        with open(INDUSTRY_CSV, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                m[r["code"]] = r
    n = 0
    for r in data:
        code = r.get("公司代號", "").strip()
        ind = INDUSTRY_CODES.get(str(r.get("產業別", "")).strip().zfill(2))
        if code and ind:
            m[code] = {"code": code, "name": r.get("公司簡稱", "").strip(), "market": "上市", "industry": ind}
            n += 1
    with open(INDUSTRY_CSV, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["code", "name", "market", "industry"])
        w.writeheader()
        w.writerows(sorted(m.values(), key=lambda x: x["code"]))
    print(f"已更新 {n} 家上市公司產業別")


# ───────────────────────────── 分析 ─────────────────────────────
def load_window(con, dates):
    """回傳 {code: {date: (name, f, t, d, tot, close)}}"""
    if not dates:
        return {}
    q = ",".join("?" * len(dates))
    rows = con.execute(
        f"""SELECT i.date, i.code, i.name, i.foreign_net, i.trust_net, i.dealer_net, i.total_net, p.close
            FROM inst i LEFT JOIN price p ON p.date=i.date AND p.code=i.code
            WHERE i.date IN ({q})""",
        dates,
    ).fetchall()
    out = defaultdict(dict)
    for d, c, n, f, t, de, tot, close in rows:
        out[c][d] = (n, f, t, de, tot, close or 0.0)
    return out


def sector_flows(con, days: int, top: int = 3):
    dates = trading_dates(con, days)
    ind = load_industry()
    data = load_window(con, dates)
    agg = defaultdict(lambda: {"f": 0.0, "t": 0.0, "d": 0.0, "stocks": defaultdict(float), "fstocks": defaultdict(float),
                               "tstocks": defaultdict(float), "n_buy_f": set(), "n_buy_t": set()})
    for code, byd in data.items():
        if code not in ind:
            continue  # ETF、存託憑證等不列入產業統計 (上市+上櫃普通股)
        name, sector = ind[code]
        for d, (_n, f, t, de, _tot, close) in byd.items():
            s = agg[sector]
            s["f"] += f * close
            s["t"] += t * close
            s["d"] += de * close
            s["fstocks"][code] += f * close
            s["tstocks"][code] += t * close
    result = []
    for sector, s in agg.items():
        def tops(dct, sign):
            items = sorted(dct.items(), key=lambda kv: kv[1] * sign, reverse=True)
            return [(c, ind[c][0], v) for c, v in items[:top] if v * sign > 0]

        result.append({
            "sector": sector, "foreign": s["f"], "trust": s["t"], "dealer": s["d"],
            "combo": s["f"] + s["t"],
            "f_top": tops(s["fstocks"], 1), "t_top": tops(s["tstocks"], 1),
            "f_buy_n": sum(1 for v in s["fstocks"].values() if v > 0),
            "t_buy_n": sum(1 for v in s["tstocks"].values() if v > 0),
        })
    result.sort(key=lambda x: x["combo"], reverse=True)
    return dates, result


def cmd_sectors(a):
    con = db()
    dates, res = sector_flows(con, a.days)
    if not dates:
        sys.exit("資料庫沒有資料，請先執行：python chip_tracker.py update --days 20")
    print(f"\n各類股法人買賣超（{dates[0]}～{dates[-1]}，{len(dates)} 個交易日，單位：億元，依 外資+投信 排序）\n")
    rows = []
    for r in res:
        rows.append([r["sector"], fmt_yi(r["foreign"]), fmt_yi(r["trust"]), fmt_yi(r["combo"]), fmt_yi(r["dealer"]),
                     " ".join(n for _, n, _ in r["f_top"]) or "-", " ".join(n for _, n, _ in r["t_top"]) or "-"])
    print_table(["產業", "外資", "投信", "外資+投信", "自營商", "外資主買", "投信主買"], rows,
                ["<", ">", ">", ">", ">", "<", "<"])


def streaks(con, days: int = 60):
    """計算每檔股票截至最新交易日的外資 / 投信 / 三大法人連續買超(或賣超)天數與累計張數。"""
    dates = trading_dates(con, days)
    data = load_window(con, dates)
    out = {}
    for code, byd in data.items():
        rec = {"code": code, "name": next(iter(byd.values()))[0]}
        for key, idx in (("foreign", 1), ("trust", 2), ("total", 4)):
            seq = [byd[d][idx] if d in byd else 0 for d in dates]
            n, cum = 0, 0
            sign = 1 if seq and seq[-1] > 0 else -1 if seq and seq[-1] < 0 else 0
            if sign:
                for v in reversed(seq):
                    if v * sign > 0:
                        n += 1
                        cum += v
                    else:
                        break
            rec[key] = (sign * n, cum)
        last = byd.get(dates[-1]) if dates else None
        rec["close"] = last[5] if last else 0
        out[code] = rec
    return dates, out


def cmd_streak(a):
    con = db()
    dates, st = streaks(con, max(a.min_days + 5, 60))
    if not dates:
        sys.exit("資料庫沒有資料，請先執行 update")
    ind = load_industry()
    who = {"foreign": "外資", "trust": "投信", "total": "三大法人"}
    for key in (["foreign", "trust"] if a.who == "both" else [a.who]):
        rows = [r for r in st.values() if r[key][0] >= a.min_days and lots(r[key][1]) >= a.min_lots]
        if a.stocks_only:
            rows = [r for r in rows if r["code"] in ind]
        rows.sort(key=lambda r: (r[key][0], r[key][1] * r["close"]), reverse=True)
        print(f"\n{who[key]} 連續買超 ≥ {a.min_days} 天（截至 {dates[-1]}，資料共 {len(dates)} 天）\n")
        print_table(
            ["代號", "名稱", "市場", "產業", "連買天數", "累計張數", "累計金額(億)", "外資連續", "投信連續", "收盤"],
            [[r["code"], r["name"], market_of(r["code"]) or "-", ind.get(r["code"], ("", "ETF/其他"))[1], r[key][0], f"{lots(r[key][1]):,}",
              f"{r[key][1] * r['close'] / 1e8:,.2f}", f"{r['foreign'][0]:+d}", f"{r['trust'][0]:+d}", r["close"]]
             for r in rows[: a.top]],
            ["<", "<", "<", "<", ">", ">", ">", ">", ">", ">"])
    print("\n註：連續天數正數=連續買超、負數=連續賣超；資料天數受限於你 update 的天數。")


def big_holder_series(con, code: str):
    """回傳 [(date, 400張以上%, 400張以上人數, 1000張以上%, 總股東數)]"""
    rows = con.execute("SELECT date, level, holders, pct FROM tdcc WHERE code=? ORDER BY date", (code,)).fetchall()
    by = defaultdict(dict)
    for d, lv, h, p in rows:
        by[d][lv] = (h, p)
    out = []
    for d in sorted(by):
        lv = by[d]
        out.append((d, sum(lv.get(i, (0, 0))[1] for i in BIG_LEVELS), sum(lv.get(i, (0, 0))[0] for i in BIG_LEVELS),
                    sum(lv.get(i, (0, 0))[1] for i in K_LEVELS), lv.get(17, (0, 0))[0]))
    return out


def big_holders(con, weeks: int, min_pct: float):
    codes = [r[0] for r in con.execute("SELECT DISTINCT code FROM tdcc")]
    ind = load_industry()
    res = []
    for c in codes:
        s = big_holder_series(con, c)
        if not s:
            continue
        up = 0
        for i in range(len(s) - 1, 0, -1):
            if s[i][1] > s[i - 1][1]:
                up += 1
            else:
                break
        last = s[-1]
        base = s[-1 - min(up, len(s) - 1)]
        if last[1] < min_pct or up < weeks:
            continue
        res.append({"code": c, "name": ind.get(c, (c, ""))[0], "industry": ind.get(c, ("", "-"))[1],
                    "pct": round(last[1], 2), "holders": last[2], "k_pct": round(last[3], 2), "up_weeks": up,
                    "chg": round(last[1] - base[1], 2), "date": last[0], "weeks_data": len(s)})
    res.sort(key=lambda x: (x["up_weeks"], x["chg"], x["pct"]), reverse=True)
    return res


def cmd_bigholders(a):
    con = db()
    n_weeks = con.execute("SELECT COUNT(DISTINCT date) FROM tdcc").fetchone()[0]
    if not n_weeks:
        sys.exit("尚無集保資料，請先執行：python chip_tracker.py tdcc-update")
    res = big_holders(con, a.weeks, a.min_pct)
    if a.stocks_only:
        ind = load_industry()
        res = [r for r in res if r["code"] in ind]
    print(f"\n400 張以上大戶持股：連續增加 ≥ {a.weeks} 週且比例 ≥ {a.min_pct}%（資料庫共 {n_weeks} 週）\n")
    if n_weeks < a.weeks + 1:
        print(f"⚠ 目前只累積 {n_weeks} 週資料，無法判斷連續 {a.weeks} 週；以下僅依比例門檻列出。\n")
        res = big_holders(con, 0, a.min_pct)
        res.sort(key=lambda x: x["pct"], reverse=True)
    print_table(["代號", "名稱", "產業", "400張以上%", "大戶人數", "千張以上%", "連增週數", "期間增減%", "資料日"],
                [[r["code"], r["name"], r["industry"], f"{r['pct']:.2f}", r["holders"], f"{r['k_pct']:.2f}",
                  r["up_weeks"], f"{r['chg']:+.2f}", r["date"]] for r in res[: a.top]],
                ["<", "<", "<", ">", ">", ">", ">", ">", "<"])


def cmd_stock(a):
    con = db()
    code = a.code.strip()
    ind = load_industry()
    rows = con.execute(
        """SELECT i.date, i.name, i.foreign_net, i.trust_net, i.dealer_net, i.total_net, p.close, p.volume
           FROM inst i LEFT JOIN price p USING(date, code) WHERE i.code=? ORDER BY i.date DESC LIMIT ?""",
        (code, a.days)).fetchall()
    if not rows:
        sys.exit(f"資料庫找不到 {code}（請確認已執行 update；上櫃需櫃買中心資料抓取成功）")
    name = rows[0][1]
    print(f"\n{code} {name}　{market_of(code) or '-'}　產業：{ind.get(code, ('', '-'))[1]}\n")
    print_table(["日期", "外資", "投信", "自營商", "三大法人", "法人占成交量", "收盤"],
                [[d, fmt_lots(f), fmt_lots(t), fmt_lots(de), fmt_lots(tot),
                  f"{abs(tot) / v * 100:.1f}%" if v else "-", c if c is not None else "-"]
                 for d, _n, f, t, de, tot, c, v in rows],
                ["<", ">", ">", ">", ">", ">", ">"])
    _, st = streaks(con, 60)
    r = st.get(code)
    if r:
        def desc(k):
            n, cum = r[k]
            return f"連續{'買' if n > 0 else '賣'}超 {abs(n)} 天，累計 {lots(cum):+,} 張" if n else "無連續"
        print(f"\n外資：{desc('foreign')}\n投信：{desc('trust')}\n三大法人：{desc('total')}")
    for n in sorted({min(5, len(rows)), min(20, len(rows))}):
        sub = rows[:n]
        print(f"近 {len(sub)} 日累計：外資 {fmt_lots(sum(x[2] for x in sub))} 張，投信 {fmt_lots(sum(x[3] for x in sub))} 張，"
              f"自營 {fmt_lots(sum(x[4] for x in sub))} 張")
    s = big_holder_series(con, code)
    if s:
        print("\n集保股權分散（400 張以上大戶）")
        print_table(["日期", "400張以上%", "大戶人數", "千張以上%", "總股東數"],
                    [[d, f"{p:.2f}", h, f"{k:.2f}", tot] for d, p, h, k, tot in s[-12:]],
                    ["<", ">", ">", ">", ">"])
    else:
        print("\n(尚無集保資料：執行 tdcc-update 後可看 400 張以上大戶變化)")


# ───────────────────────────── HTML 報告 ─────────────────────────────
def cmd_report(a):
    con = db()
    ind = load_industry()
    windows = [w for w in (1, 5, 20) if w <= len(trading_dates(con, 999))] or [1]
    sec = {w: sector_flows(con, w, top=5) for w in windows}
    dates, st = streaks(con, 60)
    if not dates:
        sys.exit("資料庫沒有資料，請先執行 update")
    stream = {}
    for key in ("foreign", "trust"):
        rs = [r for r in st.values() if r[key][0] >= a.min_days and r["code"] in ind and lots(r[key][1]) >= 100]
        rs.sort(key=lambda r: (r[key][0], r[key][1] * r["close"]), reverse=True)
        stream[key] = [{"code": r["code"], "name": r["name"], "ind": ind[r["code"]][1], "mk": market_of(r["code"]), "n": r[key][0],
                        "lots": lots(r[key][1]), "amt": round(r[key][1] * r["close"] / 1e8, 2),
                        "f": r["foreign"][0], "t": r["trust"][0], "close": r["close"]} for r in rs[:60]]
    # 個股查詢用的資料 (近 20 日)
    recent = trading_dates(con, 20)
    win = load_window(con, recent)
    stocks = {}
    for code, byd in win.items():
        if code not in ind:
            continue
        stocks[code] = {"n": ind[code][0], "i": ind[code][1], "m": market_of(code),
                        "s": [[d, lots(v[1]), lots(v[2]), lots(v[3]), v[5]] for d, v in sorted(byd.items())],
                        "fs": st.get(code, {}).get("foreign", (0, 0))[0], "ts": st.get(code, {}).get("trust", (0, 0))[0]}
        bh = big_holder_series(con, code)
        if bh:
            stocks[code]["bh"] = [[d, round(p, 2), h] for d, p, h, _k, _t in bh[-12:]]
    n_weeks = con.execute("SELECT COUNT(DISTINCT date) FROM tdcc").fetchone()[0]
    bigs = big_holders(con, min(a.weeks, max(n_weeks - 1, 0)), a.min_pct) if n_weeks else []
    bigs = [b for b in bigs if b["code"] in ind]
    if n_weeks <= 1:
        bigs.sort(key=lambda x: x["pct"], reverse=True)
    payload = {
        "asof": dates[-1], "ndays": len(dates), "tdcc_weeks": n_weeks,
        "sectors": {str(w): [{"s": r["sector"], "f": round(r["foreign"] / 1e8, 2), "t": round(r["trust"] / 1e8, 2),
                              "d": round(r["dealer"] / 1e8, 2), "ft": [[c, n, round(v / 1e8, 2)] for c, n, v in r["f_top"]],
                              "tt": [[c, n, round(v / 1e8, 2)] for c, n, v in r["t_top"]],
                              "fb": r["f_buy_n"], "tb": r["t_buy_n"]} for r in sec[w][1]] for w in windows},
        "streak": stream, "stocks": stocks, "bigs": bigs[:150],
    }
    tpl = (HERE / "report_template.html").read_text(encoding="utf-8")
    out = Path(a.out)
    out.write_text(tpl.replace("/*__DATA__*/null", json.dumps(payload, ensure_ascii=False)), encoding="utf-8")
    print(f"報告已產生：{out.resolve()}")


# ───────────────────────────── CLI ─────────────────────────────
def main(argv=None):
    p = argparse.ArgumentParser(description="台股籌碼追蹤：類股法人資金流向、連續買超、個股主力、400 張大戶")
    sp = p.add_subparsers(dest="cmd", required=True)

    s = sp.add_parser("update", help="抓取最近 N 個交易日的三大法人買賣超與收盤價")
    s.add_argument("--days", type=int, default=20)
    s.add_argument("--end", help="結束日 YYYYMMDD，預設今天")
    s.add_argument("--force", action="store_true", help="重新抓取最新一天")
    s.add_argument("--no-otc", dest="otc", action="store_false", help="不抓上櫃 (櫃買中心) 資料")
    s.set_defaults(fn=cmd_update)

    s = sp.add_parser("export-daily", help="把資料庫裡的交易日輸出成 data/daily 快照 (供 git 保存)")
    s.set_defaults(fn=cmd_export_daily)

    s = sp.add_parser("tdcc-update", help="抓取集保股權分散表 (每週一次)")
    s.add_argument("--file", help="改用已下載的 TDCC CSV 檔")
    s.set_defaults(fn=cmd_tdcc_update)

    s = sp.add_parser("industry-refresh", help="從證交所 openapi 更新上市產業分類")
    s.set_defaults(fn=cmd_industry_refresh)

    s = sp.add_parser("sectors", help="各類股外資/投信買賣超金額")
    s.add_argument("--days", type=int, default=5)
    s.set_defaults(fn=cmd_sectors)

    s = sp.add_parser("streak", help="外資/投信連續買超個股")
    s.add_argument("--who", choices=["foreign", "trust", "total", "both"], default="both")
    s.add_argument("--min-days", type=int, default=3)
    s.add_argument("--min-lots", type=int, default=100, help="累計買超至少幾張")
    s.add_argument("--top", type=int, default=30)
    s.add_argument("--all", dest="stocks_only", action="store_false", help="包含 ETF")
    s.set_defaults(fn=cmd_streak)

    s = sp.add_parser("stock", help="查詢個股主力 (法人) 買賣與大戶持股")
    s.add_argument("code")
    s.add_argument("--days", type=int, default=20)
    s.set_defaults(fn=cmd_stock)

    s = sp.add_parser("bigholders", help="400 張以上大戶持股連續增加的股票")
    s.add_argument("--weeks", type=int, default=3, help="連續增加週數")
    s.add_argument("--min-pct", type=float, default=0.0, help="400 張以上持股比例下限 (%%)")
    s.add_argument("--top", type=int, default=50)
    s.add_argument("--all", dest="stocks_only", action="store_false", help="包含 ETF")
    s.set_defaults(fn=cmd_bigholders)

    s = sp.add_parser("report", help="產生 HTML 儀表板")
    s.add_argument("--out", default="chip_report.html")
    s.add_argument("--min-days", type=int, default=3)
    s.add_argument("--weeks", type=int, default=3)
    s.add_argument("--min-pct", type=float, default=0.0)
    s.set_defaults(fn=cmd_report)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
