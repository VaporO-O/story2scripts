"""Diagnose evidence gaps separately from user-authorized, scoped repairs."""

from uuid import uuid4

from pydantic import Field, StrictInt

from .checkpoint_budget import CallBudget, _prompt
from .llm_client import LLMClient
from .logic_integration import analyze_plan
from .plot_state import DependencyIssue, DependencyRepair, PlotModel, RevisionPlan, screenplay_hash
from .plot_store import load_record, save_record
from .screenplay import Screenplay
from .security import screen_chat_message
from .task_context import ContextManager, EvidenceItem, focused_excerpt
from .yaml_export import screenplay_from_yaml


def ledger_quotes(report, logic):
    """Only use the consuming event's own citations for a proven cross-scene cause."""
    origins = {step.event_id: step.scene_id for step in report.steps if step.status == "applied"}
    evidence = {
        (scene.scene_id, event.id): [
            e.quote for e in event.evidence if e.scene_id == scene.scene_id
        ]
        for scene in logic.scenes
        for event in scene.events
    }
    links = {}
    for step in report.steps:
        if step.status != "applied":
            continue
        for cause in step.causes:
            parent = origins.get(cause)
            quotes = evidence.get((step.scene_id, step.event_id))
            if parent and parent != step.scene_id and quotes:
                links.setdefault((step.scene_id, parent), []).extend(quotes)
    return links


def _grounded(scene, quote):
    return bool(quote.strip()) and (
        quote in scene.summary or any(quote in element.text for element in scene.elements)
    )


def dependency_issues(base, dependencies):
    positions = {s.id: i for i, s in enumerate(base.scenes)}
    labels = {s.id: f"第 {i + 1} 场 · {s.location}" for i, s in enumerate(base.scenes)}
    issues = []
    for dep in dependencies:
        pos = positions[dep.scene_id]
        scene = base.scenes[pos]
        for parent in dep.depends_on_scene_ids:
            if positions.get(parent, len(positions)) >= pos:
                raise ValueError(
                    f"{labels[scene.id]} 引用了 {labels.get(parent, parent)}，"
                    "剧情依赖含未知场景、未来依赖或循环，请重新预览。"
                )
        invalid = [q for q in dep.evidence if not _grounded(scene, q)]
        missing = dep.depends_on_scene_ids and not any(q.strip() for q in dep.evidence)
        if not missing and not invalid:
            continue
        query = " ".join(dep.requires + invalid)
        issues.append(
            DependencyIssue(
                scene_id=scene.id,
                scene_label=labels[scene.id],
                parent_labels=[labels[p] for p in dep.depends_on_scene_ids],
                parent_excerpts=[
                    focused_excerpt(
                        " ".join(e.text for e in base.scenes[positions[p]].elements), query, 120
                    )[0]
                    for p in dep.depends_on_scene_ids
                ],
                excerpt=focused_excerpt(" ".join(e.text for e in scene.elements), query, 160)[0],
                message="计划标注了前文依赖，但没有引用本场原文。"
                if missing
                else "计划引用的文字在本场动作、对白或摘要中找不到。",
                invalid_quotes=[q for q in invalid if q.strip()],
            )
        )
    return issues


class EvidenceChoice(PlotModel):
    quote_ids: list[StrictInt] = Field(max_length=8)
    explanation: str = Field(min_length=1, max_length=500)


TASK = (
    "核对当前场景与所列前文的因果依赖，只修复本场引用。参考用户的 feedback 和事件账本，"
    "从 candidates 中选择能直接说明依赖的原文编号，quote_ids 为编号数组。"
    "explanation 用中文简述选择理由及如何考虑用户意见。不能修改剧情、事件或依赖关系。"
    "无法支持所有前文依赖、意见与原文矛盾或需要改动剧情时返回空数组，说明原因。"
)


