# PROJECT_STATE.md — 项目状态单页真相

> 本文件作为跨微循环（MC-1 / MC-2 / MC-3）的状态锚点，每次阶段收口同步更新。

## 1. 版本与分支基线

| 字段 | 当前值 |
| :--- | :--- |
| 当前施工分支 | `feat/v0.7.0` |
| 基线分支 / Commit | `main` @ `fd3eab6` |
| 本地包版本 (`package.json` / `dsh-plugin.json`) | `0.6.0`（发布冻结，MC-1 不升版本号） |
| 线上 DSH 市场已发布版本 | `v0.5.0`（`awesome-dsh-plugin` PR `#20379`） |
| 当前微循环 | **MC-1**：SOP 基线立规 + 底座安全网真接线 + 历史契约拆弹（基于 `fd3eab6` 单原子提交，实际 SHA 以 `git rev-parse --short HEAD` 为准） |
| 门禁状态 | `[本地门禁通过/待MC-2与实机]`（`npm.cmd test`=0；`run_test_all.mjs` 20/20 套件、`206/206` 顶层断言、`54/54` Python 套件 `371` 用例 0 跳过 0 失败；`doc-check.mjs` 28 PASS / 0 FAIL；`fault-injection.mjs` 25/25 PASS） |

## 2. MC-1 关键改动指针

1. **SOP 基线文档（根目录 7 份，未打包进 npm tarball）**：
   - `AGENTS.md`、`PROJECT_STATE.md`、`RUNBOOK.md`、`SCOPE.md`、`SCHEMA.md`、`ARCHITECTURE.md`、`ROADMAP.md`
2. **底座安全网修复与真接线**：
   - `vendor/solidworks-automation-skill/scripts/sw_guard.py`：修复 `SessionHealthMonitor` 重入死锁（`RLock` + `_status_unlocked()`）；增加 `resolve_guard_journal_path()`（禁止落盘 `Path.cwd()`）；`SystemOptionGuard` 支持 `set_integer`、`os.replace` 原子写盘、PID 活跃跳过、`.corrupt` 隔离与 COM 失败保留凭证。
   - `vendor/solidworks-automation-skill/scripts/sw_export.py`：在 STEP AP214 应用级设置（`:31`、`batch_export_formats`、`_export_generic`）真接入 `SystemOptionGuard(sw).set_integer(75, 214)`；不接入文档级 STL（`:48`）。
   - `vendor/solidworks-automation-skill/scripts/sw_connect.py`：新增 `_GUARD_RECOVERED_ONCE` 标志，首次 `connect_solidworks()` 成功拿到 `sw` 后执行非致命 `SystemOptionGuard(sw).recover_if_dirty()`。
   - `vendor/solidworks-automation-skill/mcp-server/server.py`：模块级初始化 `_SESSION_HEALTH` 与 `_LAST_SW_INSTANCE_KEY`；在 `_run_locked` 仅针对 `load_automation and requires_lock` 的实际 COM 执行段计时上报，实例变更时自动 `reset()`；在 `solidworks_connect`、`solidworks_health_check`、`solidworks_recover` 返回附加 `session_health`。
   - `scripts/uninstall.js`：兼容清理历史 `.dsh-sw-guard.json` 及受控清理用户级 `sw-guard.json`（保留 `DSH_HOME`/`DSH_PROFILE_DIR` 隔离测试安全性）。
3. **受控后端路由与口径纠偏**：
   - `vendor/solidworks-automation-skill/scripts/sw_backend.py`：`CSharpPipeBackend` 补齐 `bind_connector` 透传；`is_pipe_available()` 改用 `WaitNamedPipeW(..., 50)` 避免触发服务端 `ReadLine` 空转；`get_backend()` 支持 `DSH_SW_BACKEND`（`com` 默认 / `auto` / `pipe` / 非法回退 `com`），`set_backend()` 优先。
   - `vendor/solidworks-automation-skill/mcp-server/server.py`：`_backend_connect` 改为 `hasattr(backend, "bind_connector")`。
   - `CHANGELOG.md`、`docs/ROADMAP_V06.md`：将 `native/SwFastPathAddin/` 口径纠偏为“独立进程早绑定 Named Pipe 代理（Early-Bound Named Pipe Proxy）”。
4. **历史契约拆弹、基线坏字节定向修复与回归测试**：
   - `scripts/doctor.js`：从 `lib/policy.js` 导入 `RISK_TABLE` 进行动态同源工具数校验（`RISK_TABLE + 3` 元工具 = 86），替换写死的 `73 || 71`。
   - `tests/tool_registry_integrity_test.py`：将装饰器数量校验区间更新为 `[75, 120]`。
   - `lib/policy.js:11-13`、`tests/round2_regression_test.py:4-14,132-133`：MC-1 定向豁免修复基线 `fd3eab6` 遗留的截断 UTF-8 注释/断言文本坏字节（零逻辑/零 `RISK_TABLE`/零断言变更）。
   - `tests/v06_phase1_test.py`、`tests/mc1_safety_wiring_test.py`：补全离线死锁、崩溃恢复、路由、健康探针与 doctor 校验测试。

## 3. 已知非阻断遗留项（Tracked Non-Blocking Tech Debt）

以下已知问题在 MC-1 **刻意保留不改**，已登记待后续微循环处理：
1. `vendor/solidworks-automation-skill/mcp-server/server.py:2772`：`atexit` 清理函数 `_couninitialize()` 中 `from scripts.sw_connect import _GLOBAL_STA_WORKER` 存在大小写笔误（`sw_connect.py` 中实际为 `_global_sta_worker`），被外层 `try/except` 吞掉，排入后续阶段统一治理。
2. `docs/verification.md:7`（及中英文证据口径）：当前提及 `82 MCP tools + 3 host meta-tools`，而 `RISK_TABLE` 实际为 `83` 个 MCP 工具（`83 + 3 = 86`）；`docs/verification.md` 同步更新排入后续版本文档封版阶段。
3. `sw_brep.py`、`sw_symbolic_dfm.py`、`sw_self_heal.py`、`templates/industrial_templates.json` 以及 `native/SwFastPathAddin/` 与真实 SolidWorks 2026 实机联调：明确排入 **MC-2** 接线与实机验证。
