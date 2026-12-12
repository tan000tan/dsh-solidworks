"""v0.6.0 阶段 1 离线单元测试：CSharpPipeBackend 回退、SystemOptionGuard 崩溃恢复、SessionHealthMonitor。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "vendor" / "solidworks-automation-skill" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import sw_backend
import sw_guard


class TestV06Phase1(unittest.TestCase):
    def test_csharp_pipe_fallback_when_disconnected(self):
        fake_fallback = mock.MagicMock(spec=sw_backend.LocalComBackend)
        fake_fallback.query_edges.return_value = ([{"index": 0, "length_mm": 10.0}], [])
        backend = sw_backend.CSharpPipeBackend(pipe_name=r"\\.\pipe\nonexistent_dsh_pipe_xyz", fallback=fake_fallback)
        self.assertFalse(backend.is_pipe_available())
        edges, errs = backend.query_edges(mock.MagicMock())
        self.assertEqual(len(edges), 1)
        self.assertEqual(errs, [])
        fake_fallback.query_edges.assert_called_once()

    def test_system_option_guard_crash_recovery(self):
        with tempfile.TemporaryDirectory() as td:
            journal = Path(td) / "sw-guard.json"
            journal.write_text(json.dumps({"pid": -1, "prefs": {"42": True}}), encoding="utf-8")
            fake_sw = mock.MagicMock()
            guard = sw_guard.SystemOptionGuard(fake_sw, journal_path=journal)
            res = guard.recover_if_dirty()
            self.assertIsInstance(res, dict)
            self.assertEqual(res.get("recovered"), 1)
            self.assertEqual(res.get("restored"), [42])
            self.assertEqual(res.get("errors"), 0)
            fake_sw.SetUserPreferenceToggle.assert_called_once_with(42, True)
            self.assertFalse(journal.exists())

    def test_session_health_monitor_degradation_and_reset(self):
        mon = sw_guard.SessionHealthMonitor(max_ops_threshold=2, max_latency_ms=100.0)
        s1 = mon.record(10.0)
        self.assertFalse(s1["degraded"])
        s2 = mon.record(150.0)
        self.assertTrue(s2["degraded"])
        self.assertIsNotNone(s2["warning"])
        mon.reset()
        self.assertFalse(mon.status()["degraded"])


if __name__ == "__main__":
    unittest.main()
