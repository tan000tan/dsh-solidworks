# SCHEMA.md — 核心数据契约与环境变量协议

## 1. `sw-guard.json` 事务日志契约

### 1.1 路径解析优先级 (`resolve_guard_journal_path`)
1. 显式构造参数 `journal_path`；
2. 环境变量 `DSH_SW_GUARD_PATH`（非空时取其绝对路径）；
3. 默认用户数据目录：`%LOCALAPPDATA%\dsh-solidworks\sw-guard.json`（若 `LOCALAPPDATA` 缺失则回退 `<HOME>/dsh-solidworks/sw-guard.json`）。

> 约束：严禁回退写入 `Path.cwd()` 或插件源码目录（防止污染包目录与并发冲突）。

### 1.2 JSON 结构
```json
{
  "pid": 12345,
  "prefs": {
    "75": 203
  },
  "types": {
    "75": "integer"
  }
}
```

- `pid` (`int`): 写入该事务日志的进程 PID。`recover_if_dirty()` 发现 `pid == os.getpid()` 时跳过恢复（保护同进程活跃事务）。
- `prefs` (`dict[str, bool | int]`): 键为 SolidWorks UserPreference ID 字符串，值为修改前原始值；同一 `pref_id` 首次记录后不可覆盖。
- `types` (`dict[str, "toggle" | "integer"]`): 显式类型标记；缺失时向下兼容按 `isinstance(val, bool)` 先于 `int` 推断。
- **原子写入**：先写同目录临时文件再通过 `os.replace()` 原子替换目标文件。
- **损坏隔离**：JSON 解析失败或缺少有效 `dict` 结构时，重命名为 `*.corrupt` 并返回 `{"recovered": 0, "corrupt": True}`。
- **凭证保留**：COM 恢复过程若发生异常，保留日志文件并返回错误计数，仅当合法项全部恢复成功后执行 `unlink()`。

## 2. `session_health` 字段契约

由 `SessionHealthMonitor.status()` 生成，并作为可选字段附加于 `solidworks_connect`、`solidworks_health_check`、`solidworks_recover` 返回体：

```json
{
  "op_count": 0,
  "last_latency_ms": 0.0,
  "max_observed_ms": 0.0,
  "degraded": false,
  "warning": null
}
```

- `op_count` (`int`): 当前 SolidWorks 会话周期内已记录的实际 COM 执行次数（仅统计 `load_automation and requires_lock` 且未因锁超时/连接前置错误中断的调用）。
- `last_latency_ms` (`float`): 最近一次 COM 操作段耗时（毫秒，保留 2 位小数，不含 `_sw_lock.acquire` 等待耗时）。
- `max_observed_ms` (`float`): 当前会话观测到的最大单次 COM 耗时（毫秒）。
- `degraded` (`bool`): `op_count >= max_ops_threshold`（默认 `100`）或 `last_latency_ms >= max_latency_ms`（默认 `5000.0`）时为 `true`。
- `warning` (`string | null`): `degraded == true` 时提供中文预警提示，否则为 `null`。

## 3. `SolidWorksBackend` 接口与 `DSH_SW_BACKEND` 协议

### 3.1 `SolidWorksBackend` 抽象接口 (`sw_backend.py`)
- `name: str` — 后端标识（如 `"local-com"`、`"csharp-pipe"`）。
- `connect(**kwargs) -> tuple[sw_app, active_model]` — 建立/附着 SolidWorks 会话。
- `bind_connector(fn)` — 绑定底层连接器函数（`LocalComBackend` 与 `CSharpPipeBackend` 均支持透传，兼容 `server.connect_solidworks` 打桩）。
- `query_edges(model, body_index=None)` / `query_features(model)` / `query_components(asm_model, top_level_only=True)` — 快照查询插槽。
- `describe() -> dict` — 诊断描述。
- `close() -> None` — 释放后端资源。

### 3.2 `DSH_SW_BACKEND` 环境变量协议
仅当全局 `_active_backend is None` 时生效（显式 `set_backend()` 始终具有最高优先级）：
- 未设置 / `"com"`（默认，大小写不敏感）：惰性初始化 `LocalComBackend()`；
- `"auto"` / `"pipe"`：惰性初始化 `CSharpPipeBackend(fallback=LocalComBackend())`（通过 `WaitNamedPipeW(pipe_name, 50)` 非阻塞探测管道可用性，不可用或未下沉方法透明回退 `LocalComBackend`）；
- 其他非法值：安全回退 `LocalComBackend()`。
