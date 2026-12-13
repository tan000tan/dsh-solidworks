# SolidWorks 2026 SP4.1 实机 Live Proof 硬资产

[English](./README.md)

本目录沉淀了在 **SolidWorks 2026 SP4.1** 实机上通过 `docs/live-proof/run_live_proof.py` 一键生成的 4 套成品与全链路证据、脱敏完整 trace、3D 实机渲染截图与导出图纸/中性模型。

## 成品与实测指标

| 案例 | 工艺与特征链路 | 实测关键指标 | 产出硬资产 |
| :--- | :--- | :--- | :--- |
| **D1** | 钣金安装支架（基体法兰 + 减重槽拉伸切除 + ISO M6 沉头孔） | 体积 `28575.7217 mm³`，耗时 `33.74 s` | [case1_bracket_iso.png](./case1_bracket_iso.png)（`198,883 B`）、[case1_bracket_flat.dxf](./case1_bracket_flat.dxf)（`20,827 B`）、[case1_trace.json](./case1_trace.json) |
| **D2** | 多零件轴系装配体（法兰底座 + 回转阶梯轴 + 扫掠导流管 + 干涉检查 + 2D 工程图） | 总体积 `49392.542 mm³`，干涉数 `0`，耗时 `26.66 s` | [case2_assembly_iso.png](./case2_assembly_iso.png)（`267,150 B`）、[case2_assembly_bom.csv](./case2_assembly_bom.csv)（`117 B`）、[case2_drawing.pdf](./case2_drawing.pdf)（`50,132 B`）、[case2_trace.json](./case2_trace.json) |
| **D3** | v0.7.0 MC-3 旗舰全链路（L 型安装支架工业模板 + 法兰轴承座 B-Rep/STEP 识别 + `EquationMgr` 全局变量联动更新 + `solidworks_execute_feature_graph` DFM/自愈/视觉闭环） | L 型支架 `21250.0 mm³`，法兰座 `64795.3485 mm³`，B-Rep 歧义邻接 `0`，最终方程数 `4`，闭环状态 `ok`，耗时 `122.86 s` | [case3_l_bracket_iso.png](./case3_l_bracket_iso.png)（`209,006 B`）、[case3_flange.step](./case3_flange.step)（`17,071 B`）、[case3_trace.json](./case3_trace.json) |
| **D4** | v0.8.0 MC-3 旗舰实机大考（复合草图 + `draft`/`shell`/`revolve_cut` + SPADA `verification_spec` + `AssemblyGraphExecutor` 双内联零件同心/重合配合 + 无锁窗口上下文） | 复杂零件 `35448.8756 mm³`（`83.14 × 63.14 × 30.0 mm`，SPADA `passed=true`），装配体 `35626.6032 mm³`（`0` 干涉、`2` 配合），`cua_ready=true`，耗时 `35.67 s` | [case4_complex_part_iso.png](./case4_complex_part_iso.png)（`213,707 B`）、[case4_complex_part.step](./case4_complex_part.step)（`57,666 B`）、[case4_assembly_iso.png](./case4_assembly_iso.png)（`227,919 B`）、[case4_trace.json](./case4_trace.json) |

### D1：钣金安装支架实机 3D 截图
![钣金安装支架](./case1_bracket_iso.png)

### D2：多零件轴系装配体实机 3D 截图
![多零件轴系装配体](./case2_assembly_iso.png)

### D3：v0.7.0 MC-3 L 型安装支架实机 3D 截图（符号化 IR + 方程式联动 + 自愈视觉闭环）
![L 型安装支架](./case3_l_bracket_iso.png)

### D4：v0.8.0 MC-3 复杂零件（拔模 + 抽壳 + 旋转切除 + SPADA）与装配体 IR 实机 3D 截图
| 复杂腔体零件 | 内联衬套与销轴装配体 |
| :---: | :---: |
| ![复杂腔体零件](./case4_complex_part_iso.png) | ![内联衬套与销轴装配体](./case4_assembly_iso.png) |

## 一键复现命令

```powershell
$env:PYTHONDONTWRITEBYTECODE="1"
python -B docs/live-proof/run_live_proof.py
```

所有产物的字节数与 SHA-256 校验值见 [manifest.json](./manifest.json)。
