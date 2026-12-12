# PROJECT_STATE.md — 项目状态单页真相

> 本文件作为跨微循环（MC-1 / MC-2 / MC-3）的状态锚点，每次阶段收口同步更新。

## 1. 版本与分支基线

| 字段 | 当前值 |
| :--- | :--- |
| 当前施工分支 | `feat/v0.7.0` |
| 基线分支 / Commit | `main` @ `fd3eab6` |
| 本地包版本 (`package.json` / `dsh-plugin.json`) | `0.6.0`（发布冻结，MC-1 不升版本号） |
| 线上 DSH 市场已发布版本 | `v0.5.0`（`awesome-dsh-plugin` PR `#20379`） |
| 当前微循环 | **MC-2（P0 阻断修复收口）**：B-Rep 语义选体 + 符号化 IR/DFM + 视觉自愈闭环 + 工业模板库真接线 + MC-1 P1/P2 清零 + 4 项 P0 阻断修复（待 MC-3 实机大考） |
| 门禁状态 | `[本地全量门禁通过/待MC-3实机]`（`npm.cmd test`=0；`run_test_all.mjs` 20/20 套件、`206/206` 顶层断言、`55/55` Python 套件 0 跳过 0 失败；`doc-check.mjs` 24 PASS / 0 FAIL / 0 SKIP；`fault-injection.mjs` 25/25 PASS） |

## 2. MC-1 关键改动指针

1. **SOP 基线文档（根目录 7 份，未打包进 npm tarball）**：
   - `AGENTS.md`、`PROJECT_STATE.md`、`RUNBOOK.md`、`SCOPE.md`、`SCHEMA.md`、`ARCHITECTURE.md`、`ROADMAP.md`
2. **底座安全网修复与真接线**：
   - `vendor/solidworks-automation-skill/scripts/sw_guard.py`：修复 `SessionHealthMonitor` 重入死锁（`RLock` + `_status_unlocked()`）；增加 `resolve_guard_journal_path()`（禁止落盘 `Path.cwd()`）；`SystemOptionGuard` 支持 `set_integer`、`os.replace` 原子写盘、PID 活跃跳过、`.corrupt` 隔离与 COM 失败保留凭证。
   - `vendor/solidworks-automation-skill/scripts/sw_export.py`：在 STEP AP214 应用级设置（`:31`、`batch_export_formats`、`_export_generic`）真接入 `SystemOptionGuard(sw).set_integer(75, 214)`；不接入文档级 STL（`:48`）。
   - `vendor/solidworks-automation-skill/scripts/sw_connect.py`：新增 `_GUARD_RECOVERED_ONCE` 标志，首次 `connect_solidworks()` 成功拿到 `sw` 后执行非致命 `SystemOptionGuard(sw).recover_if_dirty()`。
   - `vendor/solidworks-automation-skill/mcp-server/server.py`：模块级初始化 `_SESSION_HEALTH` 与 `_LAST_SW_INSTANCE_KEY`；在 `_run_locked` 仅针对 `load_automation and requires_lock` 的实际 COM 执行段计时上报，实例变更时自动 `reset()`；在 `solidworks_connect`、`solidworks_health_check`、`solidworks_recover` 返回附加 `session_health`。
   - `scripts/uninstall.js`：兼容清理历史 `.dsh-sw-guard.json` 及受控清理用户级 `sw-guard.json`（保留 `DSH_HOME`/`DSH_PROFILE_DIR` 隔离测试安全性）。
3. **受控后端路由与口径纠偏**：
   - `vendor/solidworks-automation-skill/scripts/sw_backend.py`：`CSharpPipeBackend` 补齐 `bind_connector` 透传；`is_pipe_available()` 改用 `WaitNamedPipeW(..., 50)` 避免触发服务端 `ReadLine` 空转；`get_backend()` 支持 `DSH_SW_BACKEND`（`com` 默认 / `auto` / `pipe` / 非法回退 `com`），`set_backend()` 优先。
   - `vendor/solidworks-automation-skill/mcp-server/server.py`：`_backend_connect` 改为 `hasattr(backend, "bind_connector")`。
   - `CHANGELOG.md`、`docs/ROADMAP_V06.md`：将 `native/SwFastPathAddin/` 口径纠偏为“独立进程早绑定 Named Pipe 代理（Early-Bound Named Pipe Proxy）”。
