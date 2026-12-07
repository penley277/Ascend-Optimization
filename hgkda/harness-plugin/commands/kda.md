---
description: HG-KDA kernel design 控制面：状态、算子、启动运行、dashboard、历史与无头循环
argument-hint: "[status|operators|start|dashboard|history|launch|job] ..."
---

使用 `kernel-design` skill 和 `kda_*` MCP 工具处理下面的请求。先读取当前状态，再执行最小必要的显式动作；不要跳过决策、审查和正式评测。

请求：$ARGUMENTS

映射规则：

- 无参数或 `status`：调用 `kda_status`，返回最近运行阶段、最佳合格版本与 dashboard URL；没有运行时返回空列表和首次使用提示，再调用 `kda_dashboard` 并说明如何用 `kda_start` 建立运行。
- `operators [name]`：调用 `kda_operators`，有名字时返回该算子的交付清单、选中源码 SHA、合同与已有成绩。
- `start <operator>`：先 `kda_doctor`，再调用 `kda_start`。设备环境缺失时要求用户提供路径，不猜测容器、设备号或 KGS 地址。
- `dashboard`：调用 `kda_dashboard(action="ensure")`，把 URL 原样返回；不要修改运行数据。
- `history <operator>`：调用 `kda_history`，说明交付起点、正式点、最佳包络与未计分尝试；不同参考或合同不自动可比。
- `launch [run]`：调用 `kda_launch` 启动无头循环；返回作业 id、日志路径和 dashboard。不要重复启动同一运行的活动作业。
- `job [status|stop]`：调用 `kda_job`。
- `advance <action>`：调用 `kda_advance`，一次只执行一个动作；设备动作前确认审查已绑定当前源码。

硬约束：候选源码由模型生成；严格 Triton；性能优先不以阈值或轮数自动停止；不伪造预检、正式评测或历史证据；只有绑定当前源码的正式 KGS 评测才能作为性能结论。
