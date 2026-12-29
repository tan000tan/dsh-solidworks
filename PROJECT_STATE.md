# PROJECT_STATE.md — 项目状态单页真相

> 本文件作为跨微循环（MC-1 / MC-2 / MC-3）的状态锚点，每次阶段收口同步更新。

## 1. 版本与分支基线

| 字段 | 当前值 |
| :--- | :--- |
| 当前施工分支 | `feat/v0.8.2`（从 `main` @ `b85308c` 切出，待实机复验后封版） |
| 基线分支 / Commit | `main` @ `b85308c` (`v0.8.1` 封版基线) |
| 本地包版本 (`package.json` / `dsh-plugin.json`) | **`0.8.2`（`feat/v0.8.2` 已完成全量代码复核与离线门禁并本地升版；SolidWorks 2026 实机验收待合规正版环境补跑，暂未合入 `main` 与打 Tag）** |
| 线上 DSH 市场已发布版本 | `v0.7.0` -> `v0.8.0`（PR `#22780` 已提交，待合并） -> `v0.8.1` |
| 当前微循环 | **v0.8.2 全量代码复核 + 正式升版 0.8.2（代码复核与离线门禁已通过；SolidWorks 2026 实机验收待合规正版环境补跑）** |
| 门禁状态 | `[v0.8.2 5 道离线门禁全绿（20/20 JS 264 断言 + 59/59 Python 510 用例 + doc-check PASS + fault-injection 25/25 PASS + .venv-dsh-sw v082 41/41 PASS，vendor=205；SolidWorks 2026 实机验收待合规正版环境补跑）]` |

## 1.1 v0.8.0 覆盖升级实机终审（DSH 0.3.0-rc.1，真实运行环境）

> 结论：`v0.8.0` = **[实测通过]**。从 `v0.7.0` 直接覆盖升级（未卸载旧版），老配置无损迁移。

| # | 验收项 | 原始结果摘要 |
| :--- | :--- | :--- |
| 1 | 覆盖升级与启动诊断 | 本地归档 `dsh-solidworks-0.8.0.tgz`（SHA-256 `6829eeb339f84eaede010f703b8c47a9d43f49bbe86df991b2a2ec733f3a298a`，2 147 040 B）直接覆盖安装：`0.8.0 applied`；安装态 `package.json.version=0.8.0`，声明 `92` 工具（`89` CAD + `3` 元工具）；`solidworks_status` → `mode=read-only`、`registeredTools=29`、`connection={running:true,tools:89}`、`python=3.13.16/comDeps=true`；`solidworks_health_check` → `ok`（Python/COM/SolidWorks 检测正常） |
| 2 | 默认只读门禁 + `deferNonCoreTools` | `read-only`：只读工具 `solidworks_get_window_context` 直接放行（真实返回结构化窗口上下文）；写/高危工具不在注册表（`registeredTools=29`，仅 READ 层 26 + 3 元工具），调用被策略网关/宿主审批层拒绝且零写盘；`deferNonCoreTools: true` 下实测常驻 `12` 个 `CORE_EAGER_TOOLS`（9 CAD + 3 元工具）、按需展开 `80` 个非核心工具，注册零报错（测完已恢复 `read-only` + `deferNonCoreTools: false`） |
| 3 | API + 官方 `cua_run_code` 混合协同 | `solidworks_get_window_context` 全字段齐备且无锁非阻塞：`pid=23448`、`hwnd=659612`、`responding=true`、`is_elevated=false`、`uipi_blocked=false`、`cua_ready=true`、`exe_path` 正常；官方 CUA 以 `hwnd=659612` 直接定位并截图 SolidWorks 窗口成功，与 API 句柄零冲突 |
| 4 | 复杂零件闭环（复合草图 + 高级特征 + SPADA） | `solidworks_execute_feature_graph`：`success=true`、`status=COMPLETED`、`spec_verification.passed=true`；4 特征全 `SUCCEEDED`（`Sketch_Base_Rounded`（`profile_points` + 4×`sketch_fillets` R5）→ `Boss_Housing` → `Draft_Outer`(`prop_type=1`,3°) → `Shell_Housing`(3 mm 去顶面)）；体积 `36089.760454 mm³`、包围盒 `83.144467×63.144467×30.0 mm`、实体 1、DFM `pass`、视觉评审判定 `ok`（score 82，仅草图约束 warn）、4 张预览非空白；落盘 `case4_complex_part.SLDPRT` |
| 5 | 多零件装配体 IR 闭环（0 干涉） | `solidworks_execute_assembly_graph`：`success=true`、`status=COMPLETED`；2 个内联零件（带孔 `bushing_flange` 固定 + `stepped_pin` 浮动）、`concentric`/`coincident` 配合均 `created=true`、`interference.interference_count=0`、`spec_verification.passed=true`；体积 `35626.60317 mm³`、包围盒 `50×50×30 mm`；落盘 `case5_assembly.SLDASM` |

