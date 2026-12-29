# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.8.2] - 2026-12-29

COM stability, cold-launch resilience, security-boundary hardening, and DSH host-contract release keeping the **89 MCP tools + 3 host meta-tools** (92 declared tools: 26 read, 35 write, 28 high) contract unchanged.

### Added
- **Multimodal Preview, Host Contract & Multi-Instance Binding (MC-1 / MC-3)**:
  - Added DSH multimodal `attachments` / `projectContent` image forwarding, graceful drain handling, multi-separator path guard, and lock-safe `host.updateAllowedRoots` (`lib/index.js`, `lib/mcp.js`, `lib/policy.js`).
  - Added 2×2 composite PNG multimodal preview (`sw_review.py`), ROT Z-Order multi-instance SolidWorks binding (`sw_connect.py`, `sw_process.py`), and Z-up coordinate system detection (`sw_review.py`, `server.py`).
- **Cold-Launch Blocking Modal Fast-Fail (`sw_connect.py`, `sw_process.py`, `server.py`)**:
  - Added blocking SolidWorks modal dialog detection during cold launch, returning structured `SW_BLOCKING_MODAL_DIALOG` errors instead of hanging until timeout.
- **Offline Regression Suite (`tests/v082_regression_test.py`, `tests/host.test.js`, `tests/policy.test.js`, `tests/package.test.js`)**:
  - Expanded offline regression coverage to **41** `v082_regression_test` cases, **510** Python test cases, and **264** top-level Node assertions.

### Security & Hardening
- **Shared Physical-Unit Text Exemption (`lib/policy.js`, `path_security.py`)**: Unified physical-unit text exemptions across JS policy and Python path-security layers to prevent directory-traversal bypasses while preserving valid unit expressions.
- **Ownership & Save Fail-Closed Guards (`server.py`, `sw_connect.py`)**: Added pre-operation document ownership verification and `save=True` allowlist fail-closed checks for `solidworks_create_configuration` and `solidworks_set_custom_properties`.
- **Unattended Auto-Approve Boundary (`lib/policy.js`)**: Kept `solidworks_close_documents` strictly locked in `AUTO_APPROVE_NEVER_TOOLS`.

### Fixed
- **Cold-Launch Modal & COM Threading Resilience (`sw_connect.py`, `sw_process.py`)**: Fixed cross-thread COM marshaling stream lock handoff race, unmarshal error propagation, and `CloseDesktop` handle leak.
- **Document Budget Reclamation (`sw_connect.py`, `server.py`)**: Fixed budget deadlock with Tier 1/2 safe reclamation of plugin-owned documents.
- **Document Units Calibration & Readback (`dimension_manager.py`, `server.py`)**: Calibrated `document_units` `swconst` enum values (`47` / `51` / `49` / `263`) and added write-readback verification.
- **Sheet Metal Edge Flange COM (`sw_manufacturing.py`, `sw_native_wire.py`)**: Fixed `edge_flange` 13-argument COM signature and added `ICustomBendAllowance` null/dispatch protection.
- **Pure-COM STEP Import (`sw_brep.py`, `server.py`)**: Enforced allowlist validation and failed-draft document cleanup on pure-COM STEP imports.
- **B-Rep Edge & Self-Heal / Drawing / BOM Fixes (`sw_edge_select.py`, `sw_self_heal.py`, `cad_graph_executor.py`, `drawing_review.py`, `sw_delivery.py`)**:
  - Wrapped bare `PyIDispatch` objects in `describe_edge`, fixed `PlaneParams[0:3]`, closed-circle center extraction, edge direction, and differential convexity calculation.
  - Prioritized fillet-first adjustment in `self_heal`, added pre-COM spec gating and no-op equation guards, and fixed 2D PDF warnings and BOM empty `part_number` trimming.
- **Packaging Hygiene (`.npmignore`, `package.json`, `tests/package.test.js`)**: Excluded `docs/plans/` from `npm pack` tarballs and added package-manifest verification assertions.

### Verification Status & Known Limitations
- **Offline Verification Completed**: Full code review and all 5 offline verification gates passed (`npm test`: 264 top-level assertions; `run_test_all.mjs`: 510 Python tests; `doc-check.mjs`; `fault-injection.mjs`; `tests.v082_regression_test`: 41 tests).
- **Live Hardware Pending**: SolidWorks 2026 real-hardware regression remains to be re-run in a compliant licensed environment.

## [0.8.1] - 2026-12-14

Hotfix & unattended-automation release keeping the **89 MCP tools + 3 host meta-tools** (92 declared tools: 26 read, 35 write, 28 high) contract unchanged, hardening controlled unattended execution, closing 5 P0 blockers and 4 false-green paths, and fixing B-Rep / feature / assembly transform / 2D PDF drawing edge cases.

### Added
- **Controlled Unattended Mode (`autoApproveHighInAllowedRoots`, `lib/policy.js`, `lib/index.js`, `AGENTS.md`)**:
  - Added opt-in boolean setting `autoApproveHighInAllowedRoots` (strict `=== true`, default `false`) with 6 hard safety invariants, frozen `AUTO_APPROVE_NEVER_TOOLS` / `AUTO_APPROVE_PATHLESS_ALLOWED_TOOLS` sets, custom-tier exclusion, and dedicated `event: 'auto_approved_in_allowed_roots'` / `channel: 'policy-auto-approve'` audit logging without altering `approvalMode = 'balanced'`.

