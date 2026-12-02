#!/usr/bin/env python3
"""Download market data and write macro-lens/data/fred.js for the dashboard.

Sources (no API keys needed), standard library only:
- FRED public CSV endpoint: US macro, rates, US/Japan indices, FX, oil, bitcoin
- Taiwan Stock Exchange (TWSE): TAIEX daily close
- Yahoo Finance chart API: COMEX gold futures (GC=F), SPDR sector ETFs
TAIEX, gold and sectors are optional: if their source fails, the previous values are kept.
Run:  python3 macro-lens/scripts/fetch_fred.py
"""
import csv
import datetime as dt
import io
import json
import pathlib
import time
import urllib.request

URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={}&cosd={}"
OUT = pathlib.Path(__file__).resolve().parent.parent / "data" / "fred.js"
TODAY = dt.date.today()
DAILY_START = (TODAY - dt.timedelta(days=365 * 6)).isoformat()
MONTHLY_START = "2014-01-01"


def fetch(sid, start):
    for attempt in range(4):
        try:
            with urllib.request.urlopen(URL.format(sid, start), timeout=60) as r:
                text = r.read().decode()
            break
        except Exception:
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)
    rows = []
    for row in list(csv.reader(io.StringIO(text)))[1:]:
        if len(row) < 2 or row[1] in (".", ""):
            continue
        rows.append((dt.date.fromisoformat(row[0]), float(row[1])))
    if not rows:
        raise RuntimeError(f"{sid}: no data")
    return rows


