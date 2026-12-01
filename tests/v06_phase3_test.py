"""v0.6.0 阶段 3 离线单元测试：EquationMgr 符号联动与执行前 DFM 静态预检。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "vendor" / "solidworks-automation-skill" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import sw_symbolic_dfm


class TestV06Phase3(unittest.TestCase):
    def test_apply_equations_to_model(self):
        eq_mgr = mock.MagicMock()
        model = mock.MagicMock()
        model.GetEquationMgr.return_value = eq_mgr
        res = sw_symbolic_dfm.apply_equations_to_model(model, {"width": 100, "hole_dia": '"width" * 0.1'})
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["equation_count"], 2)
        self.assertEqual(eq_mgr.Add2.call_count, 2)
        eq_mgr.EvaluateAll.assert_called_once()

    def test_preflight_dfm_and_constraints(self):
        nodes = [
            {"id": "n1", "type": "extrude_boss", "parameters": {"depth_mm": 10.0}},
            {"id": "n2", "type": "hole_wizard", "parameters": {"hole_dia_mm": 0.4}},
            {"id": "n3", "type": "rib", "parameters": {"thickness_mm": 1.0}},
        ]
        res = sw_symbolic_dfm.preflight_dfm_and_constraints(nodes)
        self.assertEqual(res["status"], "fail")
        self.assertEqual(res["error_count"], 1)
        self.assertEqual(res["warning_count"], 1)


if __name__ == "__main__":
    unittest.main()
