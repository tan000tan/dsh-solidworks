# RUNBOOK.md — Windows PowerShell 运行、测试与排错手册

> 所有命令默认在仓库根目录 `<WORKSPACE>` 下使用 Windows PowerShell 5.1 执行；避免使用 `&&` 或 POSIX 工具，命令之间使用 `;` 并检查 `$LASTEXITCODE`。

## 1. 标准环境变量

```powershell
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONDONTWRITEBYTECODE = "1"
```

- 指定显式 Python 解释器（可选）：
  ```powershell
  $env:DSH_SOLIDWORKS_PYTHON = "<WORKSPACE>\.venv\Scripts\python.exe"
  ```
- 指定事务保护日志路径（可选，离线测试/隔离环境推荐）：
  ```powershell
  $env:DSH_SW_GUARD_PATH = "$env:TEMP\dsh-sw-guard-test.json"
  ```
- 切换后端路由模式（默认 `com`）：
  ```powershell
  $env:DSH_SW_BACKEND = "com"   # 可选: com | auto | pipe
  ```

## 2. 离线与实机测试命令

### 2.1 全量离线门禁（无需 SolidWorks 运行）

```powershell
Set-Location "<WORKSPACE>"
npm.cmd test
node scripts/run_test_all.mjs
node audit/promotion-phase/04-regression-validation/doc-check.mjs
node audit/promotion-phase/04-regression-validation/fault-injection.mjs
```

### 2.2 SolidWorks 2026 实机调试前置自检

1. 确认 SolidWorks 安装目录存在（默认 `<SW_INSTALL_DIR>`）且本地诊断通过：
   ```powershell
   node bin/dsh-solidworks.js doctor --json
   ```
2. 默认策略为 `read-only`；实机建模/保存需在受控测试环境显式授权允许沙箱根目录 `DSH_ALLOWED_ROOTS` 与 `DSH_ALLOW_LAUNCH_SW`。

## 3. 常见故障排查

### 3.1 残留 `SLDWORKS.exe` 进程检测与清理

检查当前是否存在残留进程：
```powershell
Get-Process -Name SLDWORKS -ErrorAction SilentlyContinue | Select-Object Id, ProcessName, StartTime
```
若实机测试后存在无响应残留进程（确认无未保存用户工作后）可执行清理：
```powershell
Stop-Process -Name SLDWORKS -Force -ErrorAction SilentlyContinue
```

### 3.2 `PYTHONUTF8=1` 与中文/空格路径乱码

Windows 中文区域设置下，未开启 UTF-8 模式会导致 Node/Python stdio JSON-RPC 中文字符解码异常或 `UnicodeEncodeError`。请始终确保：
- 宿主派生子进程前已注入 `PYTHONUTF8=1` 与 `PYTHONIOENCODING=utf-8`；
- 在 PowerShell 手工调试 Python 脚本时显式设置 `$env:PYTHONUTF8 = "1"`。

### 3.3 Microsoft Store `WindowsApps\python.exe` 0 字节占位符

Windows 上 `Get-Command python` 可能命中 Store 别名占位符（执行直接弹出商店或返回拒绝访问）。
- 检查来源：`Get-Command python | Select-Object Source`
- 处理方式：在 Windows“应用执行别名”中关闭 `python.exe` / `python3.exe`，或通过 `npm run setup` 创建 `<WORKSPACE>\.venv` 并设置 `DSH_SOLIDWORKS_PYTHON` 指向真实 64 位 Python（`>= 3.10`）。

### 3.4 无代理 / 本地回环排错

本地运行 MCP `stdio` / `streamable-http` 或 Named Pipe 通信时，若系统配置了全局 HTTP 代理（如 `HTTP_PROXY` / `HTTPS_PROXY`），可能干扰本地回环地址访问：
```powershell
Remove-Item Env:HTTP_PROXY, Env:HTTPS_PROXY, Env:ALL_PROXY -ErrorAction SilentlyContinue
$env:NO_PROXY = "localhost,127.0.0.1"
```
同时在排查前核对当前无意外的 SolidWorks 模态弹窗阻塞 COM（可调用 `solidworks_recover` 探测窗口状态）。
