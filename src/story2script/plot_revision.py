"""Plan, rewrite, and verify an adaptation branch without overwriting its source."""

from __future__ import annotations

import hashlib
import re
from uuid import uuid4

from .context_window import ContextLimit
from .plot_dependencies import dependency_issues
from .plot_intent import natural_plan
from .task_context import focused_excerpt
from .plot_context import plan_request, scene_request, audit_batches, audit_revision
from .llm_client import LLMClient, is_fatal_error
from .parser import parse_chapters
from .rag import build_story_knowledge
from .plot_models import PlotPlanRequest, SceneChange, SceneReview, ScriptRevision
from .plot_state import (
    PlotChange,
    PlotContinuity,
    PlotIssue,
    RevisionPlan,
    StoryFact,
    screenplay_hash,
)
from .plot_store import load_record, save_record
from .screenplay import Scene, Screenplay, TimelineEvent
from .security import screen_chat_message
from .checkpoint_budget import CallBudget
from .yaml_export import screenplay_from_yaml, screenplay_to_yaml
from .logic_models import SceneLogic, OPERATION_LABELS
from .creative_templates import brief_prompt
from .logic_engine import reason_story, event_for_change, effect_facts, event_matches_change
from .logic_integration import (
    LOGIC_EXTRACTION,
    EVENT_RULES,
    SCENE_LOGIC_PROMPT,
    resolve_change_event,
    replacement_retained,
    analyze_plan,
    generation_ready,
    logic_issues,
    verify_goal,
    capture_initial_source,
    preserve_registered_rules,
)


def _character_id(screenplay, requested, instruction):
    names = {c.id: {c.name, c.id} for c in screenplay.characters}
    for character in screenplay.global_state.characters:
        names[character.id].update(character.aliases)
    if requested:
        matches = [cid for cid, aliases in names.items() if requested in aliases]
    else:
        matches = [
            cid
            for cid, aliases in names.items()
            if any(name and name in instruction for name in aliases)
        ]
    if len(matches) != 1:
        raise ValueError("请明确选择事件的执行角色；姓名或别名存在歧义。")
    return matches[0]


def _tail(screenplay, scene_id):
    for index, scene in enumerate(screenplay.scenes):
        if scene.id == scene_id:
            return index, screenplay.scenes[index:]
    raise ValueError(f"生效场景不存在：{scene_id}")


def _timeline_questions(screenplay):
    questions = []
    for scene in screenplay.scenes:
        if scene.timeline_mode != "present" and not scene.event_time_scene_id:
            questions.append(
                f"请为 {scene.id} 的回忆/录音/梦境填写 event_time_scene_id（事件发生时对应的场景）。"
            )
        text = scene.heading + " " + scene.summary
        if scene.timeline_mode == "present" and re.search(
            r"闪回|倒叙|梦境|回忆场景|录音回放", text
        ):
            questions.append(
                f"{scene.id} 可能不是当下场景，请先在源码中标注 timeline_mode 和 event_time_scene_id。"
            )
    return questions


