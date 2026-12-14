# -*- coding: utf-8 -*-
"""
v0.8.1 离线 TDD 回归测试套件（覆盖 M2 / M3 / M4）：
- M2：CADGraphExecutor._last_sw_app 记录、sw_self_heal _sw_app=None 关窗兜底与防二次 CloseDoc、
      SaveAs3 改名后实时 GetTitle() 关窗、MagicMock 非字符串 GetTitle 安全回退
- M3：非 ASCII 路径前置 NON_ASCII_PATH_UNSUPPORTED、sw_assembly.add_component 非 ASCII 诊断、
      AssemblyGraphExecuteInput.overwrite_existing=None 尊重 IR、output_assembly_path 覆写拦截、
      overwrite_existing=True 失败回滚绝不删除已有磁盘文件、apply_component_transform_x 返回 False 抛 RuntimeError
- M4：sw_review 空零件 envelope=None 判 fail、sw_self_heal 与 server.py 对 evaluation.status=="fail" 不再假绿、
      case1_bracket_flat.dxf 脱敏 + 20827 字节 + manifest.json SHA-256 对齐
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
VENDOR_DIR = ROOT / "vendor" / "solidworks-automation-skill"
SCRIPTS_DIR = VENDOR_DIR / "scripts"
MCP_DIR = VENDOR_DIR / "mcp-server"

for p in (str(VENDOR_DIR), str(SCRIPTS_DIR), str(MCP_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import cad_graph_executor
import sw_assembly
import sw_review
import sw_self_heal


class _SameThreadWorker:
    def execute(self, fn):
        return fn()


def _minimal_valid_graph() -> dict:
    return {
        "graph_id": "g_v081",
        "target_part_name": "PartV081",
        "nodes": {
            "sk1": {
                "type": "sketch_2d",
                "name": "Sketch1",
                "parameters": {
                    "plane": "Front Plane",
                    "shape": "rectangle",
                    "width_m": 0.04,
                    "height_m": 0.02,
                },
            },
            "boss1": {
                "type": "extrude_boss",
                "name": "Boss1",
                "depends_on": ["sk1"],
                "parameters": {"sketch_ref": "sk1", "depth_m": 0.01},
            },
        },
    }


class TestM2CloseDocAndLiveTitle(unittest.TestCase):
    def test_executor_records_last_sw_app_without_overwriting_injected_sw_app(self):
        fake_sw = mock.MagicMock()
        fake_model = mock.MagicMock()
        fake_model.GetTitle.return_value = "Part1"
        fake_model.GetPathName.return_value = ""
        fake_model.FirstFeature.return_value = None
        fake_model.FeatureManager = mock.MagicMock()

        executor = cad_graph_executor.CADGraphExecutor(
            sta_worker=_SameThreadWorker(),
            sw_app=None,
            enable_task_context=True,
            auto_rollback_on_failure=False,
        )
        with mock.patch.object(cad_graph_executor, "connect_solidworks", return_value=(fake_sw, None)), \
             mock.patch.object(cad_graph_executor, "new_document", return_value=fake_model), \
             mock.patch.object(cad_graph_executor.CADGraphExecutor, "_dispatch_feature", return_value="Feat1"):
            res = executor.execute(
                graph_input=_minimal_valid_graph(),
                collect_metrics=False,
                close_on_finish=False,
            )
        self.assertTrue(res.success)
        self.assertIsNone(executor._sw_app)
        self.assertIs(executor._last_sw_app, fake_sw)

    def test_self_heal_closes_via_last_sw_app_once_without_double_close(self):
        fake_sw = mock.MagicMock()
        fake_model = mock.MagicMock()
        fake_model.GetTitle.return_value = "PartHeal1"

        class _FakeExec:
            _sw_app = None
            _last_sw_app = fake_sw
            last_model_doc = fake_model

            def execute(self, **kwargs):
                return {
                    "success": True,
                    "status": "COMPLETED",
                    "mass_properties": {"volume_mm3": 100.0},
                    "created_document": {"title": "PartHeal1", "path": "", "is_newly_created": True},
                    "rollback_occurred": False,
                }

        # verification_spec 强制失败 -> 触发 _rollback_round 关窗 + 标记 rollback_occurred=True -> finally 不得二次 CloseDoc
        out = sw_self_heal.execute_graph_with_self_healing(
            executor=_FakeExec(),
            graph_dict=_minimal_valid_graph(),
            max_rounds=1,
            verification_spec={"min_volume_mm3": 99999.0},
            close_on_finish=True,
        )
        self.assertEqual(out["status"], "failed")
        self.assertTrue(out["execution"].get("rollback_occurred"))
        fake_sw.CloseDoc.assert_called_once_with("PartHeal1")

    def test_self_heal_uses_live_title_after_saveas_and_falls_back_for_magicmock(self):
        # 1) SaveAs3 改名后 GetTitle() 返回新标题，应按新标题关闭
        fake_sw = mock.MagicMock()
        fake_model = mock.MagicMock()
        fake_model.GetTitle.return_value = "RenamedPart.SLDPRT"

        class _FakeExecRenamed:
            _sw_app = None
            _last_sw_app = fake_sw
            last_model_doc = fake_model

            def execute(self, **kwargs):
                return {
                    "success": True,
                    "status": "COMPLETED",
                    "mass_properties": {"volume_mm3": 500.0},
                    "created_document": {"title": "Part1", "path": "", "is_newly_created": True},
                    "rollback_occurred": False,
                }

        out1 = sw_self_heal.execute_graph_with_self_healing(
            executor=_FakeExecRenamed(),
            graph_dict=_minimal_valid_graph(),
            max_rounds=1,
            close_on_finish=True,
        )
        self.assertEqual(out1["status"], "ok")
        fake_sw.CloseDoc.assert_called_once_with("RenamedPart.SLDPRT")

        # 2) MagicMock 的 GetTitle 返回 MagicMock 实例（非 str），应安全回退 created_doc_info["title"]
        fake_sw2 = mock.MagicMock()
        fake_model2 = mock.MagicMock()  # GetTitle() 返回 MagicMock

        class _FakeExecMockTitle:
            _sw_app = None
            _last_sw_app = fake_sw2
            last_model_doc = fake_model2

            def execute(self, **kwargs):
                return {
                    "success": True,
                    "status": "COMPLETED",
                    "mass_properties": {"volume_mm3": 500.0},
                    "created_document": {"title": "PartFallback", "path": "", "is_newly_created": True},
                    "rollback_occurred": False,
                }

        out2 = sw_self_heal.execute_graph_with_self_healing(
            executor=_FakeExecMockTitle(),
            graph_dict=_minimal_valid_graph(),
            max_rounds=1,
            close_on_finish=True,
        )
        self.assertEqual(out2["status"], "ok")
        fake_sw2.CloseDoc.assert_called_once_with("PartFallback")


class TestM3NonAsciiOverwriteAndRollbackSafety(unittest.TestCase):
    def test_assembly_non_ascii_path_fails_fast_before_com(self):
        with tempfile.TemporaryDirectory(prefix="dsh_sw_v081_") as tmp:
            cn_dir = Path(tmp) / "中文目录"
            cn_dir.mkdir(parents=True, exist_ok=True)
            cn_out = str(cn_dir / "asm.SLDASM")
            asm_ir = {
                "assembly_id": "asm_non_ascii",
                "components": [
                    {
                        "id": "p1",
                        "inline_graph": _minimal_valid_graph(),
                    }
                ],
                "mates": [],
            }
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([tmp])}), \
                 mock.patch.object(cad_graph_executor, "connect_solidworks") as mock_conn:
                executor = cad_graph_executor.AssemblyGraphExecutor(
                    sw_app=None, sta_worker=_SameThreadWorker()
                )
                with self.assertRaises(ValueError) as ctx:
                    executor.execute(assembly_input=asm_ir, output_assembly_path=cn_out)
                self.assertIn("NON_ASCII_PATH_UNSUPPORTED", str(ctx.exception))
                mock_conn.assert_not_called()

    def test_add_component_non_ascii_failure_mentions_non_ascii_code(self):
        with tempfile.TemporaryDirectory(prefix="dsh_sw_v081_") as tmp:
            cn_part = Path(tmp) / "中文零件.SLDPRT"
            cn_part.write_bytes(b"stub")
            fake_asm = mock.MagicMock()
            fake_asm.AddComponent5.return_value = None
            fake_asm.AddComponent4.return_value = None
            buf = io.StringIO()
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([tmp])}), \
                 mock.patch.object(sw_assembly, "_active_solidworks_app", return_value=None), \
                 contextlib.redirect_stdout(buf):
                comp = sw_assembly.add_component(fake_asm, str(cn_part), sw=None)
            self.assertIsNone(comp)
            self.assertIn("NON_ASCII_PATH_UNSUPPORTED", buf.getvalue())

    def test_mcp_assembly_overwrite_existing_default_none_defers_to_ir(self):
        import server as sw_server

        inp = sw_server.AssemblyGraphExecuteInput(
            assembly={"assembly_id": "a1", "overwrite_existing": True, "components": []}
        )
        self.assertIsNone(inp.overwrite_existing)

        with tempfile.TemporaryDirectory(prefix="dsh_sw_v081_") as tmp:
            existing_asm = Path(tmp) / "exist.SLDASM"
            existing_asm.write_bytes(b"old-asm")
            part_file = Path(tmp) / "p1.SLDPRT"
            part_file.write_bytes(b"part")

            asm_ir_false = {
                "assembly_id": "a_no_ow",
                "overwrite_existing": False,
                "components": [{"id": "c1", "part_path": str(part_file)}],
                "mates": [],
            }
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([tmp])}):
                executor = cad_graph_executor.AssemblyGraphExecutor(
                    sw_app=mock.MagicMock(), sta_worker=_SameThreadWorker()
                )
                # output_assembly_path 已存在且 overwrite_existing=False -> 建模前即抛 FileExistsError
                with self.assertRaises(FileExistsError):
                    executor.execute(
                        assembly_input=asm_ir_false,
                        output_assembly_path=str(existing_asm),
                        overwrite_existing=None,
                    )

            # 当 IR overwrite_existing=True 且调用方传 None -> 不应抛 FileExistsError
            asm_ir_true = {
                "assembly_id": "a_yes_ow",
                "overwrite_existing": True,
                "components": [{"id": "c1", "part_path": str(part_file)}],
                "mates": [],
            }
            fake_sw = mock.MagicMock()
            fake_asm_model = mock.MagicMock()
            fake_asm_model.GetTitle.return_value = "Asm1"
            fake_comp = mock.MagicMock()
            fake_comp.Name2 = "c1-1"
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([tmp])}), \
                 mock.patch.object(cad_graph_executor, "new_document", return_value=fake_asm_model), \
                 mock.patch.object(sw_assembly, "add_component", return_value=fake_comp), \
                 mock.patch.object(sw_assembly, "set_component_fixed", return_value=True), \
                 mock.patch("sw_measure.inspect_interference", return_value={"interference_count": 0, "errors": []}), \
                 mock.patch.object(cad_graph_executor, "save_document", return_value=True) as mock_save:
                executor = cad_graph_executor.AssemblyGraphExecutor(
                    sw_app=fake_sw, sta_worker=_SameThreadWorker()
                )
                res = executor.execute(
                    assembly_input=asm_ir_true,
                    output_assembly_path=str(existing_asm),
                    collect_metrics=False,
                    close_on_finish=False,
                    overwrite_existing=None,
                )
                self.assertTrue(res["success"])
                mock_save.assert_called_once_with(fake_asm_model, str(existing_asm))

    def test_rollback_never_deletes_preexisting_output_part_file_on_failure(self):
        with tempfile.TemporaryDirectory(prefix="dsh_sw_v081_") as tmp:
            existing_part = Path(tmp) / "user_existing.SLDPRT"
            original_bytes = b"IMPORTANT_USER_CAD_DATA_DO_NOT_DELETE"
            existing_part.write_bytes(original_bytes)

            fake_sw = mock.MagicMock()
            fake_model = mock.MagicMock()
            fake_model.GetTitle.return_value = "PartUnsaved1"
            fake_model.GetPathName.return_value = ""
            fake_model.FirstFeature.return_value = None

            executor = cad_graph_executor.CADGraphExecutor(
                sta_worker=_SameThreadWorker(),
                sw_app=fake_sw,
                enable_task_context=True,
                auto_rollback_on_failure=True,
            )
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([tmp])}), \
                 mock.patch.object(cad_graph_executor, "new_document", return_value=fake_model), \
                 mock.patch.object(
                     cad_graph_executor.CADGraphExecutor,
                     "_dispatch_feature",
                     side_effect=RuntimeError("simulated_feature_failure"),
                 ):
                res = executor.execute(
                    graph_input=_minimal_valid_graph(),
                    output_part_path=str(existing_part),
                    collect_metrics=False,
                    close_on_finish=True,
                )

            self.assertFalse(res.success)
            self.assertTrue(existing_part.exists(), "Rollback MUST NOT delete pre-existing user file on disk!")
            self.assertEqual(existing_part.read_bytes(), original_bytes)

    def test_apply_component_transform_false_raises_runtime_error(self):
        with tempfile.TemporaryDirectory(prefix="dsh_sw_v081_") as tmp:
            part_file = Path(tmp) / "p1.SLDPRT"
            part_file.write_bytes(b"part")
            asm_ir = {
                "assembly_id": "a_xform_fail",
                "components": [
                    {
                        "id": "c1",
                        "part_path": str(part_file),
                        "angle_x_deg": 45.0,
                        "fixed": True,
                    }
                ],
                "mates": [],
            }
            fake_sw = mock.MagicMock()
            fake_asm_model = mock.MagicMock()
            fake_asm_model.GetTitle.return_value = "AsmXform"
            fake_comp = mock.MagicMock()
            fake_comp.Name2 = "c1-1"
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([tmp])}), \
                 mock.patch.object(cad_graph_executor, "new_document", return_value=fake_asm_model), \
                 mock.patch.object(sw_assembly, "add_component", return_value=fake_comp), \
                 mock.patch.object(sw_assembly, "set_component_fixed", return_value=True), \
                 mock.patch.object(sw_assembly, "apply_component_transform_x", return_value=False):
                executor = cad_graph_executor.AssemblyGraphExecutor(
                    sw_app=fake_sw, sta_worker=_SameThreadWorker()
                )
                res = executor.execute(assembly_input=asm_ir, collect_metrics=False)
                self.assertFalse(res["success"])
                self.assertTrue(res.get("rollback_occurred"))
                self.assertIn("apply_component_transform_x", str(res.get("error") or ""))


class TestM4ReviewFalseGreenAndDxfSanitization(unittest.TestCase):
    def test_sw_review_empty_part_envelope_none_fails(self):
        report = {
            "model": {"type": 1, "faulty_features": [], "warning_features": []},
            "cad_spec": {"envelope_mm": None},
            "previews": [
                {"exists": True, "size_bytes": 50000, "likely_blank": False, "width": 1600, "height": 1000},
                {"exists": True, "size_bytes": 50000, "likely_blank": False, "width": 1600, "height": 1000},
            ],
            "expected_outputs": [{"exists": True, "size_bytes": 2048}],
            "checks": {
                "rebuild_succeeded": True,
                "model_available": True,
                "previews_created": True,
                "previews_not_blank": True,
                "expected_outputs_exist": True,
                "feature_summary_available": True,
            },
        }
        ev = sw_review.evaluate_review_report(report)
        self.assertEqual(ev["status"], "fail")
        codes = [i["code"] for i in ev["issues"]]
        self.assertIn("empty_model_envelope", codes)

    def test_self_heal_review_does_not_false_green_on_evaluation_fail(self):
        fake_sw = mock.MagicMock()
        fake_model = mock.MagicMock()
        fake_model.GetTitle.return_value = "PartRevFail"

        class _FakeExec:
            _sw_app = fake_sw
            last_model_doc = fake_model

            def execute(self, **kwargs):
                return {
                    "success": True,
                    "status": "COMPLETED",
                    "mass_properties": {"volume_mm3": 1000.0},
                    "created_document": {"title": "PartRevFail", "path": "", "is_newly_created": True},
                    "rollback_occurred": False,
                }

        fake_report = {"evaluation": {"status": "fail", "score": 30, "issues": [{"code": "empty_model_envelope"}]}}
        with tempfile.TemporaryDirectory(prefix="dsh_sw_v081_") as tmp, \
             mock.patch.object(sw_review, "run_review", return_value=(fake_report, Path(tmp) / "r.json")):
            out = sw_self_heal.execute_graph_with_self_healing(
                executor=_FakeExec(),
                graph_dict=_minimal_valid_graph(),
                max_rounds=1,
                review_output_dir=tmp,
                close_on_finish=True,
            )
        self.assertEqual(out["status"], "failed")
        fake_sw.CloseDoc.assert_called_once_with("PartRevFail")

    def test_server_visual_review_maps_evaluation_fail_instead_of_hardcoded_ok(self):
        import server as sw_server

        fake_model = mock.MagicMock()
        fake_model.GetTitle.return_value = "PartSrvRev"
        fake_result = mock.MagicMock()
        fake_result.to_dict.return_value = {
            "success": True,
            "status": "COMPLETED",
            "graph_id": "g1",
            "target_part_name": "PartSrvRev",
            "created_document": {"title": "PartSrvRev", "path": "", "is_newly_created": True},
            "rollback_occurred": False,
        }

        with tempfile.TemporaryDirectory(prefix="dsh_sw_v081_") as tmp:
            fake_report = {
                "evaluation": {
                    "status": "fail",
                    "score": 40,
                    "manual_review_required": True,
                }
            }
            params = sw_server.FeatureGraphExecuteInput(
                graph=_minimal_valid_graph(),
                self_heal=False,
                run_visual_review=True,
                review_output_dir=tmp,
                close_on_finish=False,
            )
            import scripts.cad_graph_executor as pkg_cge
            import scripts.sw_review as pkg_rev
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([tmp])}), \
                 mock.patch.object(pkg_cge.CADGraphExecutor, "execute", return_value=fake_result), \
                 mock.patch.object(sw_server, "_active_model_required", return_value=(mock.MagicMock(), fake_model)), \
                 mock.patch.object(pkg_rev, "run_review", return_value=(fake_report, Path(tmp) / "rev.json")), \
                 mock.patch.object(sw_server, "_run_locked", side_effect=lambda op, fmt, **kw: json.dumps(op())):
                raw = sw_server.solidworks_execute_feature_graph(params)
            parsed = json.loads(raw)
            self.assertEqual(parsed["visual_review"]["status"], "failed")

    def test_case1_dxf_sanitized_length_and_manifest_sha256_match(self):
        dxf_path = ROOT / "docs" / "live-proof" / "case1_bracket_flat.dxf"
        manifest_path = ROOT / "docs" / "live-proof" / "manifest.json"
        data = dxf_path.read_bytes()
        # 构造敏感字节序列（避免在源码中硬编码本机用户名）
        forbidden = bytes([0x4B, 0x68, 0x61, 0x6C, 0x69, 0x6C])
        self.assertNotIn(forbidden, data)
        self.assertEqual(len(data), 20827)

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entry = manifest["artifacts"]["case1_bracket_flat.dxf"]
        self.assertEqual(entry["bytes"], 20827)
        actual_sha = hashlib.sha256(data).hexdigest()
        self.assertEqual(actual_sha, entry["sha256"])

    def test_mcp_assembly_tool_ir_overwrite_existing_allows_existing_comp_save_path(self):
        import server as sw_server
        import scripts.cad_graph_executor as pkg_cge
        import scripts.sw_assembly as pkg_asm
        import scripts.sw_measure as pkg_measure

        with tempfile.TemporaryDirectory(prefix="dsh_sw_v081_e2e_") as tmp:
            comp_save_path = Path(tmp) / "existing_comp.SLDPRT"
            comp_save_path.write_bytes(b"old-comp")
            out_asm_path = Path(tmp) / "out_asm.SLDASM"

            inp = sw_server.AssemblyGraphExecuteInput(
                assembly={
                    "assembly_id": "a_e2e_ow",
                    "overwrite_existing": True,
                    "components": [
                        {
                            "id": "c1",
                            "inline_graph": {
                                "graph_id": "g_inline",
                                "nodes": {
                                    "sk": {
                                        "type": "sketch_2d",
                                        "name": "Sk1",
                                        "parameters": {
                                            "shape": "rectangle",
                                            "width_m": 0.05,
                                            "height_m": 0.05,
                                        },
                                    }
                                },
                            },
                            "save_path": str(comp_save_path),
                        }
                    ],
                    "mates": [],
                },
                output_assembly_path=str(out_asm_path),
                collect_metrics=False,
                close_on_finish=False,
            )
            self.assertIsNone(inp.overwrite_existing)

            fake_sw = mock.MagicMock()
            fake_asm_model = mock.MagicMock()
            fake_asm_model.GetTitle.return_value = "OutAsm"
            fake_comp = mock.MagicMock()
            fake_comp.Name2 = "c1-1"
            fake_part_res = mock.MagicMock()
            fake_part_res.success = True
            fake_part_res.to_dict.return_value = {"success": True, "status": "COMPLETED"}

            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([tmp])}), \
                 mock.patch.object(pkg_cge, "connect_solidworks", return_value=(fake_sw, False)), \
                 mock.patch.object(pkg_cge.CADGraphExecutor, "execute", return_value=fake_part_res), \
                 mock.patch.object(pkg_cge, "new_document", return_value=fake_asm_model), \
                 mock.patch.object(pkg_asm, "add_component", return_value=fake_comp), \
                 mock.patch.object(pkg_asm, "set_component_fixed", return_value=True), \
                 mock.patch.object(pkg_measure, "inspect_interference", return_value={"interference_count": 0, "errors": []}), \
                 mock.patch.object(pkg_cge, "save_document", return_value=True) as mock_save, \
                 mock.patch.object(sw_server, "_run_locked", side_effect=lambda op, fmt, **kw: json.dumps(op())):
                raw = sw_server.solidworks_execute_assembly_graph_tool(inp)

            parsed = json.loads(raw)
            self.assertTrue(parsed["success"], msg=raw)
            mock_save.assert_called_once_with(fake_asm_model, str(out_asm_path))


if __name__ == "__main__":
    unittest.main()
