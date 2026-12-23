# Story2Script

**一款能够理解长篇小说、规划改编任务并检查修改结果的多智能体创作工作台。**

直接使用大模型改编长篇小说时，经常会遇到一些问题。小说太长，超出了模型的上下文限制；分章节处理，又容易遗忘前文的人物关系和剧情细节；修改了某个关键情节，后续故事却仍然按照原来的设定发展。

Story2Script 尝试解决这些问题。用户只需提供小说原文，通过自然语言描述自己的创作需求，Agent 就可以自主拆解任务、检索相关前文、调用工具并检查执行结果。

例如，当你提出「让原本已经死亡的角色其实是假死」时，系统会分析这一变化对后续剧情的影响，找出需要同步修改的场景，生成修改计划，在你确认后执行改写。

整个过程支持任务追踪、人工干预、结果验收与版本回退。

[快速运行](#快速运行) · [观看工作台演示](https://www.bilibili.com/video/BV1ZyE86bEAY/) · [评测结果](docs/evaluation/BENCHMARK.md) · [文档索引](#文档索引)

## 核心功能

| 能力 | 可以做什么 |
| --- | --- |
| 小说改编与编辑 | 导入文本或 EPUB，选择或自定义改编形式，用一句话描述创作目标，AI 统一规划写法与节奏。按场编辑对白、动作和镜头，导出 YAML、TXT、HTML 或 Word。 |
| RAG 前文检索与分层记忆 | 按章节和片段限制可见范围，结合原文、分层摘要和剧情状态选择上下文。故事问答可回查章节与逐字引文。 |
| 剧情推理与联动改写 | 用规则和大模型抽取事件，追踪物品、人物状态与消息传播。用自然语言提出变更，核对受影响的场景和原文依据，再决定是否采用候选稿。 |
| 审校与跨章一致性校验 | 逐场评估戏剧化、对白冲突、旁白和人物语气，检查人物出场、说话人、地点与时间线，支持人工复核。 |
| Agent 规划与验收 | 拆解自然语言目标，保护指定场景，按依赖执行改写和复评。未通过验收时根据失败原因重新规划。 |
| 动态路由与多智能体协作 | 在只读分析、规则执行、单 Agent 和团队协作之间选择。主管调度审校、一致性和改编角色，共享调用、Token、时间与费用预算。 |
| 质量与成本评测 | 对比长上下文问答、剧情事件抽取和任务路由，记录逐题结果、证据来源和模型用量。 |

## 快速运行

在仓库根目录使用 Python 3.11 或更高版本运行。本地模式无需 API Key。

```bash
python -m pip install -e .
python -m uvicorn story2script.main:app --reload
```

1. 打开[工作台](http://127.0.0.1:8000)，点击「填入示例」，或导入[《低智商犯罪》节选](examples/低智商犯罪%28example%29.txt)。
2. 在「剧本工作台」选择「本地」，点击「生成剧本」，在预览中查看分场结果。
3. 进入「智能改编」，输入“给第一场增加镜头，第二场保持不变”，点击「预览路由」，再启动 Agent。对照前两场的改动与[全剧验收结果](docs/architecture/AGENT_PLANNING.md#判断是否完成)。

第一场加上镜头后，全剧仍可能未达标。展开验收报告，分别查看目标完成情况、低分场景和剧情冲突。

**体验 AI 剧情改写**　[配置 AI 服务](docs/guides/WORKBENCH.md#ai-模式)后，进入「剧情改写」，输入“吴主任没有把文件袋交给高栋，让高栋从别处找到线索”，点击「预览修改计划」。若引用缺失，工作台会标出相关场景和原文，你可以补充意见并逐场授权修复。核对计划后点击「确认计划并生成候选」，对比满意后再点「采用新版本」。[查看完整流程](docs/guides/PLOT_REVISION_GUIDE.md)

默认使用本地 SQLite 队列。需要 Word 导出、持久化向量库或 MCP 时，按需[安装可选扩展](docs/guides/WORKBENCH.md#可选扩展)。也可以通过 [Docker 启动](docs/deployment/DEPLOYMENT.md)，或打开本地 [API 文档](http://127.0.0.1:8000/docs)试用接口。

## 评测速览

用《低智商犯罪》检查事件抽取、改写和问答。仓库自带节选可直接跑[离线评测](docs/evaluation/BENCHMARK.md#复现离线基线)，无需模型密钥。

| 任务 | 结果 |
| --- | --- |
| [离线路由](docs/evaluation/BENCHMARK.md#复现离线基线) | 5 个编辑目标全部命中预标策略，单 Agent、团队和自动路由均通过独立验收。 |
| [剧情改写窗口回放](docs/architecture/CONTEXT_MEMORY.md#剧情改写的窗口回放) | 8K、16K、32K、128K 四种模拟窗口均核验 35/35 场。8K 需分 7 批完成最终核验。 |
| [事件抽取](docs/evaluation/BENCHMARK.md#三轮实测) | 100 题各跑三轮，纯规则、纯大模型、混合抽取的 micro-F1 分别为 37.2%、81.4%、72.1%。混合抽取比纯大模型少发 35% 的请求，Token 减少 1.5%。 |
| [长上下文问答](docs/evaluation/BENCHMARK.md#正篇实测) | 加入分层记忆和任务感知选择后，带引用回答从 18/24 提升到 21/24，29 道可配对题的 Token 用量增加 19.7%。 |

后两项为单部作品的历史实测，复现需要自备同版本完整原文和模型服务。

## 文档索引

| 主题 | 文档 |
| --- | --- |
| 工作台 | [完整功能清单](docs/FEATURES.md) · [转换与审校](docs/guides/WORKBENCH.md) · [编辑与导出](docs/guides/AUTHORING_STUDIO.md) · [YAML 结构](docs/architecture/YAML_SCHEMA.md) |
| 剧情与检索 | [前文检索与问答](docs/architecture/RAG_STORAGE.md) · [上下文与分层记忆](docs/architecture/CONTEXT_MEMORY.md) · [剧情改写](docs/guides/PLOT_REVISION_GUIDE.md) · [自定义事件](docs/guides/CUSTOM_EVENTS.md) |
| 改编 Agent | [工具与多智能体协作](docs/guides/AGENT_GUIDE.md) · [目标解析、规划与验收](docs/architecture/AGENT_PLANNING.md) · [动态路由与预算](docs/architecture/AGENT_BUDGET.md) |
| 接口与部署 | [REST 示例](docs/guides/API.md) · [MCP 服务](docs/guides/MCP.md) · [Docker 与访问控制](docs/deployment/DEPLOYMENT.md) |
| 运行维护 | [可观测性与排错](docs/deployment/OBSERVABILITY.md) · [响应缓存](docs/deployment/RESPONSE_CACHE.md) · [任务队列与恢复](docs/deployment/TASK_LAYER_GUIDE.md) |
| 评测与开发 | [《低智商犯罪》Benchmark](docs/evaluation/BENCHMARK.md) · [回归测试与盲评](docs/evaluation/DEVELOPMENT.md) · [历史评测与勘误](docs/evaluation/AI_EVALUATION_REPORT.md) |
