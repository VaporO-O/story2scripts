"""Select and run one strategy within a single task and accounting boundary."""

from __future__ import annotations

import re

from ..draft_memory import draft_scope
from ..parser import parse_chapters
from ..metrics import metrics
from ..plot_extraction import extract_plot_events
from ..plot_assist import PlotMode, extraction_scope
from ..rag import build_story_knowledge
from ..runtime_budget import BudgetExceeded, BudgetLimits, RunBudget
from ..scene_review import _review_threshold
from ..screenplay import Screenplay
from ..security import screen_agent_goal
from ..story_state import extract_global_story_state
from .core import AdaptationAgent, AgentRunOutcome
from .goals import GoalParser, mentioned_scenes
from .models import (
    AgentAction,
    AgentRunResult,
    AgentStep,
    RouteDecision,
    Strategy,
    TeamRunResult,
)
from .plot import inspect_plot
from .team import SUPERVISOR, AdaptationTeam, TeamRunOutcome

_INSPECT = re.compile(
    r"剧情推理|剧情推演|剧情检查|因果|依赖|影响|连续性|一致性|检查剧情|分析剧情|(?:抽取|提取|识别)(?:剧情)?事件|事件(?:自动)?抽取"
)
_EDIT = re.compile(
    r"改写|改编|重写|修复|优化|加强|强化|调整|增加|添加|补充|减少|润色|改成|达标|通过机审"
)


def choose_route(
    script: Screenplay,
    goal: str,
    *,
    strategy: Strategy = "auto",
    mode: str = "demo",
    threshold: float | None = None,
    budget: BudgetLimits | None = None,
    plot_mode: PlotMode = "local",
) -> RouteDecision:
    screen_agent_goal(goal)
    assist = plot_mode == "hybrid" and not (script.plot_state and script.plot_state.logic)
    if mode not in ("ai", "demo") or strategy not in ("auto", "team", "single", "inspect"):
        raise ValueError("不支持的执行模式或路由策略。")
    inspect = strategy == "inspect" or (
        strategy == "auto"
        and _INSPECT.search(goal)
        and (
            not _EDIT.search(goal)
            or re.search(r"只(?:做)?(?:分析|检查|推演)|如果|假如|会有什么影响", goal)
        )
    )
    if inspect:
        ids = mentioned_scenes(script, goal)
        return RouteDecision(
            hybrid_extraction=assist,
            requested=strategy,
            selected="inspect",
            scene_ids=ids,
            reason="只读剧情分析，按需调用模型补抽事件。"
            if assist
            else "只读剧情分析，使用本地工具，无需调用模型。",
        )

    spec = GoalParser().parse(
        script, goal, threshold if threshold is not None else _review_threshold()
    )
    targets = {o.scene_id for o in spec.objectives}
    scenes = [s for s in script.scenes if s.id in targets]
    chapters = len({s.source_chapter for s in scenes})
    base = len(script.scenes) + len(spec.objectives) * 2
    downstream = []
    if (
        strategy == "auto"
        and len(scenes) == 1
        and any(o.operation != "add_camera_hints" for o in spec.objectives)
    ):
        ledger = extract_plot_events(script)
        if ledger.count or ledger.source == "provided":
            downstream = inspect_plot(script, scenes[0].id, extraction=ledger).affected_scene_ids
    if strategy != "auto":
        selected, reason = strategy, "按指定策略执行。"
    elif chapters > 1 or re.search(r"跨章|全局一致|一致性|连续性|因果", goal):
        selected, reason = "team", "涉及跨章目标或一致性约束，增加独立连续性校验。"
    elif downstream:
        selected, reason = "team", f"改写目标关联 {len(downstream)} 个后续场景，需复核事件依赖。"
    elif len(spec.objectives) == 1 and not spec.unresolved:
        selected, reason = "direct", "单场景单操作，按规则安排改写与复评，省去模型规划。"
    elif mode == "ai" and budget and budget.max_calls is not None and budget.max_calls < base + 2:
        selected, reason = "direct", "调用额度紧张，使用规则规划，保留全剧审校和改后复评。"
    else:
        selected, reason = "single", "常规质量目标或同章多步编辑，由单 Agent 动态规划。"
    overhead = {"direct": 0, "single": 2 * len(spec.objectives), "team": 3}[selected]
    return RouteDecision(
        hybrid_extraction=assist,
        requested=strategy,
        selected=selected,
        reason=reason,
        scene_ids=[s.id for s in scenes],
        chapter_count=chapters,
        estimated_calls=base + overhead if mode == "ai" else 0,
    )


