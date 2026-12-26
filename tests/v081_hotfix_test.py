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


class TestBatch1P0AndFalseGreenFixes(unittest.TestCase):
    """Batch 1 5 条 P0 断点 + 4 条假绿清零离线回归测试。"""

    def test_close_document_verified_live_title_retry_and_residual(self):
        import sw_connect

        # 1. SaveAs3 改名后实时 GetTitle() 直接关闭并回证成功
        doc1 = mock.MagicMock()
        doc1.GetTitle.return_value = "RenamedPart.SLDPRT"
        doc1.GetPathName.return_value = "C:\\sandbox\\RenamedPart.SLDPRT"
        sw1 = mock.MagicMock()
        sw1.GetDocuments.return_value = []
        res1 = sw_connect.close_document_verified(sw1, model=doc1, fallback_title="OldTitle")
        self.assertTrue(res1["attempted"])
        self.assertTrue(res1["closed"])
        self.assertTrue(res1["verified"])
        self.assertEqual(res1["title_used"], "RenamedPart.SLDPRT")
        sw1.CloseDoc.assert_called_once_with("RenamedPart.SLDPRT")

        # 2. 首次 CloseDoc 后 GetDocuments 仍残留，用 GetPathName 重试成功
        doc2 = mock.MagicMock()
        doc2.GetTitle.return_value = "Part2"
        doc2.GetPathName.return_value = "C:\\sandbox\\Part2.SLDPRT"
        sw2 = mock.MagicMock()
        sw2.GetDocuments.side_effect = [[doc2], []]
        res2 = sw_connect.close_document_verified(sw2, model=doc2)
        self.assertTrue(res2["closed"])
        self.assertTrue(res2["verified"])
        self.assertEqual(res2["title_used"], "C:\\sandbox\\Part2.SLDPRT")
        self.assertEqual(sw2.CloseDoc.call_count, 2)

        # 3. 所有候选试完仍残留 -> verified=False, closed=False
        doc3 = mock.MagicMock()
        doc3.GetTitle.return_value = "StuckPart"
        doc3.GetPathName.return_value = "C:\\sandbox\\StuckPart.SLDPRT"
        sw3 = mock.MagicMock()
        sw3.GetDocuments.return_value = [doc3]
        res3 = sw_connect.close_document_verified(sw3, model=doc3)
        self.assertTrue(res3["attempted"])
        self.assertFalse(res3["closed"])
        self.assertFalse(res3["verified"])

    def test_new_document_budget_safe_auto_reclaim(self):
        import sw_connect

        with tempfile.TemporaryDirectory(prefix="dsh_sw_b1_budget_") as td:
            root = Path(td)
            reclaim_path = str(root / "owned_saved.SLDPRT")
            unsaved_path = str(root / "owned_unsaved.SLDPRT")
            active_path = str(root / "active_owned.SLDPRT")
            foreign_path = str(root / "foreign.SLDPRT")

            def _mk_doc(title, path, dirty):
                d = mock.MagicMock()
                d.GetTitle.return_value = title
                d.GetPathName.return_value = path
                d.GetSaveFlag.return_value = dirty
                return d

            active_doc = _mk_doc("Active.SLDPRT", active_path, False)
            reclaimable_doc = _mk_doc("OwnedSaved.SLDPRT", reclaim_path, False)
            unsaved_doc = _mk_doc("OwnedDirty.SLDPRT", unsaved_path, True)
            unnamed_doc = _mk_doc("Part1", "", False)
            foreign_doc = _mk_doc("UserDoc.SLDPRT", foreign_path, False)
            filler_docs = [_mk_doc(f"Filler{i}.SLDPRT", "", True) for i in range(3)]
            new_doc = _mk_doc("NewPart", "", False)

            open_docs = [active_doc, reclaimable_doc, unsaved_doc, unnamed_doc, foreign_doc] + filler_docs

            def _fake_close(title):
                open_docs[:] = [
                    d for d in open_docs
                    if d.GetTitle() != title and d.GetPathName() != title
                ]

            sw = mock.MagicMock()
            sw.ActiveDoc = active_doc
            sw.GetDocuments.side_effect = lambda: list(open_docs)
            sw.CloseDoc.side_effect = _fake_close
            sw.NewDocument.side_effect = lambda *a: (open_docs.append(new_doc), new_doc)[1]

            def _fake_owned(doc_or_title, *_a, **_kw):
                return doc_or_title is not foreign_doc

            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([str(root)]), "SW_MAX_DOCUMENTS": "8"}), \
                 mock.patch.object(sw_connect, "find_template", return_value=str(root / "part.prtdot")), \
                 mock.patch.object(sw_connect, "is_document_owned", side_effect=_fake_owned):
                created = sw_connect.new_document(sw, "part")

            self.assertIs(created, new_doc)
            sw.CloseDoc.assert_called_once_with("OwnedSaved.SLDPRT")
            self.assertIn(unsaved_doc, open_docs)
            self.assertIn(foreign_doc, open_docs)
            self.assertIn(active_doc, open_docs)

            # 若全部不可回收（无 owned+saved+non-active），仍抛出 SW_DOCUMENT_BUDGET
            open_docs_full = [active_doc, unsaved_doc, foreign_doc] + [_mk_doc(f"F{i}", "", True) for i in range(5)]
            sw_full = mock.MagicMock()
            sw_full.ActiveDoc = active_doc
            sw_full.GetDocuments.side_effect = lambda: list(open_docs_full)
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([str(root)]), "SW_MAX_DOCUMENTS": "8"}), \
                 mock.patch.object(sw_connect, "find_template", return_value=str(root / "part.prtdot")), \
                 mock.patch.object(sw_connect, "is_document_owned", side_effect=_fake_owned):
                with self.assertRaises(sw_connect.SolidWorksConnectionError) as ctx:
                    sw_connect.new_document(sw_full, "part")
                self.assertIn("SW_DOCUMENT_BUDGET", str(ctx.exception))

    def test_add_component_raise_on_failure_and_inline_pipeline_order(self):
        with tempfile.TemporaryDirectory(prefix="dsh_sw_b1_asm_") as tmp:
            part_p = Path(tmp) / "p1.SLDPRT"
            part_p.write_bytes(b"stub")
            fake_asm = mock.MagicMock()
            fake_asm.AddComponent5.return_value = None
            fake_asm.AddComponent4.return_value = None

            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([tmp])}), \
                 mock.patch.object(sw_assembly, "_active_solidworks_app", return_value=None):
                # 默认 False 保持兼容返回 None
                self.assertIsNone(sw_assembly.add_component(fake_asm, str(part_p), sw=None))
                # raise_on_failure=True 抛带 detail 的 RuntimeError
                with self.assertRaises(RuntimeError) as ctx:
                    sw_assembly.add_component(fake_asm, str(part_p), sw=None, raise_on_failure=True)
                self.assertIn("添加组件失败", str(ctx.exception))

            # AssemblyGraphExecutor 流水线：先建装配体 -> 内联件保持打开 -> 激活装配体 -> 插入 -> 立即关闭；
            # 若插入阶段失败，回滚顺序严格保持 CloseDoc(asm) -> CloseDoc(剩余内联件) -> DeleteFile
            events = []
            fake_sw = mock.MagicMock()
            fake_sw.CloseDoc.side_effect = lambda t: events.append(("CloseDoc", t))
            fake_asm_doc = mock.MagicMock()
            fake_asm_doc.GetTitle.return_value = "AsmPipeline.SLDASM"
            inline_doc = mock.MagicMock()
            inline_doc.GetTitle.return_value = "InlinePin.SLDPRT"
            out_asm = Path(tmp) / "out.SLDASM"
            inline_file = Path(tmp) / "_asm_parts" / "pin.SLDPRT"

            part_exec_mock = mock.MagicMock()
            part_exec_mock.last_model_doc = inline_doc

            def _fake_part_exec(**kw):
                events.append(("part_execute", kw.get("close_on_finish")))
                Path(kw["output_part_path"]).parent.mkdir(parents=True, exist_ok=True)
                Path(kw["output_part_path"]).write_bytes(b"INLINE")
                res = mock.MagicMock()
                res.success = True
                res.succeeded_nodes = ["sk"]
                res.failed_nodes = []
                res.diagnostics = {}
                res.created_document = {"title": "InlinePin.SLDPRT", "is_newly_created": True}
                return res

            part_exec_mock.execute.side_effect = _fake_part_exec
            orig_remove = os.remove

            asm_dict = {
                "assembly_id": "asm_p01",
                "components": [
                    {
                        "id": "pin",
                        "inline_graph": {"nodes": {"sk": {"type": "sketch_2d", "name": "Sk1", "parameters": {}}}},
                    }
                ],
                "mates": [],
            }
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([tmp])}), \
                 mock.patch.object(cad_graph_executor, "get_sta_worker", return_value=None), \
                 mock.patch.object(cad_graph_executor, "new_document", side_effect=lambda *_a: (events.append(("new_asm",)), fake_asm_doc)[1]), \
                 mock.patch.object(cad_graph_executor, "activate_document", side_effect=lambda _sw, m: events.append(("activate", m.GetTitle())) or True), \
                 mock.patch.object(cad_graph_executor, "CADGraphExecutor", return_value=part_exec_mock), \
                 mock.patch("sw_assembly.add_component", side_effect=RuntimeError("insert_boom")), \
                 mock.patch("os.remove", side_effect=lambda p: (events.append(("DeleteFile", str(p))), orig_remove(p))[1]):
                asm_exec = cad_graph_executor.AssemblyGraphExecutor(sw_app=fake_sw, sta_worker=None)
                res_fail = asm_exec.execute(asm_dict, output_assembly_path=str(out_asm))

            self.assertFalse(res_fail["success"])
            self.assertEqual(
                events,
                [
                    ("new_asm",),
                    ("part_execute", False),
                    ("activate", "AsmPipeline.SLDASM"),
                    ("CloseDoc", "AsmPipeline.SLDASM"),
                    ("CloseDoc", "InlinePin.SLDPRT"),
                    ("DeleteFile", str(inline_file)),
                ],
            )

    def test_active_model_required_no_stale_fallback_and_geometry_doc_identity(self):
        import server as sw_server

        # 1. ActiveDoc=None 时绝不回退旧快照 model
        stale_model = mock.MagicMock()
        stale_model.GetTitle.return_value = "StalePart.SLDPRT"
        sw_none_active = mock.MagicMock()
        sw_none_active.ActiveDoc = None
        sw_none_active.GetDocuments.return_value = []
        with mock.patch.object(sw_server, "_load_automation_modules"), \
             mock.patch.object(sw_server, "_backend_connect", return_value=(sw_none_active, stale_model)):
            with self.assertRaises(RuntimeError):
                sw_server._active_model_required(must_be_owned=False)

        # 2. GetDocuments 不包含 ActiveDoc 时视为过期快照抛 RuntimeError
        sw_stale_docs = mock.MagicMock()
        sw_stale_docs.ActiveDoc = stale_model
        other_doc = mock.MagicMock()
        other_doc.GetTitle.return_value = "Other.SLDPRT"
        other_doc.GetPathName.return_value = "C:\\sandbox\\Other.SLDPRT"
        sw_stale_docs.GetDocuments.return_value = [other_doc]
        stale_model.GetPathName.return_value = "C:\\sandbox\\StalePart.SLDPRT"
        with mock.patch.object(sw_server, "_load_automation_modules"), \
             mock.patch.object(sw_server, "_backend_connect", return_value=(sw_stale_docs, stale_model)):
            with self.assertRaises(RuntimeError):
                sw_server._active_model_required(must_be_owned=False)

        # 3. solidworks_list_edges 与 solidworks_extract_brep_graph_tool 返回合法 document 且无 MagicMock 污染
        mock_model = mock.MagicMock()
        mock_model.GetTitle.return_value = "LivePart.SLDPRT"
        mock_model.GetPathName.return_value = "C:\\sandbox\\LivePart.SLDPRT"
        with mock.patch.object(sw_server, "_active_part_required", return_value=(mock.MagicMock(), mock_model)), \
             mock.patch.object(sw_server, "_active_model_required", return_value=(mock.MagicMock(), mock_model)), \
             mock.patch.object(sw_server, "iter_model_edges", create=True, return_value=([{"index": 0, "length_mm": 10.0, "mid_point_mm": [0, 0, 0], "direction": [1, 0, 0], "is_circle": False, "convexity": "convex", "errors": []}], [])), \
             mock.patch.object(sw_server, "filter_edges", create=True, side_effect=lambda ds, **kw: (ds, [])), \
             mock.patch("sw_brep.extract_brep_graph", return_value={"faces": [{"face_id": 1, "surface_type": "plane"}], "edges": [], "adjacency": []}), \
             mock.patch.object(sw_server, "_run_locked", side_effect=lambda op, fmt, **kw: json.dumps(op(), ensure_ascii=False)):
            edges_res = json.loads(sw_server.solidworks_list_edges(sw_server.SolidWorksEdgeInspectionInput()))
            brep_res = json.loads(sw_server.solidworks_extract_brep_graph_tool())

        self.assertEqual(edges_res["document"], {"title": "LivePart.SLDPRT", "path": "C:\\sandbox\\LivePart.SLDPRT"})
        self.assertEqual(brep_res["document"], {"title": "LivePart.SLDPRT", "path": "C:\\sandbox\\LivePart.SLDPRT"})

        # MagicMock 缺失字符串返回值时，安全降级为空字符串而非 repr(MagicMock)
        dirty_model = mock.MagicMock()
        ident = sw_server._read_doc_identity(dirty_model)
        self.assertEqual(ident, {"title": "", "path": ""})

    def test_extract_component_envelope_mm_and_false_green_fixes(self):
        # 1. _extract_component_envelope_mm 正常换算毫米与异常降级 None
        comp_ok = mock.MagicMock()
        comp_ok.GetBox.return_value = [0.0, -0.01, 0.0, 0.05, 0.02, 0.03]
        env = cad_graph_executor._extract_component_envelope_mm(comp_ok)
        self.assertEqual(env["min_mm"], [0.0, -10.0, 0.0])
        self.assertEqual(env["max_mm"], [50.0, 20.0, 30.0])
        self.assertEqual(env["size_mm"], [50.0, 30.0, 30.0])

        comp_extreme = mock.MagicMock()
        comp_extreme.GetBox.return_value = [0.0, 0.0, 0.0, 1e9, 0.0, 0.0]
        self.assertIsNone(cad_graph_executor._extract_component_envelope_mm(comp_extreme))
        self.assertIsNone(cad_graph_executor._extract_component_envelope_mm(mock.MagicMock()))

        # 2. sw_review 全黑图与低采样值判 likely_blank=True
        with tempfile.TemporaryDirectory(prefix="dsh_sw_b1_bmp_") as td:
            bmp_black = Path(td) / "black.bmp"
            # 构造最小 10x10 24-bit BI_RGB BMP，全部像素 (0,0,0) -> dark_pixel_ratio=1.0 > 0.97 且 unique_sample_values=1 < 8
            w, h = 10, 10
            row_stride = ((w * 24 + 31) // 32) * 4
            pixel_bytes = b"\x00" * (row_stride * h)
            file_size = 54 + len(pixel_bytes)
            header = (
                b"BM"
                + file_size.to_bytes(4, "little")
                + (0).to_bytes(4, "little")
                + (54).to_bytes(4, "little")
                + (40).to_bytes(4, "little")
                + w.to_bytes(4, "little")
                + h.to_bytes(4, "little", signed=True)
                + (1).to_bytes(2, "little")
                + (24).to_bytes(2, "little")
                + (0).to_bytes(4, "little")
                + len(pixel_bytes).to_bytes(4, "little")
                + (2835).to_bytes(4, "little") * 2
                + (0).to_bytes(8, "little")
            )
            bmp_black.write_bytes(header + pixel_bytes)
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}):
                bmp_info = sw_review.inspect_bmp_preview(str(bmp_black))
            self.assertGreater(bmp_info["dark_pixel_ratio"], 0.97)
            self.assertTrue(bmp_info["likely_blank"])

        # 3. verify_cad_spec 空规范 / 未知键 / 仅 bbox_tolerance_mm 判 passed=False
        r_empty = sw_self_heal.verify_cad_spec({"mass_properties": {"volume_mm3": 100.0}}, {})
        self.assertFalse(r_empty["passed"])
        self.assertEqual(r_empty["failed_assertions"][0]["code"], "NO_ASSERTIONS_EXECUTED")

        r_unknown = sw_self_heal.verify_cad_spec(
            {"mass_properties": {"volume_mm3": 100.0}},
            {"min_volume_mm3": 10.0, "bogus_key": 123},
        )
        self.assertFalse(r_unknown["passed"])
        self.assertEqual(r_unknown["failed_assertions"][0]["code"], "UNKNOWN_SPEC_KEYS")

        r_tol_only = sw_self_heal.verify_cad_spec({}, {"bbox_tolerance_mm": 0.5})
        self.assertFalse(r_tol_only["passed"])
        self.assertEqual(r_tol_only["failed_assertions"][0]["code"], "NO_ASSERTIONS_EXECUTED")

        # 4. CADGraphExecutor save_document 返回 False 时不回填 saved_file_path
        with tempfile.TemporaryDirectory(prefix="dsh_sw_b1_save_") as td:
            out_part = str(Path(td) / "unsaved.SLDPRT")
            fake_sw = mock.MagicMock()
            fake_model = mock.MagicMock()
            fake_model.GetTitle.return_value = "PartSaveFalse"
            fake_model.EditRebuild3.return_value = True
            fake_model.FirstFeature.return_value = None
            fake_model.GetBodies2.return_value = []
            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}), \
                 mock.patch.object(cad_graph_executor, "connect_solidworks", return_value=(fake_sw, False)), \
                 mock.patch.object(cad_graph_executor, "new_document", return_value=fake_model), \
                 mock.patch.object(cad_graph_executor, "save_document", return_value=False), \
                 mock.patch.object(cad_graph_executor.CADGraphExecutor, "_dispatch_feature", return_value="Sketch1"):
                ex = cad_graph_executor.CADGraphExecutor(sta_worker=_SameThreadWorker(), sw_app=fake_sw)
                res = ex.execute(_minimal_valid_graph(), output_part_path=out_part, collect_metrics=False, close_on_finish=False)
            self.assertIsNone(res.saved_file_path)
            self.assertEqual(res.diagnostics.get("save_error"), "save_document returned False")


