"""Bounded model views for revisions. Full texts, ledgers and proofs remain local."""

from __future__ import annotations

import hashlib
from functools import partial

from pydantic import Field

from .checkpoint_budget import _prompt
from .context_window import ContextLimit
from .logic_engine import reason_story
from .logic_integration import CUSTOM_EVENT_PROTOCOL, CUSTOM_RULE_IDS, EVENT_RULES
from .logic_models import CustomProperty, CustomRule, Entity, Event, InitialFact, StoryLogic
from .plot_dependencies import ledger_quotes
from .plot_extraction import extract_plot_events
from .plot_models import RevisionAudit, SceneReview
from .plot_state import PlannedScene, PlotModel, SceneDependency
from .task_context import ContextManager, EvidenceItem, focused_excerpt


class PlanDraft(PlotModel):
    character_id: str
    effective_scene_id: str
    operation: str
    logic: StoryLogic
    target_event: Event
    scenes: list[PlannedScene]
    dependencies: list[SceneDependency]
    unresolved_questions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class Strategy(PlotModel):
    target_event: Event
    strategy: str = Field(min_length=1)
    scenes: list[PlannedScene] = Field(default_factory=list)
    dependencies: list[SceneDependency] = Field(default_factory=list)
    unresolved_questions: list[str] = Field(default_factory=list)
    entities: list[Entity] = Field(default_factory=list)
    initial_facts: list[InitialFact] = Field(default_factory=list)


class CustomStrategy(Strategy):
    custom_properties: list[CustomProperty] = Field(default_factory=list)
    custom_rules: list[CustomRule] = Field(default_factory=list)


class NaturalStrategy(CustomStrategy):
    replace_event_id: str = ""
    effective_scene_id: str = ""
    target_event: Event | None = None
    strategy: str = ""


def _small(obj):
    return obj.model_dump(mode="json", exclude_defaults=True)


def _scene(scene):
    # Keep every action, speaker and quotation, in original order.
    return {
        k: scene[k]
        for k in (
            "id",
            "source_chapter",
            "heading",
            "summary",
            "beat",
            "characters_present",
            "elements",
            "timeline_mode",
            "event_time_scene_id",
        )
        if scene.get(k)
    }


def _fit_items(budget, task, model, context, key, items, *, tight=False):
    """Choose the largest ranked prefix that fits the final serialized request."""
    build = partial(_prompt, task, model, compact=True)
    lo, hi = 0, len(items)
    context[key] = []
    floor = build(context)
    if not budget.fits(floor):
        raise ContextLimit("必要剧情信息超出单次预算，请拆短当前场景或精简修改要求与自定义规则。")
    ceiling = budget.size(floor) + 512 if tight else None
    while lo < hi:
        mid = (lo + hi + 1) // 2
        context[key] = items[:mid]
        prompt = build(context)
        if budget.fits(prompt) and (ceiling is None or budget.size(prompt) <= ceiling):
            lo = mid
        else:
            hi = mid - 1
    context[key] = items[:lo]
    return context


def _index_unique(items, allowed):
    result = {}
    for item in items:
        if item.scene_id not in allowed or item.scene_id in result:
            raise ValueError(f"局部计划包含未知、越界或重复场景：{item.scene_id}")
        result[item.scene_id] = item
    return result


