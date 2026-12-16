<div align="center">

<img src="hgkda/harness-plugin/assets/logo.svg" alt="HG-KDA" width="88" height="88">

# HG-KDA

**Hardware-Grounded Kernel Design Agent**  
面向 Ascend NPU、NVIDIA GPU 与海光 DCU 的证据驱动算子诊断和优化平台

[完整使用流程](#完整使用流程) · [核心能力](#核心能力) · [支持后端](#支持后端) · [文档导航](#文档导航) · [参与开发](#参与开发)

</div>

HG-KDA 将硬件采集、源码与编译产物分析、结构化知识和正式评测连接成可追溯的优化工作流。Python 工具负责解析和证据管理，agent skill 为模型提供流程指导；模型由调用它的宿主提供。这里也包含 Ascend 算子交付、合同、检查和绑定证据。

> **边界说明：** 性能结论来自绑定当前源码与评测合同的正式评测。预检、静态筛查、模拟器数据和 profiler 采样各自回答不同问题，不能替代端到端评测。

## 核心能力

- **证据绑定诊断**：将比较结果、候选源码身份、编译信息、决策、审查和评测结果按运行记录。
- **分层性能分析**：结合成对 profiling、指令热点、源码区域、pipeline 时间线和适用时的模拟器分析定位待验证机制。
- **受约束的优化流程**：固定输入合同与参考，先记录修改前决策，再审查候选路径并执行完整合同评测。
- **多后端与远程执行**：支持 Ascend 工作流，以及 NVIDIA、海光 DCU 的 native harness 工作流；部分 native 工作可在远端设备服务器执行。
- **可复用工具与宿主集成**：提供 Python 包和 CLI、agent skill，以及 omp / DeepSeek Harness 桌面版（dsh）插件与本地只读 dashboard。
- **交付与历史分离**：`operators/` 保存交付版本及其合同和证据；优化运行产生的新候选和结果保存在独立运行目录。

## 完整使用流程

以下以 dsh 插件为主线。从获取仓库开始，完成插件安装、设备配置、单算子优化与结果查看。shell 命令在运行 dsh Host 的控制端执行；`kda_*` 调用由 dsh 会话中的 agent 执行。文中的 `/path/to/...` 需要替换为实际绝对路径。

### 1. 准备控制端与设备

| 位置 | 准备内容 |
| --- | --- |
| 控制端 | Git、Git LFS、Python 3.10+、Node.js 18+、npm、GNU Make，以及支持插件的 dsh CLI / Desktop |
| dsh profile | 配置可用的模型提供方和凭据，确认能进行普通对话；原生多 agent 还需要 Host 的 `subagent` 工具 |
| Ascend 设备环境 | 匹配的 CANN、PyTorch / torch_npu、Triton、采集工具、可用容器与 KGS 服务 |
| NVIDIA 设备环境 | 匹配的驱动、CUDA、PyTorch、Triton，以及固定版本的 native harness；profiling 使用 Nsight 工具 |
| 海光 DCU 设备环境 | 匹配的驱动、DTK、PyTorch、Triton，以及固定版本的 native harness；profiling 使用 rocprof 等工具 |

控制端负责模型、插件、源码与运行记录。设备可以位于同一机器，也可以通过受支持的容器 / SSH 配置访问。Python 服务端使用标准库，dsh 提供 React、MCP manager、skill 和界面服务。完整工具要求见[插件依赖说明](hgkda/harness-plugin/README.md#依赖与工具链)。

### 2. 获取仓库与交付资源

```sh
git clone https://github.com/penley277/Ascend-Optimization.git
cd Ascend-Optimization
git lfs install
git lfs pull
mkdir -p "$HOME/hgkda-work/runs"
```

Git LFS 用于获取示例归档及交付中的二进制原件。环境文件、凭据和活动运行保存在仓库外，以上工作目录可按实际情况调整。后续 Makefile 命令均从仓库根目录执行。

### 3. 安装 dsh 插件

先启动一次 dsh Desktop，初始化 `desktop` profile 并配置模型。退出该 Host 后，从仓库根目录安装。

```sh
make dsh-install DSH_PROFILE=desktop
make dsh-list DSH_PROFILE=desktop
```

`dsh-install` 会检查依赖、JS 语法、版本一致性与 MCP 导入，运行插件离线测试，生成 `dist/hgkda-kernel-design-<版本>.tgz`，再安装到指定 profile。只生成归档可运行 `make dsh-pack`。重新打开 Desktop 后，左侧应出现 **HG-KDA** 面板，会话中可使用 `/kernel-design` 和 `kda_*` MCP 工具。

**远端 dsh Host** 需要在远端控制端获取仓库，并安装到远端实际使用的 profile。以 `remote` 为例，在远端执行以下命令后重启该 Host。

```sh
make dsh-install DSH_PROFILE=remote
make dsh-list DSH_PROFILE=remote
```

如果 Desktop 自带的 dsh 未加入 PATH，可指定其 Node 和 CLI。下例适用于对应的 Linux 安装布局。

```sh
PATH="$HOME/.dsh-desktop/runtime/bin:$PATH" \
make dsh-install DSH_PROFILE=remote \
  DSH="$HOME/.dsh-desktop/runtime/bin/node $HOME/.dsh-desktop/dependencies/dsh/node_modules/@deepseek-ai/dsh/lib/bin.js"
```

Makefile 需要 GNU Make 与 POSIX shell。Windows 原生终端的手动打包、安装方式，以及 SSH Desktop 的连接说明见[dsh 安装指南](hgkda/harness-plugin/README.md#deepseek-harness-桌面版dsh)。

### 4. 让插件探测并保存设备环境

**不需要提前编写环境 JSON。** 在运行 dsh Host 的机器上，从仓库根目录执行：

```sh
make dsh-discover
make dsh-configure
make dsh-doctor
```

也可以在 dsh 会话中让 agent 调用 `kda_discover()`，再调用 `kda_configure(discover=true, distribution="/path/to/Ascend-Optimization", runs_root="/path/to/hgkda-work/runs")`。面板会显示设备环境未保存时的探测结果和待补字段。探测不会发起评测；保存成功后，插件把生成的 JSON 写入 `KDA_HOME/environments/`，并在 `KDA_HOME/config.json` 中登记。已有环境可以继续使用，也可通过 `make dsh-configure ENVIRONMENT=/path/to/existing-env.json` 显式指定。

| 场景 | 插件能探测或补全 | 仅在缺失或不明确时补充 |
| --- | --- | --- |
| 本地 NVIDIA | 可见 GPU 的索引与型号；单卡时用 GPU UUID 锁定设备；查找含 PyTorch/Triton 的 Python | 多卡时从探测结果选择 GPU UUID；补充未找到的设备 Python 或 native harness 路径 |
| 远程 NVIDIA / DCU | 校验用户提供的 `transport` 字段；`doctor` 检查 SSH 和容器可达性 | 目标设备索引、SSH 主机、容器、远端工作目录和容器 Python；不把控制端 GPU 当远端设备 |
| Ascend | 查看本机 NPU 节点；在明确指定的容器里查找单一设备、CANN SDK 和设备 Python | 要使用的 Docker 容器、KGS 服务地址，以及容器里未能唯一确定的设备或解释器 |
| 本地海光 DCU | 在设备节点可见时从 `rocminfo` 识别 Hygon 设备，并检查可找到的 Python | 实际设备索引、native harness，以及未发现的设备 Python |

如果返回 `needs_input`，让 agent 根据 `discovery.missing` / `discovery.errors` 补充缺项，不必重写整份 JSON。例如 NVIDIA 的设备已可唯一确认、只缺评测器时：

```text
kda_configure(discover=true, backend="nvidia", environment_json={"native_harness": "/path/to/harness.py"})
```

多后端时可用 `make dsh-discover BACKEND=nvidia` 限定目标后端；同一后端有多卡时，通过 `environment_json` 提供目标 `device`。涉及 KGS、远程服务器或固定版本 harness 的字段应来自实际部署。完整字段见[后端参考](hgkda/harness-plugin/skills/kernel-design/references/backends.md)；远程 native 配置见[远程执行参考](hgkda/skills/hgkda/references/remote-execution.md)。

### 5. 检查连接与设备权限

在 dsh 会话中调用 `kda_doctor()`，核对分发根、HG-KDA 导入、交付和环境文件。远程 native 运行需要 SSH 与容器检查通过。本地 NVIDIA 需要可见 `/dev/nvidia*`，DCU 需要 `/dev/kfd` 和 `/dev/dri/renderD*`。Ascend 的设备与评测合同仍由后续 runtime 动作检查；探测成功不是预检通过。

Host 使用自定义 `KDA_HOME` 时，命令行应使用同一值。`HGKDA_ENVIRONMENT` 优先于持久配置。配置保存后在面板点“重新检查”；更新插件代码后需要重新加载 Host。

### 6. 选择算子并建立运行

先通过 `kda_operators()` 查看可用名称，再读取选定算子的合同、保留源码 SHA 与交付情况。以 `log10_` 为例，使用新目录建立运行。

```text
kda_operators(operator="log10_")
kda_start(operator="log10_", run_directory="/path/to/hgkda-work/runs/log10-first",
          optimization_policy="performance_first")
```

记下返回的运行 ID 与目录。后续调用中显式传入该 ID，避免多运行时选错候选。`workspace/candidate.py` 是本次运行的候选源码。交付目录保存原件，新的实现和评测记录保存在运行目录。

从 Ascend 交付迁移到 NVIDIA/DCU 时，agent 应先根据 `starter-provenance.json` 和 `context-brief.json` 完成目标后端的 launch、stream 和参数迁移，再评测。默认 `performance_first` 在达到阈值后仍允许继续搜索；若希望达标即停，在创建运行时明确选择 `optimization_policy="target_only"`。

**自定义算子** 可准备包含 `task.json`、单文件初始实现和评测脚本的任务目录。审阅评测命令并确认可信后，让 agent 调用以下入口，再沿用后续决策、审查、预检与正式评测流程。任务的输入合同和结果协议见[任务模式指南](hgkda/harness-plugin/skills/kernel-design/references/task-mode.md)。

```text
kda_start(task="/path/to/my-task", trusted=true,
          run_directory="/path/to/hgkda-work/runs/my-task-first")
```

### 7. 在 dsh 中执行优化

在 dsh 会话中调用 `/kernel-design`，给 agent 提供已建立的运行 ID 和期望的完成条件。可使用以下指令，将占位内容替换为实际值。

```text
使用 kernel-design skill 优化运行 <运行ID> 的 log10_ 算子。
先检查运行状态、目标后端、合同和当前源码 SHA，读取上下文和已有证据。
根据 profiling 和源码/IR 提出可验证假设，修改前登记 decision。
仅修改该运行的 workspace/candidate.py，保持严格 Triton 和原合同语义。
完整审查所有路径与依赖，登记绑定当前 SHA 的 review，再执行 preflight 和完整 evaluate。
根据正式反馈继续优化，保留最佳源码及失败记录，最终报告运行目录、源码 SHA、
正确性结果、正式分数和参考类型。达到约定的完成条件后给出交付结果。
```

每轮按以下顺序执行，工具参数以实际证据和审查内容填写。

| 阶段 | agent 操作 | 产物或检查点 |
| --- | --- | --- |
| 读取上下文 | `kda_status(run="<运行ID>")`、`kda_advance(run="<运行ID>", action="context")` | 当前源码、合同、阶段和知识上下文 |
| 获取诊断证据 | Ascend 按合同用例执行 `pair` / `simulate`；NVIDIA 使用 ncu/nsys；DCU 使用 rocprof 等外部工具 | 绑定源码的采集、源码/IR 与机制判断 |
| 修改前决策 | `kda_record(kind="decision", ...)` | 假设、改动、预期、验证方式、证据路径和未知项 |
| 修改候选 | 编辑运行内 `workspace/candidate.py` | 一轮对应一个可验证机制，保留 shape、dtype、stride、别名与 stream 等语义 |
| 全路径审查 | `kda_record(kind="review", ...)` | 当前 SHA 的完整路径与依赖审查，host bridge 按实际 line/call/reason 声明 |
| 预检 | `kda_advance(run="<运行ID>", action="preflight")` | 编译、静态准入及对应后端的正确性检查 |
| 正式评测 | `kda_advance(run="<运行ID>", action="evaluate")` | 完整合同正确性、full-call 计时、分数与源码绑定 |
| 反馈与下一轮 | 检查正式结果，保留最佳候选或提出下一假设 | trace、历史曲线、失败记录和最佳版本 |

NVIDIA/DCU 和任务模式通过各自的诊断工具获取证据，其 `pair` / `simulate` 动作会返回 blocked。数值精度、用例与计时范围由合同固定，正式结果按后端、设备及参考类别解释。

**需要多 agent 时**，可让宿主为已有运行启动串行角色流程。

```text
kda_swarm(action="start", mode="staged", runs=[{"run": "<运行ID>"}],
          roles=["analyst", "author", "reviewer"], max_parallel=1)
```

dsh 原生模式返回 `delegation` 列表，宿主需要逐项调用内置 `subagent(name, cwd, task)`。角色完成后由宿主调用 `kda_swarm(action="advance", swarm="<swarm ID>", completed=["<运行ID>"])` 推进下一角色，最终调用 `select` 读取正式结果。并行假设使用 `parallel_runs`，每个假设拥有独立运行目录；设备动作由环境锁串行执行。完整操作见[多 agent 指南](hgkda/harness-plugin/skills/kernel-design/references/swarm.md)。

### 8. 查看结果、恢复最佳版本与继续运行

在 dsh 左侧 **HG-KDA** 面板查看“服务器与设备”、运行阶段、轮次、源码 diff、正式评测和历史曲线。会话中也可读取结果。

```text
kda_status(run="<运行ID>")
kda_history(operator="log10_")
kda_dashboard(action="ensure")
```

结果交付应包含以下信息。

| 内容 | 位置或字段 |
| --- | --- |
| 候选实现与 SHA | `workspace/candidate.py`，`kda_status` 的当前源码身份 |
| 决策、证据与轮次 | `trace/` |
| 源码审查 | `source-reviews/<SHA>.json` |
| 预检 | `attempts/<SHA>/preflight.json` |
| 正式结果与被测源码 | `formal-<SHA前缀>/performance-feedback.json`、`audit-final.json`、`candidate.py` |
| 参考与设备身份 | 正式结果中的 `backend`、设备信息、`reference_kind` 和 harness 身份 |

确认完整用例结果和源码证据校验通过，再读取正式分数。历史曲线按设备与参考类别分别展示。当前候选较差时，可按已保存的最佳版本恢复精确源码。

```text
kda_restore(run="<运行ID>", round="best", reason="恢复本运行已验证的最佳源码")
```

恢复后检查当前 SHA 与对应的审查、预检和正式记录。需要新建实验时，可用 `kda_start(operator="log10_", start_from="<原运行ID>", start_source="best", run_directory="/path/to/hgkda-work/runs/log10-next")` 热启动；新运行需要自己的审查、预检与正式评测。

### 9. 常见中断与恢复

| 现象 | 处理方式 |
| --- | --- |
| HG-KDA 面板未出现或 404 | 核对当前 Host 的 profile 和插件安装位置，重新加载对应 Host；检查 `/hgkda/healthz` |
| 环境或设备检查失败 | 检查环境 JSON、设备可见性、SSH、容器、解释器和服务地址，再运行 `kda_doctor` |
| 静态筛查或审查被拒绝 | 按具体问题修复候选；可声明的 host bridge 必须提供匹配的 line/call/reason |
| `already_evaluated` | 读取已保存的同 SHA 正式结果 |
| `FORMAL_EVALUATION_INCOMPLETE` | 查看运行目录中的 `operation.json` / `transport-error.json`，先确认已有操作状态并保留现场 |
| `evidence_verified=false` | 排查声明 SHA 与实际被测源码的差异，该点会被排除出最佳结果 |
| 模型会话中断 | 在新会话提供原运行 ID，让 agent 先读取 `kda_status`、当前源码与 trace 再继续 |

### Python CLI 与其他宿主

独立使用 Python CLI 时可在仓库根目录安装包，并运行离线示例。

```sh
python -m pip install ./hgkda
python -m hgkda doctor
python -m hgkda.runtime --help
```

离线分析示例见[Python 包指南](hgkda/README.md#offline-examples)，omp 安装见[插件指南](hgkda/harness-plugin/README.md#安装)，独立 skill 加载见[skill 部署指南](hgkda/docs/skill-deployment.md)。

## 支持后端

不同后端的采集器、评测合同和证据类型并不相同；结果只应在合同和参考类型兼容时比较。

| 后端 | 当前工作流 | 主要边界 |
| --- | --- | --- |
| Ascend NPU | 成对 profiling、`msprof op simulator`、预检与 KGS 正式评测 | 交付算子遵守严格 Triton 规则；性能结论以真实设备上的正式评测为准 |
| NVIDIA GPU | 基于固定 native harness 的预检与完整调用评测；可结合 Nsight 工具分析 | native 参考与 Ascend/KGS 结果分开记录；插件的通用成对采集能力不等同于 Ascend |
| 海光 DCU | 基于固定 native harness 的预检与完整调用评测；可结合 rocprof 工具分析 | 使用独立的参考类型与评测合同，不与其他后端分数混算 |
| 通用 `task.json` | 按任务声明的源文件、参考和评测器建立运行 | 能力由任务适配器合同决定；不自动获得交付算子的采集、生成或评测能力 |

完整能力矩阵、环境配置和远端执行说明见[后端指南](hgkda/docs/backends.md)与 [HG-KDA skill 后端参考](hgkda/skills/hgkda/references/backends/README.md)。

## 文档导航

| 主题 | 文档 |
| --- | --- |
| Python 包、离线示例、runtime 与能力概览 | [`hgkda/README.md`](hgkda/README.md) |
| omp / dsh 插件安装、配置、工具、多 agent 与 dashboard | [`hgkda/harness-plugin/README.md`](hgkda/harness-plugin/README.md) |
| Skill 的独立部署与使用 | [`hgkda/docs/skill-deployment.md`](hgkda/docs/skill-deployment.md) |
| 后端能力、采集与远程执行 | [`hgkda/docs/backends.md`](hgkda/docs/backends.md) |
| Runtime 参数与显式动作 | [`hgkda/docs/runtime.md`](hgkda/docs/runtime.md) |
| 算子交付版本、合同与证据 | [`operators/README.md`](operators/README.md) · [`operators/index.json`](operators/index.json) |
| 架构、维护和测试入口 | [`development/README.md`](development/README.md) · [`development/docs/architecture.md`](development/docs/architecture.md) |

## 仓库结构

| 路径 | 内容 |
| --- | --- |
| [`hgkda/`](hgkda/) | 可安装 Python 包、runtime、skill、知识库、示例及用户文档 |
| [`operators/`](operators/) | Ascend 算子交付、版本、合同、检查与绑定证据 |
| [`development/`](development/) | 软件测试、维护工具、研究支持材料及开发文档 |
| [`dist/`](dist/) | 插件发布归档 |

公开 Python 包和选定交付不依赖 `development/`。算子索引当前记录 **30 个主线算子，其中 26 个已接受**，另有九个历史记录；以 [`operators/index.json`](operators/index.json) 及各交付清单为准。历史记录不是新的优化任务。

## 参与开发

软件维护和离线测试从[开发指南](development/README.md)开始。运行与测试请使用新的输出目录；不要把环境文件、凭据、缓存、日志或活动运行写入仓库。

提交改动时请保留交付源码、合同、哈希、正式结果及来源身份；不要将新的候选分数覆盖到旧证据上。严格 Triton 交付必须让 Triton 承担设备计算、拷贝、归约、扫描及布局转换。完整约束见 [`AGENTS.md`](AGENTS.md)。

### 软件检查

从仓库根目录运行：

```sh
python -m unittest discover -s development/tests/hgkda -v
python -m unittest discover -s development/tests -p 'test_*.py' -v
```

这些软件检查不等同于设备正确性或性能验收。设备相关变更还需遵循对应的[运行手册](development/runbooks/)。
