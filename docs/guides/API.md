# REST 调用示例

[项目首页](../../README.md) · [本地接口文档](http://127.0.0.1:8000/docs) · [MCP 服务](MCP.md)

先[启动服务](../../README.md#快速运行)。以下 Python 示例按顺序运行，默认使用本地模式。若设置了 API Token，需在请求头中提供[访问凭据](../deployment/DEPLOYMENT.md#访问控制与输入边界)。

## 全文转换

`POST /api/convert` 同步返回结构化的 `screenplay` 与可编辑的 `yaml_text`。下面用两章短文得到一份可供修改的剧本。

```python
import time
import httpx

api = httpx.Client(base_url="http://127.0.0.1:8000", timeout=60)
source = {
    "title": "交接",
    "genre": "悬疑",
    "adaptation_type": "悬疑播客",
    "creative_goal": "用音效提示钥匙的位置，减少解释性旁白。",
    "mode": "demo",
    "novel_text": "第一章\n林夏把钥匙交给沈舟。沈舟说：“我来保管。”\n第二章\n沈舟拿出钥匙，打开柜门。",
}
draft = api.post("/api/convert", json=source).raise_for_status().json()
yaml_text = draft["yaml_text"]
print([s["id"] for s in draft["screenplay"]["scenes"]])
```

`adaptation_type` 可传预设或自定义名称（最多 80 字）。`creative_goal` 可选，最多 3000 字。也可沿用已有的 `creative_brief`，此时请留空目标。本地模式保留目标。AI 模式按[创作目标](AUTHORING_STUDIO.md)规划写法。

长篇可把相同请求体交给 `POST /api/convert/jobs`，用返回的 `job_id` 轮询 `GET /api/convert/jobs/{job_id}`。接收实时进度可使用 `GET /api/convert/jobs/{job_id}/events`。完成后核对 `conversion_warnings`，详见[任务进度和恢复](../deployment/TASK_LAYER_GUIDE.md)。

## 提交改编目标

先预览，再用同一请求体运行。可以在请求体中加入[预算参数](../architecture/AGENT_BUDGET.md#设置一次运行的上限)。

```python
task = {
    "yaml_text": yaml_text,
    "goal": "给第一场增加镜头，第二场保持不变",
    "strategy": "auto",
    "mode": "demo",
    "threshold": 6,
}
route = api.post("/api/agent/route", json=task).raise_for_status().json()
print(route["selected"], route["reason"])
job = api.post("/api/agent/runs", json=task).raise_for_status().json()
for _ in range(120):
    state = api.get(f"/api/agent/runs/{job['job_id']}").raise_for_status().json()
    if state["status"] == "failed":
        raise RuntimeError(state["error"])
    if state["status"] == "succeeded":
        result = state["result"]["result"]
        print(result["status"], result["verification"], result["usage"])
        break
    time.sleep(0.5)
else:
    print("请稍后继续查询任务", job["job_id"])
```

外层 `status` 表示后台任务状态。内层 `result.result.status` 表示改编目标是否完成。查看[验收报告](../architecture/AGENT_PLANNING.md#判断是否完成)了解评分缺项、约束冲突和未完成的改动。

工作台统一使用上面的 Agent 接口。兼容旧客户端的团队入口为 `POST /api/agent/teams/runs` 和 `GET /api/agent/teams/runs/{job_id}`。若需保存结果，提交时设置 `save_session: true`。单 Agent 和团队的会话列表分别位于 `GET /api/agent/sessions` 和 `GET /api/agent/teams/sessions`。

## 剧情分析

```python
analysis = api.post("/api/agent/plot/extract", json={
    "yaml_text": yaml_text, "plot_mode": "local"
}).raise_for_status().json()
print(analysis["events"])
```

将 `plot_mode` 设为 `hybrid` 可启用模型辅助抽取，可能产生费用。模拟某场结束时的变更可调用 `POST /api/agent/plot/simulate`，另传 `change` 对象。实际改写和采用版本见[剧情改写](PLOT_REVISION_GUIDE.md#http-接口)。

## 局部重生成

```python
scene_id = draft["screenplay"]["scenes"][0]["id"]
revised = api.post("/api/scenes/rewrite", json={
    "yaml_text": yaml_text,
    "scene_id": scene_id,
    "operation": "strengthen_conflict",
    "mode": "demo",
}).raise_for_status().json()
print(revised["yaml_text"])
api.close()
```

| operation | 说明 |
| --- | --- |
| `rewrite_dialogue` | 重新生成本场对白 |
| `strengthen_conflict` | 加强戏剧冲突 |
| `short_drama_pace` | 改成短剧节奏 |
| `add_camera_hints` | 增加镜头提示 |
| `reduce_narration` | 减少旁白 |
| `adjust_character_voice` | 调整某个人物的语气 |

服务端在局部重写后重新校验剧本。需要复评时调用 `POST /api/scenes/review`，合并人审结论使用 `POST /api/review/report/merge`。

## 剧情改写与逐场授权

这一流程需要[配置 AI](WORKBENCH.md#ai-模式)，预览、修复和生成可能产生费用。客户端应把核对与授权放在两个独立步骤中。

1. 向 `POST /api/plot/plan` 传入 `yaml_text` 与自然语言 `instruction`。展示返回的计划及 `dependency_issues`。如有问题，先显示场景和引用，让用户决定是否修复，也可以直接返回修改要求。
2. 仅在用户同意修复某一场后，调用 `POST /api/plot/plans/{plan_id}/repair`。请求包含当前 `yaml_text`、该场的 `scene_id`、布尔值 `confirm_repair: true` 与选填的 `feedback`。以响应中的新 `plan_id` 为准，展示 `dependency_repairs` 并重新检查剩余问题。
3. 当 `dependency_issues` 为空且用户确认计划后，向 `POST /api/plot/jobs` 提交最新 `plan_id`、当前 `yaml_text` 和 `confirm_logic: true`。修复授权仅对单场依据有效，生成和采用仍需单独确认。

详见[计划恢复、候选对比与回退接口](PLOT_REVISION_GUIDE.md#http-接口)。
