"""Plan the first draft once, before scene IDs exist or chapter workers start."""

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..creative_models import CreativeBrief
from ..llm_client import LLMClient, loads_json_object
from ..prompt_catalog import CREATIVE_PLAN_PROMPT
from ..security import DATA_FENCE_NOTICE


class CreativePlan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    approach: str = Field(min_length=1, max_length=80)
    tone: str = Field(min_length=1, max_length=120)
    pacing: Literal["balanced", "fast", "slow"]
    fidelity: Literal["strict", "balanced", "creative"]


def goal_snapshot(goal: str) -> CreativeBrief | None:
    if not goal:
        return None
    return CreativeBrief(template_id="goal", name="创作目标", instructions=goal)


def plan_adaptation(
    client: LLMClient, form: str, goal: str, genre: str, opening: str
) -> CreativeBrief:
    data = {"形式": form, "目标": goal, "题材": genre[:100], "开篇样本": opening[:500]}
    prompt = (
        "为整部作品制定统一的改编方案。根据形式、题材和开篇推断合适的表达方式，"
        "明确的创作目标优先于形式的惯例，未指定的偏好由你决定。"
        "只规划表达，不增删剧情、人物或事件，不复述原文，不预测后文。"
        "只返回 JSON 对象，包含四个字段：approach（80 字内，说明该形式具体如何用动作、"
        "对白或制作提示呈现内容），tone（120 字内的语气与氛围），"
        "pacing（fast 紧凑、balanced 适中、slow 舒缓），"
        "fidelity（strict 忠实、balanced 适度改写、creative 表达扩展）。\n"
        f"{DATA_FENCE_NOTICE}\n{json.dumps(data, ensure_ascii=False)}"
    )
    raw = client.complete_json(prompt, temperature=0.1, prompt_id=CREATIVE_PLAN_PROMPT)
    plan = CreativePlan.model_validate(loads_json_object(raw))
    return CreativeBrief(
        template_id="auto",
        name=plan.approach,
        tone=plan.tone,
        pacing=plan.pacing,
        fidelity=plan.fidelity,
        instructions=goal,
    )
