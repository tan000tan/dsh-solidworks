"""MC-1 安全网真接线、死锁修复、受控路由与契约校准离线回归测试（零 COM / 零 SKIP）。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
MCP_SERVER_DIR = REPO_ROOT / "vendor" / "solidworks-automation-skill" / "mcp-server"
SCRIPTS_DIR = REPO_ROOT / "vendor" / "solidworks-automation-skill" / "scripts"
VENDOR_ROOT = REPO_ROOT / "vendor" / "solidworks-automation-skill"

for _p in (str(VENDOR_ROOT), str(SCRIPTS_DIR), str(MCP_SERVER_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import sw_backend
import sw_guard


class TestSessionHealthMonitorConcurrency(unittest.TestCase):
    def test_single_and_multithreaded_record_no_deadlock_and_reset(self):
        mon = sw_guard.SessionHealthMonitor(max_ops_threshold=10, max_latency_ms=200.0)
        s0 = mon.record(5.0)
        self.assertEqual(s0["op_count"], 1)
        self.assertFalse(s0["degraded"])

        errors: list[BaseException] = []

        def worker():
            try:
                for _ in range(15):
                    st = mon.record(12.5)
                    self.assertIn("op_count", st)
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
            self.assertFalse(t.is_alive(), "SessionHealthMonitor.record deadlocked")

        self.assertEqual(errors, [])
        st = mon.status()
        self.assertEqual(st["op_count"], 61)
        self.assertTrue(st["degraded"])
        self.assertIsNotNone(st["warning"])

        mon.reset()
        st_reset = mon.status()
        self.assertEqual(st_reset["op_count"], 0)
        self.assertEqual(st_reset["last_latency_ms"], 0.0)
        self.assertFalse(st_reset["degraded"])
        self.assertIsNone(st_reset["warning"])


class TestSystemOptionGuardHardening(unittest.TestCase):
    def test_default_path_never_in_cwd_or_vendor(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DSH_SW_GUARD_PATH", None)
            p = sw_guard.resolve_guard_journal_path()
            resolved = p.resolve()
            self.assertNotEqual(resolved.parent, Path.cwd().resolve())
            self.assertFalse(str(resolved).startswith(str(VENDOR_ROOT.resolve())))
            self.assertEqual(resolved.name, "sw-guard.json")

        with tempfile.TemporaryDirectory() as td:
            custom = Path(td) / "custom" / "my-guard.json"
            with mock.patch.dict(os.environ, {"DSH_SW_GUARD_PATH": str(custom)}):
                resolved_env = sw_guard.resolve_guard_journal_path()
                self.assertEqual(resolved_env, custom)

    def test_set_integer_saves_once_atomic_flush_and_restores_on_exception(self):
        with tempfile.TemporaryDirectory() as td:
            journal = Path(td) / "nested" / "sw-guard.json"
            fake_sw = mock.MagicMock()
            fake_sw.GetUserPreferenceIntegerValue.return_value = 203
            fake_sw.GetUserPreferenceToggle.return_value = False

            with self.assertRaises(RuntimeError):
                with sw_guard.SystemOptionGuard(fake_sw, journal_path=journal) as guard:
                    guard.set_integer(75, 214)
                    # 第二次设置同一 pref_id 不得覆盖首次记录的原值 203
                    fake_sw.GetUserPreferenceIntegerValue.return_value = 214
                    guard.set_integer(75, 203)
                    guard.set_toggle(12, True)

                    data = json.loads(journal.read_text(encoding="utf-8"))
                    self.assertEqual(data["pid"], os.getpid())
                    self.assertEqual(data["prefs"]["75"], 203)
                    self.assertEqual(data["prefs"]["12"], False)
                    self.assertEqual(data["types"]["75"], "integer")
                    self.assertEqual(data["types"]["12"], "toggle")
                    # 不残留临时文件
                    leftover_tmp = [p for p in journal.parent.iterdir() if p.name.endswith(".tmp")]
                    self.assertEqual(leftover_tmp, [])
                    raise RuntimeError("boom")

            fake_sw.SetUserPreferenceIntegerValue.assert_any_call(75, 203)
            fake_sw.SetUserPreferenceToggle.assert_any_call(12, False)
            self.assertFalse(journal.exists())

    def test_recover_if_dirty_edge_cases(self):
        with tempfile.TemporaryDirectory() as td:
            # 1. 正常恢复（含 types 与无 types 历史兼容，bool 先于 int）
            j1 = Path(td) / "ok.json"
            j1.write_text(
                json.dumps({
                    "pid": -999,
                    "prefs": {"75": 203, "42": True, "bad_key": 1},
                    "types": {"75": "integer"},
                }),
                encoding="utf-8",
            )
            sw1 = mock.MagicMock()
            res1 = sw_guard.SystemOptionGuard(sw1, journal_path=j1).recover_if_dirty()
            self.assertEqual(res1["recovered"], 2)
            self.assertEqual(res1["errors"], 0)
            sw1.SetUserPreferenceIntegerValue.assert_called_once_with(75, 203)
            sw1.SetUserPreferenceToggle.assert_called_once_with(42, True)
            self.assertFalse(j1.exists())

            # 2. 同 PID 跳过恢复，不破坏活跃日志
            j2 = Path(td) / "active.json"
            j2.write_text(json.dumps({"pid": os.getpid(), "prefs": {"75": 203}}), encoding="utf-8")
            sw2 = mock.MagicMock()
            res2 = sw_guard.SystemOptionGuard(sw2, journal_path=j2).recover_if_dirty()
            self.assertEqual(res2, {"recovered": 0, "skipped_active_pid": True})
            self.assertTrue(j2.exists())
            sw2.SetUserPreferenceIntegerValue.assert_not_called()

            # 3. 损坏 JSON 重命名为 .corrupt
            j3 = Path(td) / "broken.json"
            j3.write_text("{not-valid-json", encoding="utf-8")
            res3 = sw_guard.SystemOptionGuard(mock.MagicMock(), journal_path=j3).recover_if_dirty()
            self.assertEqual(res3, {"recovered": 0, "corrupt": True})
            self.assertFalse(j3.exists())
            self.assertTrue((Path(td) / "broken.json.corrupt").is_file())

            # 4. COM 恢复抛错时保留日志文件与错误计数，不销毁恢复凭证
            j4 = Path(td) / "com_err.json"
            j4.write_text(json.dumps({"pid": -1, "prefs": {"75": 203}, "types": {"75": "integer"}}), encoding="utf-8")
            sw4 = mock.MagicMock()
            sw4.SetUserPreferenceIntegerValue.side_effect = RuntimeError("COM busy")
            res4 = sw_guard.SystemOptionGuard(sw4, journal_path=j4).recover_if_dirty()
            self.assertEqual(res4["recovered"], 0)
            self.assertGreaterEqual(res4["errors"], 1)
            self.assertTrue(j4.exists())


class TestSwExportAndConnectWiring(unittest.TestCase):
    def test_step_export_uses_guard_and_stl_does_not(self):
        with tempfile.TemporaryDirectory() as td:
            guard_file = Path(td) / "sw-guard.json"
            out_dir = Path(td) / "out"
            out_dir.mkdir()
            fake_sw = mock.MagicMock()
            fake_sw.GetUserPreferenceIntegerValue.return_value = 203

            fake_model = mock.MagicMock()
            fake_model.GetSldWorksObject.return_value = fake_sw
            fake_model.Extension.SaveAs.return_value = True

            with mock.patch.dict(
                os.environ,
                {"DSH_SW_GUARD_PATH": str(guard_file), "DSH_ALLOWED_ROOTS": str(td)},
            ):
                from scripts import sw_export

                step_path = out_dir / "part.step"
                ok = sw_export.export_to_step(fake_model, str(step_path))
                self.assertTrue(ok)
                fake_sw.SetUserPreferenceIntegerValue.assert_any_call(75, 214)
                fake_sw.SetUserPreferenceIntegerValue.assert_any_call(75, 203)
                self.assertFalse(guard_file.exists())

                # STL 仅设置文档级 78，严禁触发 SystemOptionGuard
                fake_sw.reset_mock()
                stl_path = out_dir / "part.stl"
                sw_export.export_to_stl(fake_model, str(stl_path), quality="fine")
                fake_model.SetUserPreferenceIntegerValue.assert_called_once_with(78, 0)
                fake_sw.GetUserPreferenceIntegerValue.assert_not_called()

    def test_sw_connect_recovers_once_non_fatal(self):
        from scripts import sw_connect

        orig_flag = sw_connect._GUARD_RECOVERED_ONCE
        try:
            sw_connect._GUARD_RECOVERED_ONCE = False
            fake_sw = mock.MagicMock()
            fake_sw.RevisionNumber.return_value = "34.4.1"
            fake_sw.GetProcessID.return_value = 0

            with (
                mock.patch.object(sw_connect, "solidworks_processes", return_value={1234: 2026}),
                mock.patch.object(sw_connect, "list_solidworks_instances", return_value=[]),
                mock.patch.object(sw_connect, "_get_active_object", return_value=fake_sw),
                mock.patch.object(sw_connect, "_wait_until_ready", return_value=None),
                mock.patch.object(sw_connect, "get_sw_version", return_value={"year": 2026, "revision": "34.4.1"}),
                mock.patch.object(sw_connect, "_read_active_document", return_value=None),
                mock.patch.object(sw_guard.SystemOptionGuard, "recover_if_dirty", side_effect=RuntimeError("ignored")) as rec_mock,
            ):
                sw, _ = sw_connect.connect_solidworks(allow_launch=False)
                self.assertIs(sw, fake_sw)
                self.assertTrue(sw_connect._GUARD_RECOVERED_ONCE)
                rec_mock.assert_called_once()

                # 第二次连接不再重复恢复
                sw_connect.connect_solidworks(allow_launch=False)
                rec_mock.assert_called_once()
        finally:
            sw_connect._GUARD_RECOVERED_ONCE = orig_flag


class TestBackendRoutingAndServerHealthWiring(unittest.TestCase):
    def tearDown(self):
        sw_backend.reset_backend()

    def test_dsh_sw_backend_env_and_set_backend_priority(self):
        sw_backend.reset_backend()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DSH_SW_BACKEND", None)
            self.assertIsInstance(sw_backend.get_backend(), sw_backend.LocalComBackend)

        for val, cls in (
            ("com", sw_backend.LocalComBackend),
            ("auto", sw_backend.CSharpPipeBackend),
            ("pipe", sw_backend.CSharpPipeBackend),
            ("invalid_backend_name", sw_backend.LocalComBackend),
        ):
            sw_backend.reset_backend()
            with mock.patch.dict(os.environ, {"DSH_SW_BACKEND": val}):
                self.assertIsInstance(sw_backend.get_backend(), cls)

        # set_backend() 始终优先于 DSH_SW_BACKEND
        sw_backend.reset_backend()
        custom = sw_backend.LocalComBackend(connector=lambda **kw: ("custom_sw", None))
        sw_backend.set_backend(custom)
        with mock.patch.dict(os.environ, {"DSH_SW_BACKEND": "pipe"}):
            self.assertIs(sw_backend.get_backend(), custom)

    def test_csharp_pipe_bind_connector_and_wait_named_pipe(self):
        backend = sw_backend.CSharpPipeBackend(pipe_name=r"\\.\pipe\nonexistent_mc1_test_pipe")
        called = {}

        def fake_connect(**kw):
            called["kw"] = kw
            return ("sw", "doc")

        backend.bind_connector(fake_connect)
        res = backend.connect(wait_seconds=2)
        self.assertEqual(res, ("sw", "doc"))
        self.assertEqual(called["kw"], {"wait_seconds": 2})

        # is_pipe_available 不应调用 builtins.open，而应走 WaitNamedPipeW
        with mock.patch("builtins.open", side_effect=AssertionError("must not open pipe in probe")):
            avail = backend.is_pipe_available()
        self.assertFalse(avail)

    def test_server_backend_connect_and_health_wiring(self):
        import server

        # 确认 health_check(start_solidworks=False) 返回 session_health 且不加载 COM
        orig_loaded = server._automation_loaded
        server._SESSION_HEALTH.reset()
        try:
            raw = server.solidworks_health_check(
                server.SolidWorksHealthCheckInput(start_solidworks=False, check_motion_type_library=False)
            )
            payload = json.loads(raw)
            self.assertIn("session_health", payload)
            self.assertEqual(payload["session_health"]["op_count"], 0)
            self.assertEqual(server._automation_loaded, orig_loaded)
        finally:
            server._automation_loaded = orig_loaded

        # 验证 CSharpPipeBackend 与 server.connect_solidworks 打桩兼容
        sw_backend.reset_backend()
        with mock.patch.dict(os.environ, {"DSH_SW_BACKEND": "pipe"}):
            fake_connect = mock.MagicMock(return_value=("fake_sw", "fake_doc"))
            with mock.patch.object(server, "connect_solidworks", fake_connect, create=True):
                res = server._backend_connect(wait_seconds=3)
            self.assertEqual(res, ("fake_sw", "fake_doc"))
            fake_connect.assert_called_once_with(wait_seconds=3)
        sw_backend.reset_backend()

    def test_run_locked_health_recording_exclusions_and_instance_reset(self):
        import server

        server._SESSION_HEALTH.reset()
        orig_instance_key = server._LAST_SW_INSTANCE_KEY
        server._LAST_SW_INSTANCE_KEY = None
        try:
            # 1. load_automation=False 不计入 SessionHealthMonitor
            r1 = json.loads(server._run_locked(lambda: {"status": "ok"}, server.ResponseFormat.JSON, load_automation=False, use_lock=False))
            self.assertEqual(r1["status"], "ok")
            self.assertEqual(server._SESSION_HEALTH.status()["op_count"], 0)

            # 2. load_automation=True + requires_lock=True 正常记录
            fake_worker = mock.MagicMock()
            fake_worker._thread = object()
            fake_worker.execute.side_effect = lambda fn, timeout=None: fn()

            class ConnErr(RuntimeError):
                def __init__(self):
                    super().__init__("blocked")
                    self.code = "SW_LAUNCH_PROHIBITED"

            with (
                mock.patch.object(server, "_load_automation_modules", return_value=None),
                mock.patch("scripts.sw_connect.get_sta_worker", return_value=fake_worker),
                mock.patch("scripts.sw_connect._LAST_CONNECTED_INSTANCE", {"pid": 1001, "create_time": 111}),
            ):
                server._run_locked(lambda: {"status": "ok"}, server.ResponseFormat.JSON, load_automation=True, use_lock=True)
                self.assertEqual(server._SESSION_HEALTH.status()["op_count"], 1)

                # 3. 连接前置错误不计入 SessionHealthMonitor
                def raise_conn():
                    raise ConnErr()

                server._run_locked(raise_conn, server.ResponseFormat.JSON, load_automation=True, use_lock=True)
                self.assertEqual(server._SESSION_HEALTH.status()["op_count"], 1)

            # 4. 实例变更（非首次）自动 reset 并记录本次
            with (
                mock.patch.object(server, "_load_automation_modules", return_value=None),
                mock.patch("scripts.sw_connect.get_sta_worker", return_value=fake_worker),
                mock.patch("scripts.sw_connect._LAST_CONNECTED_INSTANCE", {"pid": 2002, "create_time": 222}),
            ):
                server._run_locked(lambda: {"status": "ok"}, server.ResponseFormat.JSON, load_automation=True, use_lock=True)
                self.assertEqual(server._SESSION_HEALTH.status()["op_count"], 1)
                self.assertEqual(server._LAST_SW_INSTANCE_KEY, (2002, 222))
        finally:
            server._LAST_SW_INSTANCE_KEY = orig_instance_key
            server._SESSION_HEALTH.reset()


class TestDoctorToolsetIntegrity(unittest.TestCase):
    def test_doctor_reports_dynamic_86_tools_without_false_warn(self):
        node_exe = shutil.which("node")
        self.assertIsNotNone(node_exe)
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "doctor_out"
            sandbox_dir = Path(td) / "sandbox"
            sandbox_dir.mkdir(parents=True, exist_ok=True)
            env = os.environ.copy()
            env["DSH_DOCTOR_OUT_DIR"] = str(out_dir)
            env["DSH_AUDIT_LOG"] = str(Path(td) / "audit" / "audit.jsonl")
            env["DSH_ALLOWED_ROOTS"] = json.dumps([str(sandbox_dir)])
            env["DSH_HOME"] = str(Path(td) / "dsh_home")
            env.pop("DSH_PROFILE_DIR", None)

            proc = subprocess.run(
                [node_exe, str(REPO_ROOT / "scripts" / "doctor.js")],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            report_path = out_dir / "diagnostic-report.json"
            self.assertTrue(report_path.is_file(), proc.stdout + "\n" + proc.stderr)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            checks = {c["name"]: c for c in report["checks"]}
            self.assertIn("MCP_TOOLSET_INTEGRITY", checks)
            tool_check = checks["MCP_TOOLSET_INTEGRITY"]
            self.assertEqual(tool_check["level"], "PASS", tool_check)
            self.assertIn("91", tool_check["summary"])
            self.assertNotIn("91/73", tool_check["summary"])


class TestMC1LegacyGapCoverage(unittest.TestCase):
    def test_nested_guard_flushes_new_key_into_journal(self):
        with tempfile.TemporaryDirectory() as td:
            jpath = Path(td) / "sw-guard.json"
            prefs = {10: 100, 20: True}

            sw = mock.MagicMock()
            sw.GetUserPreferenceIntegerValue.side_effect = lambda k: prefs[k]
            sw.SetUserPreferenceIntegerValue.side_effect = lambda k, v: prefs.__setitem__(k, v)
            sw.GetUserPreferenceToggle.side_effect = lambda k: prefs[k]
            sw.SetUserPreferenceToggle.side_effect = lambda k, v: prefs.__setitem__(k, v)

            with sw_guard.SystemOptionGuard(sw, journal_path=jpath) as outer:
                outer.set_integer(10, 214)
                with sw_guard.SystemOptionGuard(sw, journal_path=jpath) as inner:
                    inner.set_toggle(20, False)
                    data = json.loads(jpath.read_text(encoding="utf-8"))
                    self.assertIn("10", data["prefs"])
                    self.assertIn("20", data["prefs"])
                    self.assertEqual(data["types"]["20"], "toggle")
            self.assertEqual(prefs[10], 100)
            self.assertEqual(prefs[20], True)
            self.assertFalse(jpath.exists())

    def test_export_step_exception_restores_pref_and_batch_and_generic(self):
        import sw_export

        with tempfile.TemporaryDirectory() as td:
            jpath = Path(td) / "export-guard.json"
            out_step = Path(td) / "part.step"
            state = {75: 203}

            sw = mock.MagicMock()
            sw.GetUserPreferenceIntegerValue.side_effect = lambda k: state[k]
            sw.SetUserPreferenceIntegerValue.side_effect = lambda k, v: state.__setitem__(k, v)
            sw.GetUserPreferenceToggle.return_value = False

            model = mock.MagicMock()
            model.GetSldWorksObject.return_value = sw
            model.GetTitle.return_value = "Part1"
            model.GetPathName.return_value = str(Path(td) / "part.SLDPRT")
            model.SaveAs.side_effect = RuntimeError("saveas_boom")
            model.Extension.SaveAs.side_effect = RuntimeError("ext_saveas_boom")

            with mock.patch.dict(os.environ, {"DSH_SW_GUARD_PATH": str(jpath), "DSH_ALLOWED_ROOTS": json.dumps([td])}, clear=False):
                with self.assertRaises(RuntimeError):
                    sw_export.export_to_step(model, str(out_step))
                self.assertEqual(state[75], 203)

                model.SaveAs.side_effect = None
                model.SaveAs.return_value = True
                model.Extension.SaveAs.side_effect = None
                model.Extension.SaveAs.return_value = True
                sw_export._export_generic(model, str(Path(td) / "g.step"))
                self.assertEqual(state[75], 203)
                src_part = Path(td) / "part.SLDPRT"
                src_part.write_bytes(b"mock")
                sw.OpenDoc6.return_value = model
                sw.GetOpenDocumentByName.return_value = model
                sw_export.batch_export_formats(sw, [str(src_part)], str(td), formats=["step"])
                self.assertEqual(state[75], 203)

    def test_sw_backend_wait_named_pipe_argtypes_restype_and_branches(self):
        backend = sw_backend.CSharpPipeBackend(pipe_name=r"\\.\pipe\dsh_sw_test_none")

        with mock.patch.object(sw_backend.os, "name", "posix"):
            self.assertFalse(backend.is_pipe_available())

        if sw_backend.os.name == "nt":
            fake_wait = mock.MagicMock(return_value=1)
            fake_k32 = mock.MagicMock()
            fake_k32.WaitNamedPipeW = fake_wait
            with mock.patch("ctypes.WinDLL", return_value=fake_k32) as m_windll:
                self.assertTrue(backend.is_pipe_available())
                m_windll.assert_called_once_with("kernel32", use_last_error=True)
                self.assertEqual(len(fake_wait.argtypes), 2)
                self.assertIsNotNone(fake_wait.restype)
            fake_wait.return_value = 0
            with mock.patch("ctypes.WinDLL", return_value=fake_k32):
                self.assertFalse(backend.is_pipe_available())

    def test_server_run_locked_refreshes_session_health_and_filters_precheck(self):
        import server

        server._SESSION_HEALTH.reset()
        self.assertTrue(server._is_connection_precheck_error_payload({"status": "error", "error_type": "SolidWorksConnectionError"}))
        self.assertFalse(server._is_connection_precheck_error_payload({"status": "ok", "session_health": {}}))

        # 实时刷新（不滞后一拍）：op 返回旧的 op_count=0，_run_locked 记录后原地刷新为 op_count>=1
        def op_with_health():
            return {"status": "ok", "session_health": server._SESSION_HEALTH.status()}

        def op_without_health():
            return {"status": "ok", "value": 42}

        with mock.patch.object(server, "_sync_session_health_instance"):
            with mock.patch("scripts.sw_connect.get_sta_worker", return_value=None):
                raw_h = server._run_locked(op_with_health, server.ResponseFormat.JSON, load_automation=True)
                data_h = json.loads(raw_h)
                self.assertEqual(data_h["session_health"]["op_count"], 1)

                raw_nh = server._run_locked(op_without_health, server.ResponseFormat.JSON, load_automation=True)
                data_nh = json.loads(raw_nh)
                self.assertNotIn("session_health", data_nh)

        # solidworks_recover 调用 _sync_session_health_instance 同步实例切换
        with mock.patch.object(server, "_sync_session_health_instance") as m_sync:
            with mock.patch.object(server, "missing_com_dependencies", return_value=["mock_offline"]):
                rec_raw = server.solidworks_recover(server.SolidWorksRecoverInput(probe_timeout_seconds=1.0))
                self.assertIn("session_health", json.loads(rec_raw))
                m_sync.assert_called()

    def test_uninstall_cleans_legacy_guard_journal_in_isolated_temp(self):
        node_exe = shutil.which("node")
        self.assertIsNotNone(node_exe)
        with tempfile.TemporaryDirectory() as td:
            dsh_home = Path(td) / "dsh_home"
            dsh_home.mkdir(parents=True)
            sw_guard_file = dsh_home / ".dsh-sw-guard.json"
            sw_guard_file.write_text('{"pid": 999999, "prefs": {}}', encoding="utf-8")

            env = os.environ.copy()
            env["DSH_HOME"] = str(dsh_home)
            env["DSH_SW_GUARD_PATH"] = str(sw_guard_file)
            env.pop("DSH_PROFILE_DIR", None)
            proc = subprocess.run(
                [node_exe, str(REPO_ROOT / "scripts" / "uninstall.js"), "--yes"],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)
            self.assertFalse(sw_guard_file.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