**本轮实机发现（已记录，不影响验收判定）**：

1. `AssemblyGraphExecutor` 内联零件落盘到含中文的路径（`D:\Agent工作区\...`）时，SolidWorks 2026 SP4.1 `AddComponent5/AddComponent4` 均返回 `None`，表现为“插入组件失败: add_component 返回 None”；改用 ASCII 受控临时目录后一次通过 → 中文路径为 SW COM 侧限制，建议后续在文档中显式提示。
2. 宿主会话权限预设 `danger-full-access` 绑定 `approval: never`，会使 HIGH 工具直接 `APPROVAL_REJECTED`；预设 `workspace-write` 绑定 `approval: ask`，HIGH 工具经人工批准后正常执行（与 `lib/policy.js` 的 `ctx.approval` 设计一致，无自我审批通道）。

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
6. **MC-3 实机大考与收口结果**：
   - `MC-2 P1/P2` 全数清零：单轮 `defer_save` 与 `run_visual_review`/`close_on_finish` 时序闭环、`AssemblyGraphExecutor` 先变换后固定顺序、`save_path` 覆写保护、内联零件同线程 STA 传递修复、`set_component_fixed` 与装配体符号公式双层放行单测补齐。
   - `M2` 纯内存上下文限流：`solidworks_list_edges` 与 `solidworks_extract_brep_graph` 新增 `max_inline_bytes`（默认 `16384`，`0` 关闭截断，B-Rep 截断保持邻接子图零悬空引用）及精简 `/no-prose` `x-prompt-sections`。
   - `D4` SolidWorks 2026 SP4.1 实机大考通过：`case4_complex_part`（`35448.8756 mm³`）、`case4_assembly`（`35626.6032 mm³`、`0` 干涉、`2` 配合）、`get_solidworks_window_context`（`cua_ready=true`）。
   - `v0.8.0` 仍保留 `native/SwFastPathAddin/` 实机联调与模板全覆盖在后续版本跟踪，不在本轮虚构通过。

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
6. **MC-1 遗留 7 项 P1/P2 瑕疵清单（已在 v0.8.0-MC2 全部清零）**：
   - ~~`P1`：`FeatureRevolveCut` 7 参回退~~ -> 已修正为官方 7 参签名。
   - ~~`P1`：`sketch_fillets` `_empty_callout()` 兜底兼容~~ -> 已在选点前 `ClearSelection2(True)` 并使用 `_callout_variant()` + `logger.warning`。
   - ~~`P1`：`InsertCombineFeature` 空 VARIANT 传参~~ -> 已改传 `_callout_variant()`。
   - ~~`P2`：`sw_process.py` 存量 `WinDLL` 引用清理统一~~ -> 已全部替换为隔离 `ctypes.WinDLL(..., use_last_error=True)` 并显式声明 `argtypes`/`restype`。
   - ~~`P2`：`feature_graph_ir.py` `TOOL_MAPPING` 冗余/映射一致性收口~~ -> 已将 `REVOLVE_BOSS`/`MIRROR` 对齐为 `solidworks_revolve`/`solidworks_mirror_feature`。
   - ~~`P2`：`lib/index.js` `CORE_EAGER_TOOLS` 冗余工具名清理~~ -> 已替换为真实元工具 `solidworks_confirm`/`solidworks_setup_runtime`。
   - ~~`P2`：`scripts/generate_mcp_config.js` 空数组配置字段兜底优化~~ -> 已在 `generate_mcp_config.js` 与 `doctor.js` 同步修复空数组 `[]` 退化。

