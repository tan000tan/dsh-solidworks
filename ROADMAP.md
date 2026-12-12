# ROADMAP.md — 通往 v0.7.0 的三微循环里程碑（唯一真相清单）

> 本文件替代早期碎片化规划，作为 `v0.7.0` 研发与验收的唯一路线图真相源。

## 里程碑总览

| 微循环 | 主题 | 核心交付 | 验收门槛 | 状态 |
| :--- | :--- | :--- | :--- | :--- |
| **MC-1** | SOP 基线立规 + 底座安全网真接线 + 历史契约拆弹 | 根目录 7 份 SOP；`sw_guard.py` 死锁修复与原子保护；STEP AP214/连接恢复/健康探针真接线；`CSharpPipeBackend` 路由与口径纠偏；`doctor.js` 与注册表测试拆弹 | 4 项离线门禁 100% 通过（零 SKIP）；`vendor/`=205 文件；`SLDWORKS_PROCS=0`；零禁止清单触碰；单原子本地提交 | 已完成（`abe66a0`） |
| **MC-2** | 拓扑/符号 DFM/自愈接线与实机闭环 | 接线 `sw_brep.py`、`sw_symbolic_dfm.py`、`sw_self_heal.py`、`templates/industrial_templates.json`；新增 4 MCP 工具（87/90）；清零 MC-1 P1/P2 瑕疵 | 4 项离线门禁 100% 通过（零 SKIP）+ `vendor/`=205；待 Diff 复盘与实机回归 | 已完成（待复盘） |
| **MC-3** | 全量回归封版与发布准备 | 完整 `v0.7.0` 文档双语对齐（`README*`、`CHANGELOG.md`、`docs/verification*`、`FEATURE_MATRIX*`）、版本号升级、npm tarball 打包验证与发布前最终审计 | 全量离线门禁 + 实机 Live Proof + npm pack 零缺陷，获批后合并 `main` 并发布 | 待启动 |