class TestBatch2M0ToM4Hotfix(unittest.TestCase):
    def test_m0_budget_reclaim_closedoc_verified_inline_warn_and_empty_getdocuments(self):
        import sw_connect
        import server as sw_server

        # 1. GetSaveFlag 返回 None / is_document_owned 抛错均安全跳过不关窗
        fake_sw = mock.MagicMock()
        doc_none_save = mock.MagicMock()
        doc_none_save.GetTitle.return_value = "DocNoneSave.SLDPRT"
        doc_none_save.GetPathName.return_value = "C:\\sandbox\\DocNoneSave.SLDPRT"
        doc_none_save.GetSaveFlag.return_value = None

        doc_owned_err = mock.MagicMock()
        doc_owned_err.GetTitle.return_value = "DocOwnedErr.SLDPRT"
        doc_owned_err.GetPathName.return_value = "C:\\sandbox\\DocOwnedErr.SLDPRT"
        doc_owned_err.GetSaveFlag.return_value = False

        fake_sw.GetDocuments.return_value = [doc_none_save, doc_owned_err]
        fake_sw.ActiveDoc = None

        def _owned_side_effect(d):
            if d is doc_owned_err:
                raise RuntimeError("owned check failed")
            return True

        with mock.patch.dict(os.environ, {"SW_MAX_DOCUMENTS": "2"}), \
             mock.patch.object(sw_connect, "find_template", return_value="C:\\sandbox\\part.prtdot"), \
             mock.patch.object(sw_connect, "is_document_owned", side_effect=_owned_side_effect), \
             mock.patch.object(sw_connect, "close_document_verified") as m_close:
            with self.assertRaises(sw_connect.SolidWorksConnectionError):
                sw_connect.new_document(fake_sw, "part")
            m_close.assert_not_called()

        # 2. GetDocuments() 返回 None 时 verified=False
        sw_none_docs = mock.MagicMock()
        sw_none_docs.GetDocuments.return_value = None
        doc_t = mock.MagicMock()
        doc_t.GetTitle.return_value = "TempPart"
        doc_t.GetPathName.return_value = ""
        close_res = sw_connect.close_document_verified(sw_none_docs, model=doc_t)
        self.assertTrue(close_res["attempted"])
        self.assertTrue(close_res["closed"])
        self.assertFalse(close_res["verified"])

        # 3. 内联件关窗未验证时写入 diagnostics.inline_close_warnings
        with tempfile.TemporaryDirectory(prefix="dsh_sw_b2_asm_") as td:
            asm_out = str(Path(td) / "asm.SLDASM")
            asm_ir = {
                "assembly_id": "asm_warn",
                "components": [
                    {
                        "id": "c1",
                        "inline_graph": _minimal_valid_graph(),
                        "save_path": str(Path(td) / "c1.SLDPRT"),
                    }
                ],
                "mates": [],
            }
            fake_asm_doc = mock.MagicMock()
            fake_asm_doc.GetTitle.return_value = "Asm1"
            fake_part_doc = mock.MagicMock()
            fake_part_doc.GetTitle.return_value = "c1.SLDPRT"
            fake_comp = mock.MagicMock()
            fake_comp.Name2 = "c1-1"
            fake_comp.GetBox.return_value = [0, 0, 0, 0.04, 0.02, 0.01]

            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}), \
                 mock.patch.object(cad_graph_executor, "new_document", return_value=fake_asm_doc), \
                 mock.patch.object(cad_graph_executor, "save_document", return_value=True), \
                 mock.patch.object(cad_graph_executor, "activate_document"), \
                 mock.patch.object(cad_graph_executor, "close_document_verified", return_value={"attempted": True, "closed": True, "verified": False, "title_used": "c1.SLDPRT"}), \
                 mock.patch.object(cad_graph_executor.CADGraphExecutor, "execute", return_value=mock.MagicMock(success=True, succeeded_nodes=["sk1", "boss1"], created_document={"title": "c1.SLDPRT"})), \
                 mock.patch.object(cad_graph_executor.CADGraphExecutor, "last_model_doc", create=True, new_callable=mock.PropertyMock, return_value=fake_part_doc), \
                 mock.patch.object(sw_assembly, "add_component", return_value=fake_comp), \
                 mock.patch.object(sw_assembly, "set_component_fixed"), \
                 mock.patch("sw_measure.inspect_interference", return_value={"interference_count": 0}):
                ex = cad_graph_executor.AssemblyGraphExecutor(sta_worker=_SameThreadWorker(), sw_app=mock.MagicMock())
                asm_res = ex.execute(asm_ir, output_assembly_path=asm_out, collect_metrics=False)
            self.assertIn("inline_close_warnings", asm_res.get("diagnostics", {}))
            self.assertEqual(asm_res["diagnostics"]["inline_close_warnings"][0]["component_id"], "c1")

        # 4. ActiveDoc 非空但 GetDocuments()==[] 触发过期快照拦截
        sw_stale = mock.MagicMock()
        stale_doc = mock.MagicMock()
        stale_doc.GetTitle.return_value = "Ghost.SLDPRT"
        stale_doc.GetPathName.return_value = ""
        sw_stale.ActiveDoc = stale_doc
        sw_stale.GetDocuments.return_value = []
        with mock.patch.object(sw_server, "_backend_connect", return_value=(sw_stale, stale_doc)):
            with self.assertRaises(RuntimeError) as ctx:
                sw_server._active_model_required(must_be_owned=False)
        self.assertIn("stale", str(ctx.exception).lower())

    def test_m1_brep_late_binding_fillet_rebuild_and_edge_semantics(self):
        import sw_brep
        import sw_part
        from feature_graph_ir import FeatureNode, FeatureType

        # 1. sw_brep 在 face.Normal 与 edge.GetLength 为 None 时恢复法向与边长，且不输出 [0,0,0]
        face_plane = mock.MagicMock()
        face_plane.Normal = None
        face_plane.GetArea.return_value = 0.001
        surf_plane = mock.MagicMock()
        surf_plane.IsPlane.return_value = True
        surf_plane.IsCylinder.return_value = False
        surf_plane.PlaneParams = [0, 0, 2.0, 0, 0, 0]
        face_plane.GetSurface.return_value = surf_plane

        face_zero = mock.MagicMock()
        face_zero.Normal = [0.0, 0.0, 0.0]
        face_zero.GetArea.return_value = 0.001
        surf_other = mock.MagicMock()
        surf_other.IsPlane.return_value = False
        surf_other.IsCylinder.return_value = False
        face_zero.GetSurface.return_value = surf_other

        edge_circle = mock.MagicMock()
        edge_circle.GetLength = None
        curve_circle = mock.MagicMock()
        curve_circle.IsCircle.return_value = True
        curve_circle.CircleParams = [0, 0, 0, 0, 0, 1, 0.01]
        curve_circle.GetEndParams.return_value = None
        edge_circle.GetCurve.return_value = curve_circle
        edge_circle.GetCurveParams2.return_value = []
        edge_circle.GetStartVertex.return_value = None
        edge_circle.GetEndVertex.return_value = None
        edge_circle.GetTwoAdjacentFaces2.return_value = []

        edge_line_l3 = mock.MagicMock()
        edge_line_l3.GetLength = None
        curve_l3 = mock.MagicMock()
        curve_l3.IsCircle.return_value = False
        curve_l3.CircleParams = None
        curve_l3.GetEndParams.return_value = [0.0, 1.0]
        curve_l3.GetLength3.return_value = 0.025
        edge_line_l3.GetCurve.return_value = curve_l3
        edge_line_l3.GetCurveParams2.return_value = []
        edge_line_l3.GetTwoAdjacentFaces2.return_value = []

        edge_vtx = mock.MagicMock()
        edge_vtx.GetLength = None
        edge_vtx.GetCurve.return_value = None
        edge_vtx.GetCurveParams2.return_value = []
        v1 = mock.MagicMock()
        v1.GetPoint.return_value = [0.0, 0.0, 0.0]
        v2 = mock.MagicMock()
        v2.GetPoint.return_value = [0.03, 0.04, 0.0]
        edge_vtx.GetStartVertex.return_value = v1
        edge_vtx.GetEndVertex.return_value = v2
        edge_vtx.GetTwoAdjacentFaces2.return_value = []

        body = mock.MagicMock()
        body.GetFaces.return_value = [face_plane, face_zero]
        body.GetEdges.return_value = [edge_circle, edge_line_l3, edge_vtx]
        model_brep = mock.MagicMock()
        model_brep.GetBodies2.return_value = [body]

        graph = sw_brep.extract_brep_graph(model_brep)
        self.assertEqual(graph["faces"][0]["normal"], [0.0, 0.0, 1.0])
        self.assertIsNone(graph["faces"][1]["normal"])
        self.assertTrue(graph["edges"][0]["is_circle"])
        self.assertAlmostEqual(graph["edges"][0]["length_mm"], 62.831853, places=3)
        self.assertAlmostEqual(graph["edges"][1]["length_mm"], 25.0, places=3)
        self.assertAlmostEqual(graph["edges"][2]["length_mm"], 50.0, places=3)
        self.assertEqual(graph["degraded_edge_count"], 0)

        # 2. sw_part.fillet 返回 None 时经 EditRebuild3 + FeatureByPositionReverse(0) 成功回读（末尾由 Fillet1 变为 Fillet2）
        model_fillet = mock.MagicMock()
        model_fillet.SelectionManager.GetSelectedObjectCount2.return_value = 1
        model_fillet.FeatureManager.FeatureFillet.return_value = None
        prev_feat = mock.MagicMock()
        prev_feat.GetTypeName2.return_value = "Fillet"
        prev_feat.Name = "Fillet1"
        recovered_feat = mock.MagicMock()
        recovered_feat.GetTypeName2.return_value = "Fillet"
        recovered_feat.Name = "Fillet2"
        model_fillet.FeatureByPositionReverse.side_effect = [prev_feat, recovered_feat]
        feat_out = sw_part.fillet(model_fillet, 0.002)
        self.assertIs(feat_out, recovered_feat)
        model_fillet.EditRebuild3.assert_called_once()

        # 3. FILLET 节点支持 edge_semantics 与 radius_mm
        ex = cad_graph_executor.CADGraphExecutor(sta_worker=_SameThreadWorker(), sw_app=mock.MagicMock())
        fillet_node = FeatureNode(
            id="f1",
            type=FeatureType.FILLET,
            name="Fillet1",
            parameters={"radius_mm": 3.0, "edge_semantics": {"axis": "z", "max_edges": 2}},
        )
        fake_fillet_feat = mock.MagicMock()
        fake_fillet_feat.Name = "Fillet1"
        with mock.patch("sw_brep.select_edge_by_semantics", return_value={"selected_count": 2}) as m_sel, \
             mock.patch.object(cad_graph_executor, "fillet", return_value=fake_fillet_feat) as m_fillet:
            out_name = ex._dispatch_feature(mock.MagicMock(), fillet_node, {})
        self.assertEqual(out_name, "Fillet1")
        m_sel.assert_called_once()
        self.assertAlmostEqual(m_fillet.call_args.args[1], 0.003, places=6)

    def test_m2_hole_wizard_sketch2d_normalization_and_shell_diagnostics(self):
        from feature_graph_ir import FeatureNode, FeatureType

        ex = cad_graph_executor.CADGraphExecutor(sta_worker=_SameThreadWorker(), sw_app=mock.MagicMock())

        # 1. HOLE_WIZARD 调用 create_hole_wizard_native 并在失败时抛 RuntimeError
        hw_node = FeatureNode(
            id="hw1",
            type=FeatureType.HOLE_WIZARD,
            name="CBore1",
            parameters={"hole_type": "counterbore", "diameter_mm": 6.6, "depth_mm": 15.0, "positions": [{"x_mm": 10.0, "y_mm": 20.0}]},
        )
        fake_hw_feat = mock.MagicMock()
        fake_hw_feat.Name = "CBore1"
        with mock.patch("sw_manufacturing.create_hole_wizard_native", return_value=fake_hw_feat) as m_hw:
            res_hw = ex._dispatch_feature(mock.MagicMock(), hw_node, {})
        self.assertEqual(res_hw, "CBore1")
        self.assertAlmostEqual(m_hw.call_args.kwargs["depth_m"], 0.015, places=6)
        self.assertAlmostEqual(m_hw.call_args.kwargs["x_m"], 0.010, places=6)
        self.assertAlmostEqual(m_hw.call_args.kwargs["y_m"], 0.020, places=6)

        with mock.patch("sw_manufacturing.create_hole_wizard_native", return_value=None):
            with self.assertRaises(RuntimeError):
                ex._dispatch_feature(mock.MagicMock(), hw_node, {})

        # 2. SKETCH_2D 传 cx_mm/width_mm 不再静默归零、误传 offset_mm 抛 ValueError
        sk_bad = FeatureNode(
            id="sk_bad",
            type=FeatureType.SKETCH_2D,
            name="SkBad",
            parameters={"offset_mm": 10.0, "shape": "rectangle", "width_mm": 20.0, "height_mm": 10.0},
        )
        with self.assertRaises(ValueError):
            ex._dispatch_feature(mock.MagicMock(), sk_bad, {})

        sk_mm = FeatureNode(
            id="sk_mm",
            type=FeatureType.SKETCH_2D,
            name="SkMM",
            parameters={"shape": "rectangle", "cx_mm": 15.0, "cy_mm": 25.0, "width_mm": 40.0, "height_mm": 20.0},
        )
        with mock.patch.object(cad_graph_executor, "start_sketch"), \
             mock.patch.object(cad_graph_executor, "end_sketch"), \
             mock.patch.object(cad_graph_executor, "current_sketch_name", return_value="SkMM"), \
             mock.patch.object(cad_graph_executor, "sketch_rectangle") as m_rect:
            ex._dispatch_feature(mock.MagicMock(), sk_mm, {})
        self.assertAlmostEqual(m_rect.call_args.args[1], 0.015, places=6)
        self.assertAlmostEqual(m_rect.call_args.args[2], 0.025, places=6)
        self.assertAlmostEqual(m_rect.call_args.args[3], 0.040, places=6)
        self.assertAlmostEqual(m_rect.call_args.args[4], 0.020, places=6)

        # 3. SHELL 无开口面写入 closed_shell_mode=True
        sh_node = FeatureNode(
            id="sh1",
            type=FeatureType.SHELL,
            name="Shell1",
            parameters={"thickness_mm": 2.0},
        )
        diag = {}
        fake_sh = mock.MagicMock()
        fake_sh.Name = "Shell1"
        with mock.patch.object(cad_graph_executor, "shell", return_value=fake_sh):
            ex._dispatch_feature(mock.MagicMock(), sh_node, {}, diagnostics=diag)
        self.assertTrue(diag.get("closed_shell_mode"))

    def test_m3_self_heal_ir_order_skipped_dedup_and_execution_normalize(self):
        from feature_graph_ir import FeatureGraphIR
        from scripts.core.execution import normalize_tool_payload

        # 1. default_graph_adjust_fn 对 list 节点和字符串半径真实生效，SelfHealLoop 记录 adjustment_applied
        graph_list = {
            "nodes": [
                {"id": "f1", "type": "fillet", "parameters": {"radius_mm": "5.0"}},
                {"id": "hw1", "type": "hole_wizard", "parameters": {"diameter_mm": "10.0"}},
            ]
        }
        adj = sw_self_heal.default_graph_adjust_fn(graph_list, 1, "fillet radius too large")
        self.assertEqual(adj["nodes"][0]["parameters"]["radius_mm"], 3.0)
        self.assertTrue(adj["metadata"]["self_heal_adjustments"][0]["adjustment_applied"])

        call_cnt = {"n": 0}
        def _exec_fn(p):
            call_cnt["n"] += 1
            if call_cnt["n"] == 1:
                return {"ok": False, "volume_mm3": 0.0, "error": "fillet failed"}
            return {"ok": True, "volume_mm3": 100.0}

        loop = sw_self_heal.SelfHealingCadLoop(max_rounds=2)
        heal_res = loop.run_with_healing(
            initial_params=graph_list,
            execute_fn=_exec_fn,
            rollback_fn=lambda: None,
            adjust_fn=sw_self_heal.default_graph_adjust_fn,
        )
        self.assertEqual(heal_res["status"], "healed")
        self.assertTrue(heal_res["history"][0]["adjustment_applied"])
        self.assertEqual(heal_res["history"][0]["adjusted_params"]["nodes"][0]["parameters"]["radius_mm"], 3.0)

        # 2. feature_graph_ir 同级独立节点保持声明序
        ir = FeatureGraphIR.model_validate({
            "graph_id": "g_decl",
            "target_part_name": "PartDecl",
            "nodes": {
                "z_first": {"id": "z_first", "type": "sketch_2d", "name": "Z"},
                "a_second": {"id": "a_second", "type": "sketch_2d", "name": "A"},
                "m_third": {"id": "m_third", "type": "extrude_boss", "name": "M", "depends_on": ["z_first"]},
            },
        })
        ordered_ids = [n.id for n in ir.topological_sort()]
        self.assertEqual(ordered_ids, ["z_first", "a_second", "m_third"])

        # 3. skipped_nodes 零重复
        ex = cad_graph_executor.CADGraphExecutor(sta_worker=_SameThreadWorker(), sw_app=mock.MagicMock(), auto_rollback_on_failure=False)
        dup_graph = {
            "graph_id": "g_skip_dedup",
            "target_part_name": "PartSkip",
            "nodes": {
                "n1": {"type": "sketch_2d", "name": "N1", "parameters": {"shape": "rectangle", "width_m": 0.02, "height_m": 0.02}},
                "n2": {"type": "extrude_boss", "name": "N2", "depends_on": ["n1"], "parameters": {"depth_m": 0.01}},
                "n3": {"type": "fillet", "name": "N3", "depends_on": ["n2"], "parameters": {"radius_m": 0.001}},
            },
        }
        fake_sw = mock.MagicMock()
        fake_model = mock.MagicMock()
        fake_model.GetTitle.return_value = "P1"
        fake_model.FirstFeature.return_value = None
        with mock.patch.object(cad_graph_executor, "connect_solidworks", return_value=(fake_sw, False)), \
             mock.patch.object(cad_graph_executor, "new_document", return_value=fake_model), \
             mock.patch.object(cad_graph_executor.CADGraphExecutor, "_dispatch_feature", side_effect=RuntimeError("boom")):
            res_dup = ex.execute(dup_graph, collect_metrics=False, close_on_finish=False)
        self.assertEqual(len(res_dup.skipped_nodes), len(set(res_dup.skipped_nodes)))

        # 4. normalize_tool_payload({"success": False}) 不再输出 "必要执行步骤失败: success"
        norm = normalize_tool_payload({"success": False})
        self.assertFalse(norm["success"])
        self.assertNotIn("必要执行步骤失败: success", norm.get("message", ""))
        self.assertEqual(norm["failed_fields"], [])

    def test_m4_drawing_bom_modelsize_views_and_template_discovery(self):
        drw_scripts_dir = str(VENDOR_DIR / "subskills" / "solidworks-engineering-drawing" / "scripts")
        if drw_scripts_dir not in sys.path:
            sys.path.insert(0, drw_scripts_dir)
        import drawing_spec
        import drawing_workflow

        # 1. drawing_spec 正确解析带 UTF-8 BOM 的 JSON
        with tempfile.TemporaryDirectory(prefix="dsh_sw_b2_drw_") as td:
            bom_json = Path(td) / "spec_bom.json"
            payload = {
                "schemaVersion": "1.0",
                "sourceModel": str(Path(td) / "part.SLDPRT"),
                "documentType": "part",
                "standard": "GB_T",
                "projection": "first_angle",
                "paperSize": "A3",
                "modelSizeMm": [100, 60, 20],
                "views": {"front": {"name": "front"}, "top": {}, "right": {}},
                "outputs": {"slddrw": True, "pdf": True, "report": True},
            }
            bom_json.write_bytes(b"\xef\xbb\xbf" + json.dumps(payload).encode("utf-8"))
            loaded = drawing_spec.load_drawing_spec(bom_json)
            self.assertEqual(loaded["paperSize"], "A3")

            # 2. views: {"front": {"name": "front"}} 不再触发 DRAWING_VIEW_OPTIONS_UNSUPPORTED
            cap = drawing_workflow.validate_generic_drawing_generation(payload)
            self.assertEqual(cap["status"], "pass")

            # 3. modelSizeMm 传字典返回 DRAWING_MODEL_SIZE_INVALID
            bad_spec = dict(payload, modelSizeMm={"length": 100, "width": 60, "height": 20})
            gen_bad = drawing_workflow.generate_drawing_from_spec(mock.MagicMock(), bad_spec, payload["sourceModel"])
            self.assertEqual(gen_bad["status"], "blocked")
            self.assertEqual(gen_bad["error_code"], "DRAWING_MODEL_SIZE_INVALID")

            # 4. select_drawing_template 在 templateCandidates 为空时可命中自动发现的系统 *.slddrt
            fake_tpl = Path(td) / "GB_T_A3.slddrt"
            fake_tpl.write_text("dummy", encoding="utf-8")
            with mock.patch.object(drawing_workflow, "discover_system_sheet_format_candidates", return_value=[str(fake_tpl)]):
                tpl_res = drawing_workflow.select_drawing_template([], paper_size="A3", require_gbt=True)
            self.assertEqual(tpl_res["status"], "pass")
            self.assertEqual(tpl_res["selected"], str(fake_tpl.resolve()))

    def test_b2_p0_fillet_and_chamfer_tail_diff_rejects_existing_feature(self):
        import sw_part

        # 1. fillet 失败且末尾仍为旧 Fillet1 时必须严格返回 None
        existing_fillet = mock.MagicMock()
        existing_fillet.GetTypeName2.return_value = "Fillet"
        existing_fillet.Name = "Fillet1"
        model_fillet = mock.MagicMock()
        model_fillet.SelectionManager.GetSelectedObjectCount2.return_value = 1
        model_fillet.FeatureManager.FeatureFillet.return_value = None
        model_fillet.FeatureByPositionReverse.side_effect = [existing_fillet, existing_fillet]
        self.assertIsNone(sw_part.fillet(model_fillet, 0.003))
        model_fillet.EditRebuild3.assert_called_once()

        # 2. fillet 成功新建后末尾从 Fillet1 变为 Fillet2，正向回读仍成立
        new_fillet = mock.MagicMock()
        new_fillet.GetTypeName2.return_value = "Fillet"
        new_fillet.Name = "Fillet2"
        model_fillet_ok = mock.MagicMock()
        model_fillet_ok.SelectionManager.GetSelectedObjectCount2.return_value = 1
        model_fillet_ok.FeatureManager.FeatureFillet.return_value = None
        model_fillet_ok.FeatureByPositionReverse.side_effect = [existing_fillet, new_fillet]
        self.assertIs(sw_part.fillet(model_fillet_ok, 0.003), new_fillet)

        # 3. chamfer 失败且末尾仍为旧 Chamfer1 时必须严格返回 None
        existing_chamfer = mock.MagicMock()
        existing_chamfer.GetTypeName2.return_value = "Chamfer"
        existing_chamfer.Name = "Chamfer1"
        model_chamfer = mock.MagicMock()
        model_chamfer.SelectionManager.GetSelectedObjectCount2.return_value = 1
        model_chamfer.FeatureManager.InsertFeatureChamfer.return_value = None
        model_chamfer.FeatureByPositionReverse.side_effect = [existing_chamfer, existing_chamfer]
        self.assertIsNone(sw_part.chamfer(model_chamfer, 0.002))
        model_chamfer.EditRebuild3.assert_called_once()

    def test_b2_p2_self_heal_adjustment_applied_false_for_equation_only_graph(self):
        eq_expr = '"wall_t" * 0.5'
        graph_eq = {
            "nodes": [
                {"id": "f1", "type": "fillet", "parameters": {"radius_m": eq_expr}},
            ]
        }
        calls = {"n": 0}

        def _exec_fn(p):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"ok": False, "volume_mm3": 0.0, "error": "fillet failed"}
            return {"ok": True, "volume_mm3": 100.0}

        loop = sw_self_heal.SelfHealingCadLoop(max_rounds=2)
        heal_res = loop.run_with_healing(
            initial_params=graph_eq,
            execute_fn=_exec_fn,
            rollback_fn=lambda: None,
            adjust_fn=sw_self_heal.default_graph_adjust_fn,
        )
        # P2-3: 当 adjustment_applied=False（纯方程图无可调参数）时提前退出，不空跑重复轮次
        self.assertEqual(heal_res["status"], "failed")
        self.assertEqual(heal_res["rounds"], 1)
        self.assertEqual(calls["n"], 1)
        self.assertFalse(heal_res["history"][0]["adjustment_applied"])
        self.assertEqual(
            heal_res["history"][0]["adjusted_params"]["nodes"][0]["parameters"]["radius_m"],
            eq_expr,
        )

    def test_b2_p2_drawing_template_candidates_sandbox_blocks_outside_roots(self):
        import server

        with tempfile.TemporaryDirectory(prefix="dsh_sw_b2_tpl_sec_") as td:
            allowed_dir = Path(td) / "allowed"
            out_dir = allowed_dir / "out"
            allowed_dir.mkdir(parents=True, exist_ok=True)
            out_dir.mkdir(parents=True, exist_ok=True)
            source_part = allowed_dir / "part.SLDPRT"
            source_part.write_text("dummy", encoding="utf-8")
            spec_path = allowed_dir / "spec.json"
            spec_obj = {
                "schemaVersion": "1.0",
                "sourceModel": str(source_part),
                "documentType": "part",
                "standard": "GB_T",
                "projection": "first_angle",
                "paperSize": "A3",
                "modelSizeMm": [100, 60, 20],
                "views": {"front": None, "top": None, "right": None},
                "templateCandidates": [r"C:\Windows\System32\evil.slddrt"],
                "outputs": {"slddrw": True, "pdf": True},
            }
            spec_path.write_text(json.dumps(spec_obj), encoding="utf-8")

            server._load_automation_modules()
            orig_validate = getattr(server, "drawing_validate_spec", None)
            try:
                server.drawing_validate_spec = lambda _p: {"status": "pass", "spec": spec_obj}
                with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": str(allowed_dir)}):
                    raw = server.solidworks_generate_drawing(server.SolidWorksGenerateDrawingInput(
                        spec_path=str(spec_path),
                        output_dir=str(out_dir),
                        drawing_filename="out.slddrw",
                    ))
            finally:
                if orig_validate is not None:
                    server.drawing_validate_spec = orig_validate

            payload = json.loads(raw)
            self.assertEqual(payload.get("status"), "error")
            self.assertEqual(payload.get("error_type"), "PermissionError")
            self.assertIn("templateCandidates", payload.get("message", ""))
            self.assertIn("outside allowed roots", payload.get("message", ""))