## 5. v0.8.0-MC2 关键改动指针

1. **M1（SPADA 确定性几何 TDD 验收器 `CADSpecVerifier` + 断言驱动自愈）**：
   - `cad_graph_executor.py`：`COMPLETED` 指标采集增加 `solid_body_count`（仅 `isinstance(raw_bodies, (list, tuple))` 写入，防 `MagicMock` 误计数）。
   - `sw_self_heal.py`：新增 `verify_cad_spec` / `CADSpecVerifier`；`SelfHealingCadLoop.run_with_healing` 回填结构化失败断言码与消息；`execute_graph_with_self_healing` 新增 `verification_spec`、消除假绿体积 `1.0`、中间失败轮次传 `output_part_path=None` 防脏盘；`default_graph_adjust_fn` 支持 `VOLUME_BELOW_MIN`/`VOLUME_ABOVE_MAX`。
   - `server.py`：`FeatureGraphExecuteInput` 新增 `verification_spec`，`self_heal=False` 未通过时标 `status="verification_failed"`。
2. **M2（装配体级 IR 引擎 `AssemblyGraphIR` + `AssemblyGraphExecutor`）**：
   - `sw_assembly.py`：下沉 `set_component_fixed`、改进 `add_mate5_checked` 过滤 `MateGroup` 容器、新增实体映射配合 `add_mate_by_component_entities`。
   - `feature_graph_ir.py` & `cad_graph_executor.py`：新增 `AssemblyComponentSpec`/`AssemblyMateSpec`/`AssemblyGraphIR` 与 `AssemblyGraphExecutor`（受控 `_asm_parts/` 内联落盘、单件 `close_on_finish=True` 预算控制、零干涉与 SPADA 验收、严格三步回滚顺序绝不删外部 `part_path`）。
   - `path_security.py`、`lib/policy.js`、`server.py`：双层沙箱空串堵洞（`part_path`/`save_path`/`output_assembly_path`），新增 HIGH 级工具 `solidworks_execute_assembly_graph`（88→89 MCP / 91→92 声明工具）。
3. **M3（`sw_backend.py` 纯 `ctypes` Win32 Overlapped I/O 超时加固）**：
   - `CSharpPipeBackend` 替换阻塞式 `open()`/`readline()` 为纯 `ctypes` Overlapped I/O，超时触发 `CancelIoEx` + `CloseHandle` 零线程泄漏，分块读上限 16MB，暴露 `timeout_ms` 与 `last_error`。
4. **M4（MC-1 7 项 P1/P2 清零 + 全仓 `89 / 92` 同步）**：
   - 完成上述 7 项 P1/P2 及 `doctor.js` 空数组修复，全仓代码/测试/中英文文档对齐为 `89` MCP 工具（`26 read / 35 write / 28 high`）+ `3` 元工具 = `92` 声明工具。
5. **MC-2 Diff 复盘 P0 定点修复（2/2 清零）**：
   - `P0-1`：`sw_backend.py:_wait_overlapped` 在 `WAIT_TIMEOUT` 及非 `WAIT_OBJECT_0` 分支调用 `CancelIoEx` 后，无论其返回 `True`/`False` 均同步阻塞调用 `GetOverlappedResult(h_pipe, ctypes.byref(ov), ctypes.byref(transferred), True)` 等待内核归还 IRP，根除释放 `ov`/缓冲区/`h_ev` 触发的 Use-After-Free（UAF）。
   - `P0-2`：`sw_backend.py` 新增 `_is_invalid_handle(handle, invalid_handle_val)` 统一拦截 `None`/`0`/`-1`/`ctypes.c_void_p(-1).value`/`0xFFFFFFFFFFFFFFFF`，替换 `CreateFileW` 与 `CreateEventW` 句柄校验；并在 `tests/v08_mc2_test.py` 补齐 `sizeof(_OVERLAPPED) == 32`、IRP 同步回收顺序断言、`-1` 句柄拦截断言与真实 Win32 `CreateNamedPipeW` 超时集成单测。

