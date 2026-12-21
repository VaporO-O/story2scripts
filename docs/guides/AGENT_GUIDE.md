# 改编 Agent 与多智能体协作

[项目首页](../../README.md) · [目标解析、规划与验收](../architecture/AGENT_PLANNING.md) · [动态路由与预算](../architecture/AGENT_BUDGET.md) · [REST 调用](API.md#提交改编目标)

## 启动改编

生成或载入剧本后，打开「智能改编」。在「改编 Agent」里写下要修改的场次、操作和保护范围，在「高级设置」中设置达标分数、步数和团队轮次上限。默认使用自动路由。选择「团队协作」可以直接启用主管调度。全部策略共用一次提交、执行轨迹与历史会话列表。本地模式用规则决策，AI 模式可由模型选择工具。两种模式共用验收条件。

例如，给第一场补充镜头提示后，查看第一场的差异、复评分数和第二场是否保持原样。若只想知道修改某次物品交接会影响哪些后续场景，可通过接口指定 `strategy: "inspect"`，查看返回的 `plot` 和证据。

## 单 Agent 的工具

[AdaptationAgent](../../src/story2script/agent/core.py) 根据目标和当前剧本生成下一步动作。[工具注册表](../../src/story2script/agent/tools.py) 校验工具名与参数，向规划器返回执行结果或错误。连续三次无效动作会停止循环。

| 操作 | 工具 | 用途 |
| --- | --- | --- |
| 了解剧本 | `review_screenplay`、`list_failing_scenes`、`get_scene` | 查看评分、未通过清单与场景内容 |
| 核对依据 | `search_story_context`、`inspect_plot`、`simulate_plot_change` | 查找前文，检查事件依赖或模拟变更 |
| 修改与验收 | `rewrite_scene`、`compare_scores`、`finish` | 改写目标场景，比较分数，请求结束并交由服务端核验 |

勾选「使用工作台原文检索前文」时，单 Agent、团队和自动路由都使用当前工作台原文。切换作品后请核对原文与剧本是否对应。预览路由不提交小说原文，取消勾选后正式执行也不提交原文。提供小说原文后才开放前文检索，范围由场景来源决定，详见[检索边界](../architecture/RAG_STORAGE.md#前文范围)。短期记忆 `Scratchpad` 保留近期观察，压缩较早记录。运行完成后可以保存剧本、目标、决策轨迹和指标，便于核查采用的版本。

## 剧情事件与证据

普通剧本可通过 `POST /api/agent/plot/extract` 提取动作中的人物、物品、位置和变化，使用 `POST /api/agent/plot/simulate` 推演场末变更。请求字段见[接口示例](API.md#剧情分析)。已有手工事件账本时，系统优先使用账本。

默认 `plot_mode: "local"` 使用本地规则。设为 `hybrid` 后，模型可以结合此前动作消解跨句指代。服务端核对当前动作引文、前文引用和参与者。无法验证的推断不会写入事件链。对仍有歧义的动作，请检查分析结果和原文，再决定是否[联动改写](PLOT_REVISION_GUIDE.md)。

## 多智能体协作

[AdaptationTeam](../../src/story2script/agent/team.py) 通过共享黑板保存当前剧本、审校报告、一致性问题和消息。主管按各角色的反馈派发下一轮任务，记录已接受和被拒绝的派单。

| 角色 | 工作内容 | 交付结果 |
| --- | --- | --- |
| 主管 `supervisor` | 读取目标、黑板和近期派单记录 | 下一项任务或结束请求 |
| 审校 `reviewer` | 按[四个维度](WORKBENCH.md#审校评分规则)给各场打分 | 待评场景、未达标场景和修正建议 |
| 一致性 `continuity` | 对照人物表、地点表和时间线检查最新稿 | 关联场景、问题级别和依据 |
| 改编 `adapter` | 调用单 Agent 工具执行局部修改 | 候选剧本、改动记录和复评结果 |

[跨章一致性检查](../../src/story2script/continuity.py)将角色超出已知出场章节、说话人缺席列为严重问题，将地点不在地点表、场景顺序与章节时间线逆序列为中等问题。AI 模式还可复核人物弧光，模型不可用时保留本地检查。规则依赖人物表和时间线，资料缺失时需人工核对。

## 保存与恢复

提交任务时设置 `save_session: true`。会话目录由 `AGENT_SESSION_DIR` 指定，默认 `.agent_sessions/`。单 Agent 会话使用 `ag-` 前缀，团队使用 `mag-`。工作台能查看历史会话和分角色消息，[MCP](MCP.md) 客户端可使用 `load_agent_session` 或 `load_team_session` 恢复已保存结果。运行中任务的故障恢复见[任务队列](../deployment/TASK_LAYER_GUIDE.md)。
