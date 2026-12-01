# SolidWorks 2026 SP4.1 实机 Live Proof 硬资产

[English](./README.md)

本目录沉淀了在 **SolidWorks 2026 SP4.1** 实机上通过 `docs/live-proof/run_live_proof.py` 一键生成的 2 套工业级成品、脱敏完整 trace、3D 实机渲染截图与导出图纸。

## 工业成品与实测指标

| 案例 | 工艺与特征链路 | 实测关键指标 | 产出硬资产 |
| :--- | :--- | :--- | :--- |
| **D1** | 钣金安装支架（基体法兰 + 减重槽拉伸切除 + ISO M6 沉头孔） | 体积 `28575.7217 mm³`，耗时 `33.74 s` | [case1_bracket_iso.png](./case1_bracket_iso.png)（`198,883 B`）、[case1_bracket_flat.dxf](./case1_bracket_flat.dxf)（`20,827 B`）、[case1_trace.json](./case1_trace.json) |
| **D2** | 多零件轴系装配体（法兰底座 + 回转阶梯轴 + 扫掠导流管 + 干涉检查 + 2D 工程图） | 总体积 `49392.542 mm³`，干涉数 `0`，耗时 `26.66 s` | [case2_assembly_iso.png](./case2_assembly_iso.png)（`267,150 B`）、[case2_assembly_bom.csv](./case2_assembly_bom.csv)（`117 B`）、[case2_drawing.pdf](./case2_drawing.pdf)（`50,132 B`）、[case2_trace.json](./case2_trace.json) |

### D1：钣金安装支架实机 3D 截图
![钣金安装支架](./case1_bracket_iso.png)

### D2：多零件轴系装配体实机 3D 截图
![多零件轴系装配体](./case2_assembly_iso.png)

## 一键复现命令

```powershell
$env:PYTHONDONTWRITEBYTECODE="1"
python -B docs/live-proof/run_live_proof.py
```

所有产物的字节数与 SHA-256 校验值见 [manifest.json](./manifest.json)。