## 6. v0.8.1 无人值守适配与高危热修关键改动指针（`feat/v0.8.1`）

1. **M1（受控沙箱免批模式 `autoApproveHighInAllowedRoots`）**：
   - `lib/policy.js` & `lib/index.js` & `AGENTS.md`：新增默认 `false` 的 `autoApproveHighInAllowedRoots` 布尔配置、冻结集合 `AUTO_APPROVE_NEVER_TOOLS` / `AUTO_APPROVE_PATHLESS_ALLOWED_TOOLS`、6 项硬约束免批判定，并在 `makeExecutor()` 中写入独立 `event: 'auto_approved_in_allowed_roots'` / `channel: 'policy-auto-approve'` 审计事件，不改动 `approvalMode = 'balanced'`。
2. **M2（关窗 `sw_app` 兜底、防二次 `CloseDoc` 与 `SaveAs3` 改名后实时标题）**：
   - `cad_graph_executor.py` 连接成功后记录 `self._last_sw_app = sw`；`sw_self_heal.py` 新增 `_resolve_sw_app` / `_resolve_doc_title_for_close`，回滚关窗后标记 `rollback_occurred=True` 防二次关窗，并在 `finally` 优先读取实时 `GetTitle()`（严格校验非空 `str`）；`server.py` 同步补齐 `_rollback_failed_round` 标记与 `finally` 实时标题逻辑。
3. **M3（非 ASCII 路径 Fail-Fast、`overwrite_existing` 契约修复与防回滚误删已有文件）**：
   - `AssemblyGraphExecutor.execute` 在建模前完成 `output_assembly_path` 覆写拦截与全路径纯 ASCII 预检（`NON_ASCII_PATH_UNSUPPORTED`），`sw_assembly.add_component` 失败诊断同步附加非 ASCII 提示；`server.py:AssemblyGraphExecuteInput.overwrite_existing` 改为 `Optional[bool] = None` 以尊重 IR 声明；`CADGraphExecutor` 在 `created_doc=True` 且 `output_part_path` 已存在时向 `task_ctx.register_document` 传入 `path=""` 彻底防止失败回滚误删磁盘原文件；`apply_component_transform_x` 返回 `False` 时显式抛 `RuntimeError`。
4. **M4（`sw_review.py` 三重假绿修复与 `case1_bracket_flat.dxf` 二进制等长脱敏）**：
   - `sw_review.py` 补齐零件 `envelope is None` 触发 `empty_model_envelope` 失败；`sw_self_heal.py` 与 `server.py` 改为读取 `report["evaluation"]["status"]` 不再假绿；`docs/live-proof/case1_bracket_flat.dxf` 完成 6 字节纯 ASCII 等长脱敏（保持 `20827` 字节），同步更新 `manifest.json` SHA-256 并在 `run_live_proof.py` 新增 `_sanitize_dxf_file`。
5. **回归测试**：`tests/policy.test.js` 新增 M1 六项约束矩阵及 P1-1/P1-2 边界测试，`tests/host.test.js` 新增宿主免批端到端测试，新增 `tests/v081_hotfix_test.py`（18 项用例，含 Batch 1 5 项 TDD 回归）覆盖 M2/M3/M4 与 Batch 1。

## 5. v0.8.1 Batch 1（5 条 P0 断点 + 4 条假绿清零）