def _strategy(budget, base, change, parameters, start, tight):
    extraction = extract_plot_events(base, plot_mode="local")
    logic = extraction.logic
    prior = base.plot_state.changes if base.plot_state else []
    anchor = base.scenes[start]
    custom = change.operation == "custom"
    model = CustomStrategy if custom else Strategy
    task = (
        "制定跨场景剧情改写策略。旧稿事件与依赖由本地引擎逐场重放。"
        "target_event 仅描述本次场末变更，kind、actor 必须对应 operation、character_id，"
        "id 填 target，不生成旧稿账本。冲突或歧义列入 unresolved_questions。"
        "strategy 给出贯穿后续的可拍摄节拍、线索替代路径。仅为关键场景返回少量 scenes，"
        "其余由引擎展开。dependencies 只补充向前依赖，必须引用本场逐字 evidence。"
        "跨场摘要仅用于预估影响，禁止将未来事实当作前提。entities 只补充新物品、地点、秘密，"
        "initial_facts 仅补充必要的开场假设，须 assumption=true，不得倒填变更结果。"
    )
    if custom:
        task += "custom_rules 和 custom_properties 在根对象中只列新增定义，不重复已有定义。"
        task += CUSTOM_RULE_IDS + "不得直接修改内置状态。" if tight else CUSTOM_EVENT_PROTOCOL
    text = " ".join(e.text for e in anchor.elements)
    registry = {e.id: e.name for e in logic.entities}
    if tight:
        # Keep every requested or mentioned participant, even in a very large cast.
        query = change.instruction + text + str(parameters)
        registry = {
            key: name
            for key, name in registry.items()
            if key == change.character_id
            or key in anchor.characters_present
            or key in query
            or name in query
        }
    ctx = {
        "change": _small(change),
        "requested_parameters": {
            k: v
            for k, v in parameters.items()
            if v
            and k
            not in (
                "instruction",
                "max_calls",
                "timeout_seconds",
                "character_id",
                "scene_id",
                "operation",
            )
        },
        "entities": registry,
        "constraints": [_small(c) for c in prior],
        "custom_rules": [_small(r) for r in logic.custom_rules],
        "custom_properties": [_small(p) for p in logic.custom_properties],
        "anchor_excerpt": focused_excerpt(text, change.instruction, 120 if tight else 320)[0],
        "scene_count": len(base.scenes),
    }
    options = []
    for pos, s in enumerate(base.scenes):
        kind = (
            "dependency"
            if pos == start or change.character_id in s.characters_present
            else "action"
        )
        excerpt = focused_excerpt(s.summary, change.instruction, 90)[0]
        options.append(EvidenceItem(s.id, kind, excerpt, pos))
    ranked = ContextManager("causal", change.instruction).select(
        options, before=len(options), capacity=32_000, limit=120
    )
    _fit_items(
        budget,
        task,
        model,
        ctx,
        "scene_index",
        [[i.key, i.text] for i in ranked.items],
        tight=tight,
    )
    result = budget.call(task, model, ctx, "plot.strategy", compact=True)
    return assemble_strategy(base, extraction, result, start, len(ctx["scene_index"]))


def assemble_strategy(base, extraction, result, start, index_size):
    logic = extraction.logic.model_copy(deep=True)
    prior = base.plot_state.changes if base.plot_state else []
    report = reason_story(base, logic, prior)
    registered = {e.id for e in logic.entities}
    for entity in result.entities:
        if entity.id in registered or entity.kind == "character":
            raise ValueError("规划不能覆盖旧实体或创建新角色。")
        registered.add(entity.id)
        logic.entities.append(entity)
    known = {seed.fact.key() for seed in logic.initial_facts}
    for seed in result.initial_facts:
        if not seed.assumption or seed.fact.key() in known:
            raise ValueError("不能重写原有初始事实，新增假设需明确标记。")
        logic.initial_facts.append(seed)
        known.add(seed.fact.key())
    if isinstance(result, CustomStrategy):
        logic.custom_rules.extend(result.custom_rules)
        logic.custom_properties.extend(result.custom_properties)
    logic = StoryLogic.model_validate(logic.model_dump())
    tail = base.scenes[start:]
    suggestions = _index_unique(result.scenes, {s.id for s in tail})
    links = _index_unique(result.dependencies, {s.id for s in base.scenes})
    scenes, dependencies = [], []
    citations = ledger_quotes(report, logic)
    for pos, s in enumerate(base.scenes):
        dep = links.get(s.id) or SceneDependency(scene_id=s.id)
        parents = report.dependencies.get(s.id, [])
        if parents:
            # Never conceal a missing model citation by appending an unrelated local quote.
            if not dep.depends_on_scene_ids and not dep.evidence:
                groups = [citations.get((s.id, parent), []) for parent in parents]
                if all(groups):
                    dep.evidence = list(dict.fromkeys(group[0] for group in groups))
            dep.depends_on_scene_ids = list(dict.fromkeys(dep.depends_on_scene_ids + parents))
        dependencies.append(dep)
        if pos >= start:
            scenes.append(
                suggestions.get(s.id)
                or PlannedScene(
                    scene_id=s.id,
                    impact="scan",
                    rewrite=False,
                    reason="核对本场行动前提与上游线索。",
                    replacement_beats=[result.strategy],
                )
            )
    source = "复用已确认账本" if extraction.source == "provided" else "按原文逐场抽取事件"
    warnings = [
        f"已分层规划。{source}，覆盖 {len(base.scenes)} 场。模型参考了 "
        f"{index_size} 条场景摘要，请核对自动提取的事件和假设。",
        "全局策略：" + result.strategy,
        *extraction.warnings,
    ]
    if extraction.unresolved:
        warnings.append(f"有 {len(extraction.unresolved)} 处动作指代尚未确定，请核对事件账本。")
    return PlanDraft(
        character_id=result.target_event.actor,
        effective_scene_id=base.scenes[start].id,
        operation=result.target_event.kind,
        target_event=result.target_event,
        logic=logic,
        scenes=scenes,
        dependencies=dependencies,
        warnings=warnings,
        unresolved_questions=result.unresolved_questions,
    )


