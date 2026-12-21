# 响应缓存

[项目首页](../../README.md) · [运行指标](OBSERVABILITY.md) · [Redis 配置](../archive/REDIS_GUIDE.md) · [故事索引](../architecture/RAG_STORAGE.md)

[模型客户端](../../src/story2script/llm_client.py)在请求前查找可复用的结果。重复审校相同场景时，如果提示词和模型参数一致，就能直接读取响应。不同的上下文、输出限制或模型设置可能产生新的请求。

## 选择缓存位置

| 配置 | 行为 |
| --- | --- |
| 默认 | 进程内使用线程安全的 LRU 缓存。达到上限后淘汰最近最少使用的条目 |
| `STORY2SCRIPT_LLM_CACHE_MAX_ENTRIES` | 调整内存条目上限，默认 256 |
| `STORY2SCRIPT_LLM_CACHE_DIR` | 指定可写目录，启用跨进程重启复用的磁盘缓存。磁盘不可写时仍可使用内存 |
| Redis 共享缓存 | 按[Redis 指南](../archive/REDIS_GUIDE.md)配置。启用时从共享缓存读取，遵循其过期时间 |
| `STORY2SCRIPT_LLM_CACHE_DISABLE=1` | 禁用响应缓存读写，适合排查重放或需要独立采样时使用 |

磁盘中的响应可能包含小说、角色和改写内容。请为不同项目选择合适的存储位置并限制目录访问。删除故事向量索引不会清除独立的响应缓存。

## 哪些请求会复用

- 生成请求的缓存键含服务地址、凭据指纹、协议、模型、推理配置、温度、输出上限、提示词标识与提示词内容。
- 向量按文本分别缓存。重建索引时，已命中的文本无需再次请求向量服务。[持久化索引](../architecture/RAG_STORAGE.md)另行保存片段、向量和来源。
- 局部重新生成和分块转换重试会跳过缓存。模型调用失败不会作为成功响应写入缓存。服务端返回成功后，业务层仍会单独校验剧本或引用。

## 核对命中

打开「运行指标」或请求 `GET /api/metrics`，比较重复操作前后的 `cache_hits`。缓存命中不占 Agent 的 `max_calls`。查看[缓存实现](../../src/story2script/llm_cache.py)和[预算口径](../architecture/AGENT_BUDGET.md)。
