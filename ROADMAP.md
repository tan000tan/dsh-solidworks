# ROADMAP.md — 通往 v0.7.0 的三微循环里程碑（唯一真相清单）

> 本文件替代早期碎片化规划，作为 `v0.7.0` 研发与验收的唯一路线图真相源。

## 里程碑总览

| 微循环 | 主题 | 核心交付 | 验收门槛 | 状态 |
| :--- | :--- | :--- | :--- | :--- |
| **MC-1** | SOP 基线立规 + 底座安全网真接线 + 历史契约拆弹 | 根目录 7 份 SOP；`sw_guard.py` 死锁修复与原子保护；STEP AP214/连接恢复/健康探针真接线；`CSharpPipeBackend` 路由与口径纠偏；`doctor.js` 与注册表测试拆弹 | 4 项离线门禁 100% 通过（零 SKIP）；`vendor/`=205 文件；`SLDWORKS_PROCS=0`；零禁止清单触碰；单原子本地提交 | 已完成（`abe66a0`） |
| **MC-2** | 拓扑/符号 DFM/自愈接线与实机闭环 | 接线 `sw_brep.py`、`sw_symbolic_dfm.py`、`sw_self_heal.py`、`templates/industrial_templates.json`；新增 4 MCP 工具（87/90）；清零 MC-1 P1/P2 与 4 项 P0 阻断 | 4 项离线门禁 100% 通过（零 SKIP）+ `vendor/`=205 | 已完成（`f02297f` / `6dcbd7c`） |
| **MC-3** | SolidWorks 2026 SP4.1 实机旗舰全链路验证、Live Proof 沉淀与 v0.7.0 封版发布 | 实机验证 5 套工业模板/B-Rep/STEP/EquationMgr/自愈视觉闭环；实机 COM 兼容修复；沉淀 `docs/live-proof/` D3 硬资产；升级 `0.7.0` 封版、发布 GitHub Release `v0.7.0` 并提交 DSH 市场 PR | 全量 4 道门禁通过 + 实机 Live Proof + `vendor/`=205 + `SLDWORKS_PROCS=0` + 零路径泄露 | 已完成（v0.7.0 封版发布） |
