# SCOPE.md — v0.8.0 施工边界与 Non-Goals

## 1. v0.8.0 总体定位

`v0.8.0` 在 `v0.7.0` 的基础上按 **MC-1 → MC-2 → MC-3** 三个受控微循环推进：完成 DSH `0.3.0-rc.1`（`deferNonCoreTools`、官方 Computer Use 混合协同、`--format codex`）适配、SPADA 确定性几何 TDD 验收闭环、声明式装配体级 IR 引擎、Win32 Overlapped 管道超时加固及 SolidWorks 2026 SP4.1 D4 旗舰实机验证封版。

## 2. MC-1 明确 In-Scope

1. 建立根目录 7 份 SOP 基线文档（仅工程治理，不进入 npm 发布包）。
2. 修复 `sw_guard.py` 致命重入死锁与默认路径安全问题，实现原子写盘、多类型恢复与脏日志隔离。
3. 完成 `SystemOptionGuard` 在 STEP AP214 应用级导出路径的真接线及启动单次崩溃恢复接线；完成 `SessionHealthMonitor` 在 `_run_locked` 的真接线与状态工具上报。
4. 补齐 `CSharpPipeBackend` 受控路由（`DSH_SW_BACKEND`、`bind_connector` 透传、`WaitNamedPipeW` 非阻塞探测）及文档口径纠偏。
5. 修复 `scripts/doctor.js` 工具数动态同源校验与 `tests/tool_registry_integrity_test.py` 区间上限。

## 3. 明确 Non-Goals（严禁越界）

- **MC-1 不暴露任何新 MCP 工具**：不新增 `@mcp.tool()`，不修改 `lib/policy.js` 的 `RISK_TABLE` 与 `dsh-plugin.json` 工具清单。
- **不做未经实机的空壳功能**：未经过 SolidWorks 2026 实机验证的新几何/插件能力严禁宣称为“已验证”或直接对外暴露。
- **不改文档级设置保护范围**：不将 `SystemOptionGuard` 接入文档级配置项（如 `solidworks_document_units`、`apply_ui_suppression`、文档级 STL 质量、文档级密度设置），避免误还原用户文档属性。
- **不在 MC-1 提前改动 MC-2/MC-3 目标模块**：不修改 `native/SwFastPathAddin/`、`sw_brep.py`、`sw_symbolic_dfm.py`、`sw_self_heal.py`、`templates/industrial_templates.json`、`docs/live-proof/`。
- **发布冻结**：不修改 `0.6.0` 版本号、不合并 `main`、不打 tag、不推送远端、不发市场 PR。
