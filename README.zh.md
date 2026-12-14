[![Release](https://img.shields.io/badge/version-0.8.1-blue.svg)](https://github.com/tan000tan/dsh-solidworks/releases)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL%203.0-green.svg)](LICENSE)
[![Platform: Windows x64](https://img.shields.io/badge/Platform-Windows%20x64-lightgrey.svg)](docs/INSTALL.zh.md)
[![SolidWorks: 2026 tested](https://img.shields.io/badge/SolidWorks-2026%20tested-brightgreen.svg)](docs/verification.zh.md)

# dsh-solidworks

> 一个 MCP 服务器 + DeepSeek Harness 插件，把 AI 助手接上你自己电脑上正在运行的 SolidWorks：它可以读取模型、测量模型，并在你选定的权限模式和你的确认之下创建和修改几何。

- 插件包：`dsh-solidworks`，AGPL-3.0-only
- 执行引擎：`solidworks-automation-skill` Python MCP 服务器（MIT，内嵌于 `vendor/`，见 `NOTICE`）
- 英文文档：[README.md](./README.md)
- **实机 Live Proof（SolidWorks 2026 SP4.1）**：[docs/live-proof/README.zh.md](docs/live-proof/README.zh.md) —— 钣金安装支架（`28575.72 mm³`、DXF）、三零件轴系装配体（`49392.54 mm³`、0 干涉、PDF）、L 型支架与法兰座（`21250.0 mm³` / `64795.35 mm³`），以及 **v0.8.0 复杂腔体零件与内联装配体**（`35448.88 mm³` SPADA 验收通过 + `35626.60 mm³`、`0` 干涉）

| 钣金安装支架 (D1) | 多零件轴系装配体 (D2) |
| :---: | :---: |
| ![钣金安装支架](docs/live-proof/case1_bracket_iso.png) | ![多零件轴系装配体](docs/live-proof/case2_assembly_iso.png) |

---

## 这是什么

`dsh-solidworks` 在本机启动一个 MCP 服务器，通过 COM API 驱动 SolidWorks。DeepSeek Harness（或任意标准 MCP 客户端）与该服务器通信，于是对话式 AI 可以处理已经打开的 CAD 文档，也可以替你打开文档再处理。

- **纯本地**：服务器运行在你的 Windows 机器上，控制的是同一台机器上的 SolidWorks，不涉及任何云端 CAD 服务。
- **不是 CAD 替代品**：它调用的是脚本本来也能调用的那些 SolidWorks 操作，限制也一样。
- **不是宏录制器**：每个动作都是一次显式的 MCP 工具调用，参数由调用方给出。
- **没有在所有 SolidWorks 版本上验证过**：见[当前状态](#当前状态)与 [docs/verification.zh.md](docs/verification.zh.md)。

## v0.8.0 旗舰架构亮点

### 1. DSH 0.3.0-rc.1 原生适配与低上下文税

- **`deferNonCoreTools` 按需延迟加载（`lib/index.js`）**：默认保持 `12` 个核心常驻白名单项（`CORE_EAGER_TOOLS`）即时加载，对 DSH 0.3.0+ 宿主为其余 `77` 个延迟加载项附加 `deferLoading: true`，在旧版宿主拒收未知字段时自动剥离重试降级。
- **纯内存上下文预算限流（`max_inline_bytes`）**：`solidworks_list_edges` 与 `solidworks_extract_brep_graph` 强制执行纯内存 UTF-8 JSON 字节上限（默认 `16384`，传 `0` 关闭），零磁盘写入，超限时输出结构化统计摘要、`truncated: true`、`omitted_*` 计数与引用 100% 自洽的 B-Rep 保留子图。
- **Codex TOML 配置导出**：`npm run mcp-config -- --format codex` 在原有 JSON 之外支持直接生成标准 Codex `[mcp_servers.solidworks]` TOML 片段。

### 2. API + DSH 官方 Computer Use 混合架构

- **无锁零 COM 窗口探测**：`solidworks_get_window_context`（`READ`）纯 Win32 采集 `SLDWORKS.exe` 主窗口坐标、活动文档标题、中文 `#32770` 模态弹窗列表与 UIPI 提权风险，完全不抢占 `_sw_lock` 也不触发 COM。
- **与官方 Computer Use 协同救场**：专为配合 `@deepseek-ai/dsh-cua-windows`（`dsh --profile cua-mcp`、`cua_run_code`）设计，弹窗排查或桌面交互无缝协同，绝不侵占宿主唯一 `ctx.computerUse` 槽位。

### 3. 复杂零件与多零件装配体 IR + SPADA 几何 TDD 闭环

- **复合草图与 5 类高级特征**：`SKETCH_2D` 支持多图元 `entities`、闭合 `profile_points` 与 `sketch_fillets`；`CADGraphExecutor` 支持 `REVOLVE_CUT`、`SHELL`、`MIRROR`、`DRAFT`（`InsertMultiFaceDraft`）与 `COMBINE`，并由 JS/Python 双层 AST/递归下降符号尺寸沙箱（`_m`/`_mm`/`_deg`/`_rad`）防护。
- **声明式装配体级 IR（`solidworks_execute_assembly_graph`）**：在受控 `_asm_parts/` 目录内联构建子零件（含显式 `save_path` 覆写保护），按 `Unfix -> Transform -> Fix` 顺序施放并旋转组件，通过 `MateGroup` 差分校验的 `concentric`/`coincident`/`distance`/`parallel` 配合完成装配，叠加零干涉检测与严格三步回滚。
- **SPADA 确定性几何 TDD 验收（`verification_spec`）**：校验 `min_volume_mm3`/`max_volume_mm3`、`expected_bbox_mm`、`expected_solid_bodies`、`max_interference_count` 与 `required_features`，几何断言未通过前禁止写盘（`defer_save`），并在 `close_on_finish=true` 时可靠关闭新建文档。

### 4. SolidWorks 2026 SP4.1 D4 实机硬资产预览

| 复杂拔模/抽壳/旋转切除腔体零件 (D4-1) | 双内联衬套与销轴装配体 IR (D4-2) |
| :---: | :---: |
| ![复杂腔体零件](docs/live-proof/case4_complex_part_iso.png) | ![双内联衬套装配体](docs/live-proof/case4_assembly_iso.png) |

## 能做什么

| 领域 | 已提供的工具能力 |
| :--- | :--- |
| 零件建模 | 新建文档、复合草图、拉伸、旋转/旋转切除、圆角、倒角、抽壳、拔模、组合、阵列、镜像、孔特征 |
| 装配体 | 声明式装配体 IR（`solidworks_execute_assembly_graph`）、添加并固定零部件、重合/距离/同轴配合、干涉检查 |
| 工程图与导出 | 生成工程图、审阅工程图、导出当前文档、批量导出、装配体 BOM、打包、STEP/DXF |
| 检查 | 质量属性、包围盒、限流边线列表、B-Rep 拓扑图、STEP 特征识别、配置、无锁窗口上下文 |
| 尺寸与属性 | 识别尺寸、尺寸影响分析、安全改尺寸、`EquationMgr` 全局变量方程、自定义属性、单位 |
| 复核与验收 | SPADA `verification_spec`、多视角 `solidworks_review_active`、排除已复核实体、自愈特征图闭环 |
| 诊断 | 环境体检、插件状态、工具清单、策略与审计诊断、Win32 Overlapped 管道后端 |

当前经 MCP 注册 **89 个 MCP 工具 + 3 个宿主元工具**（`solidworks_status`、`solidworks_confirm`、`solidworks_setup_runtime`）。逐个工具的状态——已实现、已注册、自动化测试通过、真实 SolidWorks 通过、尚未验证——见 [docs/FEATURE_MATRIX.zh.md](docs/FEATURE_MATRIX.zh.md)。

上面的能力列表并不是同等成熟。沿用自 v0.3.2 的 71 工具全量真机走查基线里，**v0.3.2 基线共 71 项，其中 33 项 `verified`（其中 7 项只验证了主路径）、13 项 `failed`、24 项 `blocked`**（缺前置条件，例如无 Motion 许可、目标不是 ActiveDoc）。随后在 SolidWorks 2026 SP4.1 上的定向复测与实机大考验证了 D-01..D-12、D1–D3 全链路以及 **v0.8.0 D4 旗舰套件**（`35448.8756 mm³` 复杂零件、`35626.6032 mm³` 零干涉装配体、`cua_ready=true`）；`D-13`（`pack_and_go` 复杂外部引用）与 Motion/FEA 求解器仍未完整实机闭环。依赖某个工具前先看 [docs/verification.zh.md](docs/verification.zh.md)，返回成功只说明调用跑到结束，不代表未覆盖路径的几何一定正确。

## 运行要求

| 组件 | 要求 |
| :--- | :--- |
| 操作系统 | Windows 10 或 Windows 11，64 位 |
| SolidWorks | 桌面版已安装、至少手动启动过一次、许可证已激活 |
| DeepSeek Harness | `>=0.1.7-rc.2`（支持 DSH `0.3.0-rc.1` `deferNonCoreTools` 与 CUA 协同） |
| Node.js | `>=22.12` |
| Python | 3.10+ 64 位，或使用 DSH 自带的 Python 运行时 |

DeepSeek Harness 是宿主应用：插件运行在它里面，无法替你安装它。如果你是从 DSH 插件目录来到这里的，说明宿主已经装好；否则请先装好 DeepSeek Harness，并确认 `dsh --version` 输出 `>=0.1.7-rc.2` 再继续。

本项目只在 **SolidWorks 2026 SP4.1** 上做过真机验证。其他版本属于**未验证**：代码里没有版本门控，也没有这些版本的真机证据，见[当前状态](#当前状态)。

**兼容性自检（约 3 分钟）。** 在你自己的机器上：(1) 运行 `node bin/dsh-solidworks.js doctor --json`，确认 `solidworks.installed` 为 `true`；(2) 在 SolidWorks 里打开一个已知零件，依次调用 `solidworks_health_check` 与 `solidworks_mass_properties`；(3) 把返回的数字与 SolidWorks 里「评估 → 质量属性」显示的数值对照。三步都对得上，说明只读访问在你的版本上可用；第 2 步或第 3 步失败，就把你的版本当作未验证，而不是默认它能用。

## 安装

```cmd
npm run setup
npm run doctor
```

`npm run setup` 会在插件目录准备独立 `.venv` 与依赖，不改系统 Python；以 DSH Bundle 模式（`dsh.profile.bundles`）安装时，`setup` 会自动跳过向 `cordis.patch.yml` 写入重复条目。`npm run doctor` 输出 JSON 体检报告；当本机或 DSH 内置 Python 缺少 `mcp`/`pywin32` 时，插件与诊断会直接给出包含实际插件路径的一行可复制 `setup` 命令。之后在 DSH 里启用插件即可开始对话。

整条安装路径都在终端里完成，在已经装好 DSH、Node.js、SolidWorks 的机器上大约需要 10–15 分钟，并且要求你会复制粘贴命令。完整前置条件、setup 会创建什么、如何判断安装成功、如何卸载，见 [docs/INSTALL.zh.md](docs/INSTALL.zh.md)。不要先手工去调 Python 路径——最常见的问题就是解释器不匹配，`docs/INSTALL.zh.md` 里写了这种情况。

## 权限与安全

| 模式 | 行为 |
| :--- | :--- |
| `read-only`（默认） | 只发布读取与分析类工具（89 个中的 26 个）。创建/修改/保存/导出类工具不下发，无法调用。 |
| `standard` | 发布建模类工具；保存、关闭、导出等破坏性工具仍然不下发。 |
| `full` | 破坏性工具可调用，且每次高风险调用都需要宿主应用侧的人工确认。 |

- 默认是 `read-only`。切换模式是一次显式的配置修改，AI 助手无法给自己授权。
- 加参数不能绕过：策略检查与确认校验作用在真实调用上，由插件运行时执行。
- 自助确认已禁用。`solidworks_confirm` **确实注册了**，但它只是一个诊断占位，永远返回 `SELF_APPROVAL_PROHIBITED`；插件无法为自己的高风险调用授权。见 [SECURITY.md](SECURITY.md)。
- 策略门禁在插件运行时里，不在 MCP server 里。绕过 DSH 直连 server 的工具同时也会绕过这层门禁——见 [docs/verification.zh.md](docs/verification.zh.md) 第 4.3 节。
- 文件访问被限制在配置的根目录内，除非你主动放宽，否则不会写到目录之外。
- 它**不能**做到的事：不为 SolidWorks 本身做沙箱，不审计 SolidWorks 发出的每一次 API 调用，也无法阻止一次建模操作产出你并不想要的几何。请像对待任何自动化 CAD 修改一样对待 AI 驱动的修改——重要文件先复制。

## 当前状态

| 项目 | 状态 |
| :--- | :--- |
| 当前版本 | **v0.8.0**（`package.json`，89 个 MCP 工具 + 3 个宿主元工具；SPADA `CADSpecVerifier`、装配体 IR 引擎、`deferNonCoreTools`、`solidworks_get_window_context`、纯内存限流、Win32 Overlapped 管道超时） |
| DSH 插件目录 | 投稿清单已对齐 **v0.8.0**（`docs/submission/tan000tan__dsh-solidworks.yml`）；线上目录随最新 PR 合入同步 |
| 真机验证 | Windows 11 x64 + SolidWorks 2026 SP4.1：含 v0.8.0 D4 旗舰套件、D1–D3 实机证据与 v0.3.2 全量基线，见 [docs/verification.zh.md](docs/verification.zh.md) |
| Other SolidWorks versions (unverified) | **未验证**——仅为标称兼容，代码中无版本门控 |
| 自动化测试 | `npm run test:all`：221 项断言，覆盖 20 个套件，另有 58 个 Python 套件（469 个用例）；具体见 [docs/verification.zh.md](docs/verification.zh.md) |
| 工程图 / DFM / FEA / 运动 | 已注册工具，但真机验证深度不如零件与装配建模 |
| Mock 覆盖 | fake-COM 层只覆盖策略、schema 与错误路径，不代表真实 SolidWorks 行为 |

关于这张表有两点要说明：自动化测试通过代表插件自身代码对着桩与不变量按设计运行，不代表任意 SolidWorks 几何操作必然成功；`native/SwFastPathAddin/` C# 早绑定命名管道加速仍属可选组件，尚未与真实 COM 端到端闭环（默认后端仍为 `com`）。

## 已知限制

- 仅 Windows。没有 macOS/Linux 版本，因为 SolidWorks 本身没有。
- 真机覆盖集中在 SolidWorks 2026 SP4.1 和部分工具；未列出的工具状态是 `unverified`，不等于"能用"。
- 默认 `read-only`，所以新装好之后在改模式之前不能建模。
- 影子备份只覆盖改尺寸路径，不是每次几何修改都备份。
- 重建、出图这类长操作可能超过单次调用超时（默认 300 秒），需要重试。
- SolidWorks 的模态对话框会阻塞 COM 调用；插件会快速失败并暴露 `solidworks_get_window_context` 辅助定位，但弹窗仍需操作员或 Computer Use 关闭。
- 教育版、学生版、网络许可版未做系统测试。
- 默认 `read-only` 发布的 26 项在 v0.3.2 历史基线里并非同等健康：部分历史检查工具在缺少前置条件时仍记为 `blocked` 或 `failed`。
- `sheet_metal_edge_flange`（`InsertSheetMetalEdgeFlange2`）在 SolidWorks 2026 SP4.1 晚期绑定 COM 下语义选边可成功但特征调用返回 `None`；`D-13`（`solidworks_pack_and_go`）复杂外部引用遍历仍受 COM 限制。

## 文档

| 文档 | 内容 |
| :--- | :--- |
| [docs/INSTALL.zh.md](docs/INSTALL.zh.md) | 前置条件、安装、MCP 注册、成功判断、卸载与恢复 |
| [docs/ADVANCED-CONFIG.zh.md](docs/ADVANCED-CONFIG.zh.md) | `pythonPath`、本地 `.venv`、镜像源、超时、确认有效期、多 Profile |
| [docs/TROUBLESHOOTING.zh.md](docs/TROUBLESHOOTING.zh.md) | Python、pywin32/COM、网络、MCP 启动、SolidWorks 连接失败 |
| [docs/FEATURE_MATRIX.zh.md](docs/FEATURE_MATRIX.zh.md) | 逐工具的能力与验证矩阵 |
| [docs/verification.zh.md](docs/verification.zh.md) | 实际跑过什么、在哪些版本上跑、什么没跑 |
| [CHANGELOG.md](CHANGELOG.md) | 版本变更历史 |
| [README.md](README.md) | 英文 README，以及 `docs/*.md` 下的英文文档 |

## 反馈

- Bug：打开 <https://github.com/tan000tan/dsh-solidworks/issues/new/choose> 选 **Bug report**，附上插件版本、DSH 版本、SolidWorks 版本和准确的工具名。
- 安装失败：在同一入口选 **Installation problem** 模板，并粘贴 `doctor --json` 与 `doctor --profile --json` 的输出。
- 真机结果：选 **Real SolidWorks validation report** 模板——非 2026 SP4.1 版本的报告尤其有价值。
- 安全问题：不要开公开 issue，按 [SECURITY.md](SECURITY.md) 的方式报告。

## 许可证

- 插件宿主与胶水层：[AGPL-3.0-only](LICENSE)。
- `vendor/` 下内嵌的自动化引擎：MIT，见 [NOTICE](NOTICE)。