def get(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (macro-lens dashboard)", **(headers or {})})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode()
        except Exception:
            if attempt == 3:
                raise
            time.sleep(2 ** (attempt + 1))


def fetch_taiex(months=15):
    """TAIEX daily close from TWSE's monthly market summary (FMTQIK)."""
    rows = []
    y, m = TODAY.year, TODAY.month
    for _ in range(months):
        j = json.loads(get(f"https://www.twse.com.tw/exchangeReport/FMTQIK?response=json&date={y}{m:02d}01"))
        if j.get("stat") == "OK":
            i = j["fields"].index("發行量加權股價指數")
            for row in j["data"]:
                ry, rm, rd = (int(x) for x in row[0].split("/"))
                rows.append((dt.date(ry + 1911, rm, rd), float(row[i].replace(",", ""))))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
        time.sleep(1.5)  # TWSE throttles rapid requests
    rows.sort()
    if len(rows) < 200:
        raise RuntimeError("TAIEX: too few rows")
    return rows


def fetch_yahoo(symbol):
    j = json.loads(get(f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=2y&interval=1d"))
    res = j["chart"]["result"][0]
    off = res["meta"].get("gmtoffset", 0)
    rows = {}
    for ts, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
        if c is not None:
            rows[dt.datetime.fromtimestamp(ts + off, dt.timezone.utc).date()] = c
    if len(rows) < 200:
        raise RuntimeError(f"{symbol}: too few rows")
    return sorted(rows.items())


def previous_data():
    try:
        t = OUT.read_text(encoding="utf-8")
        return json.loads(t[t.index("=") + 1:].rstrip().rstrip(";"))
    except Exception:
        return {}


def at_or_before(rows, day):
    best = None
    for d, v in rows:
        if d <= day:
            best = (d, v)
        else:
            break
    return best


def yoy(rows):
    """Year-over-year % change for a monthly series -> [(date, pct)]."""
    by = {d: v for d, v in rows}
    out = []
    for d, v in rows:
        prev = by.get(d.replace(year=d.year - 1))
        if prev:
            out.append((d, (v / prev - 1) * 100))
    return out


def pct_rank(x, arr):
    return 100 * sum(1 for a in arr if a <= x) / len(arr)


def r(x, n=2):
    return None if x is None else round(x, n)


def main():
    S = {}
    monthly = ["CPIAUCSL", "CPILFESL", "PCEPILFE", "UNRATE", "PAYEMS", "RSAFS", "INDPRO", "UMCSENT", "A191RL1Q225SBEA"]
    daily = ["DFEDTARU", "T10Y2Y", "VIXCLS", "DGS3MO", "DGS6MO", "DGS1", "DGS2", "DGS3", "DGS5", "DGS7", "DGS10",
             "DGS20", "DGS30", "SP500", "NASDAQCOM", "DJIA", "NIKKEI225", "DCOILWTICO", "CBBTCUSD", "DTWEXBGS",
             "DEXTAUS", "DEXJPUS", "DEXUSEU", "BAMLH0A0HYM2", "ICSA", "MORTGAGE30US"]
    for sid in monthly:
        S[sid] = fetch(sid, "2013-01-01" if sid != "DFEDTARU" else MONTHLY_START)
    for sid in daily:
        S[sid] = fetch(sid, MONTHLY_START if sid == "DFEDTARU" else DAILY_START)
    optional = {"TAIEX": fetch_taiex, "GOLD": lambda: fetch_yahoo("GC=F")}
    missing = set()
    for sid, fn in optional.items():
        try:
            S[sid] = fn()
        except Exception as e:
            print(f"warning: {sid} unavailable ({e}); keeping previous values")
            missing.add(sid)

    def last(sid, k=1):
        return S[sid][-k]

    cpi, ccpi, cpce = yoy(S["CPIAUCSL"]), yoy(S["CPILFESL"]), yoy(S["PCEPILFE"])
    fed = S["DFEDTARU"]
    fed_now = fed[-1]
    fed_prev = next(((d, v) for d, v in reversed(fed) if v != fed_now[1]), fed_now)
    # date the current rate took effect
    fed_since = fed_now[0]
    for d, v in reversed(fed):
        if v != fed_now[1]:
            break
        fed_since = d

    t = S["T10Y2Y"][-1]
    t_m = at_or_before(S["T10Y2Y"], t[0] - dt.timedelta(days=30))
    vix = S["VIXCLS"][-1]
    vix_w = at_or_before(S["VIXCLS"], vix[0] - dt.timedelta(days=7))
    pay = S["PAYEMS"]

    kpis = {
        "cpi": {"v": r(cpi[-1][1], 1), "p": r(cpi[-2][1], 1), "d": cpi[-1][0].isoformat()},
        "cpce": {"v": r(cpce[-1][1], 1), "p": r(cpce[-2][1], 1), "d": cpce[-1][0].isoformat()},
        "fed": {"v": fed_now[1], "p": fed_prev[1], "d": fed_now[0].isoformat(), "since": fed_since.isoformat()},
        "unrate": {"v": last("UNRATE")[1], "p": last("UNRATE", 2)[1], "d": last("UNRATE")[0].isoformat()},
        "spread": {"v": round(t[1] * 100), "p": round(t_m[1] * 100), "d": t[0].isoformat()},
        "vix": {"v": r(vix[1], 1), "p": r(vix_w[1], 1), "d": vix[0].isoformat()},
    }

    # monthly policy rate vs CPI, last 10 years
    rates = []
    for d, c in cpi:
        if d < dt.date(TODAY.year - 10, 1, 1):
            continue
        month_end = (d.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
        fr = at_or_before(fed, month_end)
        if fr:
            rates.append({"d": d.strftime("%Y-%m"), "r": fr[1], "c": r(c, 2)})

    mats = [("3M", "DGS3MO"), ("6M", "DGS6MO"), ("1Y", "DGS1"), ("2Y", "DGS2"), ("3Y", "DGS3"), ("5Y", "DGS5"),
            ("7Y", "DGS7"), ("10Y", "DGS10"), ("20Y", "DGS20"), ("30Y", "DGS30")]
    cdate = S["DGS10"][-1][0]
    adate = cdate - dt.timedelta(days=365)
    curve = {"labels": [m for m, _ in mats], "d": cdate.isoformat(), "ad": adate.isoformat(),
             "now": [at_or_before(S[s], cdate)[1] for _, s in mats],
             "ago": [at_or_before(S[s], adate)[1] for _, s in mats]}

    tick_def = [("台股加權", "TAIEX", 2, "%"), ("S&P 500", "SP500", 2, "%"), ("那斯達克", "NASDAQCOM", 2, "%"),
                ("道瓊", "DJIA", 2, "%"), ("日經 225", "NIKKEI225", 2, "%"), ("黃金", "GOLD", 1, "%"),
                ("美元廣義指數", "DTWEXBGS", 2, "%"), ("美 10 年債", "DGS10", 2, "bp"), ("美 2 年債", "DGS2", 2, "bp"),
                ("VIX", "VIXCLS", 2, "%"), ("WTI 原油", "DCOILWTICO", 2, "%"), ("比特幣", "CBBTCUSD", 0, "%"),
                ("美元/台幣", "DEXTAUS", 3, "%"), ("美元/日圓", "DEXJPUS", 2, "%"), ("歐元/美元", "DEXUSEU", 4, "%")]
    prev = previous_data()
    ticker = []
    for name, sid, dec, unit in tick_def:
        if sid in missing:
            ticker += [t for t in prev.get("ticker", []) if t["k"] == sid]
            continue
        (d, v), (_, p) = S[sid][-1], S[sid][-2]
        chg = round((v - p) * 100) if unit == "bp" else r((v / p - 1) * 100)
        ticker.append({"k": sid, "n": name, "v": round(v, 4), "c": chg, "u": unit, "dec": dec, "d": d.isoformat()})

    perf_def = [("S&P 500", "SP500", 1), ("那斯達克", "NASDAQCOM", 1), ("道瓊", "DJIA", 1), ("日經 225", "NIKKEI225", 1),
                ("台股加權", "TAIEX", 1), ("黃金", "GOLD", 1),
                ("WTI 原油", "DCOILWTICO", 1), ("比特幣", "CBBTCUSD", 1), ("美元廣義指數", "DTWEXBGS", 1),
                ("新台幣", "DEXTAUS", -1), ("日圓", "DEXJPUS", -1), ("歐元", "DEXUSEU", 1)]
    perf = []
    for name, sid, sign in perf_def:
        if sid in missing:
            perf += [p for p in prev.get("perf", []) if p["n"] == name]
            continue
        rows = S[sid]
        d, v = rows[-1]
        out = []
        for ref in (d - dt.timedelta(days=30), dt.date(d.year - 1, 12, 31), d - dt.timedelta(days=365)):
            base = at_or_before(rows, ref)
            if not base:
                out.append(None)
                continue
            ret = (v / base[1] - 1) if sign > 0 else (base[1] / v - 1)
            out.append(r(ret * 100, 1))
        perf.append({"n": name, "v": out, "d": d.isoformat()})

    # risk thermometer: percentile of each gauge over the last 5 years (100 = greed)
    five = TODAY - dt.timedelta(days=365 * 5)
    vix5 = [v for d, v in S["VIXCLS"] if d >= five]
    hy5 = [v for d, v in S["BAMLH0A0HYM2"] if d >= five]
    sp = S["SP500"]
    mom = [(sp[i][0], sp[i][1] / (sum(x for _, x in sp[i - 125:i]) / 125) - 1) for i in range(125, len(sp))]
    mom5 = [m for d, m in mom if d >= five]
    usd = S["DTWEXBGS"]
    uch = [(usd[i][0], usd[i][1] / usd[i - 21][1] - 1) for i in range(21, len(usd))]
    uch5 = [m for d, m in uch if d >= five]
    risk = [
        {"n": "VIX 波動率", "s": round(100 - pct_rank(vix[1], vix5)), "x": f"{vix[1]:.1f}"},
        {"n": "高收益債利差", "s": round(100 - pct_rank(S['BAMLH0A0HYM2'][-1][1], hy5)), "x": f"{S['BAMLH0A0HYM2'][-1][1]:.2f}%"},
        {"n": "S&P 500 動能", "s": round(pct_rank(mom[-1][1], mom5)), "x": f"{mom[-1][1] * 100:+.1f}% vs 125 日均線"},
        {"n": "美元 1 個月走勢", "s": round(100 - pct_rank(uch[-1][1], uch5)), "x": f"{uch[-1][1] * 100:+.1f}%"},
    ]

    # S&P 500 sectors via SPDR sector ETFs: 1-day, 1-month and year-to-date returns
    sector_def = [("資訊科技", "XLK"), ("通訊服務", "XLC"), ("非必需消費", "XLY"), ("金融", "XLF"), ("工業", "XLI"),
                  ("醫療保健", "XLV"), ("必需消費", "XLP"), ("能源", "XLE"), ("公用事業", "XLU"), ("原物料", "XLB"),
                  ("房地產", "XLRE")]
    try:
        sectors = []
        for name, sym in sector_def:
            rows = fetch_yahoo(sym)
            d, v = rows[-1]
            refs = [rows[-2][1], at_or_before(rows, d - dt.timedelta(days=30))[1],
                    at_or_before(rows, dt.date(d.year - 1, 12, 31))[1]]
            sectors.append({"n": name, "s": sym, "v": [r((v / b - 1) * 100, 1) for b in refs], "d": d.isoformat()})
            time.sleep(0.5)
    except Exception as e:
        print(f"warning: sectors unavailable ({e}); keeping previous values")
        sectors = prev.get("sectors", [])

    def row(name, series, unit, dec, kind="level"):
        rows = series
        if kind == "diff":
            rows = [(rows[i][0], rows[i][1] - rows[i - 1][1]) for i in range(1, len(rows))]
        (d, v), (_, p) = rows[-1], rows[-2]
        return {"n": name, "v": r(v, dec), "p": r(p, dec), "u": unit, "dec": dec, "d": d.isoformat()}

    us = [
        row("非農新增就業（千人）", S["PAYEMS"], "", 0, "diff"),
        row("失業率", S["UNRATE"], "%", 1),
        row("初領失業金（千人）", [(d, v / 1000) for d, v in S["ICSA"]], "", 0),
        row("CPI 年增率", cpi, "%", 1),
        row("核心 CPI 年增率", ccpi, "%", 1),
        row("核心 PCE 年增率", cpce, "%", 1),
        row("實質 GDP 季增年率", S["A191RL1Q225SBEA"], "%", 1),
        row("零售銷售年增率", yoy(S["RSAFS"]), "%", 1),
        row("工業生產年增率", yoy(S["INDPRO"]), "%", 1),
        row("密大消費者信心", S["UMCSENT"], "", 1),
        row("30 年房貸利率", S["MORTGAGE30US"], "%", 2),
        row("高收益債利差", S["BAMLH0A0HYM2"], "%", 2),
    ]

    data = {"updated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "kpis": kpis, "rates": rates,
            "curve": curve, "ticker": ticker, "perf": perf, "risk": risk, "us": us, "sectors": sectors}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("window.FRED_DATA=" + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";\n",
                   encoding="utf-8")
    print(f"wrote {OUT} ({OUT.stat().st_size // 1024} KB), latest CPI {kpis['cpi']['d']}, curve {curve['d']}")


if __name__ == "__main__":
    main()
