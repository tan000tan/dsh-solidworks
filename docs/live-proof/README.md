# SolidWorks 2026 SP4.1 Live Proof

[中文](./README.zh.md)

Reproducible, real-hardware CAD outputs generated on **SolidWorks 2026 SP4.1** via `docs/live-proof/run_live_proof.py`.

## Industrial Cases & Measured Results

| Case | Description | Key Metrics | Artifacts |
| :--- | :--- | :--- | :--- |
| **D1** | Sheet Metal Bracket (Base Flange + Extrude Cut + M6 Counterbore Hole Wizard) | Volume: `28575.7217 mm³`, Elapsed: `33.74 s` | [case1_bracket_iso.png](./case1_bracket_iso.png) (`198,883 B`), [case1_bracket_flat.dxf](./case1_bracket_flat.dxf) (`20,827 B`), [case1_trace.json](./case1_trace.json) |
| **D2** | 3-Part Shaft Assembly (Flange Base + Revolved Shaft + Swept Guide + 2D Drawing) | Assembly Volume: `49392.542 mm³`, Interferences: `0`, Elapsed: `26.66 s` | [case2_assembly_iso.png](./case2_assembly_iso.png) (`267,150 B`), [case2_assembly_bom.csv](./case2_assembly_bom.csv) (`117 B`), [case2_drawing.pdf](./case2_drawing.pdf) (`50,132 B`), [case2_trace.json](./case2_trace.json) |
| **D3** | v0.7.0 MC-3 Flagship Suite (`l_mounting_bracket` + `flange_bearing_housing` B-Rep/STEP recognition + `EquationMgr` overwrite + `solidworks_execute_feature_graph` DFM/self-heal/visual loop) | L-Bracket: `21250.0 mm³`, Flange: `64795.3485 mm³`, B-Rep Ambiguous Adjacency: `0`, Equations: `4`, Loop: `ok`, Elapsed: `122.86 s` | [case3_l_bracket_iso.png](./case3_l_bracket_iso.png) (`209,006 B`), [case3_flange.step](./case3_flange.step) (`17,071 B`), [case3_trace.json](./case3_trace.json) |
| **D4** | v0.8.0 MC-3 Flagship Suite (Composite Sketch + `draft`/`shell`/`revolve_cut` + SPADA `verification_spec` + `AssemblyGraphExecutor` 2 Inline Parts + Concentric/Coincident Mates + Lock-Free Window Context) | Part: `35448.8756 mm³` (`83.14 × 63.14 × 30.0 mm`, SPADA `passed=true`), Assembly: `35626.6032 mm³` (`0` interferences, `2` mates), `cua_ready=true`, Elapsed: `35.67 s` | [case4_complex_part_iso.png](./case4_complex_part_iso.png) (`213,707 B`), [case4_complex_part.step](./case4_complex_part.step) (`57,666 B`), [case4_assembly_iso.png](./case4_assembly_iso.png) (`227,919 B`), [case4_trace.json](./case4_trace.json) |

### D1: Sheet Metal Bracket
![Sheet Metal Bracket](./case1_bracket_iso.png)

### D2: Multi-Part Shaft Assembly
![Multi-Part Shaft Assembly](./case2_assembly_iso.png)

### D3: v0.7.0 MC-3 L-Mounting Bracket (Symbolic IR + Equations + Visual/Self-Heal Loop)
![L-Mounting Bracket](./case3_l_bracket_iso.png)

### D4: v0.8.0 MC-3 Complex Part (Draft + Shell + Revolve Cut + SPADA) & Assembly Graph IR
| Complex Housing Part | Inline Bushing & Pin Assembly |
| :---: | :---: |
| ![Complex Housing Part](./case4_complex_part_iso.png) | ![Inline Bushing & Pin Assembly](./case4_assembly_iso.png) |

## One-Command Reproduction

```powershell
$env:PYTHONDONTWRITEBYTECODE="1"
python -B docs/live-proof/run_live_proof.py
```

All artifact hashes and sizes are recorded in [manifest.json](./manifest.json).
