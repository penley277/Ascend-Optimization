<img src="assets/logo.svg" alt="HG-KDA" width="64" height="64">

# HG-KDA · 通用算子优化插件

把 [HG-KDA](../..) 通用算子优化平台接入 DeepSeek harness（omp）与 DeepSeek Harness 桌面版（dsh）：证据绑定诊断、候选优化、正式评测与优化历史。已交付的 Ascend 算子继续遵循严格 Triton 规则；NVIDIA、海光 DCU 与通用 task.json 工作流按各自合同执行。插件提供：

- **优化入口**：从交付清单准备运行、执行 `hgkda.runtime` 显式动作、登记修改前决策和逐路径审查、提交 KGS 完整评测。
- **无头循环**：用 `omp -p` 在运行工作区启动子代理，共享同一运行目录和工具。
- **多子代理 swarm**：按独立 run 并行搜索，或在单个 run 内串行执行 analyst/author/reviewer；每个 run 保留独立候选、trace、审查和正式评测。
- **前端**：本地只读 dashboard，展示流程阶段、轮次、决策证据、源码 diff、正式评测、事件时间线和优化历史。
- **历史**：跨运行汇总交付起点、正式评测点、最佳包络与未计分尝试，保留源码与运行身份。
- **服务器导航**：侧栏按服务器汇总运行与算子，服务器名与设备型号分层显示；“服务器与设备”页集中展示各服务器的设备记录。缺少硬件型号的历史记录保留设备选择器，并显示“型号未记录”。

候选源码仍由模型生成；插件不代写目标算子实现，也不把预检或静态筛查当作性能结论。

## 结构

```text
hgkda/harness-plugin/
├── .claude-plugin/plugin.json     插件清单
├── .mcp.json                      stdio MCP server 声明
├── cordis.patch.yml               dsh bundle 层
├── assets/logo.svg                通用算子优化平台标识
├── index.js                       dsh Host 入口（MCP、skill、/hgkda/ dashboard 代理）
├── client.cjs                     dsh 浏览器入口（左侧栏 HG-KDA 面板）
├── skills/kernel-design/SKILL.md  编排与硬约束
├── commands/kda.md                /hgkda-kernel-design:kda
├── server/
│   ├── kda_mcp.py                 MCP 工具与资源
│   ├── kda_cli.py                 同一动作集的 CLI
│   ├── kda_core.py                runtime 包装、trace 解析、历史
│   ├── kda_swarm.py               多子代理计划、角色启动与选择
│   ├── kda_dashboard.py           本地只读 HTTP 服务
│   └── dashboard/                 前端（无构建依赖）
└── tests/                         标准库单元测试
```

```mermaid
flowchart LR
  H[DeepSeek harness / omp] -->|MCP stdio| M[kda_mcp.py]
  H -->|skill + command| S[kernel-design]
  M --> C[kda_core.py]
  C --> R[hgkda.runtime]
  R --> D[(run directory<br/>trace / attempts / formal)]
  C --> D
  M --> W[kda_dashboard.py]
  W --> U[浏览器 dashboard]
  M -->|omp -p| H
```

## 设计取舍

- **MCP 而不是进程内扩展**：runtime 动作、设备采集和 KGS 评测本来就是独立进程；MCP 提供稳定工具 schema、结构化结果和长调用超时，插件不把设备依赖加载进 harness 进程。
- **只读前端**：dashboard 仅绑定 `127.0.0.1`，API 需要随机 token；没有修改接口。运行数据仍以 hgkda 的 trace/正式评测原件为准。
- **标准库实现**：服务端不使用第三方依赖，便于在设备控制端和离线环境安装；前端无构建步骤，静态文件直接由同一服务提供。
- **身份优先**：决策绑定修改前源码 SHA，审查绑定当前候选 SHA，评测按源码 SHA 归档；前端展示 SHA、运行与轮次，不以曲线平滑替代证据。
- **显式动作**：工具一次执行一个 runtime 动作；`kda_launch` 只是启动另一个受约束的 harness 会话，不内嵌自动重试、静默提交或伪造评测。

## 依赖与工具链

| 组件 | 版本或能力要求 | 用途 |
| --- | --- | --- |
| Python | 3.10+ | MCP server、runtime、打包检查和离线测试 |
| Node.js | 18+，与 `package.json` 的 `engines.node` 一致 | dsh Host 加载插件；开发时执行 JavaScript 语法检查 |
| npm | 随所用 Node.js 工具链提供 | 将插件打包为 `.tgz` |
| GNU Make | 开发与发布命令入口 | 执行仓库根目录的 `Makefile` |
| DeepSeek Harness（dsh） | 支持 `dsh.bundle`、`dsh.client` 与 `dsh plugin --profile` | 安装插件并提供 Host 与桌面界面 |
| dsh Host 服务 | `mcpManager`、`skills`、dashboard 代理使用的 `webServer` | 注册 MCP、加载 skill、提供同源 dashboard |
| dsh 浏览器模块 | React、`@deepseek-ai/dsh-client-ui-layout`、`@deepseek-ai/dsh-client-ui-sidebar` | 由 dsh 提供面板与侧栏集成 |
| HG-KDA 分发目录 | 包含 `hgkda/` 与 `operators/` | 配置为 `distribution`，供 runtime 读取源码与交付 |

Python 服务端只使用标准库，`package.json` 没有额外的 npm 安装依赖。React 和上述 dsh 服务由宿主加载。获取源码后可直接运行 `make dsh-check` 与 `make dsh-test`。模型调用还需要在所用 dsh profile 中配置模型提供方及凭据；原生子代理需要 Host 提供 `subagent` 工具。

