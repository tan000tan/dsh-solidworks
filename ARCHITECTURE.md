# ARCHITECTURE.md — 分层拓扑与依赖方向约束

## 1. 整体分层拓扑

```text
+-------------------------------------------------------------------+
| DeepSeek Harness Host (Node.js ESM: lib/)                         |
|  - lib/index.js   : 插件入口、solidworks_status/confirm/setup_runtime |
|  - lib/policy.js  : RISK_TABLE、模式门控、路径沙箱、单次审批校验    |
|  - lib/discover.js: Python/.venv 探测（屏蔽 Store 0 字节占位符）    |
|  - lib/mcp.js     : JSON-RPC stdio 子进程管理、超时与取消          |
+---------------------------------+---------------------------------+
                                  | MCP over stdio (JSON-RPC)
                                  v
+-------------------------------------------------------------------+
| Python FastMCP Server (vendor/.../mcp-server/server.py)           |
|  - @mcp.tool 路由、Pydantic 参数校验、嵌套路径沙箱前置检查          |
|  - _run_locked() : _sw_lock 互斥 + SessionHealthMonitor 探针计时    |
|  - _backend_connect() : 通过 SolidWorksBackend 路由连接             |
+---------------------------------+---------------------------------+
                                  |
                 +----------------+----------------+
                 v                                 v
+----------------------------------+  +-----------------------------+
| LocalComBackend (默认)           |  | CSharpPipeBackend (可选)    |
|  - sw_connect.connect_solidworks |  |  - WaitNamedPipeW(50ms) 探测 |
|  - 单 STA Worker 线程队列        |  |  - \\.\pipe\dsh_sw_fastpath  |
|  - SystemOptionGuard 恢复与保护   |  |  - 失败/未实现回退 LocalCom  |
+----------------+-----------------+  +--------------+--------------+
                 |                                   |
                 | pywin32 COM (STA)                 | Named Pipe (IPC)
                 v                                   v
+----------------------------------+  +-----------------------------+
| SolidWorks Desktop (SLDWORKS.exe)|  | native/SwFastPathAddin/     |
|  - 可选进程内 sw_addin_host.py    |  | 独立进程早绑定 Named Pipe 代理|
|    (Python COM ISwAddin)         |  | (.NET 8.0 Out-of-Proc Proxy)|
+----------------------------------+  +-----------------------------+
```

## 2. 依赖方向约束

1. **Host → Server 单向控制**：JS 宿主（`lib/`）在工具调用前完成策略裁决与路径规范化；Python 侧（`path_security.py`、`server.py`）执行独立二次 fail-closed 防御，禁止反向信任调用方未校验输入。
2. **纯标准库底座层**：`sw_guard.py`、`sw_backend.py` 顶层不得导入 `pywin32` / `pythoncom` / `win32com`，确保 `solidworks_health_check(start_solidworks=False)` 等无 COM 诊断工具在缺失 COM 依赖时仍可无报错启动。
3. **单 STA 线程序列化**：所有 COM 调用在 `_sw_lock`（`RLock`）保护下经单 STA Worker 线程串行执行；非 COM 工具（`use_lock=False`）不占用 `_sw_lock`，避免队头阻塞。
4. **独立进程代理 vs 进程内插件明确区分**：
   - `native/SwFastPathAddin/`（`CSharpPipeBackend` 对接目标）：为**独立进程早绑定 Named Pipe 代理（Early-Bound Named Pipe Proxy）**，通过 Named Pipe 为 Python 侧提供高频只读查询加速，未连接时透明回退 `LocalComBackend`。
   - `vendor/solidworks-automation-skill/scripts/sw_addin_host.py`：为**进程内 `ISwAddin` 宿主**原型，运行于 SolidWorks 进程内部并负责进程内事件/命令扩展，二者职责边界不可混用。
