---
name: kernel-design
description: 在 DeepSeek harness（omp 与桌面版 dsh）中驱动 HG-KDA 完成昇腾算子的证据分析、严格 Triton 候选设计、设备预检、KGS 完整评测与优化历史维护；使用 kda_* MCP 工具和本地 dashboard。
---

# HG-KDA Kernel Design

本 skill 是 HG-KDA 在 harness 中的控制流程。候选源码由模型生成和修改；插件只执行显式 runtime 动作、保存决策与审查身份、组织证据并展示流程。交付方与实验方的分工继续有效：分析者可以维护方法、工具和证据，但不代写目标算子实现。

## 何时使用

- 用户要求优化、诊断或复验 `operators/` 中的昇腾算子。
- 需要从固定交付源码开始一轮可追溯的 kernel design，或启动无头 kernel design 循环。
- 需要查看某算子的运行阶段、轮次、正式分数、失败尝试和源码 diff。
- 需要把优化过程与结果展示到前端，并保留跨运行历史。

不用于：修改冻结历史原件、伪造评测结论、用 PyTorch/CANN 计算替代候选路径。

## 前置检查

先调用 `kda_doctor`。确认：

1. `distribution.ok` 为真，且路径指向含 `hgkda/` 与 `operators/` 的分发根。
2. `hgkda_import.ok` 为真；插件默认使用分发根中的源码，也可用 `HGKDA_PYTHON` 指定已安装解释器。
3. `operators.rows` 覆盖目标算子。
4. 设备环境文件包含 `container`、`device`、`device_python`、`sdk`、`lock`、`kgs_server`。环境缺失时不要猜测容器、设备号或服务地址。

缺失分发根或环境文件时，直接告诉用户设置 `HGKDA_DISTRIBUTION`、`HGKDA_ENVIRONMENT` 并重启 DSH Host 或 MCP 会话；dashboard 顶部会显示同样的失败项和设置命令。

调用 `kda_operators` 读取目标算子的交付清单、选中源码 SHA、正式用例数、补测项与既有成绩。选中源码必须与清单 SHA 一致。

## 运行目录

`kda_start` 调用 `hgkda runtime prepare`，从交付中已选用源码建立新运行。目录结构由 HG-KDA 维护：

```text
<run>/
├── config.json / controller-state.json
├── workspace/
│   ├── starter.py / candidate.py
│   ├── contract.json / agent-config.json
│   ├── context-brief.json / knowledge.json
│   ├── diagnosis.json
│   └── latest-preflight.json / performance-feedback.json
├── trace/
│   ├── events/ sources/ artifacts/ evidence/ decisions/ rounds/
├── source-reviews/<SHA>.json
├── attempts/<SHA>/preflight.json
├── formal-<SHA前缀>/
│   ├── performance-feedback.json / audit-final.json / candidate.py
│   └── evaluation/
└── agent-calls/<invocation>/
```

不要删除或改写这些记录。原始事件与冻结证据保持不可覆盖。

## 标准循环

每轮只推进一个可独立验证的阶段，先取证、再修改、后评测。

### 1. 建立当前上下文

- 调用 `kda_status` 读取阶段、当前源码 SHA、最佳合格版本和最近事件。
- 用 `kda_advance(action="context")` 刷新绑定当前源码的 `context-brief.json` 与知识检索。
- 需要成对 profiling 时，用 `kda_advance(action="pair", options={"case": "<case>"})`。先确认 case 名来自合同。
- 需要模拟信息时，用 `kda_advance(action="simulate")`（Ascend `msprof op simulator`）。模拟配置的 `source`、`source_sha256`、`case` 必须写入本次运行配置，不能作为 `options` 传给 CLI；不要在源码/用例不匹配时复用旧预测。

读取证据时区分：

- `paired_profiling`：同输入候选/参考的硬件指标。
- `simulator`：Ascend 指令热点、区域、流水等待或可观测空闲。
- `source_ir`：实际源码或实际 IR。
- `roofline`：工作量与采集口径匹配时的数值参考。
- `knowledge`：版本化知识与历史经验。
- `evaluation`：正式 KGS 完整评测的逐 case 结果。

工具被读取不等于它构成因果贡献。多个工具同时出现时，写清触发证据、区分证据、机制证据和结果证据。

### 2. 登记修改前决策

在编辑 `workspace/candidate.py` 之前调用：

```text
kda_record(
  kind="decision",
  round="<本轮 id>",
  hypothesis="当前机制解释",
  change="准备修改的机制",
  expected="预期改变的可观察量及方向",
  validation="如何重新采集及完成正式评测",
  evidence=[{"path": "...", "category": "simulator", "role": "disambiguation", "finding": "..."}],
  alternatives=["待区分的解释"],
  discriminating_observation="哪条观察区分了解释",
  unknown=["仍未知的事实"]
)
```

