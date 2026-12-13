# AGENTS.md — 工程执行规范与安全红线

本文件为 `dsh-solidworks` 仓库的统一 AI / 工程师协作操作规程（SOP）。所有改动均须严格遵守以下启动仪式、架构与安全红线、门禁命令与熔断纪律。

## 1. 固定启动仪式

在任意施工窗口开始修改代码前，必须按顺序执行：
1. 只读核验仓库状态：
   - `git branch --show-current`
   - `git status --short`
   - `git log -n 5 --oneline`
2. 确认当前分支、基线版本与未提交改动边界；禁止在 `main` 上直接施工，所有开发均在受控特性分支（如 `feat/v0.8.0`）进行。
3. 运行起手基线测试 `npm.cmd test`，确认初始环境健康。
4. 通读目标模块源码及对应单元测试后，遵循**先写/补测试，再写实现**的顺序推进。
5. 实机验证必须使用临时隔离目录（`tempfile.TemporaryDirectory`）与隔离账本（`DSH_OWNED_LEDGER_PATH` / `DSH_SW_GUARD_PATH`），并全部脱敏后方可写入 `docs/live-proof/`，收尾必须保证 `SLDWORKS_PROCS=0`。

## 2. 技术与安全红线

- **Vendor 文件计数冻结（205 约束）**：`vendor/solidworks-automation-skill/` 内文件总数必须严格保持与 `NOTICE` 第 15 行声明一致（当前为 `205`），严禁在未同步授权前新增或删除文件；禁止遗留 `__pycache__`、`.pyc` 或 `.dsh-sw-guard.json` 等临时产物。
- **零本机路径泄露**：严禁在任何代码、文档、测试或配置文件中写入开发机绝对路径，统一使用 `<WORKSPACE>`、`<SW_INSTALL_DIR>` 等占位符；该规则由 `tests/package.test.js` 机械强校验。
- **默认只读与高危确认**：`cordis.patch.yml` 默认策略模式必须保持 `read-only`；`write` / `high` 风险工具严格受 `lib/policy.js` 的 `RISK_TABLE` 与 `ctx.approval` 单次参数绑定授权控制，禁止任何形式的自我审批或绕过策略网关。在 `full` 模式下，仅允许通过显式 opt-in 开关 `autoApproveHighInAllowedRoots`（默认 `false`）配合强制非空 `allowedRoots` 启用受控无人值守免批，且永久排除安装与无路径破坏性工具（`AUTO_APPROVE_NEVER_TOOLS`）并写入独立 `policy-auto-approve` 审计事件。
- **宿主本地自检保活**：严禁擅自修改 `lib/index.js` 中 `solidworks_status` 的纯 JS 本地可用性，确保在 Python 运行时缺失或损坏时仍可返回结构化诊断结果。
- **纯标准库隔离**：`vendor/solidworks-automation-skill/scripts/sw_guard.py` 必须保持 100% 纯 Python 标准库实现，严禁导入 `pywin32` / `win32com` / `pythoncom`。
- **路径沙箱 Fail-Closed**：所有文件读写路径必须经 `DSH_ALLOWED_ROOTS` 与物理 `realpath`（含 ancestor walk + Junction 防护）校验。
- **发布冻结约束**：未经明确发布指令，严禁修改版本号、合并回 `main`、打 tag、`git push`、创建 Release 或提交外部市场 PR。

## 3. 全量门禁命令

每次微循环收口前，必须逐项跑通以下离线门禁且退出码均为 `0`（零 `SKIPPED`、零 `EMPTY`）：

1. 核心 Node 套件：
   ```powershell
   npm.cmd test
   ```
2. 全量聚合测试（含 JS + 全部 `tests/*_test.py`）：
   ```powershell
   node scripts/run_test_all.mjs
   ```
3. 文档一致性校验：
   ```powershell
   node audit/promotion-phase/04-regression-validation/doc-check.mjs
   ```
4. 故障注入矩阵（25 项离线场景）：
   ```powershell
   node audit/promotion-phase/04-regression-validation/fault-injection.mjs
   ```
5. 进程与目录清洁核验：
   - 确认 `SLDWORKS_PROCS=0`（离线门禁不残留 `SLDWORKS.exe`）；
   - 确认 `vendor/solidworks-automation-skill/` 文件数严格为 `205` 且无 `__pycache__` / `.pyc` / `.dsh-sw-guard.json`。

## 4. 两击熔断纪律

同一报错或测试失败连续修复 **2 次** 仍未通过时：
- **严禁**削弱、跳过或删改任何既有断言凑绿；
- **立刻停止**继续试错，保留现场，如实汇报完整错误输出、堆栈与已尝试的定位结论。