### Fixed
- **5 P0 Blockers Resolved**:
  - `P0-1` (`sw_assembly.py`, `cad_graph_executor.py`): Replaced inline component handling with an open-inline → activate-assembly → `add_component` → immediate-close pipeline (peak open docs `<= 2`), adding `raise_on_failure=False` and `activate=True` fallback.
  - `P0-2` (`cad_graph_executor.py`): Added `_extract_component_envelope_mm` to populate `envelope_in_asm_mm` for transformed/rotated assembly components.
  - `P0-3` (`sw_connect.py`): Added automatic safe reclamation of owned, saved, clean, inactive documents in `new_document` before triggering `SW_DOCUMENT_BUDGET`.
  - `P0-4` (`sw_connect.py`, `cad_graph_executor.py`, `sw_self_heal.py`, `server.py`): Added unified `close_document_verified` helper writing `diagnostics["close_verified"]`, live `asm_model` / `GetTitle()` closing after `SaveAs3` rename, `sw_app` fallback, and `rollback_occurred` double-close guard.
  - `P0-5` (`server.py`): `_active_model_required` now reads live `ActiveDoc` verified against `GetDocuments()` to prevent snapshot drift; `solidworks_list_edges` and `solidworks_extract_brep_graph` now return `document: {title, path}`.
- **4 False-Green Paths Eliminated**:
  - `sw_review.py:inspect_bmp_preview`: Rejects all-black and low-sample-variance blank previews while fixing light-gray background false-red (`true_dark_pixel_ratio`).
  - `sw_self_heal.py:verify_cad_spec`: Rejects empty `verification_spec`, unknown assertion keys, and zero-assertion specs (`NO_ASSERTIONS_EXECUTED`).
  - `cad_graph_executor.py`: Prevents setting `saved_file_path` when `save_document` returns `False`.
  - `sw_review.py`, `sw_self_heal.py`, `server.py`: Fixed `empty_model_envelope` detection and switched review pass/fail gating to `report["evaluation"]["status"]`.
- **B-Rep, Feature, Transform & 2D Drawing Fixes**:
  - `cad_graph_executor.py`: Guarded fillet/chamfer fallback with pre/post tail feature diff, hardened late-binding `Transform2` COM write/readback for rotated assembly components, prevented rollback deletion of pre-existing `output_part_path`, and enforced non-ASCII path fail-fast (`NON_ASCII_PATH_UNSUPPORTED`) and `overwrite_existing` contract fidelity.
  - `sw_edge_select.py` / `sw_brep.py`: Fixed `list_edges` edge length and circular `diameter_mm` calculation with safe `GetCurveParams2` / radius fallback.
  - `sw_drawing.py` / `server.py`: Unblocked 2D drawing PDF generation (`DRAWING_MODEL_SIZE_INVALID`), preserved `SaveAs3` renamed ownership to prevent `DEF-SEC-01`, and added `finally` active-doc restoration / multi-doc visibility check.
  - `sw_self_heal.py`: Fixed `adjustment_applied` flag tracking during self-healing rounds.
  - `docs/live-proof/case1_bracket_flat.dxf`: Sanitized 6-byte ASCII placeholder preserving exact `20827` B size and updated `manifest.json` SHA-256.

### Live Verification & Known Limitations (`v0.8.2` Backlog)
- **R3 Real-Hardware Acceptance (SolidWorks 2026 SP4.1 + DSH `0.3.0-rc.1`)**: **6/7 passed** (`R3-1` rotated assembly transform & zero `inline_close_warnings`, `R3-3` empty `verification_spec` gate, `R3-4` visual review, `R3-5` `list_edges` edge length/diameter with caveats, `R3-6` 2D PDF drawing with zero `DEF-SEC-01`, `R3-7` unattended auto-approve & zero `SW_DOCUMENT_BUDGET`).
- **`v0.8.2` Backlog**:
  - `R3-2` (`self_heal` real-success path): SolidWorks 2026 accepted oversized fillets (`r=30`/`120` on 40×40×20) without failing, `geom_ok` only checked `volume > 0`, and `default_graph_adjust_fn` prioritized increasing `extrude_boss.depth_mm` before shrinking fillet radius.
  - `list_edges` circular-edge `mid_point_mm`/`direction`/`convexity` null-endpoint guard and straight-edge `convexity` normal convergence.
  - Assembly BOM CSV empty `part_number` handling for inline parts.

## [0.8.0] - 2026-12-13

Upgrades the registry to **89 MCP tools + 3 host meta-tools** (92 declared tools: 26 read, 35 write, 28 high) with DSH `0.3.0-rc.1` native adaptation, SPADA deterministic geometry TDD verification, declarative Assembly Graph IR, Win32 overlapped named-pipe timeout protection, in-memory context budget trimming, and SolidWorks 2026 SP4.1 D4 flagship live proof.

### Added
- **DSH `0.3.0-rc.1` & Official Computer Use Hybrid Architecture (MC-1/MC-3)**:
  - Added lock-free zero-COM `solidworks_get_window_context` (`READ`) returning Win32 window geometry, localized `#32770` modal dialogs, and UIPI elevation diagnostics for safe coordination with official DSH Computer Use (`cua_run_code`).
  - Added `deferNonCoreTools` (`lib/index.js`, default `false`) with a 12-tool `CORE_EAGER_TOOLS` whitelist and automatic `deferLoading` stripping fallback on legacy hosts, plus `--format codex` TOML export in `scripts/generate_mcp_config.js`.
  - Added pure in-memory JSON byte budget trimming (`max_inline_bytes`, default `16384`, `0` disables) on `solidworks_list_edges` and `solidworks_extract_brep_graph` (preserving coherent adjacency subgraphs with zero disk writes).
- **Composite Sketches, 5 Advanced Features & SPADA Geometry TDD (MC-1/MC-2/MC-3)**:
  - Extended `SKETCH_2D` (`entities`, closed `profile_points`, `sketch_fillets`) and added `REVOLVE_CUT`, `SHELL`, `MIRROR`, `DRAFT` (`InsertMultiFaceDraft` 6-arg COM signature), and `COMBINE` in `FeatureGraphIR` / `CADGraphExecutor`.
  - Added deterministic `CADSpecVerifier` (`verify_cad_spec`) and `verification_spec` support (`min_volume_mm3`/`max_volume_mm3`, `expected_bbox_mm`, `expected_solid_bodies`, `max_interference_count`, `required_features`), eliminating fake `1.0` volume pass-through and enforcing post-pass deferred saving (`defer_save`) across both multi-round and single-round flows.
