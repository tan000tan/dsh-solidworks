"""v0.6.0 阶段 2 离线单元测试：B-Rep 拓扑图提取、几何语义选面与 STEP 特征识别。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "vendor" / "solidworks-automation-skill" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import sw_brep


class TestV06Phase2(unittest.TestCase):
    def _make_mock_model(self):
        surf_plane = mock.MagicMock()
        surf_plane.IsPlane.return_value = True
        surf_plane.IsCylinder.return_value = False

        surf_cyl = mock.MagicMock()
        surf_cyl.IsPlane.return_value = False
        surf_cyl.IsCylinder.return_value = True

        face_top = mock.MagicMock()
        face_top.GetSurface.return_value = surf_plane
        face_top.GetArea.return_value = 0.0025  # 2500 mm2
        face_top.Normal = (0.0, 0.0, 1.0)

        face_hole = mock.MagicMock()
        face_hole.GetSurface.return_value = surf_cyl
        face_hole.GetArea.return_value = 0.0003
        face_hole.Normal = (1.0, 0.0, 0.0)

        edge1 = mock.MagicMock()
        edge1.GetCurveParams2.return_value = [0, 0, 0, 0.05, 0, 0, 0.0]
        edge1.GetLength.return_value = 0.05
        edge1.GetTwoAdjacentFaces2.return_value = [face_top, face_hole]

        body = mock.MagicMock()
        body.GetFaces.return_value = [face_top, face_hole]
        body.GetEdges.return_value = [edge1]

        model = mock.MagicMock()
        model.GetBodies2.return_value = [body]
        return model, face_top

    def test_extract_brep_graph_and_step_recognition(self):
        model, _ = self._make_mock_model()
        graph = sw_brep.extract_brep_graph(model)
        self.assertEqual(graph["status"], "ok")
        self.assertEqual(graph["face_count"], 2)
        self.assertEqual(graph["edge_count"], 1)
        self.assertEqual(len(graph["adjacency"]), 2)

        rec = sw_brep.recognize_step_features(model)
        self.assertEqual(rec["recognized"]["planar_faces"], 1)
        self.assertEqual(rec["recognized"]["cylindrical_faces"], 1)

    def test_select_face_by_semantics_zero_index_guessing(self):
        model, face_top = self._make_mock_model()
        meta = sw_brep.select_face_by_semantics(model, normal_dir=(0, 0, 1), surface_type="plane", min_area_mm2=1000.0)
        self.assertIsNotNone(meta)
        self.assertEqual(meta["surface_type"], "plane")
        self.assertAlmostEqual(meta["area_mm2"], 2500.0, places=2)
        face_top.Select4.assert_called_once()


if __name__ == "__main__":
    unittest.main()
