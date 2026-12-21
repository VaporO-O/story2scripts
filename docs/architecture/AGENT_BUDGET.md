# 动态路由与预算

[项目首页](../../README.md) · [改编 Agent](../guides/AGENT_GUIDE.md) · [目标与验收](AGENT_PLANNING.md)

在「智能改编」中选择执行策略。通过接口调用时，可以先预览分派结果，再决定是否提交。一次运行内，规划、检索、审校、改写、复评和各协作角色共用同一份预算。

## 预览与执行

`POST /api/agent/route` 和 `POST /api/agent/runs` 接受同样的请求体。预览默认使用 `auto`，提交和 MCP 的 `run_adaptation_agent` 默认使用 `single`。要让两次选择一致，请显式传递相同的 `strategy`。预览返回 `selected`、`reason`、目标场景和预估请求数，不会执行改写。

| 路由结果 | 自动选择条件 | 执行内容 |
| --- | --- | --- |
| `inspect` | 只查询剧情、推演假设或检查依赖 | 返回分析结果，跳过全剧评分和改写。默认本地抽取，启用混合抽取可能调用模型 |
| `team` | 目标跨章、涉及一致性或单场正文改动影响后续事件 | 主管调度各角色，单独检查连续性 |
| `direct` | 无待澄清要求的单项操作，或常规 AI 任务调用额度紧张 | 按规则安排执行，保留审校、改写、复评和验收 |
| `single` | 其余常规提分和同章多步任务 | 单 Agent 规划并执行 |

可以主动指定 `inspect`、`single` 或 `team`。`direct` 只由自动路由选出。预估次数用来比较策略，缓存、重试、检索和补评会改变实际用量。通过 `/api/agent/runs` 提交后，即使选中了团队，仍在原路径用返回的任务 ID 轮询。

## 设置一次运行的上限

把下面的字段合并到[运行请求](../guides/API.md#提交改编目标)中。各项可选，省略某项表示不设该项上限。提交前按自己的模型价格和货币单位调整示例值。

```json
{
  "strategy": "auto",
  "budget": {
    "max_calls": 15,
    "max_tokens": 60000,
    "timeout_seconds": 90,
    "price_per_million": 10,
    "max_cost": 0.5
  }
}
```

| 参数 | 解释 |
| --- | --- |
| `max_calls` | 允许发出的模型请求数，包括向量请求。缓存命中不占额度 |
| `max_tokens` | 所有实际请求的输入和输出 Token 总上限 |
| `timeout_seconds` | 任务时限，在步骤和请求边界检查，并限制网络超时 |
| `price_per_million` | 每百万 Token 的统一预算单价。多模型或输入输出价格不同时，可用其中最高价保守估算 |
| `max_cost` | 估算费用上限，必须同时给出单价 |

示例中，金额允许 `0.5 ÷ 10 × 1,000,000 = 50,000` Token。系统取金额折算值和显式上限中的较小值，因此总额度为 50,000 Token。请求发出前会预留输入并限制可用输出。有 Token 或金额限制时逐场审校，以便按实际用量结算。

## 查看消耗与停止原因

- `usage.calls` 是实际模型请求总数，`embedding_calls` 是其中的向量请求次数。旧字段 `llm_calls` 只记录规划调用。缓存命中可在[运行指标](../deployment/OBSERVABILITY.md)中单独查看。
- `usage.input_tokens`、`output_tokens` 优先使用服务商返回的用量。缺失时按字节估算，计入 `estimated_calls`。配置了单价才有 `estimated_cost`。最终费用以服务商账单为准。
- 触发预算上限时，结果为 `budget_exhausted`，`usage.stopped_by` 给出触发项。系统保留输入剧本，放弃尚未验收的中间稿。规划步数和团队轮次另有限制。
- 重规划共用原额度。Agent 任务在进程重启后重新执行时重新计量。带逐响应检查点的创作任务有自己的[恢复规则](../deployment/TASK_LAYER_GUIDE.md#检查点与预算)。

单次请求能放多少内容见[上下文窗口](CONTEXT_MEMORY.md#单次生成与超限恢复)。实现见[路由选择](../../src/story2script/agent/runtime.py)和[预算计量](../../src/story2script/runtime_budget.py)。