def _inspect(script, goal, mode, route):
    plot = inspect_plot(script, scene_ids=route.scene_ids)
    trace = [
        AgentStep(
            step=i,
            action=AgentAction(tool="inspect_plot", params={"scene_id": key}),
            observation={"message": plot.message, "issue_count": len(plot.issues)},
        )
        for i, key in enumerate(route.scene_ids or [""], 1)
    ]
    incomplete = plot.valid is None and re.search(r"因果|推理|推演|依赖|影响|事件", goal)
    result = AgentRunResult(
        goal=goal,
        mode=mode,
        status="unmet" if plot.issues or incomplete else "completed",
        steps_used=len(trace),
        trace=trace,
        message=plot.message,
        plot=plot,
    )
    return AgentRunOutcome(script, None, result)


def _knowledge(text, mode, client):
    try:
        chapters = parse_chapters(text)
        return build_story_knowledge(
            chapters, extract_global_story_state(chapters), mode=mode, client=client
        )
    except ValueError as exc:
        raise ValueError(f"小说前文知识库构建失败：{exc}") from exc


def run_task(
    screenplay: Screenplay,
    goal: str = "",
    *,
    strategy: Strategy = "auto",
    plot_mode: PlotMode = "local",
    mode: str = "demo",
    budget: BudgetLimits | RunBudget | None = None,
    threshold: float | None = None,
    max_steps=None,
    max_rounds=None,
    max_steps_per_agent=None,
    client=None,
    session_store=None,
    progress_cb=None,
    novel_text: str = "",
    knowledge_factory=None,
) -> AgentRunOutcome | TeamRunOutcome:
    # Callers running controlled comparisons need the usage even if a provider raises.
    meter = budget if isinstance(budget, RunBudget) else RunBudget(budget or BudgetLimits())
    budget = meter.usage.limits
    route = choose_route(
        screenplay,
        goal,
        strategy=strategy,
        mode=mode,
        threshold=threshold,
        budget=budget,
        plot_mode=plot_mode,
    )
    team = route.selected == "team"
    runner = None
    with meter.activate(), extraction_scope(plot_mode, client), draft_scope(screenplay) as memory:
        original_version = memory.version
        try:
            meter.check()
            if (
                plot_mode == "hybrid"
                and strategy == "auto"
                and route.selected in ("single", "direct")
            ):
                # Public previews use local evidence only. Reassess dependencies inside the budget.
                route = choose_route(
                    screenplay,
                    goal,
                    strategy=strategy,
                    mode=mode,
                    threshold=threshold,
                    budget=budget,
                    plot_mode=plot_mode,
                )
                team = route.selected == "team"
            if route.selected == "inspect":
                outcome = _inspect(screenplay, goal, mode, route)
            else:
                knowledge = knowledge_factory() if knowledge_factory else None
                if novel_text.strip():
                    knowledge = _knowledge(novel_text, mode, client)
                if team:
                    runner = AdaptationTeam(
                        mode=mode,
                        client=client,
                        threshold=threshold,
                        max_rounds=max_rounds,
                        max_steps_per_agent=max_steps_per_agent,
                    )
                else:
                    runner = AdaptationAgent(
                        mode=mode,
                        client=client,
                        threshold=threshold,
                        max_steps=max_steps,
                        rule_planner=route.selected == "direct",
                    )
                outcome = runner.run(
                    screenplay, goal=goal, progress_cb=progress_cb, knowledge=knowledge
                )
                ledger = extract_plot_events(outcome.screenplay)
                if (
                    ledger.source == "provided"
                    or ledger.count
                    or ledger.warnings
                    or ledger.unresolved
                ):
                    outcome.result.plot = inspect_plot(outcome.screenplay, extraction=ledger)
            meter.check()
        except BudgetExceeded as exc:
            # A partially scored edit must never replace the caller's original.
            trace = runner.trace if runner else []
            fields = dict(
                status="budget_exhausted",
                goal=goal,
                mode=mode,
                trace=trace,
                message=f"{exc} 已保留输入剧本，未提交部分改写。",
            )
            if team:
                rounds = sum(step.role == SUPERVISOR for step in trace)
                outcome = TeamRunOutcome(
                    screenplay, None, [], TeamRunResult(rounds_used=rounds, **fields)
                )
            else:
                outcome = AgentRunOutcome(
                    screenplay, None, AgentRunResult(steps_used=len(trace), **fields)
                )
            metrics.record_task(
                "agent_budget_stop",
                mode=mode,
                duration_ms=meter.report().elapsed_ms,
                ok=False,
                error=str(exc),
                extra={"route": route.selected, "calls": meter.usage.calls},
            )
    result = outcome.result
    if (
        route.selected != "inspect"
        and result.status == "completed"
        and result.verification
        and result.verification.passed
    ):
        memory.update(outcome.screenplay)
        if memory.version != original_version:
            result.memory_update = memory.receipt()
    result.usage = meter.report()
    result.routing = route
    if session_store is not None:
        save = session_store.save_team if team else session_store.save
        result.session_id = save(result, outcome.screenplay, outcome.report)
    return outcome
