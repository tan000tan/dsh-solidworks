# ROADMAP.md — 通往 v0.8.0 的三微循环里程碑（唯一真相清单）

> 本文件替代早期碎片化规划，作为 `v0.7.0` 至 `v0.8.0` 研发与验收的唯一路线图真相源。

## 里程碑总览

| 微循环 | 主题 | 核心交付 | 验收门槛 | 状态 |
| :--- | :--- | :--- | :--- | :--- |
| **MC-1** | SOP 基线立规 + 底座安全网真接线 + 历史契约拆弹 | 根目录 7 份 SOP；`sw_guard.py` 死锁修复与原子保护；STEP AP214/连接恢复/健康探针真接线；`CSharpPipeBackend` 路由与口径纠偏；`doctor.js` 与注册表测试拆弹 | 4 项离线门禁 100% 通过（零 SKIP）；`vendor/`=205 文件；`SLDWORKS_PROCS=0`；零禁止清单触碰；单原子本地提交 | 已完成（`abe66a0`） |
| **MC-2** | 拓扑/符号 DFM/自愈接线与实机闭环 | 接线 `sw_brep.py`、`sw_symbolic_dfm.py`、`sw_self_heal.py`、`templates/industrial_templates.json`；新增 4 MCP 工具（87/90）；清零 MC-1 P1/P2 与 4 项 P0 阻断 | 4 项离线门禁 100% 通过（零 SKIP）+ `vendor/`=205 | 已完成（`f02297f` / `6dcbd7c`） |
| **MC-3** | SolidWorks 2026 SP4.1 实机旗舰全链路验证、Live Proof 沉淀与 v0.7.0 封版发布 | 实机验证 5 套工业模板/B-Rep/STEP/EquationMgr/自愈视觉闭环；实机 COM 兼容修复；沉淀 `docs/live-proof/` D3 硬资产；升级 `0.7.0` 封版、发布 GitHub Release `v0.7.0` 并提交 DSH 市场 PR | 全量 4 道门禁通过 + 实机 Live Proof + `vendor/`=205 + `SLDWORKS_PROCS=0` + 零路径泄露 | 已完成（v0.7.0 封版发布） |
| **v0.8.0-MC1** | 多图元复合草图 + 5 类高级特征 + DSH 0.3/CUA 窗口上下文 + 双层符号沙箱与 P1/P2 清零 | `SKETCH_2D` 复合图元/闭合折线/草图圆角；`REVOLVE_CUT`/`SHELL`/`MIRROR`/`DRAFT`/`COMBINE`；无锁零 COM `solidworks_get_window_context`（88/91 工具）；`deferNonCoreTools` 与 Codex TOML；双层符号安全沙箱与 `native/` 路径防泄露 | 4 项离线门禁 100% 通过（零 SKIP）+ `vendor/`=205 + `SLDWORKS_PROCS=0` + 零禁止清单触碰 | 已完成（`f23e9d0` / `2579b4f`） |
| **v0.8.0-MC2** | SPADA 确定性几何 TDD 验收闭环 + 装配体级 IR 引擎 + Win32 Overlapped 管道超时 + MC-1 7 项 P1/P2 清零 | `CADSpecVerifier`/`verify_cad_spec` 与防假绿自愈；`AssemblyGraphIR` & `AssemblyGraphExecutor`；新增 `solidworks_execute_assembly_graph`（89/92 工具）；`CSharpPipeBackend` Win32 Overlapped I/O 超时与 `CancelIoEx`；7 项 P1/P2 与 `doctor.js` 清零 | 4 项离线门禁 100% 通过（零 SKIP）+ `vendor/`=205 + `SLDWORKS_PROCS=0` + 零禁止清单触碰 | 已完成（`cf0cb74` / `68fc897`） |
| **v0.8.0-MC3** | MC-2 P1/P2 收口 + 纯内存上下文限流 + D4 实机大考 + 双语门面与 `v0.8.0` 封版 | 单轮 `defer_save`/`visual_review`/`close_on_finish` 时序与 `AssemblyGraphExecutor` 覆写/旋转/STA 修复；`max_inline_bytes` 限流与 `/no-prose` 提示段；SW 2026 SP4.1 D4 实机硬资产；双语 README 改版与 `v0.8.0` 发布 | 全量 4 道门禁通过 + D4 实机 Live Proof + `.tgz` 第 3 层验真 + `vendor/`=205 + `SLDWORKS_PROCS=0` + 零路径泄露 | 已完成（`v0.8.0` 封版发布） |
