"""改编 Agent 的数据结构：决策、轨迹与运行结果。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from ..scene_rewrite import SceneRewriteOperation
from ..runtime_budget import UsageReport
from .plot import PlotAnalysis


AgentRunStatus = Literal["completed", "unmet", "budget_exhausted", "failed"]


class AgentAction(BaseModel):
    """一次工具调用决策：由 planner 返回、经注册表校验后执行。"""

    tool: str
    params: dict = {}


class AgentStep(BaseModel):
    """决策轨迹中的一步：思考、动作、观察值与耗时。

    role 用于多智能体协作时标注这一步出自哪个角色；单体运行留空。
    """

    step: int
    thought: str = ""
    action: AgentAction | None = None
    observation: dict = {}
    error: str = ""
    duration_ms: int = 0
    role: str = ""


class Objective(BaseModel):
    scene_id: str
    operation: SceneRewriteOperation
    character_id: str = ""
    tone: str = ""


class GoalSpec(BaseModel):
    threshold: float
    objectives: list[Objective] = []
    protected_scene_ids: list[str] = []
    forbidden_phrases: list[str] = []
    require_continuity: bool = False
    unresolved: list[str] = []


class PlanTask(BaseModel):
    id: str
    tool: str
    scene_id: str = ""
    operation: str = ""
    depends_on: list[str] = []


class PlanRevision(BaseModel):
    version: int
    after_step: int
    reason: str
    tasks: list[PlanTask]
    role: str = "agent"


class VerificationResult(BaseModel):
    passed: bool
    changed_scene_ids: list[str]
    pending_scene_ids: list[str]
    failing_scene_ids: list[str]
    missing_objectives: list[Objective]
    violations: list[str]
    continuity_ok: bool | None = None


Strategy = Literal["auto", "single", "team", "inspect"]


class RouteDecision(BaseModel):
    hybrid_extraction: bool = False
    requested: Strategy
    selected: Literal["direct", "single", "team", "inspect"]
    reason: str
    scene_ids: list[str] = []
    chapter_count: int = 0
    estimated_calls: int = 0


class PlanningResult(BaseModel):
    memory_update: dict | None = None
    routing: RouteDecision | None = None
    usage: UsageReport | None = None
    plot: PlotAnalysis | None = None
    # Optional for sessions saved before structured planning.
    parsed_goal: GoalSpec | None = None
    plans: list[PlanRevision] = []
    verification: VerificationResult | None = None


class AgentRunResult(PlanningResult):
    """一次 Agent 运行的完整结果（不含剧本全文，剧本另行传递）。"""

    status: AgentRunStatus
    goal: str = ""
    mode: str = "demo"
    steps_used: int = 0
    llm_calls: int = 0
    initial_summary: dict = {}
    final_summary: dict = {}
    trace: list[AgentStep] = []
    message: str = ""
    session_id: str = ""
    role: str = ""


class AgentMessage(BaseModel):
    """协作消息：主管派单与专职回报都走这一条通道。"""

    seq: int
    sender: str
    recipient: str
    kind: str = "report"  # dispatch | report
    content: str = ""
    at: str = ""


class TeamRunResult(PlanningResult):
    """一次多智能体协作的完整结果（剧本与报告另行传递）。"""

    status: AgentRunStatus
    goal: str = ""
    mode: str = "demo"
    rounds_used: int = 0
    llm_calls: int = 0
    initial_summary: dict = {}
    final_summary: dict = {}
    continuity_summary: dict = {}
    role_summaries: dict = {}
    trace: list[AgentStep] = []
    messages: list[AgentMessage] = []
    message: str = ""
    session_id: str = ""