def _select_quotes(budget, base, plan, dep, feedback, proofs):
    scenes = {s.id: s for s in base.scenes}
    scene = scenes[dep.scene_id]
    query = " ".join([feedback, *dep.requires, *dep.evidence, plan.change.instruction])
    candidates = []
    for i, element in enumerate(scene.elements):
        excerpt = focused_excerpt(element.text, query, 200)[0]
        candidates.append(EvidenceItem(str(i), "action", excerpt, i))
    ranked = ContextManager("causal", query).select(
        candidates, before=len(candidates), capacity=14000, limit=24
    )
    quotes = list(dict.fromkeys([*proofs, *(item.text for item in ranked.items)]))
    context = {
        "scene_id": scene.id,
        "feedback": feedback,
        "instruction": plan.change.instruction,
        "requires": dep.requires,
        "original_quotes": dep.evidence,
        "parents": {
            p: focused_excerpt(" ".join(e.text for e in scenes[p].elements), query, 120)[0]
            for p in dep.depends_on_scene_ids
        },
        "candidates": [],
    }
    for index, quote in enumerate(quotes):
        context["candidates"].append([index, quote])
        if not budget.fits(_prompt(TASK, EvidenceChoice, context, compact=True)):
            context["candidates"].pop()
            break
    if not context["candidates"]:
        raise ValueError("本场修复材料超出上下文预算，请精简意见或重新预览。未调用模型。")
    answer = budget.call(TASK, EvidenceChoice, context, "plot.repair_dependency", compact=True)
    if not answer.quote_ids:
        raise ValueError("本场依赖仍待核实。" + answer.explanation)
    if any(i < 0 or i >= len(context["candidates"]) for i in answer.quote_ids):
        raise ValueError("模型未选中有效的本场原文，请核对依赖或补充意见。")
    return [quotes[i] for i in answer.quote_ids], answer.explanation


def repair_dependency(plan_id, request, client=None):
    if request.confirm_repair is not True:
        raise ValueError("尚未同意修复，未修改计划。")
    saved = load_record("plan", plan_id)
    plan = RevisionPlan.model_validate(saved["plan"])
    base = Screenplay.model_validate(saved["base"])
    if screenplay_hash(screenplay_from_yaml(request.yaml_text)) != plan.base_hash:
        raise ValueError("剧本已变化，请重新预览修改计划。")
    feedback = request.feedback.strip()
    screen_chat_message(feedback)
    issues = dependency_issues(base, plan.dependencies)
    issue = next((row for row in issues if row.scene_id == request.scene_id), None)
    if not issue:
        raise ValueError("本场没有待修复的依赖依据。")
    dep = next(d for d in plan.dependencies if d.scene_id == issue.scene_id)
    scene = next(s for s in base.scenes if s.id == issue.scene_id)
    links = ledger_quotes(plan.baseline_reasoning, plan.logic)
    by_parent = [
        [q for q in links.get((dep.scene_id, p), []) if _grounded(scene, q)]
        for p in dep.depends_on_scene_ids
    ]
    proofs = [group[0] for group in by_parent if group]
    if not feedback and by_parent and all(by_parent):
        quotes = proofs
        source = "ledger"
        explanation = "已从事件账本找到本场使用前文事实的原文。"
    else:
        source = "model"
        llm = client or LLMClient(usage_label="AI plot dependency repair")
        try:
            budget = CallBudget(llm, 1, min(plan.timeout_seconds, 180), {}, lambda cp: None)
            quotes, explanation = _select_quotes(budget, base, plan, dep, feedback, proofs)
        finally:
            if client is None:
                llm.client.close()
    kept = [q for q in dep.evidence if _grounded(scene, q)]
    dep.evidence = list(dict.fromkeys(kept + quotes))
    plan.dependency_issues = dependency_issues(base, plan.dependencies)
    if any(row.scene_id == dep.scene_id for row in plan.dependency_issues):
        raise ValueError("新依据未通过原文校验，仍待核实。")
    plan.dependency_repairs.append(
        DependencyRepair(
            scene_id=scene.id,
            scene_label=issue.scene_label,
            source=source,
            evidence=dep.evidence,
            explanation=explanation,
            feedback=feedback,
        )
    )
    plan.plan_id = str(uuid4())
    analyze_plan(plan, base)
    saved["plan"] = plan.model_dump(mode="json")
    save_record("plan", plan.plan_id, saved)
    return plan
