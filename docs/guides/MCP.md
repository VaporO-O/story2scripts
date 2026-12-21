# MCP 服务

[项目首页](../../README.md) · [REST 示例](API.md) · [访问控制](../deployment/DEPLOYMENT.md#访问控制与输入边界)

Story2Script 通过 stdio 为 MCP 客户端提供小说导入、剧本转换、审校、改编与导出工具。在仓库根目录执行 `python -m pip install -e ".[mcp]"`，让客户端使用已安装本项目的 Python。

## 连接客户端

在 Claude Code 中注册时，请把路径替换为本机路径。使用本地模式时可省略 `--env-file` 和路径。

```bash
claude mcp add story2script -- python -m story2script.mcp_server --env-file /path/to/repo/.env
```

Claude Desktop 的 `claude_desktop_config.json` 可使用下面的配置。如果客户端找不到虚拟环境，请把 `python` 换成解释器绝对路径。

```json
{
  "mcpServers": {
    "story2script": {
      "command": "python",
      "args": ["-m", "story2script.mcp_server"],
      "env": {"PYTHONUTF8": "1"}
    }
  }
}
```

AI 模式可在 `args` 末尾追加 `"--env-file"` 和配置文件绝对路径。环境变量优先。仓库提供 [Claude Code 改编工作流](../../.claude/skills/adapt-with-story2script/SKILL.md)，可通过 `/adapt-with-story2script` 执行分步改编。

## 工具与会话

先调用 `get_example_novel`，用返回的 `novel_id` 调用 `preview_chapters` 和 `convert_novel`。随后使用 `screenplay_id` 查询场景、审校和导出。短 ID 属于当前服务工作区，重启后可以载入保存的剧本或会话。

| MCP 工具 | 作用 |
| --- | --- |
| `get_example_novel` | 载入内置示例《低智商犯罪》，返回 `novel_id` |
| `import_novel_file` | 从本地路径导入 TXT/Markdown/CSV/LOG/EPUB 小说 |
| `preview_chapters` | 预览章节切分结果 |
| `convert_novel` | 转换为结构化剧本（demo/ai，带进度通知，可选转换后自动机审） |
| `list_scenes` / `get_scene` | 场景索引 / 单场景完整结构 |
| `rewrite_scene` | 六种局部重写操作，支持注入审校意见 |
| `review_screenplay` | 机审打分（四项标准），`auto_fix` 自动修正不达标场景 |
| `get_review_report` / `merge_human_review` | 完整审校报告 / 合并人审结论 |
| `load_screenplay` / `get_screenplay_yaml` / `save_screenplay` | YAML 载入 / 导出 / 落盘（可旁写审校报告） |
| `validate_yaml` | 校验剧本 YAML |
| `analyze_plot` | 从普通剧本自动抽取带引文的事件、查询后续依赖或模拟场末变更 |
| `extract_character_profiles` | 提取人物小传（demo/ai） |
| `run_adaptation_agent` | 自主改编代理接管剧本，自主规划审校/重写/复评并返回决策轨迹（传 `novel_id` 可启用前文检索工具） |
| `load_agent_session` | 恢复已持久化的 Agent 会话到工作区 |
| `run_adaptation_team` | 改编团队接管剧本，审校 / 一致性 / 改编三个专职由主管调度，返回分角色轨迹与消息流 |
| `load_team_session` | 恢复已持久化的协作会话（`mag-*`）到工作区 |
| `get_metrics` | 运行指标，LLM 成功率/延迟/Token 消耗与任务统计 |
| `build_novel_knowledge` / `search_novel_knowledge` | 构建 / 查询小说 RAG 前文知识库 |

资源 `screenplay://schema` 提供剧本 JSON Schema。内置小说示例依赖仓库的 [examples](../../examples) 目录。`import_novel_file` 和 `save_screenplay` 的路径受 `STORY2SCRIPT_FILE_ROOTS` 限制。