路径相对运行目录；引用文件会按 SHA 冻结到 `trace/evidence/`。没有使用某类工具就不填写它；没有实际区分两个解释时不要写 `disambiguation`。证据结构化绑定的源码与当前候选不一致时，核对来源，不能把旧版本反馈当作当前源码的 trigger/mechanism。模拟器预测与真机测量时要分开字段。

### 3. 生成候选

- 候选由你（模型）生成；只修改 `workspace/candidate.py`，必要时更新 `workspace/diagnosis.json`。
- 已有正确候选时，一轮只实现一个可独立验证的性能机制，保留已验证布局与启动路径。
- 优先小范围修改；长实现拆分，避免单次输出上限。
- 所有设备计算、搬运、布局转换和回退使用 Triton。CANN/Ascend C 仅作参考；PyTorch 或其他后端不能替代候选路径。
- 保留 stride、offset、dtype、原地/out 别名、特殊值、当前设备和 stream；不缓存张量结果或旧 stream。
- 编译或语义失败先做最小修复，不同时引入新优化机制。

### 4. 逐路径审查

修改后读取完整候选，检查全部调用路径、依赖、回退和辅助函数，然后调用：

```text
kda_record(
  kind="review",
  reviewer="审查人及范围",
  review_note="逐路径结论：入口、kernel、回退、宿主调用、依赖",
  method="本轮方法",
  all_branches_reviewed=true,
  dependencies_reviewed=true
)
```

插件先运行 HG-KDA 静态筛查，再保存 `source-reviews/<当前 SHA>.json`。静态筛查通过不能代替逐路径审查；审查记录绑定错误源码时会被拒绝。

### 5. 设备预检

调用 `kda_advance(action="preflight")`。预检会：

- 检查当前源码的审查记录；
- 采集实际编译产物与补充正确性；
- 保存 `attempts/<SHA>/preflight.json`。

预检失败按失败日志修改候选；不要重复同一源码测试，不要绕过审查。预检通过只说明可以提交正式评测，不能宣布性能达标。

### 6. 正式 KGS 评测

调用 `kda_advance(action="evaluate")`。结果保存到 `formal-<SHA前缀>/`：

- `performance-feedback.json`：逐 case 加速比、几何平均、保留决策；
- `audit-final.json`：完整通过、补测状态；
- `evaluation/`：原始服务返回。

只有绑定当前源码、完整用例覆盖、正确性与必要补测全部通过的正式结果才能作为性能结论。超时或连接中断保留现场和 operation id，禁止自动重发。

### 7. 继续或保留

`performance_first` 是默认策略：验收阈值只决定候选能否保留，不是搜索终点。没有收益时更换假设、分块、数据组织或优化层次；不能把连续失败当作自动停止条件。用户明确指定预算或 `target_only` 时遵循相应条件。

每次交接评测是阶段边界，不是任务结束。保留已验证最佳源码与证据；失败、退步和恢复同样保留。

## 前端与历史

- `kda_dashboard` 启动本地只读 dashboard，返回一次性 token URL。只绑定 `127.0.0.1`。
- `kda_status` 返回的阶段、轮次、决策、预检、正式评测和事件会出现在前端。
- `kda_history(operator)` 汇总交付起点、跨运行正式评测点、最佳包络和未计分尝试。不同参考或合同不自动可比，历史图保留运行与源码身份。
- 前端展示阶段进度、轮次表、决策证据、diff、补测表、逐 case 加速比、事件时间线和无头作业日志。
- `kda_job(action="status"|"stop")` 查询或停止无头作业。

## 无头 harness

`kda_launch` 使用 `omp -p --mode json` 在运行工作区启动子代理，共享同一运行目录、插件工具和 dashboard。启动前确认没有同一运行的活动作业。子代理同样遵守上述决策、审查与评测规则；不要用无头模式绕过人工或宿主审查。

## 失败与未知

- 采集失败保存现场与显式待办；修复后重新采集，不把失败伪装成已读取证据。
- 历史日志缺时间就保留缺失；不凭时间相邻推断因果。
- 模拟器指令时间不能相加为正式耗时；公共时钟需要核验，缺失时声明相对窗口。
- 不修改 `operators/` 冻结原件；新结果在运行目录与历史中单独记录。

## 工具速查

| 工具 | 用途 |
| --- | --- |
| `kda_doctor` | 安装、交付、dashboard、harness 与设备环境检查 |
| `kda_operators` | 算子索引或单个交付详情 |
| `kda_start` | prepare 新运行 |
| `kda_status` | 阶段、轮次、正式评测、事件、作业 |
| `kda_advance` | context / pair / simulate / preflight / evaluate 等单个动作 |
| `kda_record` | 修改前决策或逐路径源码审查 |
| `kda_launch` | 无头 DeepSeek harness 循环 |
| `kda_job` | 查询或停止无头作业 |
| `kda_history` | 跨运行优化历史 |
| `kda_dashboard` | 启动、查询、停止或打开前端 |

运行目录内还提供 `skills/hgkda/SKILL.md` 与 `skills/hgkda/references/`。需要具体 CLI 参数时读取该文件；本 skill 只规定编排和不可放宽的约束。