class TestBatch3R2ResidualFixes(unittest.TestCase):
    """Batch 3 (NF-1/2/4/5/6/7/8/9) 红队 R2 剩余项回归测试。"""

    def test_nf1_apply_component_transform_x_math_util_and_readback(self):
        import math
        import sw_assembly

        # 1. 优先使用 GetMathUtility().CreateTransform 并回读校验通过
        created_xform = mock.MagicMock()
        math_util = mock.MagicMock()
        math_util.CreateTransform.return_value = created_xform
        fake_sw = mock.MagicMock()
        fake_sw.GetMathUtility.return_value = math_util

        angle = math.radians(30.0)
        expected_arr = list(sw_assembly.build_transform_data_x(0.1, 0.2, 0.3, angle))
        comp_ok = mock.MagicMock()
        comp_ok.SetTransformAndSolve2.return_value = True
        comp_ok.Transform2.ArrayData = expected_arr

        self.assertTrue(
            sw_assembly.apply_component_transform_x(comp_ok, 0.1, 0.2, 0.3, angle_rad=angle, sw=fake_sw)
        )
        math_util.CreateTransform.assert_called_once()
        comp_ok.SetTransformAndSolve2.assert_called_once_with(created_xform)

        # 2. 回读显示平移被重置回原点 -> 严格返回 False
        comp_reset = mock.MagicMock()
        comp_reset.SetTransformAndSolve2.return_value = True
        comp_reset.Transform2.ArrayData = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]
        self.assertFalse(
            sw_assembly.apply_component_transform_x(comp_reset, 0.1, 0.2, 0.3, angle_rad=angle, sw=fake_sw)
        )

        # 3. MagicMock 回读不误伤
        comp_mock = mock.MagicMock()
        comp_mock.SetTransformAndSolve2.return_value = True
        self.assertTrue(
            sw_assembly.apply_component_transform_x(comp_mock, 0.1, 0.2, 0.3, angle_rad=angle, sw=fake_sw)
        )

    def test_nf4_drawing_rename_ownership_sync_and_finally_cleanup(self):
        import server
        import sw_connect

        server._load_automation_modules()
        with tempfile.TemporaryDirectory(prefix="dsh_sw_b3_nf4_") as td:
            td_path = Path(td)
            source_part = td_path / "u2_base.SLDPRT"
            source_part.write_text("dummy", encoding="utf-8")
            out_dir = td_path / "out"
            out_dir.mkdir(parents=True, exist_ok=True)
            spec_path = td_path / "spec.json"
            spec_obj = {
                "schemaVersion": "1.0",
                "sourceModel": str(source_part),
                "documentType": "part",
                "standard": "GB_T",
                "projection": "first_angle",
                "paperSize": "A3",
                "modelSizeMm": [100, 60, 20],
                "views": {"front": {}},
                "outputs": {"slddrw": True, "pdf": True, "report": True},
            }
            spec_path.write_text(json.dumps(spec_obj), encoding="utf-8")

            class _FakeDoc:
                def __init__(self, title):
                    self._title = title
                def GetTitle(self):
                    return self._title
                def GetPathName(self):
                    return ""

            drawing_doc = _FakeDoc("工程图2 - 图纸1")
            source_doc = _FakeDoc("u2_base.SLDPRT")
            fake_sw = mock.MagicMock()
            fake_sw.GetOpenDocumentByName.return_value = None
            closed_titles = []

            def _fake_generate(drw_model, *_a, **_kw):
                # 模拟 SolidWorks 插入视图后工程图标题发生重命名
                drw_model._title = "u2_base - 图纸1"
                return {"status": "pass", "structure": {}}

            def _fake_save(doc, target):
                if not sw_connect.is_document_owned(doc):
                    raise RuntimeError("DEF-SEC-01: unowned document")
                Path(target).write_text("slddrw", encoding="utf-8")
                return True

            def _fake_close(_sw, doc, **_kw):
                if not sw_connect.is_document_owned(doc):
                    raise RuntimeError("DEF-SEC-01: unowned document on close")
                closed_titles.append(doc.GetTitle())
                return True

            with (
                mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": str(td_path), "DSH_OWNED_LEDGER_PATH": str(td_path / "ledger.json")}),
                mock.patch.object(server, "_load_automation_modules", lambda: None),
                mock.patch.object(server, "_backend_connect", lambda **_kw: (fake_sw, None), create=True),
                mock.patch.object(server, "open_document", lambda *_a, **_kw: source_doc, create=True),
                mock.patch.object(server, "new_document", lambda *_a, **_kw: drawing_doc, create=True),
                mock.patch.object(server, "save_document", _fake_save, create=True),
                mock.patch.object(sw_connect, "close_document", _fake_close),
                mock.patch.object(server, "close_document", _fake_close, create=True),
                mock.patch("scripts.sw_drawing.validate_generic_drawing_generation", return_value={"status": "pass"}),
                mock.patch.object(server, "drawing_validate_spec", lambda _p: {"status": "pass", "spec": spec_obj}, create=True),
                mock.patch.object(server, "drawing_generate_from_spec", _fake_generate, create=True),
                mock.patch.object(server, "drawing_export_sheet_to_pdf", lambda *_a, **_kw: True, create=True),
                mock.patch.object(server, "drawing_save_review_previews", lambda *_a, **_kw: [], create=True),
                mock.patch.object(server, "drawing_review_artifacts", lambda *_a, **_kw: {"status": "pass", "manual_review_required": False}, create=True),
                mock.patch.object(server, "_run_locked", side_effect=lambda op, fmt, **_kw: json.dumps(op(), ensure_ascii=False)),
            ):
                raw = server.solidworks_generate_drawing(server.SolidWorksGenerateDrawingInput(
                    spec_path=str(spec_path),
                    output_dir=str(out_dir),
                    drawing_filename="u2_base.SLDDRW",
                    overwrite=True,
                ))
                payload = json.loads(raw)
                self.assertEqual(payload["status"], "pass")
                self.assertIn("u2_base - 图纸1", closed_titles)

                # 失败早退时，finally 同样先登记再干净关窗
                closed_titles.clear()
                drawing_doc_fail = _FakeDoc("工程图3 - 图纸1")
                def _fake_generate_fail(drw_model, *_a, **_kw):
                    drw_model._title = "u2_base_fail - 图纸1"
                    return {"status": "blocked", "error_code": "SIMULATED_FAIL"}

                with (
                    mock.patch.object(server, "new_document", lambda *_a, **_kw: drawing_doc_fail, create=True),
                    mock.patch.object(server, "drawing_generate_from_spec", _fake_generate_fail, create=True),
                ):
                    raw_fail = server.solidworks_generate_drawing(server.SolidWorksGenerateDrawingInput(
                        spec_path=str(spec_path),
                        output_dir=str(out_dir),
                        drawing_filename="u2_base.SLDDRW",
                        overwrite=True,
                    ))
                    payload_fail = json.loads(raw_fail)
                    self.assertEqual(payload_fail["status"], "blocked")
                    self.assertIn("u2_base_fail - 图纸1", closed_titles)

    def test_nf6_inspect_bmp_preview_decouples_white_and_black_thresholds(self):
        import sw_review

        def _write_24bit_bmp(path: Path, pixels_bgr):
            h = len(pixels_bgr)
            w = len(pixels_bgr[0])
            row_stride = ((w * 24 + 31) // 32) * 4
            pad = b"\x00" * (row_stride - w * 3)
            rows = []
            for row in reversed(pixels_bgr):
                rows.append(b"".join(bytes((b, g, r)) for (b, g, r) in row) + pad)
            pixel_bytes = b"".join(rows)
            file_size = 54 + len(pixel_bytes)
            header = (
                b"BM"
                + file_size.to_bytes(4, "little")
                + (0).to_bytes(4, "little")
                + (54).to_bytes(4, "little")
                + (40).to_bytes(4, "little")
                + w.to_bytes(4, "little")
                + h.to_bytes(4, "little", signed=True)
                + (1).to_bytes(2, "little")
                + (24).to_bytes(2, "little")
                + (0).to_bytes(4, "little")
                + len(pixel_bytes).to_bytes(4, "little")
                + (2835).to_bytes(4, "little") * 2
                + (0).to_bytes(8, "little")
            )
            path.write_bytes(header + pixel_bytes)

        with tempfile.TemporaryDirectory(prefix="dsh_sw_b3_nf6_") as td:
            # 1. 浅灰背景 (206,206,206) + 少量暗色模型轮廓线条与渐变阴影 -> dark_pixel_ratio>0.97 但 likely_blank=False
            grid = [[(206, 206, 206) for _ in range(20)] for _ in range(20)]
            for idx in range(10):
                grid[10][idx] = (20 + idx * 10, 20 + idx * 10, 20 + idx * 10)
            bmp_gray = Path(td) / "model_gray_bg.bmp"
            _write_24bit_bmp(bmp_gray, grid)

            # 2. 全黑 (0,0,0) BMP -> true_dark_pixel_ratio == 1.0 且 likely_blank=True
            bmp_black = Path(td) / "all_black.bmp"
            _write_24bit_bmp(bmp_black, [[(0, 0, 0) for _ in range(10)] for _ in range(10)])

            with mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}):
                gray_info = sw_review.inspect_bmp_preview(str(bmp_gray))
                black_info = sw_review.inspect_bmp_preview(str(bmp_black))

            self.assertGreater(gray_info["dark_pixel_ratio"], 0.97)
            self.assertLess(gray_info["true_dark_pixel_ratio"], 0.1)
            self.assertFalse(gray_info["likely_blank"])

            self.assertEqual(black_info["true_dark_pixel_ratio"], 1.0)
            self.assertTrue(black_info["likely_blank"])

    def test_nf5_empty_spec_gate_and_inline_close_hidden_referenced(self):
        import server
        import sw_connect

        # 1. 非自愈 solidworks_execute_feature_graph 传入 verification_spec={} -> verification_failed 且不落盘
        with tempfile.TemporaryDirectory(prefix="dsh_sw_b3_nf5_") as td:
            out_p = str(Path(td) / "empty_spec.SLDPRT")
            sw_mock = mock.MagicMock()
            doc_mock = mock.MagicMock()
            doc_mock.GetTitle.return_value = "EmptySpecDoc.SLDPRT"
            exec_mock = mock.MagicMock()
            exec_mock._sw_app = sw_mock
            exec_mock.last_model_doc = doc_mock
            res_obj = mock.MagicMock()
            res_obj.to_dict.return_value = {
                "success": True,
                "status": "COMPLETED",
                "created_document": {"title": "EmptySpecDoc.SLDPRT", "is_newly_created": True},
                "mass_properties": {"volume_mm3": 100.0},
                "created_features": ["Boss1"],
                "succeeded_nodes": ["boss1"],
            }
            exec_mock.execute.return_value = res_obj

            save_mock = mock.MagicMock(return_value=True)
            with (
                mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": json.dumps([td])}),
                mock.patch("scripts.cad_graph_executor.CADGraphExecutor", return_value=exec_mock),
                mock.patch("scripts.sw_connect.save_document", save_mock),
                mock.patch.object(server, "_run_locked", side_effect=lambda op, fmt, **_kw: json.dumps(op(), ensure_ascii=False)),
            ):
                inp = server.FeatureGraphExecuteInput(
                    graph={"nodes": {}},
                    output_path=out_p,
                    self_heal=False,
                    close_on_finish=True,
                    verification_spec={},
                )
                payload = json.loads(server.solidworks_execute_feature_graph(inp))

            self.assertEqual(payload["status"], "verification_failed")
            self.assertEqual(payload["spec_verification"]["failed_assertions"][0]["code"], "NO_ASSERTIONS_EXECUTED")
            save_mock.assert_not_called()

        # 2. close_document_verified(..., allow_hidden_referenced=True)
        hidden_doc = mock.MagicMock()
        hidden_doc.GetTitle.return_value = "SubPart.SLDPRT"
        hidden_doc.GetPathName.return_value = "C:/asm/SubPart.SLDPRT"
        hidden_doc.Visible = False
        sw_hidden = mock.MagicMock()
        sw_hidden.GetDocuments.return_value = [hidden_doc]
        res_hidden = sw_connect.close_document_verified(sw_hidden, model=hidden_doc, allow_hidden_referenced=True)
        self.assertTrue(res_hidden["closed"])
        self.assertTrue(res_hidden["verified"])
        self.assertTrue(res_hidden.get("hidden_referenced"))

        visible_doc = mock.MagicMock()
        visible_doc.GetTitle.return_value = "OpenPart.SLDPRT"
        visible_doc.GetPathName.return_value = "C:/asm/OpenPart.SLDPRT"
        visible_doc.Visible = True
        sw_visible = mock.MagicMock()
        sw_visible.GetDocuments.return_value = [visible_doc]
        res_visible = sw_connect.close_document_verified(sw_visible, model=visible_doc, allow_hidden_referenced=True)
        self.assertFalse(res_visible["closed"])

    def test_nf7_describe_edge_4_level_fallback_and_no_garbage_diameter(self):
        import math
        import sw_edge_select

        # 1. GetLength 返回 None，GetCurve().GetLength3() 返回 0.05 -> length_mm == 50.0, errors == []
        curve = mock.MagicMock()
        curve.IsLine.return_value = True
        curve.IsCircle.return_value = False
        curve.GetEndParams.return_value = [0.0, 0.05]
        curve.GetLength3.return_value = 0.05
        v1 = mock.MagicMock()
        v1.GetPoint.return_value = [0.0, 0.0, 0.0]
        v2 = mock.MagicMock()
        v2.GetPoint.return_value = [0.05, 0.0, 0.0]
        edge = mock.MagicMock()
        edge.GetLength.return_value = None
        edge.GetCurve.return_value = curve
        edge.GetCurveParams2.return_value = [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.5]
        edge.GetStartVertex.return_value = v1
        edge.GetEndVertex.return_value = v2

        desc_line = sw_edge_select.describe_edge(edge, 0)
        self.assertAlmostEqual(desc_line["length_mm"], 50.0, places=4)
        self.assertEqual(desc_line["errors"], [])
        self.assertIsNone(desc_line["diameter_mm"])

        # 2. 闭合圆通过 CircleParams 恢复 diameter_mm 与 length_mm，无 errors
        c_curve = mock.MagicMock()
        c_curve.IsLine.return_value = False
        c_curve.IsCircle.return_value = True
        c_curve.CircleParams = [0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.01]
        cv1 = mock.MagicMock()
        cv1.GetPoint.return_value = [0.01, 0.0, 0.0]
        cv2 = mock.MagicMock()
        cv2.GetPoint.return_value = [0.01, 0.0, 0.0]
        c_edge = mock.MagicMock()
        c_edge.GetLength.return_value = None
        c_edge.GetCurve.return_value = c_curve
        c_edge.GetCurveParams2.return_value = []
        c_edge.GetStartVertex.return_value = cv1
        c_edge.GetEndVertex.return_value = cv2

        desc_circle = sw_edge_select.describe_edge(c_edge, 1)
        self.assertAlmostEqual(desc_circle["diameter_mm"], 20.0, places=4)
        self.assertAlmostEqual(desc_circle["length_mm"], math.pi * 20.0, places=3)
        self.assertEqual(desc_circle["errors"], [])

    def test_nf8_nf9_extrude_depth_mm_and_drawing_model_size_invalid(self):
        import server
        import cad_graph_executor

        # 1. NF-8: EXTRUDE_BOSS / EXTRUDE_CUT 支持 depth_mm=25 -> 0.025m
        ex = cad_graph_executor.CADGraphExecutor(sw_app=mock.MagicMock())
        fake_model = mock.MagicMock()
        fake_feat = mock.MagicMock()
        fake_feat.Name = "Feat1"
        boss_node = cad_graph_executor.FeatureNode(
            id="boss1",
            type=cad_graph_executor.FeatureType.EXTRUDE_BOSS,
            name="Boss1",
            depends_on=["sk1"],
            parameters={"sketch_name": "Sketch1", "depth_mm": 25},
        )
        cut_node = cad_graph_executor.FeatureNode(
            id="cut1",
            type=cad_graph_executor.FeatureType.EXTRUDE_CUT,
            name="Cut1",
            depends_on=["sk1"],
            parameters={"sketch_name": "Sketch1", "depth_mm": 25},
        )
        with (
            mock.patch.object(cad_graph_executor, "extrude_boss", return_value=fake_feat) as m_boss,
            mock.patch.object(cad_graph_executor, "extrude_cut", return_value=fake_feat) as m_cut,
        ):
            ex._dispatch_feature(fake_model, boss_node, {"sk1": "Sketch1"})
            ex._dispatch_feature(fake_model, cut_node, {"sk1": "Sketch1"})
            self.assertAlmostEqual(m_boss.call_args[0][2], 0.025, places=6)
            self.assertAlmostEqual(m_cut.call_args[0][2], 0.025, places=6)

        # 2. NF-9: 对象型 modelSizeMm 经 drawing_validate_spec 返回 DRAWING_MODEL_SIZE_INVALID
        server._load_automation_modules()
        with tempfile.TemporaryDirectory(prefix="dsh_sw_b3_nf9_") as td:
            spec_p = Path(td) / "bad_size_spec.json"
            spec_p.write_text(
                json.dumps({
                    "schemaVersion": "1.0",
                    "sourceModel": str(Path(td) / "part.SLDPRT"),
                    "documentType": "part",
                    "standard": "GB_T",
                    "projection": "first_angle",
                    "paperSize": "A3",
                    "modelSizeMm": {"x": 80},
                    "views": {"front": {}},
                    "outputs": {"slddrw": True, "pdf": True, "report": True},
                }),
                encoding="utf-8",
            )
            res = server.drawing_validate_spec(str(spec_p))
            self.assertEqual(res["status"], "blocked")
            codes = [item.get("code") for item in res.get("issues", [])]
            self.assertIn("DRAWING_MODEL_SIZE_INVALID", codes)