4. **历史契约拆弹、基线坏字节定向修复与回归测试**：
   - `scripts/doctor.js`：从 `lib/policy.js` 导入 `RISK_TABLE` 进行动态同源工具数校验（`RISK_TABLE + 3` 元工具 = 86），替换写死的 `73 || 71`。
   - `tests/tool_registry_integrity_test.py`：将装饰器数量校验区间更新为 `[75, 120]`。
   - `lib/policy.js:11-13`、`tests/round2_regression_test.py:4-14,132-133`：MC-1 定向豁免修复基线 `fd3eab6` 遗留的截断 UTF-8 注释/断言文本坏字节（零逻辑/零 `RISK_TABLE`/零断言变更）。
   - `tests/v06_phase1_test.py`、`tests/mc1_safety_wiring_test.py`：补全离线死锁、崩溃恢复、路由、健康探针与 doctor 校验测试。

## 3. MC-2 关键改动指针与遗留项状态

1. **M1**：`sw_brep.py` 三级邻接匹配防误合并（`id` -> `GetFaceId`/`GetPersistReference3` -> 含 `GetBox` 几何指纹 + `ambiguous_adjacency_count`）与 `select_edge_by_semantics`；`sw_manufacturing.py:sheet_metal_edge_flange` 支持 `edge_semantics`；新增 `solidworks_select_by_semantics`（WRITE）、`solidworks_recognize_step_features`（READ）。
2. **M2**：`sw_symbolic_dfm.py` 新增无 `eval()` 受限 AST 求值器、EquationMgr 同名更新兼容、双单位 `*_m`/`*_mm` DFM 预检与 5 套工业模板 IR 生成器；`feature_graph_ir.py` 新增 `equations`；`cad_graph_executor.py` 补齐 `REFERENCE_PLANE`/`RIB`/`SWEEP`/`LOFT`/`SHEET_METAL_BASE_FLANGE`/`SHEET_METAL_EDGE_FLANGE` 与半成品脏特征回滚差集捕获；新增 `solidworks_apply_equations`（WRITE）、`solidworks_list_industrial_templates`（READ）。
3. **M3**：`sw_self_heal.py` 扩展 `review_fn`/`geometry_check_fn` 与 `execute_graph_with_self_healing`；`server.py:solidworks_execute_feature_graph` 接入 `preflight_dfm`/`apply_equations`/`self_heal`/`run_visual_review` 与 `validate_path_against_allowed_roots` 强沙箱校验。
4. **M4 & M5**：工具契约全仓同步为 **87 MCP 工具（25 read / 35 write / 27 high）+ 3 宿主元工具 = 90 声明工具**；已清零 MC-1 P1/P2 瑕疵（`WaitNamedPipeW` `argtypes`/`restype`、`_run_locked` 实时刷新 `session_health`、`solidworks_recover` 实例同步、`_global_sta_worker` 大小写修正、嵌套 Guard 异键刷盘、`doctor.js` 注释更新）。
5. **MC-2 P0 阻断定点修复（4/4 清零）**：
   - `P0-1`：`sw_symbolic_dfm.py:apply_equations_to_model` 改为收集全部待替换旧方程索引后按降序 `Delete(idx)`，再统一 `Add2(-1, line, True)`，根除多变量更新时的索引偏移错删 Bug。
   - `P0-2`：`sw_symbolic_dfm.py:evaluate_symbolic_expression` 增设长度（512）、AST 节点数（128）与嵌套深度（24）上限，并统一捕获 `OverflowError`/`RecursionError`/`ArithmeticError`/`TypeError` 及非有限数结果转为 `ValueError`。
   - `P0-3`：`sw_symbolic_dfm.py:build_template_feature_graph("l_mounting_bracket")` 补齐 `Sketch_Vertical` + `Boss_Vertical` 垂直立板节点链路，使 `Sketch_Rib`/`Rib_Support` 形成真实 L 型支撑体。
   - `P0-4`：`sw_self_heal.py:execute_graph_with_self_healing` 与 `server.py:solidworks_execute_feature_graph` 打通 `active_model_getter` 活跃模型句柄透传及视觉评审失败后的文档关闭/残留特征逆序回滚。
6. **保留至 MC-3 实机大考收口的 P1/P2 清单**：
   - `P1`：SolidWorks 2026 SP4.1 实机端到端验证 5 套工业模板（含 L 型支架 `InsertRib` 方向与实体合并验证）、视觉自愈多轮真机闭环及 `sw_brep.py` 实机 `GetPersistReference3`/邻接面稳定性校准。
   - `P1`：`native/SwFastPathAddin/` 早绑定 Named Pipe 代理与 `DSH_SW_BACKEND=auto/pipe` 实机联调回归。
   - `P2`：视觉自愈默认调参策略对符号化方程参数的联动微调优化，以及 MC-3 正式版本号升级与发布封版。