- **Declarative Assembly Graph IR (`solidworks_execute_assembly_graph`, HIGH) (MC-2/MC-3)**:
  - Added `AssemblyGraphIR` and `AssemblyGraphExecutor` supporting inline part generation under controlled `_asm_parts/`, entity-mapped `concentric`/`coincident`/`distance`/`parallel` mates (`add_mate5_checked` filtering `MateGroup` containers), zero-interference & SPADA checks, explicit `save_path` overwrite protection (`overwrite_existing=False`), same-thread STA worker propagation for inline parts, and strict 3-step rollback (never deleting external `part_path`).
- **Live Proof D4 (`docs/live-proof/`)**:
  - Verified on SolidWorks 2026 SP4.1 (`34.4.1`): D4-1 rounded/drafted/shelled/revolve-cut complex part (`35448.8756 mm³`, `[83.1445, 63.1445, 30.0] mm`, SPADA `passed=true`), D4-2 2-part inline `AssemblyGraphExecutor` (`35626.6032 mm³`, `0` interferences, `2` mates), and D4-3 `get_solidworks_window_context` (`cua_ready=true`).

### Security & Hardening
- **Dual-Layer Symbolic Dimension Sandbox (`lib/policy.js`, `path_security.py`)**: Replaced regex heuristic with a zero-dependency lexer + recursive-descent parser on JS and strict AST whitelist on Python (`_m`/`_mm`/`_deg`/`_rad` keys), enforcing empty-string path sandbox fail-closed across nested assembly payloads.
- **Win32 Overlapped Named Pipe I/O (`sw_backend.py`)**: Replaced blocking pipe reads with `ctypes` Overlapped I/O + `CancelIoEx` + synchronous `GetOverlappedResult(..., True)` IRP reclamation and unified invalid handle checks.

### Fixed
- `sw_self_heal.py` & `server.py`: Fixed single-round `defer_save`, `run_visual_review` + `close_on_finish` execution order (`execute -> save -> review -> CloseDoc`), and document-leak prevention on `verification_failed`.
- `cad_graph_executor.py`: Fixed `AssemblyGraphExecutor` component rotation order (`Unfix -> Transform -> Fix` when `angle_x_deg != 0`), explicit `save_path` overwrite guard, and same-thread STA worker delegation for inline parts (`SW_DOCUMENT_STATE_UNAVAILABLE`).

## [0.7.0] - 2026-12-12

Upgrades the registry to **87 MCP tools + 3 host meta-tools** (90 declared tools: 25 read, 35 write, 27 high) and completes the MC-1/MC-2/MC-3 real-hardware validation and release milestone on **SolidWorks 2026 SP4.1 (`34.4.1`)**.

### Added
- **B-Rep Semantics & STEP Recognition (MC-2/MC-3)**: Added `solidworks_select_by_semantics` (WRITE) and `solidworks_recognize_step_features` (READ); hardened `sw_brep.py` with 3-tier face adjacency matching (`id` -> `GetFaceId`/`GetPersistReference3` with `memoryview` support -> `GetBox` geometry fingerprint + `ambiguous_adjacency_count`). Verified on SolidWorks 2026 SP4.1 (`faces=4, edges=4, adjacency=8, ambiguous=0`, `GetPersistReference3` returned `memoryview` of 517 bytes, STEP export `17,071 B` re-imported and recognized `planar=2, cylindrical=4, circular_edges=4`).
- **Symbolic IR 2.0, EquationMgr & Industrial Templates (MC-2/MC-3)**: Added `solidworks_apply_equations` (WRITE) and `solidworks_list_industrial_templates` (READ), restricted AST evaluator (zero `eval()`, depth/node/length DoS bounds), dual-unit `*_m`/`*_mm` DFM preflight, and 5 parameterized industrial templates. Verified on SolidWorks 2026 SP4.1 (`l_mounting_bracket` `21250.0 mm³`, `flange_bearing_housing` `64795.3485 mm³`, `stepped_drive_shaft` `14065.9575 mm³`, `manifold_valve_block` `158631.5222 mm³`, `EquationMgr` descending-delete overwrite yielding 4 equations with zero index shift).
- **Visual & Self-Healing Closed Loop (MC-2/MC-3)**: Wired `preflight_dfm`, `apply_equations`, `self_heal`, and `run_visual_review` into `solidworks_execute_feature_graph` with strict `DSH_ALLOWED_ROOTS` sandbox enforcement and rollback cleanup; verified end-to-end (`status=ok`) on SolidWorks 2026 SP4.1.
- **Safety Net & Guard Wiring (MC-1)**: Resolved `SessionHealthMonitor` re-entrancy deadlock (`RLock`), wired `SystemOptionGuard` atomic crash-recovery journal into STEP AP214 export and `connect_solidworks()`, and added `DSH_SW_BACKEND` routing (`com` | `auto` | `pipe`).
- **Live Proof Hard Assets (`docs/live-proof/`)**: Added D3 MC-3 flagship suite (`case3_l_bracket_iso.png`, `case3_flange.step`, `case3_trace.json`) and updated `manifest.json` / `run_live_proof.py`.

### Fixed
- `sw_symbolic_dfm.py`: Fixed `apply_equations_to_model` pywin32 COM `CDispatch` property call (`GetEquationMgr` / `GetCount`) via `_com_get` and descending index deletion on overwrite.
- `path_security.py`: Allowed strict numeric symbolic expressions (e.g., `"width" / 1000.0`) on dimension keys without triggering false-positive path sandbox blocks while preserving fail-closed path checks.
- `sw_edge_select.py`: Added vertex Euclidean distance fallback for `length_mm` when `IEdge.GetLength` is unavailable in SolidWorks 2026 COM.
- `cad_graph_executor.py`: Added automatic semantic edge selection fallback before `CHAMFER` when selection is empty.
- `README.md`: Updated default read-only tool count from 22 to 25.