def plan_request(budget, task, base, change, parameters, start):
    # A full ledger also needs output space for every element, fact and dependency.
    size_hint = sum(120 * len(s.elements) + 180 for s in base.scenes)
    try:
        if budget.window is None or size_hint <= budget.window.output:
            ctx = {
                "change": change.model_dump(mode="json"),
                "screenplay": base.model_dump(mode="json"),
                "requested_parameters": parameters,
            }
            if budget.fits(_prompt(task, PlanDraft, ctx)):
                return budget.call(task, PlanDraft, ctx, "plot.plan")
        return _strategy(budget, base, change, parameters, start, False)
    except ContextLimit:
        return _strategy(budget, base, change, parameters, start, True)


def _scene_view(context, tight):
    state = context["adapted_revision"]
    scene = context["scene"]
    change = context["change"]
    relevant = set(scene["characters_present"] + scene["characters"])
    relevant.update(x["character"] for x in scene["elements"] if "character" in x)
    relevant.update(value for value in change.values() if isinstance(value, str))
    relevant.update(change["bindings"].values())
    # Facts are authoritative at the historical cutoff. Never replace them with a summary.
    facts = [[f["subject"], f["predicate"], f["target"], f["value"]] for f in state["facts"]]
    # Group equal unary facts without discarding the status of off-screen actors.
    status = {}
    rest = []
    for subject, predicate, target, value in facts:
        if not target and predicate in {"alive", "available"}:
            status.setdefault(predicate + "=" + value, []).append(subject)
        else:
            rest.append([subject, predicate, target, value])
            relevant.update([subject, target, value])
    original = context["original_scene_logic"]
    if tight:
        original = {
            "events": [
                {k: v for k, v in e.items() if v and k not in ("evidence", "id")}
                for e in original["events"]
            ]
        }

    entities = context["logic_entities"]
    if tight:
        relevant.update(scene["props"])
        text = str(_scene(scene)) + change["instruction"] + str(context["original_scene_logic"])
        entities = [
            e for e in entities if e["id"] in relevant or e["name"] in text or e["id"] in text
        ]
    # The current scene and author decisions are never optional retrieval hits.
    view = {
        "scene": _scene(scene) if tight else scene,
        "change": _small_change(change),
        "plan": context["plan"],
        "adaptation_type": context["adaptation_type"],
        "creative_preferences": context["creative_preferences"],
        "dependencies": context["dependencies"],
        "logic_entities": {e["id"]: [e["name"], e["kind"]] for e in entities},
        "custom_rules": context["custom_rules"],
        "custom_properties": context["custom_properties"],
        "original_scene_logic": original,
        "feedback": context.get("feedback", []),
        "adapted_revision": {
            "facts_as_of_scene_start": state["facts_as_of_scene_start"],
            "facts": rest,
            "status": status,
            "constraints": [_small_change(c) for c in state["constraints"] if c != change],
        },
    }

    if tight:
        view["dependencies"] = _small_change(view["dependencies"])
        view["scene"]["elements"] = [_small_change(e) for e in scene["elements"]]
        if not original["events"]:
            del view["original_scene_logic"]
        view = _small_change(view)
    return view


