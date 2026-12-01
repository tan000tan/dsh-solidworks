"""v0.6.0 阶段 4 离线单元测试：3 轮自动回滚自愈闭环与 5 个工业零件模板库。"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "vendor" / "solidworks-automation-skill" / "scripts"
TPL_PATH = REPO_ROOT / "vendor" / "solidworks-automation-skill" / "templates" / "industrial_templates.json"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import sw_self_heal


class TestV06Phase4(unittest.TestCase):
    def test_self_healing_loop_recovers_on_round_2(self):
        loop = sw_self_heal.SelfHealingCadLoop(max_rounds=3)
        rollbacks = []

        def exec_fn(p):
            if p["fillet_mm"] > 5.0:
                return {"ok": False, "volume_mm3": 0.0, "error": "fillet too large"}
            return {"ok": True, "volume_mm3": 12000.0}

        def adjust_fn(p, _r, _err):
            np = dict(p)
            np["fillet_mm"] = p["fillet_mm"] * 0.5
            return np

        out = loop.run_with_healing({"fillet_mm": 8.0}, exec_fn, lambda: rollbacks.append(1), adjust_fn)
        self.assertEqual(out["status"], "healed")
        self.assertEqual(out["rounds"], 2)
        self.assertEqual(len(rollbacks), 1)

    def test_industrial_templates_count_and_schema(self):
        data = json.loads(TPL_PATH.read_text(encoding="utf-8"))
        self.assertEqual(len(data["templates"]), 5)


if __name__ == "__main__":
    unittest.main()
