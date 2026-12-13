# PROJECT_STATE.md — 项目状态单页真相

> 本文件作为跨微循环（MC-1 / MC-2 / MC-3）的状态锚点，每次阶段收口同步更新。

## 1. 版本与分支基线

| 字段 | 当前值 |
| :--- | :--- |
| 当前施工分支 | `feat/v0.8.0`（v0.8.0-MC1 隔离施工窗口，2 项 P0 定点修复已收口） |
| 基线分支 / Commit | `main` @ `0febc5a` (`v0.7.0`) |
| 本地包版本 (`package.json` / `dsh-plugin.json`) | `0.7.0`（发布冻结，保持 `0.7.0`） |
| 线上 DSH 市场已发布版本 | `v0.5.0` -> `v0.7.0` |
| 当前微循环 | **v0.8.0-MC1（多图元复合草图 + 5 类高级特征 + DSH 0.3.0-rc.1 & CUA 窗口上下文 + 双层符号沙箱与 P1/P2 清零）** |
| 门禁状态 | `[v0.8.0-MC1 2 项 P0 定点修复收口 & 4 道离线门禁全绿（20/20 JS + 56/56 Python + doc-check 24 PASS/0 FAIL/0 SKIP + fault-injection 25/25 PASS）]` |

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

## 4. v0.8.0-MC1 关键改动指针

1. **M1（复合草图 + 5 类高级特征 + 递归符号求值）**：
   - `sw_symbolic_dfm.py`：升级 `resolve_symbolic_parameters` 递归求值嵌套 `dict`/`list`（`entities`/`profile_points`/`sketch_fillets`）；升级 `preflight_dfm_and_constraints` 检查嵌套非正尺寸；`stepped_drive_shaft` 模板 `chamfer_end` 补齐显式 `edge_semantics`；加固 `_com_get` 兜底分支。
   - `sw_part.py` & `feature_graph_ir.py` & `cad_graph_executor.py`：补齐 `revolve_cut`、`draft`、`combine` 底层函数与 `REVOLVE_CUT`/`SHELL`/`MIRROR`/`DRAFT`/`COMBINE` 5 类特征派发；升级 `SKETCH_2D` 支持 `entities`、`profile_points`（默认首尾闭合）与 `sketch_fillets`；`sw_brep.py:select_face_by_semantics` 支持可选 `mark`。
2. **M2（DSH 0.3.0-rc.1 适配 + 无锁零 COM 窗口上下文 + Codex TOML）**：
   - `sw_process.py` & `server.py`：新增纯 Win32 无 COM `get_solidworks_window_context` 与无锁只读 MCP 工具 `solidworks_get_window_context`（支持中文 `#32770` 弹窗捕获与 UIPI 提权探测）。
   - `lib/index.js`：新增 `deferNonCoreTools` 配置项（默认 `false`）、`CORE_EAGER_TOOLS` 白名单与旧宿主剥离 `deferLoading` 自动重试降级。
   - `scripts/generate_mcp_config.js`：新增 `--format json|codex` 支持标准 Codex TOML 输出。
3. **M3（双层符号安全沙箱 + P1/P2 清零 + `native/` 路径防泄露）**：
   - `path_security.py` & `lib/policy.js`：显式路径键优先于符号表达式豁免；Python 侧升级为严格 AST 白名单校验，JS 侧补齐同源 `isSymbolicDimExpr` 校验。
   - `sw_manufacturing.py`、`cad_graph_executor.py`、`sw_edge_select.py`：修复 `sheet_metal_edge_flange` 参数一致与失败显式报错、`CHAMFER` 移除盲选逻辑并要求显式选边或 `edge_semantics`、圆弧长度兜底仅限闭合整圆。
   - `native/SwFastPathAddin/SwFastPathAddin.csproj` & `tests/package.test.js`：移除本机硬编码路径改用 `$(SOLIDWORKS_API_DIR)`，并将 `native/` 纳入全仓本机路径泄露扫描。
4. **M4（全仓工具契约同步）**：87 → 88 MCP 工具（26 read / 35 write / 27 high），90 → 91 声明工具，全仓代码/测试/文档同源对齐。
5. **v0.8.0-MC1 P0 阻断定点修复（2/2 清零）**：
   - `P0-1`：`sw_part.py:draft` 与 `cad_graph_executor.py` 移除不存在的 `InsertFeatureDraft` / `InsertDraft2`，改为调用 SolidWorks 官方 `IFeatureManager::InsertMultiFaceDraft(Angle, FlipDir, EdgeDraft, PropType, IsStepDraft, IsBodyDraft)` 精确 6 参数签名，保持 `draft_type` / `step_draft_type` 向后兼容映射，并修正 `tests/v08_mc1_test.py` 假绿 Mock。
   - `P0-2`：`lib/policy.js:isSymbolicDimExpr` 移除易被绕过的正则判定，替换为零外部依赖词法器（128 token 上限，拒绝 `True`/`False`/`None` 与任意非法字符/点分扩展名）+ 递归下降算术解析器（最大深度 24，严格消费到 EOF，逗号仅限 `abs`/`min`/`max`/`round` 参数列表，要求至少含 1 个数值或白名单调用），与 Python `path_security.py:_is_symbolic_dim_expr` 同源；并在 `tests/policy.test.js` 补齐含非空 `allowedRoots` + `normalizePathArgs` 的完整对抗矩阵。
6. **保留至 v0.8.0-MC2 收口的 P1/P2 瑕疵清单**：
   - `P1`：`FeatureRevolveCut` 7 参回退（`sw_part.py` 旋转切除旧版本/晚期绑定兼容分支）。
   - `P1`：`sketch_fillets` `_empty_callout()` 兜底兼容（空标注对象防御）。
   - `P1`：`InsertCombineFeature` 空 VARIANT 传参（COM 晚期绑定空数组/VARIANT 兼容校准）。
   - `P2`：`sw_process.py` 存量 `WinDLL` 引用清理统一（与 `_get_isolated_win_dlls` 对齐）。
   - `P2`：`feature_graph_ir.py` `TOOL_MAPPING` 冗余/映射一致性收口。
   - `P2`：`lib/index.js` `CORE_EAGER_TOOLS` 冗余工具名清理。
   - `P2`：`scripts/generate_mcp_config.js` 空数组配置字段兜底优化。
