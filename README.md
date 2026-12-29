[![Release](https://img.shields.io/badge/version-0.8.1-blue.svg)](https://github.com/tan000tan/dsh-solidworks/releases)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL%203.0-green.svg)](LICENSE)
[![Platform: Windows x64](https://img.shields.io/badge/Platform-Windows%20x64-lightgrey.svg)](INSTALL.md)
[![SolidWorks: 2026 tested](https://img.shields.io/badge/SolidWorks-2026%20tested-brightgreen.svg)](docs/verification.md)

# dsh-solidworks
[项目站](https://dsh-solidworks.cloud.run) · [主页](https://jinchuntan.com) · 邮箱 me@jinchuntan.com


> An MCP server plus DeepSeek Harness plugin that connects an AI assistant to the SolidWorks desktop session running on your own machine: it can read models, measure them, and — in a permission mode you choose and with your confirmation — create and modify geometry.

- Plugin package: `dsh-solidworks`, AGPL-3.0-only
- Execution engine: `solidworks-automation-skill` Python MCP server (MIT, vendored under `vendor/`, see `NOTICE`)
- Chinese documentation: [README.zh.md](./README.zh.md)
- **Live Proof (SolidWorks 2026 SP4.1)**: [docs/live-proof/README.md](docs/live-proof/README.md) — Sheet Metal Bracket (`28575.72 mm³`, DXF), 3-Part Shaft Assembly (`49392.54 mm³`, 0 interferences, PDF), L-Bracket & Flange (`21250.0 mm³` / `64795.35 mm³`), and **v0.8.0 Complex Housing & Inline Bushing Assembly** (`35448.88 mm³` SPADA-verified + `35626.60 mm³`, `0` interferences)

| Sheet Metal Bracket (D1) | Multi-Part Shaft Assembly (D2) |
| :---: | :---: |
| ![Sheet Metal Bracket](docs/live-proof/case1_bracket_iso.png) | ![Multi-Part Shaft Assembly](docs/live-proof/case2_assembly_iso.png) |

---

## What it is

`dsh-solidworks` runs a local MCP server that drives SolidWorks through its COM API. DeepSeek Harness (or any standard MCP client) talks to that server, so a conversational assistant can work on the CAD documents that are already open — or that it opens for you.

- It is **local only**: the server runs on your Windows machine and controls the SolidWorks instance on that machine. No cloud CAD service is involved.
- It is **not a CAD replacement**: it calls the same SolidWorks operations a script would call, with the same limits.
- It is **not macro recording**: every action is an explicit MCP tool call with explicit arguments.
- It is **not verified on every SolidWorks release** — see [Current status](#current-status) and [docs/verification.md](docs/verification.md).

## v0.8.0 Flagship Architecture

### 1. DSH 0.3.0-rc.1 Native Adaptation & Context Budget

- **`deferNonCoreTools` lazy loading (`lib/index.js`)**: Keeps `12` core eager tools (`CORE_EAGER_TOOLS`) loaded upfront while attaching `deferLoading: true` to the remaining `77` deferred items on DSH 0.3.0+ hosts, automatically stripping `deferLoading` on legacy hosts that reject unknown tool fields.
- **In-memory context budget (`max_inline_bytes`)**: `solidworks_list_edges` and `solidworks_extract_brep_graph` enforce an in-memory UTF-8 JSON byte limit (default `16384`, `0` disables) with zero disk side effects, emitting structured summaries, `truncated: true`, `omitted_*` counts, and consistent retained B-Rep subgraphs.
- **Codex TOML config export**: `npm run mcp-config -- --format codex` emits ready-to-paste Codex `[mcp_servers.solidworks]` TOML alongside JSON config output.

### 2. Hybrid API + Official DSH Computer Use Architecture

- **Zero-COM lock-free window probe**: `solidworks_get_window_context` (`READ`) inspects Win32 `SLDWORKS.exe` window coordinates, active document title, localized `#32770` modal dialogs, and UIPI elevation mismatches without acquiring `_sw_lock` or calling COM.
- **Cooperative Computer Use handoff**: Designed to pair with `@deepseek-ai/dsh-cua-windows` (`dsh --profile cua-mcp`, `cua_run_code`) for modal dismissal or desktop UI fallback without occupying the host's single `ctx.computerUse` slot.

### 3. Complex Part & Assembly Graph IR + SPADA Geometry TDD

- **Composite sketches & 5 advanced features**: `SKETCH_2D` supports multi-primitive `entities`, closed `profile_points`, and `sketch_fillets`; `CADGraphExecutor` dispatches `REVOLVE_CUT`, `SHELL`, `MIRROR`, `DRAFT` (`InsertMultiFaceDraft`), and `COMBINE`, protected by a dual-layer AST / recursive-descent symbolic dimension sandbox (`_m`/`_mm`/`_deg`/`_rad`).
- **Declarative Assembly Graph IR (`solidworks_execute_assembly_graph`)**: Builds inline parts under controlled `_asm_parts/` with explicit `save_path` overwrite protection, inserts components with `Unfix -> Transform -> Fix` ordering, applies entity-mapped `concentric`/`coincident`/`distance`/`parallel` mates verified by `MateGroup` delta checks, and runs zero-interference + strict 3-step rollback.
- **SPADA deterministic geometry verification (`verification_spec`)**: Validates `min_volume_mm3`/`max_volume_mm3`, `expected_bbox_mm`, `expected_solid_bodies`, `max_interference_count`, and `required_features`, deferring disk persistence (`defer_save`) until geometry assertions pass and closing newly created documents cleanly under `close_on_finish=true`.

### 4. SolidWorks 2026 SP4.1 D4 Live Proof

| Complex Draft/Shell/Revolve-Cut Part (D4-1) | Inline Bushing & Pin Assembly IR (D4-2) |
| :---: | :---: |
| ![Complex Housing Part](docs/live-proof/case4_complex_part_iso.png) | ![Inline Bushing Assembly](docs/live-proof/case4_assembly_iso.png) |

## What you can do

| Area | What is available |
| :--- | :--- |
| Part modelling | Documents, composite sketches, extrude, revolve/revolve-cut, fillet, chamfer, shell, draft, combine, pattern, mirror, holes |
| Assemblies | Declarative Assembly Graph IR (`solidworks_execute_assembly_graph`), add/fix components, coincident/distance/concentric mates, interference check |
| Drawings and export | Generate drawing, review drawing, export active document, batch export, assembly BOM, pack and go, STEP/DXF |
| Inspection | Mass properties, bounding box, budgeted edge listing, B-Rep topology graph, STEP feature recognition, configurations, window context |
| Dimensions and metadata | Identify dimensions, dimension impact analysis, safe dimension modification, `EquationMgr` equations, custom properties, units |
| Review & verification | SPADA `verification_spec`, multi-view `solidworks_review_active`, reviewed-body exclusion, self-healing feature graph loop |
| Diagnostics | Environment health check, plugin status, tool catalogue, policy/audit diagnostics, Win32 Overlapped pipe backend |

The registry currently exposes **89 MCP tools + 3 host meta-tools** (`solidworks_status`, `solidworks_confirm`, `solidworks_setup_runtime`). Per-tool status — implemented, registered, covered by automated tests, covered on real SolidWorks, or unverified — is listed in [docs/FEATURE_MATRIX.md](docs/FEATURE_MATRIX.md).

The results are uneven, and the areas above are not equally proven. In the full-matrix real-hardware baseline inherited from v0.3.2, **33 of 71 baseline entries were verified (7 only on their main path), 13 failed and 24 were blocked** by a missing precondition such as a Motion licence or an `ActiveDoc`. Subsequent targeted runs on SolidWorks 2026 SP4.1 verified D-01..D-12, D1–D3 suites, and the **v0.8.0 D4 flagship suite** (`35448.8756 mm³` complex part, `35626.6032 mm³` 0-interference assembly, `cua_ready=true`); `D-13` (`pack_and_go` complex external references) and Motion/FEA backends remain unverified in full. Check [docs/verification.md](docs/verification.md) before relying on a tool, and treat a successful response as evidence that the call ran, not that unverified geometry is guaranteed.

## Requirements

| Component | Requirement |
| :--- | :--- |
| Operating system | Windows 10 or Windows 11, 64-bit |
| SolidWorks | Desktop installation, launched manually at least once, licence activated |
| DeepSeek Harness | `>=0.1.7-rc.2` (DSH `0.3.0-rc.1` supported for `deferNonCoreTools` & CUA pairing) |
| Node.js | `>=22.12` |
| Python | 3.10+ 64-bit, or the Python runtime bundled with DSH |

DeepSeek Harness is the host application: the plugin runs inside it and cannot install it for you. If you arrived from the DSH plugin catalogue, the host is already installed. Otherwise install DeepSeek Harness first and confirm `dsh --version` reports `>=0.1.7-rc.2` before continuing.

SolidWorks **2026 SP4.1** is the only release this project has been exercised against on real hardware. Other SolidWorks versions are unverified, but there is no version gate in the code and no real-machine evidence for them; see [Current status](#current-status).

**Compatibility self-check (about 3 minutes).** On your own machine: (1) run `node bin/dsh-solidworks.js doctor --json` and confirm `solidworks.installed` is `true`; (2) open one known part in SolidWorks and call `solidworks_health_check`, then `solidworks_mass_properties`; (3) compare the numbers with the values SolidWorks shows under *Evaluate → Mass Properties*. If all three steps agree, read-only access works on your release; if step 2 or 3 fails, treat your release as unverified rather than assuming it works.

## Install

```cmd
npm run setup
npm run doctor
```

The whole path is terminal-only and takes roughly 10–15 minutes on a machine that already has DSH, Node.js and SolidWorks; you need to be able to copy and paste commands. `npm run setup` prepares the plugin's own `.venv` and installs Python dependencies without modifying your system Python; when installed via DSH bundle (`dsh.profile.bundles`), `setup` skips writing duplicate `cordis.patch.yml` entries automatically. `npm run doctor` prints a JSON health report and, if `mcp`/`pywin32` are missing (including when DSH's bundled runtime lacks them), prints a copyable one-line setup command pointing to the actual plugin directory. Then enable the plugin in DSH and start a conversation.

Full prerequisites, what setup creates, how to verify success, and how to uninstall are in [INSTALL.md](INSTALL.md). Do not tune the Python path by hand first — the usual failure is a mismatched interpreter, and `INSTALL.md` covers that case.

## Permissions and safety

| Mode | Behaviour |
| :--- | :--- |
| `read-only` (default) | Only read and analysis tools are published (26 of 89). Create/modify/save/export tools are withheld and cannot be called. |
| `standard` | Modelling tools are published; destructive tools such as save, close and export remain withheld. |
| `full` | Destructive tools become callable, and each high-risk call requires interactive approval from the host application. |

- The default is `read-only`. Changing the mode is an explicit configuration edit, not something an AI assistant can grant itself.
- Extra arguments are not a bypass: approval and policy checks are applied to the actual call, in the plugin runtime.
- Self-approval is disabled. `solidworks_confirm` **is** registered, as a diagnostic stub that always returns `SELF_APPROVAL_PROHIBITED`; the plugin cannot approve its own high-risk calls. See [SECURITY.md](SECURITY.md).
- The policy gate sits in the plugin runtime, not in the MCP server. A tool connected to the server directly, bypassing DSH, bypasses this gate as well — see [docs/verification.md](docs/verification.md) §4.3.
- The plugin confines file access to configured roots and does not write outside them unless you configure it to.
- What this does **not** do: it does not sandbox SolidWorks itself, it does not audit every API call SolidWorks makes, and it cannot prevent a modelling operation from producing geometry you did not intend. Treat AI-driven edits like any other automated CAD edit — work on copies of important files.

## Current status

| Item | Status |
| :--- | :--- |
| Current release | **v0.8.0** (`package.json`, 89 MCP tools + 3 host meta-tools; SPADA `CADSpecVerifier`, `AssemblyGraphIR` executor, `deferNonCoreTools`, `solidworks_get_window_context`, in-memory context budget, Win32 Overlapped pipe timeout) |
| DSH plugin catalogue | Submission manifest tracks **v0.8.0** (`docs/submission/tan000tan__dsh-solidworks.yml`); live catalogue reflects the latest merged PR |
| Real SolidWorks verification | Windows 11 x64 + SolidWorks 2026 SP4.1: v0.8.0 D4 flagship suite + D1–D3 live proofs + v0.3.2 full-matrix baseline in [docs/verification.md](docs/verification.md) |
| Other SolidWorks versions (unverified) | **Not verified** — claimed compatibility only, no version gate in code |
| Automated tests | `npm run test:all`: 221 assertions across 20 suites, plus 58 Python suites (469 cases); see [docs/verification.md](docs/verification.md) |
| Drawings / DFM / FEA / motion | Registered tools that have not been exercised on real hardware to the same depth as part and assembly modelling |
| Mock-only coverage | The fake-COM layer covers policy, schema and error paths, not real SolidWorks behaviour |

Two caveats about that table. Passing automated tests means the plugin's own code behaves as designed against stubs and invariants, not that an arbitrary SolidWorks geometry operation will succeed. And `native/SwFastPathAddin/` early-bound named-pipe C# acceleration remains optional and unverified end-to-end against live COM (`com` remains the default backend).

## Known limitations

- Windows only. There is no macOS or Linux build, because SolidWorks has none.
- Real-machine coverage is concentrated on SolidWorks 2026 SP4.1 and on a subset of tools; unlisted tools are `unverified`, not "working".
- `read-only` is the default, so a new installation cannot model anything until you change the mode.
- Shadow backups cover the dimension-modification path, not every geometry edit.
- Long-running rebuilds and drawings can exceed the per-call timeout (default 300 s) and must be retried.
- SolidWorks modal dialogs block COM calls; the plugin fast-fails instead of hanging and exposes `solidworks_get_window_context` for diagnosis, but the user or Computer Use must dismiss the dialog.
- Educational, student and network-licence editions are not systematically tested.
- The default `read-only` tool set is not uniformly healthy across the v0.3.2 baseline: of the 26 read-only tools published by default, some legacy inspection items remain `blocked` or `failed` when preconditions are missing.
- `sheet_metal_edge_flange` (`InsertSheetMetalEdgeFlange2`) returns `None` under SolidWorks 2026 SP4.1 late-binding COM despite semantic edge selection succeeding; `D-13` (`solidworks_pack_and_go`) external reference traversal remains a known COM limitation.

## Documentation

| Document | Contents |
| :--- | :--- |
| [INSTALL.md](INSTALL.md) | Prerequisites, setup, MCP registration, success checks, uninstall and recovery |
| [docs/ADVANCED-CONFIG.md](docs/ADVANCED-CONFIG.md) | `pythonPath`, local `.venv`, mirrors, timeouts, approval TTLs, multi-profile setup |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Python, pywin32/COM, network, MCP startup and SolidWorks connection failures |
| [docs/FEATURE_MATRIX.md](docs/FEATURE_MATRIX.md) | Tool-by-tool capability and verification matrix |
| [docs/verification.md](docs/verification.md) | What was actually run, on which versions, and what was not |
| [CHANGELOG.md](CHANGELOG.md) | Release history |
| [README.zh.md](README.zh.md) | Chinese README, plus the mirrored Chinese docs under `docs/*.zh.md` |

## Feedback

- Bug: open <https://github.com/tan000tan/dsh-solidworks/issues/new/choose> and pick **Bug report**; include the plugin version, DSH version, SolidWorks version and the exact tool name.
- Installation failure: pick the **Installation problem** template at the same link and paste `doctor --json` and `doctor --profile --json` output.
- Real-machine result: pick the **Real SolidWorks validation report** template — reports from versions other than 2026 SP4.1 are especially useful.
- Security: do not open a public issue; follow [SECURITY.md](SECURITY.md).

## License

- Plugin host and glue: [AGPL-3.0-only](LICENSE).
- Vendored automation engine under `vendor/`: MIT, see [NOTICE](NOTICE).
