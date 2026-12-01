"""阶段 C 离线单元测试：C1 后端解耦 + C2 批处理快照缓存 + C3 远程鉴权桥接与多文档轮转。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "vendor" / "solidworks-automation-skill" / "scripts"
SERVER_DIR = REPO_ROOT / "vendor" / "solidworks-automation-skill" / "mcp-server"
for p in (str(SERVER_DIR), str(SCRIPTS_DIR), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import server
from scripts import sw_backend, sw_batch_query, sw_remote_bridge


class _MockBackend(sw_backend.SolidWorksBackend):
    name = "mock-backend"

    def __init__(self, sw_obj, model_obj):
        self.sw_obj = sw_obj
        self.model_obj = model_obj
        self.connect_calls = 0

    def connect(self, **kwargs):
        self.connect_calls += 1
        return self.sw_obj, self.model_obj


class TestPhaseCArchitecture(unittest.TestCase):
    def tearDown(self):
        sw_backend.reset_backend()
        sw_batch_query.clear_snapshot_cache()
        sw_batch_query.reset_com_call_count()

    def test_c1_mock_backend_injection_and_reset(self):
        default = sw_backend.get_backend()
        self.assertIsInstance(default, sw_backend.LocalComBackend)
        self.assertEqual(default.name, "local-com")

        fake_sw = mock.MagicMock()
        fake_model = mock.MagicMock()
        mb = _MockBackend(fake_sw, fake_model)
        sw_backend.set_backend(mb)
        try:
            sw, model = server._backend_connect(wait_seconds=1)
            self.assertIs(sw, fake_sw)
            self.assertIs(model, fake_model)
            self.assertEqual(mb.connect_calls, 1)
        finally:
            sw_backend.reset_backend()

        self.assertIsInstance(sw_backend.get_backend(), sw_backend.LocalComBackend)

    def test_c2_batch_query_snapshot_and_cache_hit(self):
        edge1 = mock.MagicMock()
        edge1.GetCurveParams2.return_value = [0.0, 0.0, 0.0, 0.05, 0.0, 0.0]
        edge1.GetLength.return_value = 0.05

        body = mock.MagicMock()
        body.GetEdges.return_value = [edge1]

        model = mock.MagicMock()
        model.GetPathName.return_value = "C:\\sandbox\\part_c2.SLDPRT"
        model.GetTitle.return_value = "part_c2.SLDPRT"
        model.GetUpdateStamp.return_value = 42
        model.GetBodies2.return_value = [body]

        sw_batch_query.reset_com_call_count()
        d1, err1 = sw_batch_query.snapshot_edges(model)
        calls_first = sw_batch_query.get_com_call_count()
        self.assertEqual(len(d1), 1)
        self.assertEqual(err1, [])
        self.assertAlmostEqual(d1[0]["length_mm"], 50.0, places=4)
        self.assertGreater(calls_first, 0)

        # Second call with same GetUpdateStamp hits cache (only 3 key-lookup COM calls, 0 body/edge calls)
        sw_batch_query.reset_com_call_count()
        d2, _ = sw_batch_query.snapshot_edges(model)
        calls_cached = sw_batch_query.get_com_call_count()
        self.assertEqual(len(d2), 1)
        self.assertLess(calls_cached, calls_first)

    def test_c3_remote_bridge_default_disabled_auth_and_session_rotation(self):
        # 1. Default disabled
        srv_disabled = sw_remote_bridge.RemoteBridgeServer()
        self.assertFalse(srv_disabled.config.enabled)
        with self.assertRaises(sw_remote_bridge.BridgeDisabledError):
            srv_disabled.handle_request("any-token", "session.list")

        # 2. Enabled with token: reject missing/wrong token
        cfg = sw_remote_bridge.RemoteBridgeConfig(enabled=True, auth_token="secret-c3-token")
        srv = sw_remote_bridge.RemoteBridgeServer(config=cfg)
        with self.assertRaises(sw_remote_bridge.BridgeAuthError):
            srv.handle_request(None, "session.list")
        with self.assertRaises(sw_remote_bridge.BridgeAuthError):
            srv.handle_request("wrong-token", "session.list")

        # 3. Valid token pass-through + multi-document session switching
        r1 = srv.handle_request("secret-c3-token", "session.register", {"session_id": "docA", "doc_path": "A.SLDPRT"})
        r2 = srv.handle_request("secret-c3-token", "session.register", {"session_id": "docB", "doc_path": "B.SLDPRT"})
        self.assertEqual(r1["status"], "ok")
        self.assertEqual(r2["status"], "ok")

        sw_res = srv.handle_request("secret-c3-token", "session.switch", {"session_id": "docB"})
        self.assertEqual(sw_res["active_session"], "docB")

        rot_res = srv.handle_request("secret-c3-token", "session.rotate")
        self.assertEqual(rot_res["active_session"], "docA")

        # 4. Thin client backend
        remote_backend = sw_remote_bridge.RemoteBridgeBackend(srv, token="secret-c3-token")
        self.assertEqual(remote_backend.name, "remote-bridge")
        self.assertTrue(remote_backend.describe()["enabled"])


if __name__ == "__main__":
    unittest.main()
