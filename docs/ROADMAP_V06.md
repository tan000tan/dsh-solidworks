# dsh-solidworks v0.6.0 架构蓝图：拓扑感知与自治式 CAD 智能体

> 分支：`feat/v0.6.0-leapfrog`（基于 `main` / `v0.5.0`）

## 全局定位
融合 `danielproxd2/solidworks-mcp`、`soheil-mp/solidworks-mcp`、`haunchen/solidworks-mcp`、`Hiram31/CADialogue` 与前沿研究（`BrepCoder`、`CRAFT`、`ExpConCAD`、`RA-CAD`、`CADCodeVerify`），将 `dsh-solidworks` 升级为**“拓扑感知、符号驱动、视觉与几何双闭环自愈”的自治式 CAD 工程智能体**。

## 五阶段演进路线

1. **阶段 1（底座革命）**：
   - C# `.NET 8.0` 独立进程早绑定 Named Pipe 代理（Early-Bound Named Pipe Proxy，`native/SwFastPathAddin/` + `\\.\pipe\dsh_sw_fastpath`，区别于进程内 `sw_addin_host.py`）与 `CSharpPipeBackend`（无缝回退 `LocalComBackend`）；
   - `SystemOptionGuard` 事务级系统设置崩溃恢复（`.dsh-sw-guard.json`）；
   - 单 STA 线程队列序列化与 `SessionHealthMonitor` 长会话健康探针。
2. **阶段 2（拓扑感知）**：
   - `solidworks_extract_brep_graph` 面-边邻接拓扑图提取；
   - 几何语义选边/选面（零索引盲猜）；
   - 导入 STEP 实体特征识别。
3. **阶段 3（符号编译与预检）**：
   - 符号化 `FeatureGraph IR 2.0`（接入 SolidWorks `EquationMgr` 全局变量联动）；
   - 执行前空间约束与 DFM 静态预检器。
4. **阶段 4（自治自愈与模板库）**：
   - 多视角渲染 + 几何奖励断言 + 3 轮自动回滚自愈闭环；
   - 5 个高复用参数化工业零件模板库。
5. **阶段 5（跨代旗舰 Live Proof 与封版）**：
   - 完整机电装配总成一键生成、全局参数联动修改、故障自动自愈演示与工程图/DXF/BOM 全输出；
   - 全量回归通过后统一封版。
