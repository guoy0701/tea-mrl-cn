# -*- coding: utf-8 -*-
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import tea_mrl  # noqa: E402

DATA = tea_mrl.load_mrl()
CN = tea_mrl.load_cn_names()


def lim(hit, d):
    return tea_mrl.limit_at(hit, d)


class TestFind(unittest.TestCase):
    def test_find_thiamethoxam(self):
        h = tea_mrl.find("噻虫嗪", DATA, CN)
        self.assertIsNotNone(h)
        self.assertTrue(h.substance["name"].startswith("Thiamethoxam"))
        _, v1, k1, _ = lim(h, "2026-03-06")
        _, v2, k2, _ = lim(h, "2026-03-07")
        self.assertEqual((k1, v1), ("mrl", 20.0))
        self.assertEqual((k2, v2), ("mrl", 0.05))

    def test_find_english(self):
        h = tea_mrl.find("Acetamiprid", DATA, CN)
        self.assertIsNotNone(h)
        self.assertTrue(h.substance["name"].lower().startswith("acetamiprid"))

    def test_find_unrecognized(self):
        self.assertIsNone(tea_mrl.find("根本不存在的药xyz", DATA, CN))


class TestLimits(unittest.TestCase):
    def test_dinotefuran_default(self):
        h = tea_mrl.find("呋虫胺", DATA, CN)
        text, v, kind, _ = lim(h, "2026-12-12")
        self.assertEqual(kind, "blank")
        self.assertAlmostEqual(v, 0.01)
        j = tea_mrl.judge("num", 0.047, kind, v)
        self.assertEqual(j, "不合格")

    def test_not_in_eu(self):
        h = tea_mrl.find("唑虫酰胺", DATA, CN)
        self.assertFalse(h.in_eu)
        text, v, kind, note = lim(h, "2026-12-12")
        self.assertEqual(kind, "not_in_eu")
        self.assertIn("不在欧盟清单", note)
        # 判定口径按规格：超限量=限量<x<=2×限量，不合格=x>2×限量。
        # 0.02 恰为 2×0.01，按“<=2×限量”归入超限量；再大才是不合格。
        self.assertEqual(tea_mrl.judge("num", 0.015, kind, v), "超限量")
        self.assertEqual(tea_mrl.judge("num", 0.02, kind, v), "超限量")   # 恰在 2× 边界
        self.assertEqual(tea_mrl.judge("num", 0.025, kind, v), "不合格")

    def test_carbendazim_change(self):
        h = tea_mrl.find("多菌灵", DATA, CN)
        _, v1, k1, _ = lim(h, "2026-12-12")
        _, v2, k2, _ = lim(h, "2027-01-29")
        self.assertEqual((k1, v1), ("mrl", 0.1))
        self.assertEqual(tea_mrl.judge("num", 0.08, k1, v1), "合格")
        self.assertEqual((k2, v2), ("mrl", 0.05))
        self.assertEqual(tea_mrl.judge("num", 0.08, k2, v2), "超限量")

    def test_difenoconazole_change(self):
        h = tea_mrl.find("苯醚甲环唑", DATA, CN)
        _, v1, k1, _ = lim(h, "2026-12-12")
        _, v2, k2, _ = lim(h, "2027-05-06")
        self.assertEqual((k1, v1), ("mrl", 0.05))
        self.assertEqual(tea_mrl.judge("num", 0.5, k1, v1), "不合格")
        self.assertEqual((k2, v2), ("mrl", 20.0))
        self.assertEqual(tea_mrl.judge("num", 0.5, k2, v2), "合格")

    def test_nd_tokens(self):
        for tok in ("未检出", "<0.01", "ND"):
            k, v = tea_mrl.parse_value(tok)
            self.assertEqual(k, "nd", tok)
            self.assertEqual(tea_mrl.judge(k, v, "mrl", 0.01), "未检出")


class TestDraftAndCompare(unittest.TestCase):
    def test_chlorfenapyr_draft_risk(self):
        h = tea_mrl.find("虫螨腈", DATA, CN)
        _, v, k, _ = lim(h, "2026-12-12")
        self.assertEqual((k, v), ("mrl", 50.0))
        self.assertEqual(tea_mrl.judge("num", 0.8, k, v), "合格")
        d = tea_mrl.DRAFTS[0]
        self.assertEqual(d["cn"], "虫螨腈")
        self.assertTrue(0.8 > d["draft"])

    def test_flonicamid_cn_ok_eu_over(self):
        h = tea_mrl.find("氟啶虫酰胺", DATA, CN)
        _, v, k, _ = lim(h, "2026-12-12")
        self.assertEqual(tea_mrl.judge("num", 1.1, k, v), "不合格")
        # 检测值 1.1 <= 国标 15，且当天判定为不合格 → 国标合格但欧盟超
        cn_lim = 15
        verdict = tea_mrl.judge("num", 1.1, k, v)
        self.assertTrue(1.1 <= cn_lim and verdict in ("超限量", "不合格"))


class TestCLI(unittest.TestCase):
    def test_changes_contains_key_rows(self):
        out = subprocess.run(
            [sys.executable, str(BASE / "tea_mrl.py"), "changes",
             "--from", "2026-01-01", "--to", "2027-12-31"],
            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(out.returncode, 0)
        self.assertIn("Thiamethoxam", out.stdout)
        self.assertIn("2026-03-07", out.stdout)
        self.assertIn("Difenoconazole", out.stdout)
        self.assertIn("2027-05-06", out.stdout)

    def test_check_strict_exit_and_outputs(self):
        with tempfile.TemporaryDirectory() as td:
            out = subprocess.run(
                [sys.executable, str(BASE / "tea_mrl.py"), "check",
                 str(BASE / "examples" / "demo_report.csv"),
                 "--today", "2026-12-12", "--out", td, "--strict"],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(out.returncode, 1)
            for name in ("summary.csv", "report.md", "result.json"):
                p = Path(td) / name
                self.assertTrue(p.exists(), name)
            with open(Path(td) / "result.json", encoding="utf-8") as f:
                js = json.load(f)
            self.assertTrue(len(js["rows"]) >= 14)
            # 抽查一行：呋虫胺 0.047 应判不合格
            row = [r for r in js["rows"] if r["农药"] == "呋虫胺"][0]
            self.assertEqual(row["2026-12-12 判定"], "不合格")
            row = [r for r in js["rows"] if r["农药"] == "氟啶虫酰胺"][0]
            self.assertEqual(row["国标对比"], "国标合格但欧盟超")
            row = [r for r in js["rows"] if r["农药"] == "虫螨腈"][0]
            self.assertIn("草案施行后超", row["草案风险"])
            row = [r for r in js["rows"] if r["农药"] == "不认识的药"][0]
            self.assertEqual(row["2026-12-12 判定"], "未识别")


if __name__ == "__main__":
    unittest.main()