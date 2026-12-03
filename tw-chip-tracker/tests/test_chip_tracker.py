import gzip
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
_TMP = tempfile.mkdtemp()
os.environ["CHIP_DB"] = os.path.join(_TMP, "t.db")
os.environ["CHIP_TDCC_HISTORY"] = os.path.join(_TMP, "hist")
os.environ["CHIP_DAILY_DIR"] = os.path.join(_TMP, "daily")
import chip_tracker as ct  # noqa: E402


def tdcc_csv(date, code, big_pct):
    lines = ["資料日期,證券代號,持股分級,人數,股數,占集保庫存數比例%"]
    for lv in range(1, 18):
        pct = {12: big_pct / 4, 13: big_pct / 4, 14: big_pct / 4, 15: big_pct / 4}.get(lv, 1.0)
        lines.append(f"{date},{code},{lv},{10 if lv < 17 else 5000},{1000 * lv},{pct}")
    return "\n".join(lines)


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.con = ct.db()
        # 2330：外資連買 3 天；投信先買後賣
        rows = [
            ("20261125", "2330", "台積電", -1000, 500, 0, -500),
            ("20261126", "2330", "台積電", 2000, 500, 0, 2500),
            ("20261127", "2330", "台積電", 3000, -100, 0, 2900),
            ("20261128", "2330", "台積電", 4000, -200, 0, 3800),
            ("20261128", "1101", "台泥", -5000, 0, 0, -5000),
        ]
        cls.con.executemany("INSERT INTO inst VALUES (?,?,?,?,?,?,?)", rows)
        cls.con.executemany("INSERT INTO price VALUES (?,?,?,?)",
                            [(d, c, 1000.0, 10000) for d, c, *_ in rows])
        for d, p in [("20261107", 70), ("20261114", 71), ("20261121", 72), ("20261128", 73.5)]:
            cls.con.executemany("INSERT INTO tdcc VALUES (?,?,?,?,?,?)", ct.parse_tdcc_csv(tdcc_csv(d, "2330", p)))
        for d, p in [("20261107", 50), ("20261114", 49), ("20261121", 51), ("20261128", 52)]:
            cls.con.executemany("INSERT INTO tdcc VALUES (?,?,?,?,?,?)", ct.parse_tdcc_csv(tdcc_csv(d, "1101", p)))
        cls.con.commit()

    def test_parse_t86(self):
        row = ["2330", "台積電 ", "1", "1", "6,172,426", "0", "0", "10", "1", "1", "-347,795", "-402,291",
               "", "", "", "", "", "", "5,422,340"]
        self.assertEqual(ct.parse_t86({"data": [row]})[0], ("2330", "台積電", 6172436, -347795, -402291, 5422340))

    def test_streaks(self):
        _, st = ct.streaks(self.con, 60)
        self.assertEqual(st["2330"]["foreign"], (3, 9000))
        self.assertEqual(st["2330"]["trust"], (-2, -300))
        self.assertEqual(st["1101"]["foreign"][0], -1)

    def test_sector_flows(self):
        _, res = ct.sector_flows(self.con, 1)
        by = {r["sector"]: r for r in res}
        self.assertAlmostEqual(by["半導體業"]["foreign"], 4000 * 1000.0)
        self.assertAlmostEqual(by["水泥工業"]["foreign"], -5000 * 1000.0)
        self.assertEqual(res[0]["sector"], "半導體業")

    def test_big_holders(self):
        s = ct.big_holder_series(self.con, "2330")
        self.assertAlmostEqual(s[-1][1], 73.5)
        self.assertEqual(s[-1][2], 40)
        res = {r["code"]: r for r in ct.big_holders(self.con, 3, 0)}
        self.assertIn("2330", res)
        self.assertEqual(res["2330"]["up_weeks"], 3)
        self.assertAlmostEqual(res["2330"]["chg"], 3.5)
        self.assertNotIn("1101", res)  # 只連增 2 週
        self.assertIn("1101", {r["code"] for r in ct.big_holders(self.con, 2, 0)})

    def test_tpex_inst_new_format(self):
        fields = ["代號", "名稱",
                  "外資及陸資(不含外資自營商)-買進股數", "外資及陸資(不含外資自營商)-賣出股數", "外資及陸資(不含外資自營商)-買賣超股數",
                  "外資自營商-買進股數", "外資自營商-賣出股數", "外資自營商-買賣超股數",
                  "外資及陸資-買進股數", "外資及陸資-賣出股數", "外資及陸資-買賣超股數",
                  "投信-買進股數", "投信-賣出股數", "投信-買賣超股數",
                  "自營商(自行買賣)-買進股數", "自營商(自行買賣)-賣出股數", "自營商(自行買賣)-買賣超股數",
                  "自營商(避險)-買進股數", "自營商(避險)-賣出股數", "自營商(避險)-買賣超股數",
                  "自營商-買進股數", "自營商-賣出股數", "自營商-買賣超股數", "三大法人買賣超股數合計"]
        row = ["6488", "環球晶", "0", "0", "1,000", "0", "0", "50", "0", "0", "1,050", "0", "0", "-200",
               "0", "0", "30", "0", "0", "-10", "0", "0", "20", "870"]
        got = ct.parse_tpex_inst({"stat": "ok", "tables": [{"fields": fields, "data": [row]}]})
        self.assertEqual(got, [("6488", "環球晶", 1050, -200, 20, 870)])

    def test_tpex_inst_fields_without_totals(self):
        fields = ["代號", "名稱", "外資及陸資(不含外資自營商) 買賣超股數", "外資自營商 買賣超股數", "投信 買賣超股數",
                  "自營商(自行買賣) 買賣超股數", "自營商(避險) 買賣超股數", "三大法人買賣超股數"]
        row = ["6488", "環球晶", "1,000", "50", "-200", "30", "-10", "870"]
        got = ct.parse_tpex_inst({"tables": [{"fields": fields, "data": [row]}]})
        self.assertEqual(got, [("6488", "環球晶", 1050, -200, 20, 870)])

    def test_tpex_inst_old_positional(self):
        row = ["6488", "環球晶"] + ["0"] * 8 + ["1,050"] + ["0", "0", "-200"] + ["0"] * 8 + ["20", "870"]
        self.assertEqual(len(row), 24)
        self.assertEqual(ct.parse_tpex_inst({"aaData": [row]}), [("6488", "環球晶", 1050, -200, 20, 870)])

    def test_tpex_prices(self):
        new = {"tables": [{"fields": ["代號", "名稱", "收盤", "漲跌", "開盤", "最高", "最低", "成交股數"],
                           "data": [["6488", "環球晶", "512.00", "+3", "510", "515", "505", "1,234,000"]]}]}
        self.assertEqual(ct.parse_tpex_prices(new), [("6488", 512.0, 1234000)])
        old = {"aaData": [["6488", "環球晶", "512.00", "+3", "510", "515", "505", "1,234,000"]]}
        self.assertEqual(ct.parse_tpex_prices(old), [("6488", 512.0, 1234000)])

    def test_tpex_dates(self):
        self.assertEqual(ct.tpex_dates("20261202"), {"slash": "2026/12/02", "roc": "115/12/02"})

    def test_update_fetches_tpex_with_mocked_http(self):
        import argparse
        twse_inst = {"stat": "OK", "data": [["2330", "台積電", "0", "0", "1,000", "0", "0", "0", "0", "0", "0", "0",
                                              "", "", "", "", "", "", "1,000"]]}
        twse_px = {"tables": [{"fields": ["證券代號", "成交股數", "收盤價"], "data": [["2330", "10", "1000"]]}]}
        tpex_inst = {"aaData": [["6488", "環球晶"] + ["0"] * 8 + ["2,000"] + ["0", "0", "500"] + ["0"] * 8 + ["0", "2,500"]]}
        tpex_px = {"aaData": [["6488", "環球晶", "500.00", "0", "0", "0", "0", "1,000"]]}

        def fake(url, timeout=30):
            if "T86" in url:
                return json.dumps(twse_inst if "20261201" in url else {"stat": "no data"}).encode()
            if "MI_INDEX" in url:
                return json.dumps(twse_px).encode()
            if "insti" in url or "3insti" in url:
                if "dailyTrade" in url:
                    raise OSError("new site down")  # 測試會改用舊版網址
                return json.dumps(tpex_inst).encode()
            return json.dumps(tpex_px).encode()

        orig = ct.http_get
        ct.http_get = fake
        try:
            ct.cmd_update(argparse.Namespace(days=1, end="20261201", force=False, otc=True))
        finally:
            ct.http_get = orig
        row = self.con.execute("SELECT foreign_net, trust_net FROM inst WHERE date='20261201' AND code='6488'").fetchone()
        self.assertEqual(row, (2000, 500))
        self.assertEqual(self.con.execute("SELECT close FROM price WHERE date='20261201' AND code='6488'").fetchone()[0], 500.0)
        self.assertEqual(ct.market_of("6488"), "上櫃")

    def test_tdcc_history_roundtrip(self):
        import sqlite3
        rows = ct.parse_tdcc_csv(tdcc_csv("20261204", "9999", 60))
        paths = ct.save_tdcc_history(rows)
        self.assertEqual([p.name for p in paths], ["20261204.csv.gz"])
        again = ct.save_tdcc_history(rows)[0].read_bytes()
        self.assertEqual(again, paths[0].read_bytes())  # 內容固定，不會產生 git 變更
        fresh = sqlite3.connect(":memory:")
        fresh.execute("CREATE TABLE tdcc (date TEXT, code TEXT, level INTEGER, holders INTEGER, shares INTEGER, pct REAL,"
                      " PRIMARY KEY (date, code, level))")
        self.assertEqual(ct.load_tdcc_history(fresh), 1)
        self.assertEqual(ct.load_tdcc_history(fresh), 0)  # 已載入的日期不重複載入
        s = ct.big_holder_series(fresh, "9999")
        self.assertAlmostEqual(s[-1][1], 60)
        self.assertEqual(s[-1][4], 5000)  # 總股東數 (分級 17)

    def test_daily_snapshot_roundtrip(self):
        import sqlite3
        con = self.con
        con.execute("INSERT OR REPLACE INTO inst VALUES ('20261203','2330','台積電',1000,-200,30,830)")
        con.execute("INSERT OR REPLACE INTO inst VALUES ('20261203','6488','環球晶',-500,0,0,-500)")
        con.execute("INSERT OR REPLACE INTO price VALUES ('20261203','2330',1000.0,123)")
        con.execute("INSERT OR REPLACE INTO price VALUES ('20261203','6488',NULL,811)")  # 有成交量但無收盤價
        con.execute("INSERT OR REPLACE INTO fetched VALUES ('twse','20261203','ok')")
        con.execute("INSERT OR REPLACE INTO fetched VALUES ('tpex','20261203','ok')")
        con.commit()
        try:
            path = ct.save_daily_snapshot(con, "20261203")
        finally:
            for t in ("inst", "price", "fetched"):
                con.execute(f"DELETE FROM {t} WHERE date='20261203'")
            con.commit()
        data = path.read_bytes()
        self.assertEqual(gzip.compress(gzip.decompress(data), mtime=0), data)  # 固定 mtime，重寫結果相同
        fresh = sqlite3.connect(":memory:")
        fresh.executescript("""
            CREATE TABLE inst (date TEXT, code TEXT, name TEXT, foreign_net INTEGER, trust_net INTEGER,
                               dealer_net INTEGER, total_net INTEGER, PRIMARY KEY (date, code));
            CREATE TABLE price (date TEXT, code TEXT, close REAL, volume INTEGER, PRIMARY KEY (date, code));
            CREATE TABLE fetched (kind TEXT, date TEXT, status TEXT, PRIMARY KEY (kind, date));""")
        self.assertGreaterEqual(ct.load_daily_history(fresh), 1)
        self.assertEqual(ct.load_daily_history(fresh), 0)
        self.assertEqual(fresh.execute("SELECT foreign_net, trust_net FROM inst WHERE date='20261203' AND code='2330'")
                         .fetchone(), (1000, -200))
        self.assertEqual(fresh.execute("SELECT close FROM price WHERE date='20261203' AND code='2330'").fetchone(), (1000.0,))
        self.assertEqual(fresh.execute("SELECT close, volume FROM price WHERE date='20261203' AND code='6488'").fetchone(),
                         (None, 811))
        # 從快照載入後再存一次，內容必須完全相同 (否則每日排程會誤判有變更)
        fresh.execute("INSERT INTO fetched VALUES ('x','00000000','ok')")
        ct_path = ct.DAILY_DIR / "20261203.csv.gz"
        before = ct_path.read_bytes()
        self.assertEqual(ct.save_daily_snapshot(fresh, "20261203").read_bytes(), before)
        self.assertEqual({r[0] for r in fresh.execute("SELECT kind FROM fetched WHERE date='20261203'")}, {"twse", "tpex"})

    def test_unpublished_recent_day_not_marked_closed(self):
        import datetime as dt
        today = dt.date.today().strftime("%Y%m%d")
        old = "20200106"
        orig = ct.http_get
        ct.http_get = lambda url, timeout=30: json.dumps({"stat": "很抱歉，沒有符合條件的資料!"}).encode()
        try:
            self.assertFalse(ct.fetch_day(self.con, today))
            self.assertFalse(ct.fetch_day(self.con, old))
        finally:
            ct.http_get = orig
        st = dict(self.con.execute("SELECT date, status FROM fetched WHERE date IN (?, ?)", (today, old)).fetchall())
        self.assertNotIn(today, st)  # 今天可能只是還沒公布
        self.assertEqual(st.get(old), "closed")
        self.con.execute("DELETE FROM fetched WHERE date=?", (old,))
        self.con.commit()

    def test_same_content_different_gzip_header_not_rewritten(self):
        p = Path(tempfile.mkdtemp()) / "x.csv.gz"
        data = bytearray(gzip.compress(b"a,b\n1,2\n", mtime=0))
        data[9] = 3  # 其他平台的 gzip 標頭 OS 欄位
        p.write_bytes(bytes(data))
        self.assertFalse(ct.write_gz_if_changed(p, "a,b\n1,2\n"))
        self.assertEqual(p.read_bytes(), bytes(data))  # 原檔不動
        self.assertTrue(ct.write_gz_if_changed(p, "a,b\n1,3\n"))
        self.assertEqual(gzip.decompress(p.read_bytes()), b"a,b\n1,3\n")


if __name__ == "__main__":
    unittest.main()