class TestBatch3P1P2Fixes(unittest.TestCase):
    """Batch 3 P1-1/2/3 与 P2 回归负例测试。"""

    def test_p1_1_apply_component_transform_x_fallback_and_late_binding_array_data(self):
        import math
        import sw_assembly

        angle = math.radians(30.0)
        expected_arr = list(sw_assembly.build_transform_data_x(0.1, 0.2, 0.3, angle))
        reset_arr = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]

        class _LateBindingTransform:
            def __init__(self, readback_arr):
                self._readback = readback_arr
                self.ArrayData = None

            def __call__(self):
                return self

        class _LateBindingReadbackXform:
            def __init__(self, readback_arr):
                self._readback = readback_arr

            def ArrayData(self):
                return self._readback

        class _LateBindingComp:
            def __init__(self, readback_arr):
                self._init_xform = _LateBindingTransform(readback_arr)
                self._readback_xform = _LateBindingReadbackXform(readback_arr)
                self._assigned_xform = None

            def Transform2(self):
                return self._readback_xform if self._assigned_xform is not None else self._init_xform

            def SetTransformAndSolve2(self, _xform):
                return False

            def __setattr__(self, name, value):
                if name == "Transform2":
                    object.__setattr__(self, "_assigned_xform", value)
                    return
                object.__setattr__(self, name, value)

        # 1. SetTransformAndSolve2 返回 False 回退至 Transform2 = transform，晚绑定 ArrayData() 返回正确位姿 -> True
        comp_ok = _LateBindingComp(expected_arr)
        self.assertTrue(
            sw_assembly.apply_component_transform_x(comp_ok, 0.1, 0.2, 0.3, angle_rad=angle, sw=None)
        )
        self.assertIsNotNone(comp_ok._assigned_xform)

        # 2. 回退至 Transform2 = transform 后，晚绑定 ArrayData() 返回被重置为原点的位姿 -> 严格返回 False
        comp_bad = _LateBindingComp(reset_arr)
        self.assertFalse(
            sw_assembly.apply_component_transform_x(comp_bad, 0.1, 0.2, 0.3, angle_rad=angle, sw=None)
        )

    def test_p1_2_drawing_finally_registers_and_triggers_verified_fallback_on_exc(self):
        import server
        import sw_connect

        server._load_automation_modules()
        with tempfile.TemporaryDirectory(prefix="dsh_sw_b3_p1_2_") as td:
            td_path = Path(td)
            source_part = td_path / "u2_base.SLDPRT"
            source_part.write_text("dummy", encoding="utf-8")
            out_dir = td_path / "out"
            out_dir.mkdir(parents=True, exist_ok=True)
            spec_path = td_path / "spec.json"
            spec_obj = {
                "schemaVersion": "1.0",
                "sourceModel": str(source_part),
                "documentType": "part",
                "standard": "GB_T",
                "projection": "first_angle",
                "paperSize": "A3",
                "modelSizeMm": [100, 60, 20],
                "views": {"front": {}},
                "outputs": {"slddrw": True, "pdf": True, "report": True},
            }
            spec_path.write_text(json.dumps(spec_obj), encoding="utf-8")

            class _FakeDoc:
                def __init__(self, title):
                    self._title = title
                def GetTitle(self):
                    return self._title
                def GetPathName(self):
                    return ""

            drawing_doc = _FakeDoc("工程图4 - 图纸1")
            source_doc = _FakeDoc("u2_base.SLDPRT")
            fake_sw = mock.MagicMock()
            fake_sw.GetOpenDocumentByName.return_value = None
            verified_calls = []

            def _boom_generate(drw_model, *_a, **_kw):
                drw_model._title = "u2_base_boom - 图纸1"
                raise RuntimeError("uncaught generate failure")

            def _boom_close(_sw, doc, **_kw):
                self.assertTrue(sw_connect.is_document_owned(doc))
                raise RuntimeError("close_document failed")

            def _fake_close_verified(_sw, model=None, **_kw):
                verified_calls.append(model.GetTitle() if model is not None else None)
                return {"attempted": True, "closed": True, "verified": True}

            with (
                mock.patch.dict(os.environ, {"DSH_ALLOWED_ROOTS": str(td_path), "DSH_OWNED_LEDGER_PATH": str(td_path / "ledger.json")}),
                mock.patch.object(server, "_load_automation_modules", lambda: None),
                mock.patch.object(server, "_backend_connect", lambda **_kw: (fake_sw, None), create=True),
                mock.patch.object(server, "open_document", lambda *_a, **_kw: source_doc, create=True),
                mock.patch.object(server, "new_document", lambda *_a, **_kw: drawing_doc, create=True),
                mock.patch.object(sw_connect, "close_document", _boom_close),
                mock.patch.object(server, "close_document", _boom_close, create=True),
                mock.patch.object(sw_connect, "close_document_verified", _fake_close_verified),
                mock.patch.object(server, "close_document_verified", _fake_close_verified, create=True),
                mock.patch("scripts.sw_drawing.validate_generic_drawing_generation", return_value={"status": "pass"}),
                mock.patch.object(server, "drawing_validate_spec", lambda _p: {"status": "pass", "spec": spec_obj}, create=True),
                mock.patch.object(server, "drawing_generate_from_spec", _boom_generate, create=True),
                mock.patch.object(server, "_run_locked", side_effect=lambda op, fmt, **_kw: json.dumps(op(), ensure_ascii=False)),
            ):
                with self.assertRaises(RuntimeError):
                    server.solidworks_generate_drawing(server.SolidWorksGenerateDrawingInput(
                        spec_path=str(spec_path),
                        output_dir=str(out_dir),
                        drawing_filename="u2_base.SLDDRW",
                        overwrite=True,
                    ))
            self.assertEqual(verified_calls, ["u2_base_boom - 图纸1"])

    def test_p1_3_close_document_verified_multi_doc_mixed_visibility(self):
        import sw_connect

        hidden_doc = mock.MagicMock()
        hidden_doc.GetTitle.return_value = "DupPart.SLDPRT"
        hidden_doc.GetPathName.return_value = "C:/asm/DupPart.SLDPRT"
        hidden_doc.Visible = False

        visible_doc = mock.MagicMock()
        visible_doc.GetTitle.return_value = "DupPart.SLDPRT"
        visible_doc.GetPathName.return_value = "C:/asm/DupPart.SLDPRT"
        visible_doc.Visible = True

        sw_mixed = mock.MagicMock()
        sw_mixed.GetDocuments.return_value = [hidden_doc, visible_doc]

        res = sw_connect.close_document_verified(sw_mixed, model=hidden_doc, allow_hidden_referenced=True)
        self.assertFalse(res["closed"])

    def test_p2_describe_edge_all_fallbacks_none_records_error(self):
        import sw_edge_select

        curve = mock.MagicMock()
        curve.IsLine.return_value = False
        curve.IsCircle.return_value = True
        curve.GetEndParams.return_value = [0.0, 1.0]
        curve.GetLength3.return_value = None
        curve.CircleParams = None
        v1 = mock.MagicMock()
        v1.GetPoint.return_value = [0.0, 0.0, 0.0]
        v2 = mock.MagicMock()
        v2.GetPoint.return_value = [0.01, 0.0, 0.0]
        edge = mock.MagicMock()
        edge.GetLength.return_value = None
        edge.GetCurve.return_value = curve
        edge.GetCurveParams2.return_value = []
        edge.GetStartVertex.return_value = v1
        edge.GetEndVertex.return_value = v2

        desc = sw_edge_select.describe_edge(edge, 0)
        self.assertIsNone(desc["length_mm"])
        self.assertTrue(any("读取边长失败" in e for e in desc["errors"]))


if __name__ == "__main__":
    unittest.main()