def create_plan(request: PlotPlanRequest, client=None) -> RevisionPlan:
    screen_chat_message(request.instruction)
    base = screenplay_from_yaml(request.yaml_text)
    questions = _timeline_questions(base)
    source_text = request.novel_text.strip()
    source_warnings = []
    if source_text:
        try:
            chapters = parse_chapters(source_text)
            if [c.title for c in chapters] != base.source.chapter_titles:
                raise ValueError("章节不匹配")
        except ValueError:
            source_text = ""
            source_warnings.append("工作台原文与当前剧本章节不匹配，本次仅使用当前剧本作参考。")
    plan_id = str(uuid4())
    own_client = client is None
    client = client or LLMClient(usage_label="AI plot plan")
    try:
        budget = CallBudget(client, 2, min(request.timeout_seconds, 180), {}, lambda cp: None)
        replaced_event = None
        if not request.scene_id:
            if request.operation or request.character_id:
                raise ValueError("请直接描述改写要求，或为结构化变更提供生效场景。")
            draft, replaced_event = natural_plan(budget, base, request.instruction)
            request = request.model_copy(
                update={
                    "character_id": draft.character_id,
                    "scene_id": draft.effective_scene_id,
                    "operation": draft.operation,
                }
            )
        else:
            # Existing structured callers used death when only a scene was supplied.
            if request.operation is None:
                request = request.model_copy(update={"operation": "death"})
            draft = None
        character_id = _character_id(base, request.character_id, request.instruction)
        start, tail = _tail(base, request.scene_id)
        if tail[0].timeline_mode != "present":
            raise ValueError("请在当下时间线的场景设置剧情变更事件。")
        change = PlotChange(
            change_id=str(uuid4()),
            instruction=request.instruction,
            character_id=character_id,
            effective_scene_id=request.scene_id,
            operation=request.operation,
        )
        if draft is None:
            minimum_calls = len(tail) + 2  # transition rewrite, every-scene review, final audit
            if request.max_calls < minimum_calls:
                raise ValueError(f"至少需要 {minimum_calls} 次生成阶段调用预算，请提高上限。")
            draft = plan_request(
                budget,
                "制定跨场景剧情改写计划。character_id、effective_scene_id、operation 必须准确解释用户意图；"
                "若与用户指定字段不符，保留指定字段并把冲突写入 unresolved_questions。"
                "本次事件发生在选中场景结尾。不要擅自更换参与者或变更生效时间。"
                "target_event 编译本次指令为一个结构化事件，不是旧稿中已有的事件。"
                "支持死亡、离场、复活、回归、物品转移、地点移动、获知秘密、关系变化，以及 custom 自定义事件。"
                "无法确定意图或超出事件集时列出问题；规则前提缺失交给引擎报告，不擅自补造。"
                "dependencies 必须覆盖全部场景，按原顺序；依赖只能指向更早的场景，"
                "requires/produces 描述线索、物品、知情与关系，evidence 逐字摘录对应场景。"
                "scenes 必须覆盖从生效场景开始的全部场景，按原顺序，不能遗漏未出现目标角色的间接影响。"
                "直接或间接受影响的场景 rewrite=true，给出可拍摄的新节拍和新的信息获取路径；"
                "其他场景 impact=scan、rewrite=false 仍要检查。不能仅删台词或把台词全部转交他人。"
                "回忆与单纯提及不代表角色复活。现有 plot_state 约束继续有效，显式复活/回归可以更新状态。"
                "logic 提取当前旧稿的事件账本，不要提前插入本次变更；沿用已有实体和初始事实。"
                + LOGIC_EXTRACTION,
                base,
                change,
                request.model_dump(exclude={"yaml_text", "novel_text"}),
                start,
            )
        prior = base.plot_state.changes if base.plot_state else []
        audit_calls = sum(1 for _ in audit_batches(budget, base, change, start, prior, force=True))
    finally:
        if own_client:
            client.client.close()
    if (
        draft.character_id != character_id
        or draft.operation != request.operation
        or draft.effective_scene_id != request.scene_id
    ):
        raise ValueError("模型解析的角色、操作或生效点与选择不一致，请明确要求后重试。")
    resolve_change_event(change, draft.target_event, draft.logic, request)
    preserve_registered_rules(draft.logic, base)
    capture_initial_source(draft.logic, base)
    if [s.scene_id for s in draft.scenes] != [s.id for s in tail]:
        raise ValueError("剧情计划遗漏、重复或重排了后续场景，请重新生成计划。")
    if [d.scene_id for d in draft.dependencies] != [s.id for s in base.scenes]:
        raise ValueError("剧情依赖必须覆盖全部场景，请重新生成计划。")
    positions = {s.id: i for i, s in enumerate(base.scenes)}
    issues = dependency_issues(base, draft.dependencies)
    affected = {request.scene_id}
    for scene, entry in zip(tail, draft.scenes):
        direct = character_id in scene.characters_present or any(
            e.type == "dialogue" and e.character == character_id for e in scene.elements
        )
        dependency = draft.dependencies[positions[scene.id]]
        indirect = bool(affected.intersection(dependency.depends_on_scene_ids))
        if direct or scene.id == request.scene_id or indirect or entry.rewrite:
            affected.add(scene.id)
            entry.rewrite = True
            if direct or scene.id == request.scene_id:
                entry.impact = "direct"
            elif indirect:
                entry.impact = "indirect"
                entry.reason += "；上游剧情已变更，需要重新确认线索与行动前提。"
    expected = sum(s.rewrite for s in draft.scenes) + len(tail) + audit_calls
    plan = RevisionPlan(
        plan_id=plan_id,
        base_hash=screenplay_hash(base),
        parent_revision_id=base.plot_state.revision_id if base.plot_state else "",
        change=change,
        replaced_event=replaced_event,
        scene_label=f"第 {start + 1} 场 · {tail[0].location}",
        scene_excerpt=focused_excerpt(
            " ".join(e.text for e in tail[0].elements), request.instruction, 95
        )[0],
        scenes=draft.scenes,
        dependencies=draft.dependencies,
        dependency_issues=issues,
        unresolved_questions=list(dict.fromkeys(questions + draft.unresolved_questions)),
        warnings=draft.warnings
        + source_warnings
        + ["生成后先保存候选版本；一致性检查通过后才能采用。"],
        estimated_calls=expected,
        preview_calls=budget.checkpoint["calls"],
        audit_calls=audit_calls,
        max_calls=request.max_calls,
        timeout_seconds=request.timeout_seconds,
        logic=draft.logic,
    )
    analyze_plan(plan, base)
    if plan.estimated_calls > request.max_calls:
        plan.unresolved_questions.append(
            f"计划预计调用 {plan.estimated_calls} 次，超过当前预算，请提高上限后重新规划。"
        )
    if audit_calls > 1:
        plan.warnings.append(f"预计分 {audit_calls} 批核验全剧，实际批数取决于改写后的长度。")
    save_record(
        "plan",
        plan_id,
        {
            "plan": plan.model_dump(mode="json"),
            "base": base.model_dump(mode="json"),
            "source_novel": source_text,
        },
    )
    return plan