- **P0-4**：`sw_connect.py` 新增统一实证关窗助手 `close_document_verified`，收拢全仓关窗调用并写入 `diagnostics["close_verified"]`，装配体改用实时 `asm_model` 关窗消除 `SaveAs3` 改名漏关。
- **P0-3**：`sw_connect.py:new_document` 在触发 `SW_DOCUMENT_BUDGET` 前自动安全回收“自有 + 已落盘 + 非脏 + 非活动”文档。
- **P0-1**：`sw_assembly.add_component` 新增 `raise_on_failure=False` 与 `activate=True` 回退；`AssemblyGraphExecutor` 改为先建装配体、内联件保持打开→激活装配体→插入→立即关闭流水线（峰值 `<= 2`）。
- **P0-5**：`server.py:_active_model_required` 实时读取 `ActiveDoc` 并经 `GetDocuments()` 回证防快照漂移；`solidworks_list_edges` 与 `solidworks_extract_brep_graph` 返回 `document: {title, path}`。
- **P0-2**：`cad_graph_executor.py` 新增 `_extract_component_envelope_mm` 回填装配体组件 `envelope_in_asm_mm`。
- **4 条假绿清零**：`sw_review.inspect_bmp_preview` 拦截全黑图与低采样值；`sw_self_heal.verify_cad_spec` 拒绝空规范/未知键/零断言；`CADGraphExecutor` 在 `save_document` 返回 `False` 时不回填 `saved_file_path`；`sw_review.py` 修复 `empty_model_envelope` 与 `evaluation.status` 判定。

## 6. R3 真机验收与 `v0.8.2` 待办（SolidWorks 2026 SP4.1 + DSH `0.3.0-rc.1`）

