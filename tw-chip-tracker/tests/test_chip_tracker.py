import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["CHIP_DB"] = os.path.join(tempfile.mkdtemp(), "t.db")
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


if __name__ == "__main__":
    unittest.main()