### Known Limitations (Real Hardware)
- `sheet_metal_edge_flange` (`InsertSheetMetalEdgeFlange2`): Semantic edge selection succeeds (`status=ok`, `selected_count=1`), while `InsertSheetMetalEdgeFlange2` returns `None` under SolidWorks 2026 SP4.1 late-binding COM (recorded honestly as a known SW 2026 COM limitation).

## [0.6.0] - 2026-12-01

Upgrades the registry to **83 MCP tools + 3 host meta-tools** (86 declared tools: 23 read, 33 write, 27 high).

### Added
- **Phase 1 (Fast-Path & Guards)**: C# `.NET 8.0` out-of-process Early-Bound Named Pipe Proxy scaffold (`native/SwFastPathAddin/`, distinct from in-process `sw_addin_host.py`), `CSharpPipeBackend` with transparent `LocalComBackend` fallback (`sw_backend.py`), `SystemOptionGuard` crash-recovery journal (`sw-guard.json`), and `SessionHealthMonitor` (`sw_guard.py`).
- **Phase 2 (Topology-Aware B-Rep)**: `solidworks_extract_brep_graph` face-edge adjacency graph, zero-index semantic face selection (`select_face_by_semantics`), and STEP feature recognition (`sw_brep.py`), verified on SolidWorks 2026 SP4.1.
- **Phase 3 (Symbolic IR 2.0 & DFM)**: `EquationMgr` global parameter linking (`apply_equations_to_model`) and pre-execution DFM static checker (`preflight_dfm_and_constraints` in `sw_symbolic_dfm.py`).
- **Phase 4 (Self-Healing & Templates)**: `SelfHealingCadLoop` 3-round auto-rollback healing loop (`sw_self_heal.py`) and 5 parameterized industrial part templates (`industrial_templates.json`).

## [0.5.0] - 2026-12-01

Upgrades the registry to **82 MCP tools + 3 host meta-tools** (85 declared tools: 22 read, 33 write, 27 high).

### Security & Engineering Hygiene (Phase A)
- Disabled unauthorized external PowerShell bridge by default (`NATIVE_SHELL_DISABLED`).
- Enforced strict directory allowlist (`DSH_ALLOWED_ROOTS`), blocked Microsoft Store `WindowsApps\python.exe` 0-byte stubs, and enforced `PYTHONUTF8=1` across all Python/Node boundaries for Chinese/space paths.

### Core Manufacturing Features & FeatureGraph IR (Phase B)
- Added native SolidWorks 2026 manufacturing tools (`solidworks_extrude_cut`, `solidworks_rib`, `solidworks_hole_wizard`, `solidworks_sweep`, `solidworks_loft`, `solidworks_sheet_metal_base_flange`, `solidworks_sheet_metal_edge_flange`, `solidworks_sheet_metal_flat_pattern`) and wired them into `FeatureGraphIR`.
- Real SolidWorks 2026 SP4.1 verified: `extrude_cut` (`0.0000%` error), `rib` (`20000 -> 21500 mm³`, `0.0000%` error), `hole_wizard` (`48926.5052 mm³`, `0.0000%` error), `sweep` (`3926.9908 mm³`, `0.0000%` error), `loft` (`35080.7490 mm³`), `sheet_metal_base_flange` (`12000.0000 mm³`), and `sheet_metal_flat_pattern` (`.DXF` `20,665 B`).

### Performance & Architecture (Phase C)
- Abstracted `SolidWorksBackend` & `LocalComBackend` (`sw_backend.py`), decoupling all 13 `connect_solidworks` entrypoints in `server.py`.
- Added batched geometry/feature/component aggregation & `GetUpdateStamp` snapshot caching (`sw_batch_query.py`): SolidWorks 2026 benchmarked **3.57×** faster cold (`5870.80 -> 1644.61 ms`) and **95.6×** faster cached (`61.40 ms`, 94.3% fewer COM calls).
- Added default-disabled Token-authenticated `RemoteBridgeServer` / `RemoteBridgeBackend` and `SessionRotator` (`sw_remote_bridge.py`).

### Public Live Proof Hard Assets (Phase D)
- Added `docs/live-proof/` (`run_live_proof.py`, `case1_bracket_iso.png`, `case1_bracket_flat.dxf`, `case2_assembly_iso.png`, `case2_assembly_bom.csv`, `case2_drawing.pdf`, `case1_trace.json`, `case2_trace.json`, `manifest.json`).

### Added
- Integrated 3 Stage 5 offline workflow tools (solidworks_plan_multi_schemes, solidworks_optimize_feature_tree, solidworks_inspect_cad_quality) under READ tier.
- Added minimal built-in templates (minimal_design_spec.json, minimal_drawing_spec.json).

### Fixed
- `solidworks_revolve`: fixed sketch exit, `SKETCHSEGMENT` / centerline selection with `Mark=4`, and `EditRebuild3`; real-SW 2026 volume verified at `28274.3339 mm³` (`0.0000%` error).
- `solidworks_add_concentric_mate`: upgraded `select_entities_for_mate` to `Select4(CreateSelectData(Mark))` with `Select2` fallback; real-SW 2026 assembly concentric mate + `interference_check` (`0` interferences) passed.
- `solidworks_generate_drawing`: verified real-SW 2026 generation of non-empty `.SLDDRW` (`65,828` bytes) and `.PDF` (`44,748` bytes) from `minimal_drawing_spec.json`.
- `FeatureGraph IR` & Stage 5 E2E: verified `COMPLETED` forward execution, `ROLLED_BACK` auto-rollback on invalid chamfer, and `plan_multi_schemes` → `revolve_boss` → `inspect_cad_quality` (`pass`, `0.0%` error).
- `D-09`: normalized `schema_version` / `schemaVersion` across `design_spec.py` and `drawing_spec.py`.
- `D-13`: enabled recursive `GetDependencies2(Traverseflag=True)` and assembly `GetComponents` fallback in `sw_delivery.py`.

