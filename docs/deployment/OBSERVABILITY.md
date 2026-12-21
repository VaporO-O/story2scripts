# 可观测性与故障排查

[项目首页](../../README.md) · [转换配置](../guides/WORKBENCH.md#ai-模式) · [响应缓存](RESPONSE_CACHE.md) · [任务恢复](TASK_LAYER_GUIDE.md)

## 查看运行指标

工作台「系统设置 → 运行指标」可以刷新当前服务进程的统计。MCP 使用 `get_metrics`。REST 可分别查询汇总和最近 50 条事件。

```bash
curl http://127.0.0.1:8000/api/metrics
curl "http://127.0.0.1:8000/api/metrics/events?limit=50"
```

| 要查的问题 | 查看内容 |
| --- | --- |
| 哪一步最慢 | 对比各类模型调用和任务的平均耗时、p50、p95。分位数仅基于最近保留的事件 |
| 模型请求失败在哪里 | 按调用来源和 `error_kind` 定位问题。分块重试按次记录，一个任务可能包含多次调用 |
| 为什么调用数与费用对不上 | 命中缓存也记录调用，标记 `cached=true` 并累计 `cache_hits`。核对某次任务的实际请求请看[预算报告](../architecture/AGENT_BUDGET.md#查看消耗与停止原因) |
| 为什么任务成功但剧本缺场 | 对照任务终态、片段进度和 `conversion_warnings`。失败片段重试后仍可能被跳过，其他成功片段可单独出稿 |

[指标实现](../../src/story2script/metrics.py)分别统计模型调用和业务任务。累计量随进程重启清零。`STORY2SCRIPT_METRICS_MAX_EVENTS` 控制最近事件容量，默认 500。设置 `STORY2SCRIPT_METRICS_LOG` 可逐条追加 JSONL，目录需要可写。使用独立 Worker 时还需核对[队列与 Worker 状态](../archive/REDIS_GUIDE.md)。

## 转换异常

先在最近事件中定位 `error_kind`，再调整对应设置。临时超时、限流和服务端故障会按 `AI_RETRY_BACKOFF_SECONDS` 退避重试。

| 现象 | 建议 |
| --- | --- |
| `http_status` 502 或 504 | 检查上游服务或网关。尝试把片段缩到 800 字符，并将并发降到 1 |
| `http_status` 429 | 降低并发，增加重试间隔，例如 `AI_RETRY_BACKOFF_SECONDS=5,15` |
| `http_status` 401 或 403 | 核对服务地址、密钥和模型使用权限 |
| `timeout` 或 `network` | 核对网络连通性、代理和客户端超时。必要时调整 `AI_TIMEOUT_SECONDS` |
| `truncated` | 在模型窗口允许的范围内增加输出预留，或缩小 `AI_CHAPTER_CHUNK_CHARS` |
| 空响应、格式或 JSON 错误 | 确认 `AI_WIRE_API` 与服务端匹配，检查服务是否支持所需输出格式 |

遇到上下文超限或分段遗漏时，查阅[拆分、恢复与失败区间](../architecture/CONTEXT_MEMORY.md#单次生成与超限恢复)。
