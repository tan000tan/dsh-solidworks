# 单机实验室真机迁移验收手册（Live Verification Runbook）

本手册用于在具备正版 **SolidWorks 2026** 授权的独立实验室 Windows 工作站上，完成 `feat/v0.8.2`（轨 A）与 `feat/v1.0-next`（轨 B）的真机闭环验收。所有命令均为纯脱敏模板，请先在 PowerShell 会话中替换以下占位符变量。

```powershell
# 统一占位符定义（按实验室实际环境填写，严禁提交到版本库）
$REPO_ROOT    = "<REPO_ROOT>"         # 仓库根目录
$VENV_PYTHON  = "<VENV_PYTHON>"       # 隔离 Python 虚拟环境解释器路径（如 <REPO_ROOT>\.venv-dsh-sw\Scripts\python.exe）
$LAB_TEMP     = "<LAB_TEMP>"          # 实验室专用临时目录（需具备读写权限）
$TARBALL_PATH = "<TARBALL_PATH>"      # dsh-solidworks-0.8.2-dev.tgz 路径
$LEDGER_FILE  = "<LEDGER_FILE>"       # 隔离所有权账本 JSON 文件路径（例如 $LAB_TEMP\owned_ledger.json）

New-Item -ItemType Directory -Force -Path $LAB_TEMP | Out-Null
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:TEMP = $LAB_TEMP
$env:TMP  = $LAB_TEMP
$env:DSH_OWNED_LEDGER_PATH = $LEDGER_FILE
$env:DSH_SW_ORACLE_PYTHON  = $VENV_PYTHON
```

---

## 一、前置核验清单

进入轨 A / 轨 B 之前，必须逐项核验并通过以下检查：

1. **正版 SolidWorks 2026 桌面环境**
   - 已完成合法授权激活，无许可证过期、插件加载异常、恢复文档或升级提示弹窗；
   - **零预开零件要求**：启动 SolidWorks 后保持空会话（零打开的 `.SLDPRT` / `.SLDASM` / `.SLDDRW` 文档），避免污染 `owned_ledger` 所有权账本或触发未保存关闭拦截。
2. **Node.js 与构建工具链**
   - Node.js 版本 `>= 22.12`（对齐 `package.json` 的 `engines.node`）；
   - Windows 内置 `.NET Framework 4.8`（`Framework64\v4.0.30319\csc.exe`）可用。
3. **Python 隔离虚拟环境依赖**
   - 必须安装齐备以下全部 8 个包：`mcp`、`pywin32`、`numpy`、`scipy`、`trimesh`、`shapely`、`Pillow`、`pymupdf`。
4. **一键环境自检命令**

```powershell
# 核验 Node.js 版本与无残留桌面文档
node -v
Get-Process -Name SLDWORKS,SwCoreHost -ErrorAction SilentlyContinue | Select-Object Name,Id,MainWindowTitle

# 核验 Python 虚拟环境全部 8 项依赖（严禁缺项或触发字节码写入）
& $VENV_PYTHON -B -c "
import importlib, sys
mods = ['mcp', 'win32com.client', 'numpy', 'scipy', 'trimesh', 'shapely', 'PIL', 'pymupdf']
missing = []
for m in mods:
    try:
        mod = importlib.import_module(m)
        print(f'OK   {m}: {getattr(mod, \"__version__\", \"installed\")}')
    except Exception as exc:
        missing.append((m, str(exc)))
        print(f'FAIL {m}: {exc}')
sys.exit(1 if missing else 0)
"
```

---

## 二、轨 A：`feat/v0.8.2` 终验与封版路径

> 目标：在冻结 `0.8.1` 的基础上，通过 `dsh-solidworks-0.8.2-dev.tgz` 完整打穿 R4-HELL Part 2 真机全链路，确认全部遗留门禁闭环后再升版 `0.8.2` 合入 `main`。

### A.1 安装待验包并确认插件状态

```powershell
Set-Location $REPO_ROOT

# 在隔离目录安装候选包（避免污染现有主环境）
$LAB_PLUGIN_DIR = Join-Path $LAB_TEMP "dsh-sw-v082-lab"
New-Item -ItemType Directory -Force -Path $LAB_PLUGIN_DIR | Out-Null
Set-Location $LAB_PLUGIN_DIR
npm.cmd init -y | Out-Null
npm.cmd install $TARBALL_PATH

# 核验安装版本、工具清单与自检（零 SolidWorks 写操作）
npx.cmd dsh-solidworks doctor --json
npx.cmd dsh-solidworks list-tools --mode full --json | Out-Null
npx.cmd dsh-solidworks selftest
```

### A.2 重跑 R4-HELL Part 2（5 大必打穿验收项）