def _small_change(change):
    return {k: v for k, v in change.items() if v}


def _memories(context, review):
    state = context["adapted_revision"]
    history = state["prefix"]
    parents = set(context["dependencies"]["depends_on_scene_ids"])
    query = context["instruction"] + context["scene"]["summary"]
    candidates = []
    for pos, item in enumerate(history):
        kind = (
            "dependency"
            if item["id"] in parents
            else "recent"
            if pos >= len(history) - 2
            else "summary"
        )
        text = item["summary"] + " " + item["beat"]
        candidates.append(EvidenceItem(item["id"], kind, focused_excerpt(text, query)[0], pos))
    for hit in context["source_novel"]["evidence"]:
        candidates.append(EvidenceItem("旧小说:" + hit["doc_id"], "source", hit["snippet"], -1))
    ranked = ContextManager("review" if review else "rewrite", query).select(
        candidates, before=len(history), capacity=24000, limit=32
    )
    return [[v.key, v.text] for v in ranked.items]


def scene_request(budget, task, model, context, prompt_id):
    review = model is SceneReview
    # Once the proof history grows, spend space on ranked evidence instead.
    full = (not budget.window or len(context["adapted_revision"]["prefix"]) <= 3) and budget.fits(
        _prompt(task, model, context)
    )
    short_task = (
        "核验本场正文、摘要与行动前提，检查场末变更、隐式复活、物品和知情来源。"
        "issues 只报本场问题，facts 仅含已发生的变化，source=scene。"
        if review
        else task.removesuffix(EVENT_RULES)
    )
    short_task += (
        "输入 facts 每行为[主体,谓词,对象,值]。按生效点遵守变更，旧小说仅供参考。"
        "事件用已声明实体 ID。"
    )
    if review:
        short_task += (
            "logic 必填。每个 elements 按从0开始的索引给出一条 coverage。"
            "所有动作和状态变化逐项提取，evidence 必须逐字引用正文，事件 ID 全剧唯一。"
            "纯背景才 context_only=true。未使用的可选字段省略。"
        )
    else:
        short_task += "heading 格式 INT. 地点 - DAY，dramatization_decisions 至少一项，简洁作答。"
    attempts = 0
    for level in range(3):
        if level == 0:
            if not full:
                continue
            instruction, data, compact = task, context, False
        else:
            instruction, compact = short_task, True
            try:
                data = _fit_items(
                    budget,
                    instruction,
                    model,
                    _scene_view(context, level == 2),
                    "history",
                    _memories(context, review),
                    tight=level == 2,
                )
            except ContextLimit:
                if level == 1:
                    continue
                sid = context["scene"]["id"]
                raise ContextLimit(f"{sid} 的正文与必要约束超出窗口，请将该场拆短后重新预览。")
        try:
            attempts += 1
            return budget.call(instruction, model, data, prompt_id, compact=compact)
        except ContextLimit:
            if level == 2 or attempts >= 2:
                raise


AUDIT_TASK = (
    "独立核验所列场景，scanned_scene_ids 必须依次列出 required_scene_ids 全部场景。"
    "按生效时间检查本次及历次变更、生死、隐式行动、线索传递、知情、回忆时间、"
    "正文与摘要、跨场因果。历史仅供核对，issues 只报告本批实际问题，没有问题返回空列表。"
)


def _audit_view(script, change, scenes, prior):
    return {
        "change": _small(change),
        "constraints": [_small(c) for c in prior if c.change_id != change.change_id],
        "required_scene_ids": [s.id for s in scenes],
        "screenplay": {"scenes": [_scene(_small(s)) for s in scenes]},
    }