def load_plan(plan_id):
    saved = load_record("plan", plan_id)
    return RevisionPlan.model_validate(saved["plan"]), Screenplay.model_validate(saved["base"])


def check_base(plan, current):
    if screenplay_hash(current) != plan.base_hash:
        raise ValueError("剧本已在计划生成后发生变化，旧计划不能覆盖新编辑；请重新预览计划。")
    if plan.unresolved_questions:
        raise ValueError("计划仍有待确认问题，请先修改要求或时间标注并重新规划。")
    generation_ready(plan)


def hard_issues(base, candidate, changes, start=0):
    issues = []
    if [s.id for s in candidate.scenes] != [s.id for s in base.scenes]:
        return [PlotIssue(scene_id="", kind="structure", message="场景数量或顺序被改变。")]
    positions = {s.id: i for i, s in enumerate(base.scenes)}
    ledger = candidate.plot_state.logic if candidate.plot_state else None
    rules = {r.id: r for r in ledger.custom_rules} if ledger else {}
    properties = {p.id: p for p in ledger.custom_properties} if ledger else {}
    for index, scene in enumerate(candidate.scenes):
        original = base.scenes[index]
        if index < start and scene != original:
            issues.append(
                PlotIssue(scene_id=scene.id, kind="structure", message="生效点之前的场景被修改。")
            )
        for key in ("source_chapter", "timeline_mode", "event_time_scene_id"):
            if getattr(scene, key) != getattr(original, key):
                issues.append(
                    PlotIssue(scene_id=scene.id, kind="timeline", message=f"不得改动场景的 {key}。")
                )
        cutoff = (
            positions.get(scene.event_time_scene_id, index)
            if scene.timeline_mode != "present"
            else index
        )
        state = {}
        for change in sorted(changes, key=lambda c: positions[c.effective_scene_id]):
            if positions[change.effective_scene_id] >= cutoff:
                continue
            for value in effect_facts(event_for_change(change), rules, properties):
                if value.predicate in ("alive", "available"):
                    state[(value.subject, value.predicate)] = value.value
        incoming = {
            v.subject
            for c in changes
            if c.effective_scene_id == scene.id and scene.timeline_mode == "present"
            for v in effect_facts(event_for_change(c), rules, properties)
            if v.predicate in ("alive", "available") and v.value == "true"
        }
        for cid in set(scene.characters_present) | {
            e.character for e in scene.elements if e.type == "dialogue"
        }:
            if cid not in incoming and any(
                state.get((cid, p)) == "false" for p in ("alive", "available")
            ):
                issues.append(
                    PlotIssue(
                        scene_id=scene.id,
                        kind="state",
                        message=f"{cid} 已死亡/离场，需要显式复活或回归事件才能行动。",
                    )
                )
    return issues