## [0.4.0] - 2026-11-26

Unified public release superseding the unpublished `0.3.3` staging build. Keeps the **71 MCP tools + 3 host meta-tools** (`solidworks_status`, `solidworks_confirm`, `solidworks_setup_runtime`) accounting unchanged.

### Added
- **Interactive runtime setup meta-tool (`solidworks_setup_runtime`, host meta-tool #3)**:
  - Creates an isolated `<pluginRoot>/.venv` and installs `mcp`/`pywin32` on demand with `ctx.approval` fail-closed confirmation, re-entry lock, bounded timeout, failure rollback cleanup, and hot reload (`ensureClientSynced()`), without modifying system Python or `PATH`.
- **Cross-process ownership ledger (`D-03b`, `sw_connect.py`)**:
  - Persists plugin-created document ownership in `owned-docs.json` via file lock and atomic replace (`os.replace`), ensuring external documents remain 100% blocked by `DEF-SEC-01`.
- **Installer/upgrader & CLI risk enhancements (`scripts/setup.js`, `scripts/upgrade.js`, `bin/dsh-solidworks.js`)**:
  - Added `--no-profile` to `setup.js`, `--profile` forwarding and strict rollback errors to `upgrade.js`, and dynamic `conditionalRisk` annotations in `list-tools`.

### Fixed (Re-verified on SolidWorks 2026 SP4.1 + Integrated from v0.3.3 Staging)
- **Cold-start, ActiveDoc switching, assembly ownership & shell fixes (`D-01`, `D-02`, `D-03a`, `D-04`, `D-08`)**:
  - `D-01` cold-start propagation & policy gating; `D-02` `open_document` `ActiveDoc` switching (`ActivateDoc3`); `D-03a` assembly component ownership & parent reactivation; `D-04` `solidworks_shell` `VT_VOID` (`None`) false-failure fix; `D-08` `solidworks_add_coincident_mate` decorator binding fix (real-SW verified).
- **CAD & inspection remediation (`D-05`, `D-06`, `D-07`, `D-10`, `D-11`, `D-12`, `D-14`)**:
  - `D-05` (`solidworks_list_edges`): late-bound COM member protection so edge enumeration and directions succeed without crashing.
  - `D-06` (`solidworks_chamfer`): edge selection pre-check and `EditRebuild3` verification.
  - `D-07` (`solidworks_pattern`): datum plane fallback matching (`Front Plane` / `Top Plane` / `Right Plane`).
  - `D-10` (`solidworks_export_active` PDF): decoupled `ISldWorks` resolution without calling `model.GetSldWorksObject()`.
  - `D-11` (`solidworks_interference_check`): empty assembly cleanly returns `status="insufficient_input"`.
  - `D-12` (`dimension_reader.py`, `sw_review.py`): mapped `ICE` to `Extrusion` and inferred `through_state` from cylinder edge counts.
  - `D-14` (`sw_native_wire.py`): relaxed target-document pre-existence requirement for `import` actions (logic/offline verified).

### Known Limitations & Deferred to v0.5.0
- **`D-09`** (`schema_version` compatibility across drawing templates), **`D-13`** (`solidworks_pack_and_go` complex assembly dependency enumeration), and **`solidworks_revolve`** (real-SW revolve axis/closed profile creation) are explicitly **deferred to v0.5.0**.

## [0.3.3] - 2026-11-25 (Unpublished Staging — Superseded by v0.5.0)

Productization, documentation-truth pass, and targeted blocking CAD/CLI fixes ahead of wider promotion. No tool was added or removed; the 71-tool registry is unchanged.

### Fixed (Targeted v0.3.3 Remediation — Re-verified on SolidWorks 2026 SP4.1)
- **`D-01` Cold-start SolidWorks launch propagation and gating (`bin/dsh-solidworks.js`, `server.py`)**:
  - `bin/dsh-solidworks.js` (`callTool`, `listTools`, `selftest`) now forwards `DSH_POLICY_MODE`, `DSH_ALLOW_LAUNCH_SW`, `DSH_ALLOWED_ROOTS`, and `DSH_DEFAULT_CWD` to the spawned Python MCP server (matching `lib/index.js`).
  - `SolidWorksConnectInput` gains `start_if_needed` (default `True`, `wait_seconds` up to `120`); `solidworks_connect` enforces fail-closed `allow_launch=False` under `read-only` or `DSH_ALLOW_LAUNCH_SW=0` and passes `allow_launch=bool(params.start_if_needed)` under `standard`/`full` (`DSH_ALLOW_LAUNCH_SW=1`). `solidworks_health_check(start_solidworks=true)` now passes `allow_launch=True, wait_seconds=15` after passing the policy gate.
- **`D-02` `open_document` `ActiveDoc` switching (`sw_connect.py`, `sw_assembly.py`)**:
  - Added `activate_document()` and `activate: bool = True` to `open_document()`. Reusing an already-open document (`GetOpenDocumentByName`) and opening via `OpenDoc6`/`LoadFile4` now invoke `ActivateDoc3` (with `ActivateDoc2`/dynamic proxy fallback) and verify `sw.ActiveDoc`. `sw_assembly.add_component` preloads pass `activate=False`.
- **`D-03a` Assembly component ownership & mate follow-up activation (`server.py`)**:
  - `solidworks_add_component` registers components residing inside `DSH_ALLOWED_ROOTS` via `register_owned_document()` and re-activates the parent assembly; `solidworks_add_coincident_mate`, `solidworks_add_distance_mate`, and `solidworks_add_concentric_mate` re-activate the parent assembly after mate solve so follow-up calls (`mass_properties`, `export_assembly_bom`) succeed on the assembly without hitting `DEF-SEC-01`. (`D-03b` cross-process CLI ledger persistence remains deferred to `v0.5.0`.)
- **`D-04` `solidworks_shell` COM `VT_VOID` (`None`) false-failure (`sw_part.py`)**:
  - Real SolidWorks 2026 `sldworks.tlb` defines `IModelDoc2::InsertFeatureShell` as `VT_VOID` (which returns `None` in Python COM). `sw_part.shell()` now only treats explicit `False` as immediate failure; on `None` or `True`, it runs `EditRebuild3()` and verifies `_snapshot_feature_names()` delta growth so valid shells return `feature_created=True` while failing shells (e.g. `50 mm` wall on a `40 mm` box) still return `feature_created=False`.
- **DSH bundled Python mitigation & bundle-mode `cordis.patch.yml` guard (`lib/discover.js`, `bin/dsh-solidworks.js`, `scripts/dsh_adapter.js`, `scripts/setup.js`)**:
  - Kept default silent `autoBootstrap` strictly disabled on load; `PYTHON_NOT_FOUND` / `PYTHON_INVALID` and `doctor` `nextSteps` now print plain bilingual instructions with a one-line copyable `cd /d "<pluginRoot>" && npm run setup` command using the actual resolved `<pluginRoot>`.
  - Added `isInstalledAsDshBundle()` so `scripts/setup.js` skips writing redundant `cordis.patch.yml` entries when running inside a DSH bundle install (`dsh.profile.bundles` + `<profile>/node_modules/dsh-solidworks`, unless `--force-patch`).
- **Offline test portability (`tests/d02_d12_d13_config_and_discovery_test.mjs`)**:
  - Decoupled the `D-17` `COMDEP` test from host `.dsh` Python state via deterministic `_probePython` injection plus fail-closed `PYTHON_INVALID` handling when host runtime deps are absent.

### Fixed (Stage 3 Productization)
- **`solidworks_add_coincident_mate` was registered but unusable.** In the vendored snapshot
  `vendor/solidworks-automation-skill/mcp-server/server.py` the `@mcp.tool(...)` decorator had
  drifted onto the private helper `_mate_delta_payload`, so the advertised tool resolved to a
  function with the wrong signature. The decorator is back on
  `def solidworks_add_coincident_mate(...)` (upstream `d8b9547` layout). Regression guard:
  `tests/tool_registry_integrity_test.py`.
- **Re-running `setup` / `upgrade` silently dropped user security configuration.** Rewriting the
  profile entry only kept `mode` / `pythonPath` / `toolTimeoutMs`, discarding `auditLog`,
  `allow`, `deny`, `allowedRoots`, `grantTtlMs`, `challengeTtlMs`, `customTiers`.
  `scripts/dsh_adapter.js` now merges the existing `config:` block and only replaces the keys it
  manages (`BUG-0004`), covered by `tests/dsh_adapter_scripts.test.js`.
- **`doctor` reported `ready: true` while COM dependencies were missing** and never read the
  profile's real configuration, so a dangling `pythonPath` looked healthy while the host would
  refuse to load the plugin (`PYTHON_INVALID`). `bin/dsh-solidworks.js` now splits
  `readiness.core` / `readiness.full` (`readyFull`), reads the installed profile entry
  (`--profile`, bundle list plus `cordis.patch.yml`), reports the effective configuration source,
  and surfaces dangling paths in `nextSteps`.
- `uninstall.bat` launched the uninstaller without confirmation when double-clicked; it now
  prints the deletion scope and requires typing `y` (arguments are still forwarded verbatim).

### Changed
- README (EN/ZH) rewritten as a mirrored, non-marketing first screen: what it is, what it does,
  requirements, one install entry point, permission model, current verification status, known
  limitations, documentation map, feedback channels. The previous "enterprise-grade",
  "Zero-Friction", "Zero-Trust", "Double-Precision Physical Verification" claims are gone.
- New detailed docs, each with an English/Chinese pair: `INSTALL.md` / `docs/INSTALL.zh.md`,
  `docs/ADVANCED-CONFIG.md`, `docs/USER_GUIDE.md`, `docs/TROUBLESHOOTING.md`,
  `docs/FEATURE_MATRIX.md`, `docs/verification.md`, plus `CONTRIBUTING.md`, `SECURITY.md`,
  `SUPPORT.md` and their `docs/*.zh.md` counterparts.
- `dsh-plugin.json` description/presentation/permissions now state that only 19 read-only tools
  are published under the default `read-only` mode, that the ceiling is 71 tools, and that the
  audit log is optional; `docs/locale/en.json` and `docs/locale/zh.json` no longer tell users to
  self-authorize through `solidworks_confirm` (it always fails closed).
- `PROVENANCE.md` rewritten from measured facts: 193 files / 2,436,053 bytes / tree digest
  `928e10d99b7f6f601bb21bf2f1c0a7742d91fc62b9c2de75237ba07fd5bbafed`; 0 files byte-identical
  to upstream `d8b9547`, 146 differ only by CRLF, 28 differ in content, 19 do not exist upstream.
  `NOTICE.md` is now an explicit "superseded" pointer to `NOTICE` instead of contradicting it.
- Added `.github/ISSUE_TEMPLATE/` (bug report, installation problem, real SolidWorks validation
  report, feature request) with desensitisation requirements, and a documentation consistency
  checker at `audit/promotion-phase/04-regression-validation/doc-check.mjs`.
- `docs/verification.md` (and the new `docs/verification.zh.md`) rewritten as a bilingual,
  evidence-based L1–L4 record: 71 tools reached on real hardware, 33 `verified` (7 partial),
  13 `failed`, 24 `blocked`, 1 `known-limitation`, defects D-01…D-14; 20 top-level offline
  suites / 202 assertions plus 44 Python suites / 336 cases. The older 66-tool evidence journal
  is kept unchanged at `docs/archive/verification-2026-11-17-legacy.md`.
- `docs/FEATURE_MATRIX.md` and `docs/FEATURE_MATRIX.zh.md` are now generated from the runtime
  registry plus the real-SolidWorks run, and use explicit per-tool states
  (`verified` / `failed` / `blocked` / `known-limitation`) instead of the previous blanket
  "PRODUCTION_READY" labels.
- Added `docs/market-submission.md`: records the DSH catalogue entry (updated to v0.3.2 via
  `awesome-dsh-plugin#16343`, merged 2026-11-17), the remaining asset/description lag, and
  the fact that the marketplace UI install path is still unverified.
- `package.json` `files` allowlist now ships `INSTALL.md`, `CONTRIBUTING.md`, `SECURITY.md`,
  `SUPPORT.md` and `NOTICE.md`, so an install from the published tarball carries the same
  guidance as the repository.

## [0.3.2] - 2026-11-17

### CAD Remediation & False-Success Prevention
- **`solidworks_shell` (`sw_part.py`, `server.py`)**:
  - Fixed `AttributeError: <unknown>.InsertFeatureShell` by invoking `IModelDoc2.InsertFeatureShell(thickness, outward)` (verified against SolidWorks 2026 `sldworks.tlb`) instead of `FeatureManager.InsertFeatureShell`.
  - Added strict positive finite thickness checks, `SelectByID2` face-selection failure guards (`SHELL_FACE_NOT_SELECTED`), and post-feature tree verification.
- **Assembly Mate Commit Verification (`sw_assembly.py`, `server.py`)**:
  - Added pre/post `MateGroup` feature-tree delta verification inside `add_mate5_checked` and `solidworks_add_coincident_mate` / `solidworks_add_distance_mate` / `solidworks_add_concentric_mate` to block `SUSPECT_FALSE_SUCCESS` (`MATE_NOT_COMMITTED`) when `AddMate5` returns a proxy without committing a mate feature.
- **Documentation & Package Parity (`docs/verification.md`)**:
  - Updated `docs/verification.md` `tests/host.test.js` historical wording (`21` tools / `tools: 71`) and bumped release candidate metadata to `0.3.2` (live SolidWorks 2026 COM/CAD re-execution remains explicitly gated by `L5-BLOCK-01` where Student Edition is expired).

## [0.3.1] - 2026-11-11

### Security Hardening (P0 Fixes)
- **Fail-Closed Interactive Host Approval (`lib/policy.js`, `lib/index.js`, `lib/validate.js`)**:
  - Completely eliminated the vulnerable `confirmedByHuman: true` boolean check and disabled self-service `solidworks_confirm` (always fails closed with `SELF_APPROVAL_PROHIBITED`).
  - High-risk operations (`mode: full`) generate bound challenges (`challengeId`, canonical arguments digest, target paths, session ID, `callId`, `expiresAt`) and strictly require host-native interactive user authorization (`ctx.approval`); when absent or denied, calls refuse closed (`APPROVAL_CHANNEL_UNAVAILABLE` / `APPROVAL_DENIED`).
  - Merged strict JSON boolean/schema validation (`lib/validate.js`, `AUD-SEC-001`) and session/digest challenge-grant binding (`AUD-SEC-002`).
  - Verified across adversarial and security regression suites (`tests/approval_security_adversarial_test.mjs`, `tests/r1_r5_security_matrix_test.mjs`, `tests/confirm_human_authorization_test.js`, `tests/phase5_security_approval_test.js`).

### Runtime Isolation & Productization (P1 Fixes)
- **Dedicated Python Virtual Environment Isolation (`lib/discover.js`)**:
  - Fixed runtime discovery so host Python installations and DSH Primary Runtimes are treated strictly as seed interpreters.
  - All dependency auto-bootstrapping now creates a dedicated `.venv` inside `<pluginRoot>` and installs core packages (`mcp>=1.0.0`, `pywin32>=306`) inside the private `.venv` only.
  - Ensured host Python and DSH Primary Runtime site-packages remain 100% pristine and uncontaminated.
- **CAD Toolset & Manifest Reconciliation**:
  - Unified exact tool accounting: 71 vendored CAD tools (19 READ, 26 WRITE, 26 HIGH) plus 2 DSH host meta/policy tools (`solidworks_status`, `solidworks_confirm`), totaling 73 declared tools in `dsh-plugin.json` and registered into the DSH host.
### Diagnostics & Lifecycle Verification
- Full PASS on `node scripts/doctor.js` (12/12 checks, 0 blocking errors).
- Full PASS on `node scripts/run_test_all.mjs` (20/20 top-level suites, 201/201 assertions).
- Full PASS on `python -B scripts/run_all_python_tests.py` (42/42 Python test suites, 0 skipped, 0 failed).
- Final Closure & Real-Environment Hardening (`D-02` / `D-11` / `D-12` / `D-13` / `D-17` / `D-18` / `AUD-COM-001`):
  - Added optional `@deepseek-ai/schemastery` native `Config` export in `lib/index.js` for DSH settings form integration (gracefully degrades offline).
  - Added `COMDEP` optional `comtypes`/`win32com` probing in `lib/discover.js` and `environment.degraded` reporting in `lib/index.js`.
  - Eliminated Head-of-Line Blocking in `server.py` (`use_lock=False` for 14 non-COM `cadstudio_*` tools and `solidworks_recover`; finite `SW_LOCK_WAIT_TIMEOUT_SECONDS` fast-fail for COM calls; paired `_com_initialized()` in `solidworks_recover`).
- Note on physical CAD verification: historical live SolidWorks 2026 runs are recorded in `docs/verification.md` and `audit/real-test-integrated-closure/12-final-closure/`; when local SolidWorks Student Edition license expires (`L5-BLOCK-01`), live COM creation is blocked externally until re-activated, while all mock/offline/policy/DSH host regressions remain verified.

## [0.3.0] - 2026-11-10

### Added
- **Multi-Version SolidWorks Compatibility Matrix (`sw_compat.py`)**: Seamless compatibility adapters across SolidWorks 2020 through 2026, dynamic feature probe, and transparent degradation to legacy COM interfaces when modern APIs are unavailable.
- **DSH Plugin Manifest v0.15 Compliance (`dsh-plugin.json`)**: Upgraded to DSH manifest schema v0.15, declaring complete tool permissions, process spawn facets, and multi-language display metadata.

## [0.2.0] - 2026-11-01

### Added
- **CAD Failure Auto-Purge & Safe Retry State Machine (`scripts/cad_task_context.py`)**: Built an industrial-grade failure recovery and task isolation system. Features explicit task ID tracking, reverse feature cleanup protecting native datum planes/origins, automated document purge on failure, COM handle release, and strict state machine verification (`RUNNING` -> `FAILED` -> `ROLLING_BACK` -> `CLEANUP_VERIFYING` -> `READY_TO_RETRY`). Rigorously validated across 10 consecutive live failure injections on SolidWorks 2026, achieving zero background document stacking and zero residual temp files.
- **Automated Zero-Friction Setup Flow (`scripts/setup.js`)**: Pure Node.js cross-language setup pipeline (`npm run setup`). Automatically discovers system Node.js and Python 3.10+ environments across drive letters, provisions an isolated local virtual environment (`.venv`), installs runtime requirements idempotently with optional Tsinghua/Aliyun mirror flags (`--tsinghua`, `--aliyun`), and executes `pywin32_postinstall.py` to register SolidWorks COM automation classes.
- **8-Dimensional System Doctor (`scripts/doctor.js`)**: Comprehensive self-healing diagnostic CLI (`npm run doctor`) validating Windows x64 architecture, Node.js runtime, Python virtual environment, SolidWorks COM registration, STA Worker thread integrity, SolidWorks live heartbeats, workspace I/O sandbox permissions, and MCP configuration endpoints with PASS/WARN/FAIL triage and actionable fix instructions.
- **Safe Workspace Cleanup & Dry-Run Uninstaller (`scripts/uninstall.js`)**: Added `npm run uninstall` supporting `--dry-run` simulation and `--purge` modes. Whitelist-based cleanup safely removes virtual environments and cache directories while strictly protecting user CAD parts (`.sldprt`, `.sldasm`, `.slddrw`) and configuration snapshots.
- **Automated Backup & Safe Upgrader (`scripts/upgrade.js`)**: Added `npm run upgrade` with automated pre-upgrade configuration snapshots (`config-backups/`), idempotent dependency synchronization, automated diagnostic checks, and non-destructive failure rollback hints.
- **Natural Language CAD Parameter Extractor (`vendor/solidworks-automation-skill/scripts/sw_param_extractor.py`)**: Built an intelligent engineering parameter parsing engine supporting bilingual regex extraction (length, width, height, thickness, hole diameter), automated unit normalization (mm, cm, m, inch), geometric and physical validation, and interactive clarification prompt generation when essential dimensions are missing.
- **Kahn Topological Feature Graph Compiler (`scripts/feature_graph_ir.py`)**: Intermediate Representation (IR) for CAD modeling operations featuring Directed Acyclic Graph (DAG) cycle detection, dependency tracking, and Kahn's topological sorting algorithm for deterministic feature execution sequencing.
- **Atomic Shadow Backup & Self-Healing Rollback (`scripts/shadow_backup.py`)**: Integrated transaction-level snapshot management into `sw_session.py`. Creates hidden binary shadow backups prior to destructive geometric mutations, enabling lossless byte-level restoration upon COM rebuild errors or API failures.
- **Model Dimension Inspection & Safe Modification Engine (`scripts/dimension_manager.py`)**: Implemented automated traversal of feature tree sketch dimensions, fuzzy parameter search, downstream topological impact assessment, and self-healing dimension modification with transaction rollbacks.
- **Comprehensive Product Documentation Suite**:
  - `README.md` & `README.zh.md`: User-centric quickstart guides focusing on zero-friction setup and natural language prompts.
  - `docs/USER_GUIDE.md`: In-depth tutorial covering installation, parameter rules, error recovery, and interactive modeling workflows.
  - `docs/TROUBLESHOOTING.md`: Systematic diagnostics and recovery guide for COM errors, virtualenv issues, and file lock collisions.
  - `docs/FEATURE_MATRIX.md`: Transparent capability status matrix covering 13 modeling features, assemblies, drawings, and export formats.

### Fixed
- **Development Path Hardcoding Elimination**: Completely purged developer-specific hardcoded paths across `scripts/setup.js`, `scripts/doctor.js`, and test suites in favor of dynamic cross-disk probing and environment variable overrides.
- **Modal Dialog Guard & Safe Recovery**: Hardened `solidworks_recover` in `server.py` with an explicit bilingual whitelist (`Save As / 另存为`, `Options / 系统选项`, `Open / 打开`), completely eliminating accidental closures of active user dialogs during automated error recovery.
- **Windows Exclusive File Lock Collision (`PermissionError [Errno 13]`)**: Resolved file lock conflicts during shadow restoration by explicitly invoking `CloseDoc` to release native COM file locks before byte-level overwrites, followed by `OpenDoc6` to seamlessly reload the clean model.
- **PowerShell Script Execution Policy Blocking**: Deprecated all `.ps1` wrapper scripts in favor of native Node.js subprocess pipelines, completely bypassing Windows Restricted ExecutionPolicy constraints on developer and enterprise machines.
- **Python Dependency Decoupling**: Separated core runtime dependencies (`requirements.txt`: pywin32, comtypes, pydantic, mcp) from heavy optional numerical analysis packages (`requirements-optional.txt`: numpy, scipy, matplotlib) for lightning-fast installations.