def audit_batches(budget, script, change, start, prior, *, force=False):
    """Use one full audit if possible, otherwise partition all required scenes in order."""
    remaining = script.scenes[start:]
    if not force:
        full = {
            "change": change.model_dump(mode="json"),
            "required_scene_ids": [s.id for s in remaining],
            "screenplay": script.model_dump(mode="json"),
        }
        if budget.fits(_prompt(AUDIT_TASK, RevisionAudit, full)):
            yield full, False
            return
    while remaining:
        lo, hi = 0, len(remaining)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            view = _audit_view(script, change, remaining[:mid], prior)
            prompt = _prompt(AUDIT_TASK, RevisionAudit, view, compact=True)
            reserve = min(1400, budget.window.input_limit // 6) if budget.window else 0
            if budget.fits(prompt) and (
                mid == 1
                or not reserve
                or budget.size(prompt) + reserve <= budget.window.input_limit
            ):
                lo = mid
            else:
                hi = mid - 1
        if not lo:
            raise ContextLimit(f"{remaining[0].id} 单场正文超出核验窗口，请拆短该场后重新规划。")
        # Prefer natural chapter boundaries near the end of a full batch.
        if lo < len(remaining):
            for cut in range(lo, max(1, lo * 3 // 4) - 1, -1):
                if remaining[cut - 1].source_chapter != remaining[cut].source_chapter:
                    lo = cut
                    break
        yield _audit_view(script, change, remaining[:lo], prior), True
        remaining = remaining[lo:]


def audit_revision(budget, script, plan, start, reasoning):
    prior = script.plot_state.changes
    history = {s.id: s.summary for s in script.scenes}
    positions = {key: i for i, key in enumerate(history)}
    parents = {d.scene_id: d.depends_on_scene_ids for d in plan.dependencies}
    results = budget.checkpoint.setdefault("audits", {})
    splits = budget.checkpoint.setdefault("audit_splits", [])

    def verify(data, compact, depth=0):
        ids = data["required_scene_ids"]
        if compact:
            first = positions[ids[0]]
            links = {
                p
                for sid in ids
                for p in (*parents.get(sid, []), *reasoning.dependencies.get(sid, []))
            }
            candidates = [
                EvidenceItem(k, "dependency" if k in links else "recent", v[:120], i)
                for i, (k, v) in enumerate(history.items())
                if i < first
            ]
            refs = ContextManager("review", plan.change.instruction).select(
                candidates, before=first, capacity=7000, limit=12
            )
            _fit_items(
                budget,
                AUDIT_TASK,
                RevisionAudit,
                data,
                "history",
                [[v.key, v.text] for v in refs.items],
                tight=bool(depth),
            )
        prompt = _prompt(AUDIT_TASK, RevisionAudit, data, compact=compact)
        key = hashlib.sha256(prompt.encode()).hexdigest()
        if key in results:
            audit = RevisionAudit.model_validate(results[key])
        else:
            if key not in splits:
                try:
                    audit = budget.call(
                        AUDIT_TASK, RevisionAudit, data, "plot.audit", compact=compact
                    )
                except ContextLimit:
                    if depth >= 5 or (compact and len(ids) == 1):
                        raise
                    splits.append(key)
                    budget.persist()
            if key in splits:
                mid = (len(ids) + 1) // 2
                issues = []
                for batch in (ids[:mid], ids[mid:]):
                    if batch:
                        scenes = [script.scenes[positions[k]] for k in batch]
                        issues.extend(
                            verify(_audit_view(script, plan.change, scenes, prior), True, depth + 1)
                        )
                return issues
        if audit.scanned_scene_ids != ids:
            raise ValueError("全剧检查未覆盖全部后续场景。")
        if any(issue.scene_id not in ids for issue in audit.issues):
            raise ValueError("全剧检查引用了不存在的场景。")
        results[key] = audit.model_dump(mode="json")
        budget.persist()
        return audit.issues

    issues = []
    for data, compact in audit_batches(budget, script, plan.change, start, prior):
        issues.extend(verify(data, compact))
    return issues