def _context(base, candidate, plan, entry, source_knowledge=None, source_hash="", *, compact=False):
    index = next(i for i, s in enumerate(base.scenes) if s.id == entry.scene_id)
    dependencies = next(d for d in plan.dependencies if d.scene_id == entry.scene_id)
    positions = {s.id: i for i, s in enumerate(base.scenes)}
    scene_time = candidate.scenes[index]
    fact_cutoff = (
        positions[scene_time.event_time_scene_id]
        if scene_time.timeline_mode != "present" and scene_time.event_time_scene_id
        else index
    )
    report = reason_story(
        candidate,
        candidate.plot_state.logic,
        candidate.plot_state.changes,
        stop_before=base.scenes[fact_cutoff].id,
    )
    # Only the adapted prefix is authoritative. Old scenes remain explicitly labeled references.
    return {
        "logic_entities": [e.model_dump(mode="json") for e in plan.logic.entities],
        "custom_rules": [r.model_dump(mode="json") for r in plan.logic.custom_rules],
        "custom_properties": [p.model_dump(mode="json") for p in plan.logic.custom_properties],
        "initial_facts": [f.model_dump(mode="json") for f in plan.logic.initial_facts],
        "original_scene_logic": plan.logic.scenes[index].model_dump(mode="json"),
        "instruction": plan.change.instruction,
        "adaptation_type": candidate.adaptation_type,
        "creative_preferences": brief_prompt(candidate.creative_brief),
        "change": plan.change.model_dump(mode="json"),
        "plan": {
            **entry.model_dump(mode="json"),
            **(
                {
                    "replace_original_event": plan.replaced_event.model_dump(
                        mode="json", exclude_defaults=True
                    )
                }
                if plan.replaced_event and entry.scene_id == plan.change.effective_scene_id
                else {}
            ),
        },
        "dependencies": dependencies.model_dump(mode="json"),
        "characters": [c.model_dump(mode="json") for c in candidate.characters],
        "adapted_revision": {
            "revision_id": candidate.plot_state.revision_id,
            "constraints": [c.model_dump(mode="json") for c in candidate.plot_state.changes],
            "facts": [f.model_dump(mode="json") for f in report.final_facts],
            "proof": [] if compact else [s.model_dump(mode="json") for s in report.steps],
            "facts_as_of_scene_start": base.scenes[fact_cutoff].id,
            "prefix": [
                {"id": s.id, "summary": s.summary, "beat": s.beat, "timeline_mode": s.timeline_mode}
                for s in candidate.scenes[:fact_cutoff]
            ],
            "relevant_scenes": []
            if compact
            else [
                s.model_dump(mode="json")
                for i, s in enumerate(candidate.scenes[:fact_cutoff])
                if i >= fact_cutoff - 2 or s.id in dependencies.depends_on_scene_ids
            ],
        },
        "source_reference": {
            "namespace": "original_script",
            "base_hash": plan.base_hash,
            "note": "旧稿仅供背景与风格参考；被改编约束推翻的旧情节不得恢复。",
            "scene": base.scenes[index].model_dump(mode="json"),
        },
        "source_novel": {
            "namespace": "source_novel",
            "source_hash": source_hash,
            "revision_id": candidate.plot_state.revision_id,
            "authority": "仅作背景/风格参考；冲突时以 adapted_revision 的变更约束为准",
            "evidence": source_knowledge.search(
                plan.change.instruction
                + " "
                + base.scenes[index].summary
                + " "
                + " ".join(
                    c.name for c in base.characters if c.id in base.scenes[index].characters_present
                ),
                top_k=3,
                kinds=["chunk"],
                before_chapter=base.source.chapter_titles.index(
                    base.scenes[fact_cutoff].source_chapter
                )
                + 2,
            )
            if source_knowledge
            else [],
        },
        "scene": candidate.scenes[index].model_dump(mode="json"),
    }