- **R3 实机结果（6/7 通过）**：`R3-1`（旋转件平移与 `inline_close_warnings` 归零）、`R3-3`（空 `verification_spec={}` 拦死）、`R3-4`（视觉评审不假红）、`R3-5`（`list_edges` 边长/孔径恢复，带保留）、`R3-6`（2D 工程图 PDF 与零 `DEF-SEC-01`）、`R3-7`（受控无人值守免批与零 `SW_DOCUMENT_BUDGET`）全部通过；`R3-2`（自愈真成功）未闭环。
- **`v0.8.2` 离线三连施工已收口（`feat/v0.8.2`）**：
  1. **MC-1**：多分隔符（`.` / `/` / `:`）命名空间护栏、四步幂等优雅排空卸载（含待批中止与 `setup.js` 跟踪清理）、DSH `0.3.0-rc.5` `ctx.attachments.saveImages + WeakMap + ToolDefinition.projectContent` 真实多模态图像通道（无 `attachments` 时严格降级纯文本）、`server.py` `stdout_lock` + `CapacityLimiter(1)` 零竞态串行化与 `DSH_CONTROL_NONCE` 鉴权 `host.updateAllowedRoots` 零重启热更新、`workingDirectory.host?()` 远端宿主 Fail-Closed、`businessOutcome()` 识别 `healed`/`warn`/`review_required`；
  2. **MC-2**：`sw_self_heal.py` 收紧无 spec 时 `geom_ok` 防坍缩/报错假绿并改为局部修饰特征（圆角/倒角/孔/切除）优先收敛、`sw_brep.py` + `sw_edge_select.py` 双文件修复 `PlaneParams[0:3]` + `FaceInSurfaceSense()`、闭合圆边 `None` 顶点守卫与 `CircleParams` 圆心回填、`describe_convexity` 改用微分几何 $s = (\mathbf{n}_0 \times \mathbf{t}_0) \cdot \mathbf{n}_1$（彻底删除 `GetBox()` 兜底）、2D 工程图缺 `PyMuPDF` 且 PDF 已落盘时降级为 `warn`、`sw_delivery.py` BOM 空白属性 `.strip()` 回退文件名；
  3. **MC-3**：`sw_review.py` + `server.py` 新增 2×2 四视图 PNG 角标拼图与四阶 `<= 256 KB` 自适应压缩（缺 Pillow 优雅降级）并清除 `sw_review.py:561` 硬编码 `GetActiveObject`、`sw_process.py` + `sw_connect.py` 实现 Win32 `EnumWindows` Z-Order 排序与 ROT Moniker `!SolidWorks_PID_<pid>` 真多实例绑定、`sw_connect.py` + `server.py` 接入只读 Z-up/Y-up 坐标系与 `MMGS` 单位制检测及模板最新年份公制优先排序；
  4. **步骤 5 审计清零（2 P0 + 5 P1 + 3 P2）**：`lib/index.js` 修复 `projectContent` 对无图/报错结果返回 `undefined` 防抹空、`isRemoteHostInfo` 适配真实 DSH `{ id, cwd }` 远端契约（Fail-Closed）、多模态能力探测 `llm.resolveModelInfo().inputModalities`（纯文本模型跳过 `saveImages`）、`cleanup()` 超时与 `startClientWithRoots`/`setup` 并发防孤儿进程泄露、空 `effectiveRoots` 不覆盖共享活跃子进程白名单；`path_security.py` 拒绝空 `roots: []` 并新增单锁原子快照 `read_runtime_roots_snapshot()`；`sw_self_heal.py` 联合 `boss_depths_mm` 与草图跨度防误杀正常细长件/薄板并在 `adjustment_applied=False` 时提前 `break`；`sw_connect.py` 按 `SolidWorks.Interop.swconst.dll` 反射权威值修正 `swUnitSystem=263`/`swUnitsLinear=47` 与 `swUnitSystem_e`/`swLengthUnit_e`；`sw_brep.py` 移除危险 `PlaneParams[3:6]` 回退。
  5. **R4-HELL A 层 12 项缺陷定点清零（DEF-01 ~ DEF-12）**：
     - `DEF-01/02/10`：`server.py` 非自愈 `verification_failed` 强制回收新建未保存草稿；`sw_connect.py:new_document` 两级严格自有文档预算回收（Tier 1 干净已落盘 -> Tier 2 未保存草稿与 `allowedRoots` 标脏件，绝不触碰外部文档与活动文档）；`lib/policy.js` 与 `path_security.py` 双层免误报物理单位文本（如 `"2700 kg/m3"`），`solidworks_create_configuration`/`solidworks_set_custom_properties` 受控纳入 `AUTO_APPROVE_PATHLESS_ALLOWED_TOOLS` 且 Python 侧 `save=True` 二次校验所有权与 `DSH_ALLOWED_ROOTS`（`solidworks_close_documents` 仍严锁 `AUTO_APPROVE_NEVER_TOOLS`）；
     - `DEF-03`：`sw_manufacturing.py:sheet_metal_edge_flange` 删除 14 参分支，严格按 13 参真实 COM 签名调用 `InsertSheetMetalEdgeFlange2` 并经 `CreateCustomBendAllowance()` 注入 `Type=2`/`KFactor=0.5`；
     - `DEF-04`：`server.py:solidworks_document_units` 修正 `263/47/49/51` 与 `rad=3`/`mil=9`/`in_micro=10`，改用文档级 `model.Extension.Get/SetUserPreferenceInteger(pref, 0)` 且写入前先切 `swUnitSystem_Custom (4)`；
     - `DEF-05`：`sw_self_heal.py` 新增零 COM `validate_verification_spec`，在 `server.py` 与 `execute_graph_with_self_healing` 入口第一时间 Fail-Fast 拦截非法规范；
     - `DEF-06/12`：`dimension_manager.py` 修改前扫描 `EquationMgr` 拦停 `EQUATION_LOCKED`，重建后回读偏差 `> 1e-3 mm` 报 `DIMENSION_NOOP_REVERTED`；`inspect_dimension_impact` 剥离 `@Part.Part` 后缀精准命中 `owner_feature`；
     - `DEF-07/08`：`sw_edge_select.py` 修复直边 `direction = _normalize(cp[3:6] - cp[0:3])` 与中点回填；`_faces_topologically_same` 移除不存在的 `ext.IsSame`，按 `is` -> `IFace2.IsSame` -> `GetPersistReference3`/`IsSamePersistentID` -> `GetFaceId() > 0` 判同并兼容裸 `PyIDispatch`；
     - `DEF-09`：`sw_native_wire.py` 默认禁用 PS 桥接时 `import` 自动走纯 COM `open_document`（`LoadFile4`）+ `save_document`；
     - `DEF-11`：`cad_graph_executor.py` `CHAMFER` 支持 `distance_mm`、`HOLE_WIZARD` 遍历全部 `positions`、`sw_brep.py:select_edge_by_semantics` 透传 `diameter_tolerance_mm`、`sw_self_heal.py` `shell` 自愈改为缩减壁厚（`× 0.75`，下限 `0.5 mm`）。
  6. **步骤 5 复盘 6 项定点清零（P0-01 + P1-01~03 + P2-06/07）**：
     - `P0-01`：`package.json` `"files"` 追加 `"!docs/plans/**"`、`.npmignore` 追加 `docs/plans/`，`tests/package.test.js` 新增 `npm pack --dry-run --json` 防回归守卫；
     - `P1-01`：`server.py` `solidworks_create_configuration` / `solidworks_set_custom_properties` 全分支前置 `is_document_owned`，且 `save=True` 于修改内存前强制校验 `bool(active_path)` 与 `validate_path_against_allowed_roots`；
     - `P1-02`：`server.py:solidworks_document_units` 全面经 `get_com_member` 路由 `Extension` 与偏好读写，校验 `SetUserPreferenceInteger` 显式 `False` 及 `units_after` 回读一致性，未生效时返回 `UNIT_UPDATE_NOT_APPLIED`；
     - `P1-03`：`sw_manufacturing.py:sheet_metal_edge_flange` 经 `get_com_member` 取 `ICustomBendAllowance` 并对裸 `PyIDispatch` 尝试 `win32com.client.Dispatch` 包装，移除异常吞噬并回读校验 `Type == 2`，失败即抛 `RuntimeError`；
     - `P2-06`：`sw_connect.py:open_document` 为 `LoadFile4` 补齐 `(model, errors)` 元组解包，`sw_native_wire.py:_import_step_via_com` 在 `save_document` 失败或抛异常时调用 `close_document(..., force_discard=True)` 回收草稿；
     - `P2-07`：`sw_edge_select.py:describe_edge` 入口及顶点/曲线读出统一经 `_wrap_com_object` 包装裸 `PyIDispatch`。
  7. **B-0 冷启动模态弹窗 5–10s 快败检测**：
     - `sw_process.py` 新增 64 位安全只读 Win32 探测函数 `detect_blocking_modal_dialogs(target_pids=None)`，精准识别归属 `SLDWORKS.exe`/子进程（如 `swlmwiz.exe`）的 `#32770` 带标题模态框与明确阻断关键词对话框，并基于 `IsWindowVisible`、`IsWindowEnabled`、`WS_CAPTION` 与 `Afx:` 主框架类排斥规则严防误杀启动 Splash 画面与常规应用窗口；
     - `sw_connect.py` 新增 `_BlockingModalTracker` 与 `_dispatch_with_modal_guard`，在冷启动 `Dispatch`、已有实例附着轮询与 `_wait_until_ready` 中持续监测阻塞弹窗，连续超过阈值（默认 `modal_fast_fail_grace_s=6.0`，支持参数与 `DSH_SW_MODAL_FAST_FAIL_GRACE_S` 覆盖）即快败抛出 `SolidWorksConnectionError("SW_BLOCKING_MODAL_DIALOG", "launch", ..., diagnostics=...)`（不误杀弹窗进程、彻底告别 140s 盲等），并在 `server.py:_tool_error` 中以 `status="blocked"` 输出完整诊断载荷。
  8. **B-5B-2 清零 B-2 遗留 P1-7（离线全绿 RC，待合规正版环境终验）**：
     - `sw_connect.py` 新增 `_release_marshal_stream` 与 `_close_desktop_handle`：用 `threading.Lock()` 保护 `state["aborted"]` 与 `state["stream"]` 读写交接（主线程放弃等待时在持锁下置 `aborted=True` 并单方接管释放已封送流；守护线程 `Dispatch` 完成后先持锁核验 `aborted` 跳过封送，若封送在途被放弃则在 `CoUninitialize()` 前主动调用 `CoGetInterfaceAndReleaseStream` 消费释放 `IStream`），彻底消除 TOCTOU 竞态与悬空 COM stub 泄漏；
     - `_unmarshal_or_return_com_object` 仅在 `raw_obj is not None` 时降级返回 `raw_obj`，`raw_obj is None` 且反封送/包装失败时明确重抛异常绝不吞错返回 `None`；
     - `_dispatch_with_modal_guard` 对 `OpenDesktop` 返回的 `hdesk` 严格包裹 `try / finally` 调用 `CloseDesktop`（优先 `PyHDESK.CloseDesktop()`，兼容 `win32service.CloseDesktop` 与 64 位安全 `user32.CloseDesktop`）。
