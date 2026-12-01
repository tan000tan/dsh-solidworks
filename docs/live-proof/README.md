# SolidWorks 2026 SP4.1 Live Proof

[中文](./README.zh.md)

Reproducible, real-hardware CAD outputs generated on **SolidWorks 2026 SP4.1** via `docs/live-proof/run_live_proof.py`.

## Industrial Cases & Measured Results

| Case | Description | Key Metrics | Artifacts |
| :--- | :--- | :--- | :--- |
| **D1** | Sheet Metal Bracket (Base Flange + Extrude Cut + M6 Counterbore Hole Wizard) | Volume: `28575.7217 mm³`, Elapsed: `33.74 s` | [case1_bracket_iso.png](./case1_bracket_iso.png) (`198,883 B`), [case1_bracket_flat.dxf](./case1_bracket_flat.dxf) (`20,827 B`), [case1_trace.json](./case1_trace.json) |
| **D2** | 3-Part Shaft Assembly (Flange Base + Revolved Shaft + Swept Guide + 2D Drawing) | Assembly Volume: `49392.542 mm³`, Interferences: `0`, Elapsed: `26.66 s` | [case2_assembly_iso.png](./case2_assembly_iso.png) (`267,150 B`), [case2_assembly_bom.csv](./case2_assembly_bom.csv) (`117 B`), [case2_drawing.pdf](./case2_drawing.pdf) (`50,132 B`), [case2_trace.json](./case2_trace.json) |

### D1: Sheet Metal Bracket
![Sheet Metal Bracket](./case1_bracket_iso.png)

### D2: Multi-Part Shaft Assembly
![Multi-Part Shaft Assembly](./case2_assembly_iso.png)

## One-Command Reproduction

```powershell
$env:PYTHONDONTWRITEBYTECODE="1"
python -B docs/live-proof/run_live_proof.py
```

All artifact hashes and sizes are recorded in [manifest.json](./manifest.json).