设备侧依赖按工作流准备。Ascend 使用 CANN、采集工具、运行容器与 KGS 服务；NVIDIA 使用匹配驱动的 CUDA、PyTorch/Triton 与固定 native harness；海光 DCU 使用匹配的 DTK、PyTorch/Triton 与固定 native harness。Nsight、rocprof 等工具用于相应的 profiling 动作。远程 native 执行还需要 SSH 客户端、可访问的设备服务器及配置的容器环境。具体字段见[后端参考](skills/kernel-design/references/backends.md)。

Makefile 适用于 Linux、macOS 和 WSL 等提供 GNU Make 与 POSIX shell 的环境。Windows 原生终端可使用下文列出的 `npm pack`、`dsh plugin` 与 Python 命令。


## 安装

在仓库根目录添加本地 marketplace，再安装插件：

```text
/marketplace add ./Ascend-Optimization
/marketplace install hgkda-kernel-design@ascend-optimization
```

DeepSeek Harness 桌面版（dsh）的安装见[其他机器安装](#其他机器安装)中的 dsh 小节。

也可以直接用插件目录启动一次会话：

```bash
omp --plugin-dir ./Ascend-Optimization/hgkda/harness-plugin
```

安装后可用：

- `/hgkda-kernel-design:kda`
- skill `kernel-design`
- MCP 工具 `mcp__hgkda__kda_*`

## 首次配置

先让插件探测本机，不需要准备环境 JSON：

```text
kda_discover()
kda_configure(distribution="/path/to/Ascend-Optimization", discover=true)
```

或在仓库根目录执行 `make dsh-discover` 和 `make dsh-configure`。未能确定时返回 `needs_input`，通过 `environment_json` 补充缺项，插件合并新探测的字段并保存完整结果。例如 `kda_configure(discover=true, backend="nvidia", environment_json={"native_harness": "/path/to/harness.py"})`。已有 JSON 可直接用 `environment` 传入。

插件不会猜测 KGS 地址、评测器或远程容器。多设备时不默认选择第一张卡；Ascend 在明确指定的 Docker 容器内探测，DCU 设备索引需要明确指定。配置保存在 `KDA_HOME/config.json`，生成的设备环境保存在 `KDA_HOME/environments/`；`HGKDA_ENVIRONMENT` 可以覆盖默认环境。

## 配置

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `HGKDA_DISTRIBUTION` | `KDA_HOME/config.json` 的 `distribution`，或插件根/cwd 向上查找 | 含 `hgkda/` 与 `operators/` 的分发根；优先用 `kda_configure` 保存 |
| `HGKDA_ENVIRONMENT` | `KDA_HOME/config.json` 的 `environment`、分发根 `environment.json` 或 `KDA_HOME/environment.json` | 设备环境 JSON；按 `backend` 校验（Ascend 六字段 / NVIDIA 四字段 / DCU 四字段） |
| `HGKDA_PYTHON` | MCP server 的 `sys.executable` | 执行 `hgkda.runtime` 的解释器；插件会把分发根的 `hgkda/src` 加入 `PYTHONPATH` |
| `KDA_HOME` | `~/.local/share/hgkda-kernel-design` | 运行登记、作业、dashboard 状态、插件日志 |
| `KDA_DASHBOARD_PORT` | `0`（随机） | dashboard 端口；默认只绑定 `127.0.0.1` |
| `KDA_DASHBOARD_TOKEN` | 随机 | 覆盖 dashboard token；不建议固定 |
| `KDA_HARNESS_KIND` | 自动：插件位于 `.dsh/profiles` 下为 `dsh`，否则 `omp` | 选择无头 harness；可显式设为 `omp` 或 `dsh` |
| `KDA_HARNESS_BIN` | `omp` | omp 无头 harness 可执行文件；dsh 模式忽略 |
| `KDA_DSH_NATIVE` | `1` | dsh 默认把角色委派给 Host 原生 `subagent` 工具；设为 `0` 才使用外部 headless |
| `KDA_DSH_PROFILE` | `headless` | 外部 headless 模式使用的 profile；必须安装同版本插件并启用 MCP manager |
| `KDA_DSH_BIN` | 自动查找 `~/.dsh-desktop` 或 PATH | dsh 可执行文件 |
| `KDA_DSH_NODE` / `KDA_DSH_JS` | `~/.dsh-desktop/runtime/bin/node` / dsh 的 `lib/bin.js` | 当 `dsh` 不在 PATH 时显式指定 Node 与 CLI |
| `DSH_HOME` | `~/.dsh` | dsh profile 与凭据目录 |
| `KDA_RUNS_ROOT` | `KDA_HOME/runs` | 允许直接引用的额外运行根 |
| `KDA_ALLOW_ANY_RUN` | 未设置 | 设为 `1` 才允许按任意本地目录打开运行；仅用于受信任环境 |

设备环境对象可通过 `kda_start` 的 `environment_json` 传入；插件写入 `KDA_HOME/environments/`，不写入仓库。

## 工具

| 工具 | 作用 | 读/写 |
| --- | --- | --- |
| `kda_doctor` | 检查分发根、hgkda 导入、operators、dashboard、harness、环境文件 | 只读 |
| `kda_discover` | 探测本地设备与环境字段并报告缺项 | 只读 |
| `kda_configure` | 探测并保存完整环境，或持久化现有配置 | 写插件状态目录 |
| `kda_operators` | 列出算子索引或读取单个交付详情 | 只读 |
| `kda_wiki_search` | 元数据过滤后做有界正文检索，返回 `matched_in` 与 snippet，支持 offset 分页 | 只读 |
| `kda_start` | 交付算子 prepare，或通用 `task.json` 建运行；可用 `start_from` 从既有运行的精确源码热启动 | 写运行目录与登记表 |
| `kda_status` | 阶段、轮次、正式评测、决策、事件、作业；`all=true` 列出运行 | 只读 |
| `kda_advance` | 执行 `context`、`pair`、`simulate`、`preflight`、`evaluate` 等单个动作 | 写运行目录 |
| `kda_record` | `kind=decision` 登记修改前决策；`kind=review` 静态筛查并保存审查 | 写 trace / 审查文件 |
| `kda_restore` | 把本运行或显式来源运行的精确源码恢复到候选；只导入字节，不导入评分/决策/审查 | 写候选与 trace 事件 |
| `kda_launch` | 用 `omp -p --mode json` 启动后台算子优化循环 | 启动作业 |
| `kda_swarm` | `plan/start/status/advance/select/stop`：多 run 并行或单 run 角色串行 | 启动作业与选择 |
| `kda_job` | 查询、列出或停止作业，返回日志尾部 | 控制作业 |
| `kda_history` | 算子优化历史 | 只读 |
| `kda_dashboard` | 启动、查询、停止或打开 dashboard | 本地服务 |

长动作（模拟器、预检、KGS 评测）使用 MCP `timeout: 3600000`，并各自带子进程超时；超时保留现场，自动重试不在插件内发生。

## Multi-agent swarm

`kda_swarm` adds explicit multi-agent orchestration without weakening evidence identity:

- `parallel_runs` prepares one run per hypothesis and launches one `author` per run.
- `staged` uses one run and executes `analyst` → `author` → `reviewer` in order; `advance` starts the next role only after the previous job finishes.
- `max_parallel` limits model jobs; device actions remain serialized by the environment lock.
- `select` ranks source-bound formal points inside one backend/device/reference series and never mixes devices or references.

See [references/swarm.md](skills/kernel-design/references/swarm.md) for plans, role contracts, failure semantics, and CLI examples.

### dsh native subagents (default)

When the plugin runs inside a dsh profile, `kda_swarm(action="start")` prepares the
runs and returns a `delegation` list. It does **not** launch an external process. The
dsh Host model calls its built-in `subagent` tool once per entry:

```text
subagent(name="kda-...", cwd="<run>/workspace", task="<delegation[].task>")
```

Each child appears in the dsh Subagent panel and inherits the Host's MCP tools and
`kernel-design` skill. After the completion notices arrive, mark them complete:

```text
kda_swarm(action="advance", swarm="swarm-...", completed=["<run-id>", "..."])
```

For `parallel_runs`, one `author` is delegated per run. For `staged`, the first role
(`analyst`) is delegated; `advance(completed=...)` returns the next role (`author`,
then `reviewer`). Finally `kda_swarm(action="select", ...)` ranks the source-bound
formal points. Device actions still serialize through the environment lock.

`KDA_DSH_NATIVE=0` disables native delegation and uses the external headless fallback
below. Native delegation is the supported dsh path.

### dsh headless fallback

With `KDA_DSH_NATIVE=0`, `kda_launch` and `kda_swarm` start:

```text
dsh --profile headless --json --approval-policy never -
```

The role prompt is written to a job file and passed on stdin. Prerequisites:

1. Install the same plugin version into the headless profile:
   ```sh
   dsh plugin --profile headless add ~/.dsh/plugins/hgkda-kernel-design-0.8.14.tgz
   ```
2. Give the headless profile the MCP manager and credentials, and select the same
   model route as the desktop Host. Example `~/.dsh/profiles/headless/cordis.patch.yml`:
   ```yaml
   - id: credentials
     disabled: false
   - id: llm-pi-ai
     name: "@deepseek-ai/dsh-llm-pi-ai"
     config:
       providers:
         kxyai:
           displayName: kxyai
           apiKeyEnv: KXYAI_API_KEY
           api: anthropic-messages
           baseURL: https://api.kxyai.top
           models:
             - id: deepseek-flash
               contextWindow: 1000000
               maxTokens: 384000
               input: [text, image]
               reasoningEfforts: {off: null, low: low, high: high, max: max}
               name: deepseek-flash
   - id: llm-deepseek
     name: "@deepseek-ai/dsh-llm-deepseek-api-key"
     config:
       baseURL: https://api.kxyai.top
   - id: agent-default-model
     name: "@deepseek-ai/dsh-agent-default-model"
     config:
       provider: kxyai
       model: deepseek-flash
   - insert:
       - id: mcp-manager
         name: '@deepseek-ai/dsh-mcp-manager'
         inject: [credentials]
   ```
3. Confirm `kda_doctor` reports `harness: dsh:headless` and the headless plugin
   version matches the Host plugin version.

dsh has no `--max-time` or `--model` headless flag. The profile model is used; stop
a long role with `kda_job(action="stop")`.

## 标准流程

1. `kda_doctor` 与 `kda_operators` 确认安装、交付、源码 SHA 和设备环境。
2. `kda_start` 从交付中已选用源码建立运行。
3. `kda_advance(context/pair/simulate)` 收集当前源码绑定证据。
4. `kda_record(decision)` 在修改前登记证据、假设、改法、预期与验证。
5. 模型修改 `workspace/candidate.py`。
6. `kda_record(review)` 完成逐路径审查并通过静态筛查。
7. `kda_advance(preflight)` 采集实际编译产物与补充正确性。
8. `kda_advance(evaluate)` 提交 KGS 完整评测；只有绑定当前源码的完整结果作为性能结论。
9. 依据逐 case 损失继续优化或保留最佳；`performance_first` 不设默认轮数、耗时或成本上限。

细节在 `skills/kernel-design/SKILL.md`；运行目录内的 `skills/hgkda/` 提供 HG-KDA 原始接口说明。

## 证据校验、精确恢复与热启动

- `kda_status` 读取 `formal-*` 时复核 `candidate.py`、`audit-final.json`、`performance-feedback.json` 与 `request.json` 的源码绑定。声明的源码与 `candidate.py` 字节不一致时标记 `evidence_verified=false`：该正式点不进入最佳/历史包络，流程阶段显示证据绑定失败，但原始文件不被改写。
- `kda_restore` 把本运行或显式来源运行中的精确源码字节恢复到 `workspace/candidate.py`。只导入源码，不导入评分、决策、审查或运行状态；恢复写入 `source_restored` trace 事件，并要求按新 SHA 继续审查、预检和正式评测。`round="best"` 恢复该运行已验证的最佳合格源码，`expected_source_sha256` 用于防止覆盖并发修改。
- `kda_start(..., start_from="<run>", start_source="best")` 在新运行准备完成后直接热启动来源运行的精确源码。来源运行、源码 SHA 和 `scores_imported=false` 写入 `start_source`、`config.json` 与 `starter-provenance.json`；跨运行恢复要求同一 operator。
- 同一源码已有完成的正式评测时，`kda_advance(action="evaluate")` 返回 `already_evaluated` 并复用现有结果；正式目录存在但没有 `performance-feedback.json` 时返回 `FORMAL_EVALUATION_INCOMPLETE`，指向 `operation.json`/`transport-error.json` 中的 operation id，禁止自动重发。

## 通用任务模式

不在 `operators/` 中的单文件算子可以用任务目录，不需要交付清单或 HG-KDA 设备环境：

```text
my-task/
├── task.json
├── starter.py
└── eval.py
```

```json
{
  "schema": "hgkda.task/v1",
  "operator": "my_op",
  "source": "starter.py",
  "backend": "generic",
  "gate": "none",
  "reference": {"kind": "pytorch", "path": "reference.py"},
  "preflight": {"command": ["python3", "eval.py", "preflight", "--source", "{source}", "--output", "{output}"], "result": "preflight.json"},
  "evaluate": {"command": ["python3", "eval.py", "evaluate", "--source", "{source}", "--output", "{output}"], "result": "result.json", "formal_cases": 12},
  "baseline": {"score": 1.0, "label": "reference", "reference_kind": "pytorch"}
}
```

- `kda_start(task="/path/to/my-task", trusted=True)`；CLI 为 `start --task ... --trusted`。
- 任务模式会执行任务命令并可能跳过静态筛查，必须显式确认任务目录可信；未确认的任务会被拒绝。
- 任务运行目录不能位于任务目录或分发仓库内；快照排除 caches、VCS、`.env` 和常见凭据文件，并限制文件数/总大小。
- 任务模式不要求 `operators/`、`HGKDA_DISTRIBUTION` 或设备环境；`kda_doctor` 显示 `mode=task`。
- 命令占位符 `{source}`、`{output}`、`{run}`、`{workspace}`、`{config}`、`{operator}`，在任务快照目录内执行。
- `evaluate` 结果至少包含有限 `score`；可选 `status`、`full_passed`、`cases`、`checks`。`source_sha256` 若提供必须匹配。
- `gate: none` 跳过 HG-KDA 静态筛查，但仍需 `kda_record(kind=review)`；`strict_triton` 保留筛查。
- 分数只在同一 `reference_kind` 内比较；任务 baseline 不与 CANN 混比。
- 当前限制：单文件 source；`pair`/`simulate`/`generate` 返回 blocked；多文件与自定义采集需扩展协议。

## NVIDIA native 运行

NVIDIA 运行使用同一插件和 dashboard，但设备环境与正式评测来源不同：

```json
{
  "backend": "nvidia",
  "device": "0",
  "device_python": "/path/to/python",
  "native_harness": "/path/to/nvidia-native-harness/harness.py",
  "harness_version": "nvidia-native-harness/1",
  "reference_kind": "native_pytorch",
  "lock": "/path/to/device.lock"
}
```

- `kda_start` 记录 `backend`、`reference_kind`、harness 版本与 SHA；harness 改变会被拒绝。
- `preflight` 运行 pinned harness 的 `verify`；`evaluate` 运行 `verify` + full-call timing，写 `performance-feedback.json` 与 `audit-final.json`。
- 分数只相对交付的 `references/pytorch/oracle.py`；`kda_history` 按 `backend/device/reference_kind` 分为独立 series，同一算子在不同 GPU 上的点分页/分段显示，best 包络不跨设备或参考混比。
- `pair` / `simulate` 在 NVIDIA 上返回 blocked；ncu/nsys 证据只作诊断。
- `/dev/nvidia*` 必须对 MCP 进程可见；bwrap 或 `CapEff=0` 的 Host 需要在非沙箱模式运行，插件不自行提权。
- 设置 `KDA_RUNS_ROOT` 后，`kda_start` 默认把新运行建在该目录（仓库外）。

## 海光 DCU native 运行

海光 DCU 复用同一插件与 native harness 协议，设备环境和参考类别与 NVIDIA 分离：

```json
{
  "backend": "dcu",
  "device": "0",
  "device_python": "/opt/dtk/bin/python",
  "native_harness": "/path/to/dcu-native-harness/harness.py",
  "harness_version": "dcu-native-harness/1",
  "reference_kind": "dcu_native_pytorch",
  "lock": "/path/to/device.lock"
}
```

- `kda_start` 记录 `backend=dcu`、`reference_kind=dcu_native_pytorch`、harness 版本与 SHA。
- `preflight` 运行 pinned harness 的 `verify`；`evaluate` 运行 `verify` + full-call timing，写 `performance-feedback.json` 与 `audit-final.json`。
- harness 进程使用 `ROCR_VISIBLE_DEVICES` 与 `HIP_VISIBLE_DEVICES`；可用 `device_environment` 追加变量。
- 分数只在 `dcu_native_pytorch` 内比较，不得与 CANN 或 NVIDIA `native_pytorch` 混比。
- `pair` / `simulate` 在 DCU 上返回 blocked；`rocprof`/`rocprofv3` 与 `rocprof-sys` 证据只作诊断。
- `/dev/kfd` 与 `/dev/dri/renderD*` 必须对 MCP 进程可见；沙箱 Host 需在非沙箱模式运行。

## 跨后端起步与 Ascend 代码隔离

交付源码目前以 Ascend/CANN 合同和实现为主。在 NVIDIA/DCU 上运行时，`prepare` 会把
`starter-provenance.json` 标记为：

- `source_backend=ascend`、`execution_backend=nvidia|dcu`
- `prior_best_source_provided=false`、`portability_required=true`

此时交付源码是**合同与数值参考**，不是目标设备的 prior best。`context-brief.json`
的 `portability` 会列出 `torch_npu`/`torch.npu`/`_npu_`、`triton.backends.ascend`、
`packed_metadata`、`enable_msprof_register_tensor`、`msprof` 等不可迁移路径；改写
launch/current-stream/tile/grid 前，`kda_record(kind="review")` 会拒绝登记，native
preflight 返回 `portability_required`。不要把 Ascend 启动器 ABI、UB 大小 tile 或
40 核 grid 当作 DCU/NVIDIA 基线来调优。

## 远程服务器 native 运行

控制端（模型、插件、源码、审查、运行目录）与设备分离时，在 NVIDIA/DCU 环境里增加 `transport`：

```json
{
  "backend": "nvidia",
  "device": "0",
  "device_python": "/usr/bin/python3",
  "native_harness": "/control/host/harness.py",
  "reference_kind": "native_pytorch",
  "transport": {
    "ssh_host": "gpu-server",
    "ssh_key": "~/.ssh/id_ed25519",
    "strict_host_key": true,
    "container": "cuda-env",
    "container_runtime": "docker",
    "remote_root": "/srv/hgkda",
    "device_python": "/opt/venv/bin/python"
  }
}
```

- `kda_start` 记录 `ssh_host`、`container`、runtime 与 `remote_root`；`preflight`/`evaluate` 通过内置 `remote_driver.py` 在远端容器执行 pinned harness。
- 每次动作在 `remote_root/runs/<run>/` 下新建目录，推送冻结的 operator、harness、source/request 并校验 SHA-256，结束后拉回 JSON 与 `*.transport.json`。
- `native_harness` 与交付仍在控制端；顶层 `device_python` 不参与远程执行，`transport.device_python` 是远端容器解释器。
- `kda_doctor` 对 `transport` 环境执行短超时 `ssh ... true` 与 `docker/podman exec ... true` 探测，不再要求控制端有 `/dev/nvidia*` 或 `/dev/kfd`。
- 不接收 SSH 密码或私钥口令；请用 ssh-agent、密钥或 `~/.ssh/config`。Ascend 的 `pair`/`simulate`/KGS 仍要求本地可达容器与服务。

## 知识索引

分发根的 `hgkda/src/hgkda/data/knowledge/` 是结构化知识树：`normative/`、`backends/<name>/backend.json`、`operators/<name>.md`、`mechanisms/<type>/<id>.json`，以及生成的 `index.json`。

- `kda_wiki_search(query/kind/operator/operator_type/backend/status/limit/offset)` 先按元数据过滤，再对候选正文做有界 token 扫描；结果带 `matched_in`、`snippet`，默认把 `validated` 排在 `observed_failure`/`historically_observed` 之前。
- 精确 operator 优先；关键词要求全部命中，支持少量别名（`ub`→unified buffer、`mte`→memory transfer、`ptr`→pointer）。
- `kda://wiki/index` 返回索引；`kda://wiki/<id>` 返回条目（机制、规范、后端或算子页）。
- `python -m hgkda.knowledge_build --check` 校验生成文件是否过期，并检查状态枚举、源码 SHA、`supersedes` 引用、`order.json` 覆盖、文件名/id/type 目录一致性、证据条目和生成页链接。
- 机制一条一文件；`mechanisms.json` 是兼容聚合，原始字节在 `mechanisms/legacy/`。

## 前端

`kda_start` 与 `kda_dashboard` 会启动本地 dashboard。页面提供两种主导航视图：

- **算子视图**：按算子查看 series 历史、轮次、决策与证据；历史上的设备/参考系列可下拉筛选。
- **设备视图**：按 `机器 + backend + 设备标识` 汇总该设备上的算子、正式点与运行；表格同时显示机器名/IP 与设备名，点击算子直接进入已按该设备筛选的算子历史。
- 侧栏运行列表按机器与设备分组并支持折叠，显示机器短名/IP；搜索框可按机器、设备或运行过滤。
- 侧栏算子列表同样按设备折叠分组；点击分组标题展开/收起，未登记运行的交付算子归入默认收起的“未登记运行”组。
- 总览按设备拆分行：每个算子在每个设备上的最佳正式分独立计算并展示，不跨设备取一个最佳；图表和表格均标注机器/设备。

页面包含：

- **流程阶段**：准备、证据上下文、基线采集、候选设计、源码审查、设备预检、完整评测、性能反馈。
- **环境引导**：分发根、hgkda 导入、算子交付或设备环境缺失时，页面顶部列出失败项、设置命令和“重新检查”按钮。
- **优化历史**：交付起点、正式评测点、最佳包络、未计分尝试；点击点跳转对应运行和轮次。
- **优化轮次**：状态、方法、源码 SHA、预检、正式分数、是否保留。
- **轮次详情**：决策证据与 finding、预期、预检补测、正式评测 checks 与逐 case 加速比、证据绑定校验、源码 diff。
- **运行状态**：从活动作业、controller、当前源码正式评测和轮次证据推导：运行中、待审查、进行中、已评测、评测未通过、已达标、需处理、证据异常、已中断；侧栏和总览显示，`controller-state` 仅作回退。
- **证据完整性**：正式点显示“已校验/证据不符”；未通过点孤立显示，不连入曲线或最佳包络；运行头与总览显示未通过计数。
- **热启动**：运行头与状态卡显示来源运行和源码 SHA，并标记未导入评分。
- **流程事件**：trace 事件时间线。
- **无头作业**：状态与日志尾部。

前端只读，所有 API 需要 token，服务只绑定 `127.0.0.1`，CSP 禁止外部脚本与内联脚本引用。

历史语义：

- 正式点来自 `formal-*/performance-feedback.json` 的 `geo_mean`，并保留源码 SHA、运行与轮次。
- 交付起点来自 `operators/index.json` 的 `cann_score` 与选中源码 SHA。
- `best_so_far` 是运行顺序上的最佳合格分数；`retained` 标记当时刷新最佳的轮次。
- `evidence_verified=false` 的正式点不参与最佳包络或历史最高分，图上以警告色孤立显示，并保留原始文件与 SHA 供排查。
- 不同参考、合同或环境不自动可比；图不会补造缺失点，也不会把失败尝试填成 0 分。
- 同一算子的不同 GPU/后端按 `backend/device/reference_kind` 分为独立 series，历史图分段显示，并提供“全部设备/参考（分段）”下拉筛选；总览表显示“最佳设备”。旧运行若只记录 `cuda:0`，在该运行 `config.json` 增加 `device_label`（或新运行使用本地自动探测/远端显式标签）即可区分。

## 安全边界

- MCP server 只执行显式动作；不提供任意 shell、文件读取或候选生成。
- 写操作限制在已登记运行目录、`KDA_HOME` 和源码审查/决策文件；`kda_start` 拒绝已存在目录。
- `kda_record(review)` 要求 `all_branches_reviewed`、`dependencies_reviewed`、审查人和说明，并先运行 HG-KDA 静态筛查。
- dashboard 只读、loopback、随机 token、无内联脚本、无外部资源。
- 无头 harness 继承当前模型凭据，在运行工作区以 `yolo` 审批模式启动；只在受信任的运行目录使用。用 `--max-time` 约束墙钟，作业可停止。设备锁与单项防挂死超时仍由 HG-KDA 维护。

## 发布与跨机器安装

插件没有编译步骤：服务端只使用 Python 3.10+ 标准库，前端是静态 HTML/CSS/JS。发布就是提交 Git 仓库并更新 marketplace 目录中的版本。

### 版本与发布

同时更新以下四处版本，保持一致：

- `.claude-plugin/plugin.json`
- `package.json`
- `server/kda_core.py` 的 `PLUGIN_VERSION`
- `.omp-plugin/marketplace.json` 与 `.claude-plugin/marketplace.json` 的插件条目 `version`

marketplace 条目的 `version` 用于升级检测。发布流程：

```bash
cd Ascend-Optimization
python3 -m unittest discover -s hgkda/harness-plugin/tests -v

git add hgkda/harness-plugin .omp-plugin .claude-plugin README.md hgkda/README.md
git commit -m "harness-plugin: release v0.8.14"
git tag v0.8.14
git push origin main --tags
```

当前仓库本身就是 marketplace：catalog 在仓库根 `.omp-plugin/marketplace.json`，插件源为 `./hgkda/harness-plugin`。其他机器可以直接添加该仓库。

### 其他机器安装

前置条件：

- omp 19 或更高版本（`omp --version`）
- Python 3.10+（MCP server 与 hgkda runtime 入口）
- 一份包含 `hgkda/` 与 `operators/` 的分发目录
- 可用的设备、KGS 服务与设备环境 JSON

步骤：

```bash
# 1. 获取分发与算子交付
git clone <repo-url> /opt/Ascend-Optimization
cd /opt/Ascend-Optimization
git lfs pull          # 示例合同、二进制等 LFS 原件

# 2. 安装插件
omp plugin marketplace add <owner>/<repo>
omp plugin install hgkda-kernel-design@ascend-optimization

# 3. 保存分发根（安装后插件位于 profile 的 node_modules 下）
python3 /opt/Ascend-Optimization/hgkda/harness-plugin/server/kda_cli.py \
  configure --distribution /opt/Ascend-Optimization

# 4. 保存设备环境（设备动作前）
python3 /opt/Ascend-Optimization/hgkda/harness-plugin/server/kda_cli.py \
  configure --environment /opt/envs/ascend-910b.json

# 5. 检查
python3 /opt/Ascend-Optimization/hgkda/harness-plugin/server/kda_cli.py doctor --pretty
```

也可以在会话中调用 `kda_configure` 完成第 3、4 步。然后在新会话中使用 `/hgkda-kernel-design:kda` 或 `kda_start`。

不需要 `pip install hgkda`：插件会把 `<HGKDA_DISTRIBUTION>/hgkda/src` 加入 `PYTHONPATH`。若目标机已安装 hgkda，仍以分发目录中的源码和 `operators/` 为准；插件缓存本身不包含算子交付。

升级：

```text
/marketplace update ascend-optimization
/marketplace upgrade hgkda-kernel-design@ascend-optimization
```

### DeepSeek Harness 桌面版（dsh）

插件同时是一个 dsh bundle，Host 与浏览器两半区共用同一份服务端代码：

- `package.json` 的 `dsh.bundle` 指向 `cordis.patch.yml`；`index.js` 注册 `hgkda` MCP server 与 `kernel-design` skill。
- `package.json` 的 `dsh.client` 与 `exports["./client"]` 指向 `client.cjs`；浏览器半区在 DSH 左侧栏注册 `HG-KDA` 全局面板，主区域以同源 iframe 打开 `/hgkda/dashboard/`。
- `index.js` 在 Host 的 `webServer` 上注册 `/hgkda` 前缀路由（路由路径不带尾部斜杠），覆盖 `/hgkda/dashboard/` 页面、`/hgkda/dashboard/api/*` 与静态资源，把面板代理到 MCP server 内的 dashboard。面板不直接访问 dashboard 端口。

在仓库根目录打包并安装到 `desktop` profile。先启动一次 Desktop 初始化该 profile，退出后执行安装，再重新打开。

```bash
make dsh-pack
make dsh-install DSH_PROFILE=desktop
make dsh-list DSH_PROFILE=desktop
```

`dsh-pack` 会检查工具版本、JavaScript 语法、插件版本一致性与 MCP 导入，并运行离线插件测试，然后调用 `npm pack`。归档名从 `package.json` 获取，默认写入仓库根目录 `dist/`。`dsh-install` 包含相同的检查与打包流程。

独立打包和安装也可直接使用工具命令。从插件目录执行：

```bash
cd hgkda/harness-plugin
npm pack --pack-destination ../../dist
dsh plugin --profile desktop add ../../dist/hgkda-kernel-design-0.8.14.tgz
dsh plugin --profile desktop list
```

远端 Host 使用对应的 profile，在远端仓库根目录运行 `make dsh-install DSH_PROFILE=remote`。若 `dsh` 未加入 PATH，可传入 Desktop 自带的 Node 与 CLI，路径按实际安装位置替换：

```bash
PATH="$HOME/.dsh-desktop/runtime/bin:$PATH" \
make dsh-install DSH_PROFILE=remote \
  DSH="$HOME/.dsh-desktop/runtime/bin/node $HOME/.dsh-desktop/dependencies/dsh/node_modules/@deepseek-ai/dsh/lib/bin.js"
```

首次保存控制端配置时，在仓库根目录运行：

```bash
make dsh-discover
make dsh-configure
make dsh-doctor
```

`dsh-configure` 默认使用当前仓库作为分发根并探测设备。可用 `DISTRIBUTION` 覆盖分发根，`BACKEND` 限定后端，或 `ENVIRONMENT` 指定现有 JSON 并跳过探测。使用自定义状态目录的 Host 应向 make 传入同一 `KDA_HOME`。

重新打开后，左侧栏出现 `HG-KDA` 面板；Host 同时注册 MCP 工具 `mcp__hgkda__kda_*` 与 skill `kernel-design`（可直接 `/kernel-design` 调起）。

首次使用：

1. 打开左侧 `HG-KDA` 面板，在会话中调用 `kda_configure(distribution=..., discover=true)`；如果结果列出缺失字段，只补齐这些字段。
2. 打开左侧 `HG-KDA` 面板。面板会自动检查 Host 与 MCP server；dashboard 尚未启动或 MCP 仍在连接时会在几秒后自动重试，无需手动刷新。
3. 如果分发根或设备环境缺失，dashboard 顶部会列出问题、探测结果和可复制的 `kda_configure` 调用。保存后点“重新检查”，不需要重启。
4. 在会话中依次调用 `kda_doctor`、`kda_operators`、`kda_start`。算子视图也会提示对应的 `kda_start` 调用。

#### Windows 桌面远程 SSH 运行

用户实际可能在 Windows 桌面通过 SSH 连接远端 Linux 运行优化。此时 **DSH Host、MCP server、dashboard 都在远端**，左侧栏面板也必须由远端 Host 提供：

1. 插件安装到**远端** profile，而不是 Windows 的 `desktop` profile。连上远端后，插件页操作的就是远端 Host；也可以在远端执行：
   ```bash
   dsh plugin --profile <远端 profile> add /path/to/hgkda-kernel-design-0.8.14.tgz
   ```
2. 在**远端**会话中调用 `kda_configure` 保存分发根与环境；也可以在远端启动 dsh 的环境中设置 `HGKDA_DISTRIBUTION`、`HGKDA_ENVIRONMENT`、`HGKDA_PYTHON`（如需要），不是 Windows 环境变量。
3. Desktop 内置 Remote 插件的“同步”只接受可解析的 npm/Git 依赖；本地 tgz 或 `file:`/`link:` 安装会显示 `local-path dependency; it cannot be resolved on the remote`。要用同步，请把插件发布到 npm 或独立 Git 仓库后再安装；否则直接把 tgz 拷到远端安装。
4. 面板通过远端 Host 的 `/hgkda/dashboard/` 加载，走现有 Remote 隧道，不需要额外 `ssh -L`。只有想在 Windows 浏览器单独打开完整 dashboard 时，才需要把远端 dashboard 端口转发到本地。

MCP server 启动时会自动启动 dashboard。面板会显示当前 MCP 状态：`failed` 时给出启动错误，`unregistered` 时提示插件未启用；dashboard 尚未就绪时自动重试。也可以在会话中调用 `kda_dashboard`（action=ensure）单独启动。

#### 面板 404 / 连接失败 / 左栏不出现

- `dashboard/` 或 `/hgkda/dashboard/` 返回 404：Host 半区没有注册代理。确认当前 profile 的 `hgkda-kernel-design` 是 0.8.14，并完整重启 Host；远端模式必须在远端 profile 安装，不能只装在 Windows 本地。
- 在 Host 上打开 `http://127.0.0.1:3080/hgkda/healthz`：应返回 `{"status":"ok","plugin":"hgkda-kernel-design","python":{"ok":true,...},"mcp":{...},"dashboard":{"running":true,...}}`。404 表示代理未注册；`running:false` 表示 dashboard 未启动（看 `dashboard.error`）；`mcp.state=failed` 时看 `mcp.lastError`。
- 面板显示 `MCP ... Connection closed`：0.3.1 注册 MCP server 时没有设置 `cwd`，DSH 的 schema 会把它填成空字符串，Node 对空 `cwd` 的 `spawn` 返回 `ENOENT`，最终表现为连接关闭。0.3.2 起设置 `cwd`；0.3.4 起改用用户主目录，并容忍进程 cwd 失效。确认安装的是 0.8.14 并完整重启 Host。
- 面板或工具返回 `[Errno 2] No such file or directory`：升级时 pnpm 替换了插件目录，仍在运行的旧 MCP 进程 cwd 随之消失，`Path.cwd()` 抛出 `FileNotFoundError`。0.3.4 已捕获该情况且不再以插件目录为 cwd；升级后完整重启 Host 即可。
- 面板显示 `python.ok=false`：Host 找不到可用的 Python 3.10+。Windows 优先使用 `py -3`，其次 `python`、`python3`；也可以设置 `HGKDA_PYTHON` 指向 `python.exe` 的绝对路径后重启 Host。`python.error` 会给出实际启动错误。
- 面板能打开但一直显示“连接失败”或没有数据：常见原因是旧版本只注册了 `/hgkda/` 前缀，导致 `/hgkda/dashboard/api/*` 404。升级到包含当前路由修复的版本并重启 Host。
- `plugins/events` 的 `ERR_FAILED`、`dsh-market/update` 的 502 通常来自 Remote 隧道或第三方插件市场，不是 HG-KDA；重连 SSH/重启远端 Host 后再看面板。

### 本地开发

```bash
cd /opt/Ascend-Optimization
omp plugin link ./hgkda/harness-plugin
# 或一次性加载：
omp --plugin-dir ./hgkda/harness-plugin
```

`omp plugin link` 建立指向工作区目录的符号链接，修改 skill、command 或前端静态文件后 `/reload-plugins` 即可生效；修改 MCP server 代码或 `.mcp.json` 后重启会话。

### 独立插件仓库

如果只想发布插件、不发布整个算子仓库：

1. 新建仓库，把 `hgkda/harness-plugin/` 内容放到根目录。
2. 在根目录放 `.omp-plugin/marketplace.json`，插件源写 `"./"`：

```json
{
  "name": "hgkda-plugins",
  "owner": { "name": "HG-KDA" },
  "plugins": [
    {
      "name": "hgkda-kernel-design",
      "version": "0.8.14",
      "source": "./"
    }
  ]
}
```

3. 保留根目录的 `.claude-plugin/plugin.json`、`package.json`、`.mcp.json`、`skills/`、`commands/`、`server/`。
4. 其他机器仍需另外获取 `HGKDA_DISTRIBUTION`；独立插件仓库不携带 `operators/` 与设备依赖。

也可以在单独的 marketplace 仓库中使用 `git-subdir` 指向主仓库：

```json
{
  "name": "hgkda-kernel-design",
  "source": {
    "source": "git-subdir",
    "url": "https://github.com/<owner>/Ascend-Optimization.git",
    "path": "hgkda/harness-plugin",
    "ref": "v0.8.14"
  }
}
```

### 内网 / 离线

- 用 `rsync`/压缩包复制整个 `Ascend-Optimization` 到目标机。
- `omp plugin marketplace add /opt/Ascend-Optimization` 使用本地目录源。
- 插件运行不需要 npm、PyPI 或外网；Python 标准库即可。
- 设备采集、KGS 与模型凭据仍是外部依赖。
- `KDA_HOME` 默认在 `~/.local/share/hgkda-kernel-design`，可在每台机器独立配置。

### 发布检查清单

- `python3 -m unittest discover -s hgkda/harness-plugin/tests -v` 通过。
- 在隔离 profile 中完成 `marketplace add`、`install`、`uninstall`。
- `kda_cli.py doctor --pretty` 返回 `ready`。
- dashboard 能打开并显示流程、轮次与历史。
- 版本号、tag 和 catalog 条目一致；`python3 scripts/check_versions.py` 通过。
- 不在仓库内创建运行目录或设备状态。
- CI：`.github/workflows/hgkda-plugin.yml` 通过 Makefile 运行插件检查与测试，并执行 hgkda 包测试及知识索引检查。

## 开发与测试

从仓库根目录运行：

```bash
make help
make dsh-check dsh-test
```

| 目标 | 行为 |
| --- | --- |
| `dsh-deps` | 检查 Python 3.10+、Node.js 18+ 和 npm 可用性 |
| `dsh-check` | 依赖检查、三个 JavaScript 入口语法、版本一致性与 MCP 导入检查 |
| `dsh-test` | 插件离线单元测试 |
| `dsh-pack` | 执行检查与测试，创建 npm 归档 |
| `dsh-install` | 打包并调用 dsh 安装到指定 profile |
| `dsh-list` | 列出指定 profile 的插件 |
| `dsh-discover` | 只读探测本机设备与可自动填充的环境字段 |
| `dsh-configure` | 探测并保存完整环境，或使用指定环境文件 |
| `dsh-doctor` | 检查当前配置、runtime 与设备环境 |

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `PYTHON` | `python3` | Python 可执行文件路径 |
| `NODE` | `node` | Node.js 可执行文件路径 |
| `NPM` | `npm` | npm 命令，可附带参数 |
| `DSH` | `dsh` | dsh 命令，可指定 Node 与 CLI 路径组合 |
| `DSH_PROFILE` | `desktop` | 安装和查询的目标 profile |
| `DIST_DIR` | 仓库根 `dist/` | 归档输出目录，支持相对或绝对路径 |
| `DISTRIBUTION` | 当前仓库根 | `dsh-configure` 保存的分发根 |
| `ENVIRONMENT` | 空 | `dsh-configure` 保存的设备环境 JSON 路径 |
| `BACKEND` | 自动判断 | `dsh-discover` / `dsh-configure` 的目标后端 |

例如 `make dsh-pack DIST_DIR=/tmp/hgkda-dist PYTHON=/path/to/venv/bin/python`。仅查看安装命令可运行 `make -n dsh-install DSH_PROFILE=remote`。

测试使用临时运行目录和合成 trace，不连接设备、不调用 KGS，也不安装第三方依赖。

## 限制

- 设备采集、KGS 服务和模型凭据由外部提供；插件不自动启动、重启或修复这些服务。
- 当前正式评测边界沿用 HG-KDA：单文件自包含候选、固定合同、完整用例覆盖。
- 历史图按运行登记顺序展示；跨批次参考切换需要结合运行详情阅读。
- 无头子代理仍受模型上下文与单次输出容量限制；分段续接是宿主技术边界，不是搜索预算。