def _refresh_global_state(candidate):
    candidate.global_state.timeline = [
        TimelineEvent(
            id=f"event-{i + 1}",
            order=i + 1,
            chapter=s.source_chapter,
            time_marker=s.timeline_mode,
            summary=s.summary,
        )
        for i, s in enumerate(candidate.scenes)
    ]
    positions = {s.id: i for i, s in enumerate(candidate.scenes)}
    for change in sorted(
        candidate.plot_state.changes, key=lambda c: positions[c.effective_scene_id]
    ):
        if change.operation not in ("death", "exit", "revive", "return"):
            continue
        note = f"改编事件：在 {change.effective_scene_id} 场末，角色{OPERATION_LABELS[change.operation]}。"
        for character in candidate.global_state.characters:
            if character.id == change.character_id:
                character.consistency_note = note
                character.arc = note
        for character in candidate.characters:
            if character.id == change.character_id:
                character.arc = note


def check_local_logic(base, candidate, scene_id, mode="demo", client=None):
    """Keep a local prose edit from silently invalidating an adopted ledger."""
    if not base.plot_state.logic:
        return
    index = next(i for i, s in enumerate(base.scenes) if s.id == scene_id)
    if base.scenes[index].elements != candidate.scenes[index].elements:
        if mode != "ai":
            raise ValueError(
                "该剧本已有事件账本；修改正文请使用 AI 局部润色以重新核对事件，或使用剧情改写。"
            )
        llm = LLMClient(client=client, usage_label="AI local plot validation")
        try:
            review = CallBudget(llm, 1, 180, {}, lambda cp: None).call(
                "检查局部润色后的正文，不能更改该场结束时的剧情事实。" + SCENE_LOGIC_PROMPT,
                SceneReview,
                {
                    "scene": candidate.scenes[index].model_dump(mode="json"),
                    "logic_entities": [
                        e.model_dump(mode="json") for e in base.plot_state.logic.entities
                    ],
                    "initial_facts": [
                        f.model_dump(mode="json") for f in base.plot_state.logic.initial_facts
                    ],
                    "custom_rules": [
                        r.model_dump(mode="json") for r in base.plot_state.logic.custom_rules
                    ],
                    "custom_properties": [
                        p.model_dump(mode="json") for p in base.plot_state.logic.custom_properties
                    ],
                    "original_scene_logic": base.plot_state.logic.scenes[index].model_dump(
                        mode="json"
                    ),
                    "constraints": [c.model_dump(mode="json") for c in base.plot_state.changes],
                },
                "plot.local_review",
            )
        finally:
            if client is None:
                llm.client.close()
        if (
            review.issues
            or review.scene_id != scene_id
            or not review.logic
            or review.logic.scene_id != scene_id
        ):
            raise ValueError("局部润色未通过事件检查，请改用剧情改写预览影响。")
        candidate.plot_state.logic.scenes[index] = review.logic
    before = reason_story(base, base.plot_state.logic, base.plot_state.changes, stop_after=scene_id)
    after = reason_story(
        candidate, candidate.plot_state.logic, candidate.plot_state.changes, stop_after=scene_id
    )
    if {f.key(): f.value for f in before.final_facts} != {
        f.key(): f.value for f in after.final_facts
    }:
        raise ValueError("局部润色改变了剧情状态，请使用剧情改写联动后续情节。")
    report = reason_story(candidate, candidate.plot_state.logic, candidate.plot_state.changes)
    if not report.valid:
        raise ValueError("局部改写违反剧情规则：" + report.issues[0].message)