保持 SolidWorks 2026 在空会话状态运行，将工作根目录加入允许白名单后，逐项执行 R4-HELL Part 2 真机验证并保存证据至 `$LAB_TEMP\r4_part2_evidence\`：

| 关卡 | 必打穿验证目标 | 合格判据 |
|---|---|---|
| **G4 总成配合** | 多组件插入、世界毫米（mm）位姿变换、同心/重合/距离配合与过盈/间隙检查 | 配合零过约束/零失败，过盈与间隙回读值与理论值误差在公差内 |
| **G6 真 2×2 PNG 盲审** | 真实无染色 2×2 多视图截图导出与 3D→2D Set-of-Mark（SoM）投射拼图盲审 | `coloring_applied === false`、`overlap_pairs === 0`、文件 `<= 256 KB`（无 `MAX_BYTES_EXCEEDED`） |
| **G7 真 PyMuPDF 工程图** | 真实导出 A3 矢量工程图 PDF 并运行 `pdf_layout_oracle` 审查与防碰撞校验 | `dim_dim_overlap === 0`、`dim_view_overlap === 0`、`out_of_border === 0`、`cjk_or_encoding_defect === []`（且边缘压盖标题栏尺寸未被误丢弃） |
| **G2 钣金折边** | 钣金基体法兰 + 边线法兰（`edge_flange`）+ 展开 DXF 导出 | 折弯角度/内半径/展平尺寸回读准确，无异常弹回 |
| **G8 单位制** | 文档单位切换（mm/in/deg/decimals）与真实回读核对 | 写入后回读值 100% 匹配请求单位（零“报 ok 但回读纹丝不动”假成功） |

### A.3 封版升版与合入 `main`

全部 5 项真机门禁均取得可审计原始证据（JSON 回读、PNG、PDF、DXF）且全绿后，方可按以下顺序执行封版：

```powershell
Set-Location $REPO_ROOT
git checkout feat/v0.8.2
# 核验工作区干净并完成所有离线回归测试后：
# 1. 将 package.json 与发布元数据升版至 0.8.2，更新 CHANGELOG.md
# 2. git commit 封版提交，合入 main 并打标签 v0.8.2
# 3. 验收结束后仅清理本次任务创建的临时文件与隔离账本
```

---

## 三、轨 B：`feat/v1.0-next` 真机影子差分与 50 题基准

> 目标：验证无 PIA 零依赖原生宿主 `SwCoreHost.exe` + `oracle/` 几何/视觉/工程图预言机 + PTC 15 正交原语在真实 SolidWorks 2026 会话下与旧链路 `legacy_89` 完全对齐或实现严格增强。

### B.1 编译原生宿主（`--mode=nopia`）

```powershell
Set-Location $REPO_ROOT

# 编译零 PIA 依赖（IDispatch + ROT）SwCoreHost.exe，并核验外部 Interop 引用数 === 0
node scripts/build-sw-core-host.mjs --mode=nopia --out (Join-Path $LAB_TEMP "SwCoreHost.exe") --json
```

> 说明：确认输出中 `interopReferences === 0`（或反射检查零外部 `SolidWorks.Interop.*` 程序集依赖）。

### B.2 执行真机影子差分对账（`--mode=live`）

```powershell
Set-Location $REPO_ROOT

# 1. 离线回放基线对照（确认 0 DRIFT）
node scripts/run-shadow-diff.mjs --mode=replay --json > (Join-Path $LAB_TEMP "shadow_replay.json")

# 2. 真机影子差分探活与对账（需保持 SolidWorks 2026 已启动且无弹窗）
node scripts/run-shadow-diff.mjs --mode=live --json > (Join-Path $LAB_TEMP "shadow_live.json")
$LASTEXITCODE
Get-Content (Join-Path $LAB_TEMP "shadow_live.json")
```

> 说明：若当前未检测到运行中的 SolidWorks 实例，命令将显式返回 `PENDING_LIVE_SW` 与退出码 `3`（绝不虚标 `PASS`）。

### B.3 执行 50 题基准测试（`--mode=live`）

```powershell
Set-Location $REPO_ROOT

# 1. 离线 Schema 与 16 道离线题基线核验
node bench/runner.mjs --mode=offline-validate --json > (Join-Path $LAB_TEMP "bench_offline.json")

# 2. 真机 50 题基准入口（含 34 道 live_solidworks 题）
node bench/runner.mjs --mode=live --json > (Join-Path $LAB_TEMP "bench_live.json")
$LASTEXITCODE
Get-Content (Join-Path $LAB_TEMP "bench_live.json")
```

### B.4 主入口切换评估判定门槛（缺一不可）

仅当以下全部门槛同时满足时，方可启动将 `ptc_15` 评估为主入口（或替换 `lib/index.js` 默认路径）的决策评审：

1. **影子差分零漂移**：`shadow_live.json` 中 **`drift_count === 0`** 且 `blocked_count === 0`，全部用例结论严格为 **`PASS`** 或 **`UPGRADED`**（B-Rep 法向点积 `>= 0.9999`、直边共线 `>= 0.999`、中点 L2 `<= 0.05 mm`、圆直径误差 `<= 0.02 mm`、体积相对误差 `<= 1.0%`、包围盒轴向误差 `<= 0.5 mm`，无任何 `NaN`/`Infinity` 或零法向静默通过）；
2. **50 题基准全绿**：16 道离线题与 34 道真机题（合计 50/50）无 `FAIL`、无 `DRIFT`、无 `PENDING_LIVE_SW` 残留；
3. **安全与红线零退化**：`PTC_15_MAP` 保持无原型键安全拒绝（`UNKNOWN_PTC_PRIMITIVE`）、`sw_modify:delete_owned` 与 `NEVER_AUTO` 动作在 `autoApproveHighInAllowedRoots: true` 下仍严格拦截并返回 `CONFIRMATION_REQUIRED`、全量单位契约拒绝 `*_m` / `*_rad`；
4. **环境卫生回收**：实验结束确认 `SLDWORKS` 无僵尸实例与弹窗、`SwCoreHost` 进程归零、无残留 `__pycache__`/`.pyc`，并妥善归档 `$LAB_TEMP` 下的 JSON/PNG/PDF/DXF 证据。