def generate_revision(plan_id, job_id, progress=lambda *args: None, client=None):
    plan, base = load_plan(plan_id)
    check_base(plan, base)
    revision_id = "revision-" + job_id
    try:
        finished = ScriptRevision.model_validate(load_record("revision", revision_id))
        return finished  # Recovery after revision commit but before job completion.
    except KeyError:
        pass
    try:
        cp = load_record("checkpoint", job_id)
    except KeyError:
        cp = {"calls": 0, "elapsed": 0.0, "done": [], "scenes": {}, "facts": [], "attempts": {}}
    cp.setdefault("logic", {})
    start, tail = _tail(base, plan.change.effective_scene_id)
    source_text = load_record("plan", plan_id).get("source_novel", "")
    # This index is private to the job and never shared across revision namespaces.
    source_knowledge = (
        build_story_knowledge(parse_chapters(source_text), retrieval="lexical")
        if source_text
        else None
    )
    source_hash = hashlib.sha256(source_text.encode("utf-8")).hexdigest() if source_text else ""
    previous_changes = base.plot_state.changes if base.plot_state else []
    # Future facts from the old branch must not leak into the rewritten prefix.
    positions = {s.id: i for i, s in enumerate(base.scenes)}
    prior_facts = [
        f.model_dump(mode="json")
        for f in (base.plot_state.facts if base.plot_state else [])
        if positions[f.valid_from_scene_id] < start or f.source == "user"
    ]
    candidate = base.model_copy(deep=True)
    candidate.editing = None
    candidate.plot_state = PlotContinuity(
        revision_id=revision_id,
        changes=previous_changes + [plan.change],
        logic=plan.logic.model_copy(deep=True),
    )
    for index, scene in enumerate(candidate.scenes):
        if scene.id in cp["logic"]:
            candidate.plot_state.logic.scenes[index] = SceneLogic.model_validate(
                cp["logic"][scene.id]
            )
        if scene.id in cp["scenes"]:
            candidate.scenes[index] = Scene.model_validate(cp["scenes"][scene.id])
    own_client = client is None
    client = client or LLMClient(usage_label="AI plot revision")
    budget = CallBudget(
        client,
        plan.max_calls,
        plan.timeout_seconds,
        cp,
        lambda value: save_record("checkpoint", job_id, value),
    )
    issues = []
    try:
        for offset, entry in enumerate(plan.scenes):
            if entry.scene_id in cp["done"]:
                continue
            index = positions[entry.scene_id]
            progress(
                int(5 + 85 * offset / len(tail)),
                "改写与检查",
                f"正在处理 {entry.scene_id}（{offset + 1}/{len(tail)}）",
            )
            compact = bool(budget.window and index > 3)
            feedback = []
            rewrite = entry.rewrite
            while True:
                if rewrite:
                    context = _context(
                        base, candidate, plan, entry, source_knowledge, source_hash, compact=compact
                    )
                    attempts = cp["attempts"].get(entry.scene_id, 0)
                    if attempts >= 2:
                        issues = feedback or [
                            PlotIssue(
                                scene_id=entry.scene_id,
                                kind="structure",
                                message="场景已达到两次生成上限，需要重新规划。",
                            )
                        ]
                        break
                    cp["attempts"][entry.scene_id] = attempts + 1
                    budget.persist()
                    context["feedback"] = [i.model_dump(mode="json") for i in feedback]
                    try:
                        scene = scene_request(
                            budget,
                            "根据计划重写当前 scene，返回完整 Scene。保留 id、source_chapter、timeline_mode、"
                            "event_time_scene_id。沿用已存在角色 ID，不新增人物。明确改变事件与因果路径，"
                            "保持有吸引力的冲突与自然对白。生效场景末尾明确呈现 change 对应事件，"
                            "遵守事件前提、已确认初始事实和前文状态；使用已声明实体。复活/回归须显式授权。"
                            "更新 summary/goal/conflict/beat/subtext/props/戏剧化决策与正文保持一致。"
                            "不能把旧稿中已失效的事实带回新分支。反馈存在时逐项修正。"
                            + EVENT_RULES,
                            Scene,
                            context,
                            "plot.rewrite",
                        )
                        if scene.id != entry.scene_id:
                            raise ValueError("模型改变了场景 ID。")
                        candidate.scenes[index] = scene
                        candidate = Screenplay.model_validate(candidate.model_dump(mode="json"))
                    except ValueError as exc:
                        if isinstance(exc, ContextLimit) or is_fatal_error(exc):
                            raise
                        candidate.scenes[index] = base.scenes[index].model_copy(deep=True)
                        feedback = [
                            PlotIssue(scene_id=entry.scene_id, kind="structure", message=str(exc))
                        ]
                        continue
                problems = [
                    i
                    for i in hard_issues(base, candidate, candidate.plot_state.changes, start)
                    if i.scene_id == entry.scene_id
                ]
                if not problems:
                    context = _context(
                        base,
                        candidate,
                        plan,
                        entry,
                        source_knowledge,
                        source_hash,
                        compact=compact,
                    )
                    review = scene_request(
                        budget,
                        "独立核验当前 scene 与已改写前文。检查用户变更在生效场末确实发生、角色生死/离场、"
                        "动作里的隐式复活、物品与知情来源、间接因果、场景元数据与正文是否一致。"
                        "仅提及或合法过去回忆不算复活。人物不能从被删除的旧事件获得线索。"
                        "issues 必须列出所有未解决的问题，scene_id 只能为当前场景。"
                        "facts 提取本场实际产生的状态变化（物品持有、知情、地点、关系），"
                        "valid_from_scene_id 为当前场景，source=scene；按故事时间应用用户事件，显式复活/回归可以更新对应状态。"
                        "如果有问题，不要声称已通过。" + SCENE_LOGIC_PROMPT,
                        SceneReview,
                        context,
                        "plot.scene_review",
                    )
                    if review.scene_id != entry.scene_id or any(
                        i.scene_id != entry.scene_id for i in review.issues
                    ):
                        raise ValueError("场景检查返回了错误的场景 ID。")
                    if any(
                        f.valid_from_scene_id != entry.scene_id or f.source != "scene"
                        for f in review.facts
                    ):
                        raise ValueError("模型返回了无效的剧情事实来源。")
                    problems = list(review.issues)
                    if review.logic is None or review.logic.scene_id != entry.scene_id:
                        problems.append(
                            PlotIssue(
                                scene_id=entry.scene_id,
                                kind="structure",
                                message="检查器未提供当前场景的事件账本。",
                            )
                        )
                    else:
                        candidate.plot_state.logic.scenes[index] = review.logic
                        report = reason_story(
                            candidate,
                            candidate.plot_state.logic,
                            candidate.plot_state.changes,
                            stop_after=entry.scene_id,
                        )
                        problems.extend(logic_issues(report))
                        if replacement_retained(plan, review.logic):
                            problems.append(
                                PlotIssue(
                                    scene_id=entry.scene_id,
                                    kind="instruction",
                                    message="被指定替换的原事件仍在发生，请改写相应动作与对白。",
                                )
                            )
                        if candidate.scenes[index].timeline_mode == "present":
                            effective = {
                                (f.subject, f.predicate, f.target): f.value
                                for f in report.final_facts
                            }
                            for declared in review.facts:
                                if (
                                    effective.get(
                                        (declared.subject, declared.predicate, declared.target)
                                    )
                                    != declared.value
                                ):
                                    problems.append(
                                        PlotIssue(
                                            scene_id=entry.scene_id,
                                            kind="state",
                                            message="模型补充事实没有已执行规则的支持。",
                                        )
                                    )
                if not problems:
                    if candidate.scenes[index].timeline_mode == "present":
                        # Legacy display ledger is derived only from committed rule effects.
                        user_events = {
                            s.id
                            for s in review.logic.events
                            if any(
                                event_matches_change(s, c)
                                for c in candidate.plot_state.changes
                                if c.effective_scene_id == entry.scene_id
                            )
                        }
                        for step in report.steps:
                            if step.scene_id != entry.scene_id or step.status != "applied":
                                continue
                            for value in step.effects:
                                cp["facts"].append(
                                    StoryFact(
                                        subject=value.subject,
                                        predicate=value.predicate,
                                        value=value.value,
                                        target=value.target,
                                        valid_from_scene_id=entry.scene_id,
                                        source="user" if step.event_id in user_events else "scene",
                                        revision_id=revision_id,
                                    ).model_dump(mode="json")
                                )
                    cp["logic"][entry.scene_id] = review.logic.model_dump(mode="json")
                    cp["done"].append(entry.scene_id)
                    cp["scenes"][entry.scene_id] = candidate.scenes[index].model_dump(mode="json")
                    budget.persist()
                    break
                feedback = problems
                rewrite = True
            if issues:
                break
        candidate.plot_state.facts = [
            StoryFact.model_validate(f) for f in prior_facts + cp["facts"]
        ]
        reasoning = reason_story(
            candidate, candidate.plot_state.logic, candidate.plot_state.changes
        )
        issues.extend(logic_issues(reasoning))
        if not verify_goal(reasoning, candidate.plot_state.logic, plan.change, plan=plan):
            issues.append(
                PlotIssue(
                    scene_id=plan.change.effective_scene_id,
                    kind="instruction",
                    message="用户事件未成功执行，不能采用候选版本。",
                )
            )
        if not issues:
            progress(94, "全剧一致性检查", "核对所有后续场景及因果连续性。")
            _refresh_global_state(candidate)
            candidate = Screenplay.model_validate(candidate.model_dump(mode="json"))
            issues = hard_issues(base, candidate, candidate.plot_state.changes, start)
            if not issues:
                issues = audit_revision(budget, candidate, plan, start, reasoning)
        budget.persist()
        result = ScriptRevision(
            revision_id=revision_id,
            parent_revision_id=plan.parent_revision_id,
            plan_id=plan_id,
            base_hash=plan.base_hash,
            result_hash=screenplay_hash(candidate),
            status="needs_review" if issues else "candidate",
            base_screenplay=base,
            screenplay=candidate,
            plan=plan,
            issues=issues,
            scanned_scene_ids=list(cp["done"]),
            changes=[
                SceneChange(
                    scene_id=e.scene_id,
                    reason=e.reason,
                    before=base.scenes[positions[e.scene_id]],
                    after=candidate.scenes[positions[e.scene_id]],
                )
                for e in plan.scenes
                if base.scenes[positions[e.scene_id]] != candidate.scenes[positions[e.scene_id]]
            ],
            calls=cp["calls"],
            duration_seconds=round(cp["elapsed"], 2),
            yaml_text=screenplay_to_yaml(candidate),
            reasoning=reasoning,
        )
        save_record("revision", revision_id, result.model_dump(mode="json"))
        return result
    finally:
        if own_client:
            client.client.close()
