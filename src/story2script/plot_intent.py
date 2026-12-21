"""Ground a free-form revision in the current screenplay before expanding its plan."""

import re
from typing import get_args

from pydantic import ValidationError

from .context_window import ContextLimit
from .logic_integration import CUSTOM_EVENT_PROTOCOL, CUSTOM_RULE_IDS
from .logic_models import Operation
from .plot_context import NaturalStrategy, _fit_items, _small, assemble_strategy
from .plot_extraction import extract_plot_events
from .scene_chat import resolve_scene_ordinal
from .task_context import ContextManager, EvidenceItem, focused_excerpt


TASK = (
    "从 instruction 制定一项剧情变更和后续改写策略。根据角色表 characters 和场景索引 "
    "scene_index（场景ID、场次、地点、人物和原文片段）定位。effective_scene_id 必须是索引中的"
    "当下场景，优先遵守指定场次，否则选最早需要改变的情节。target_event.id 填 target，actor 填"
    "主要行动者的角色ID。strategy 说明从本场末开始如何落实要求，scenes 只写本场及之后的关键改写。"
    "无法定位、意图有歧义时只返回 unresolved_questions，说明需要补充什么，不要编造人物或场景。"
    "死亡 death、离场 exit、复活 revive、回归 return、转交 transfer、移动 move、知情 learn、"
    "关系 relationship 使用内置事件，必须省略 custom_rule、bindings 和自定义定义。"
    "其它事件用 custom，target_event.custom_rule 引用规则，根对象只补充新增规则和属性。"
    "区分事实、他人认知与被否定的情节。要改掉已有事件，replace_event_id 填本场原事件 ID，"
    "以目标事件取代原事件，不得先执行旧结果再逆转。若为新增事件则留空。"
    "每个索引条目末尾列出可替换事件的 ID、类型、角色与原文依据。没有明确依据时不要编造替换。"
    "dependencies 可省略。补充依赖时只指向更早场景，evidence 必须逐字摘录依赖方本场的原文，禁止编造。"
    "新增实体仅限物品、地点、秘密。不得将变更结果写成初始事实。correction 是上次输出的校验反馈，须修正。"
)


def _scene_options(base, instruction, names, specified, logic):
    options = []
    for pos, scene in enumerate(base.scenes):
        if scene.timeline_mode != "present":
            continue
        text = " ".join(e.text for e in scene.elements)
        excerpt = focused_excerpt(text, instruction, 110)[0]
        cast = [names[c] for c in scene.characters_present if c in names]
        label = f"第{pos + 1}场 {scene.location} {'、'.join(cast)} {excerpt}"
        relevant = any(n in instruction and (n in cast or n in text) for n in names.values())
        options.append(EvidenceItem(scene.id, "dependency" if relevant else "action", label, pos))
    if specified:
        options = [o for o in options if o.key == specified]
    if not options:
        raise ValueError("请在描述中指定当下时间线的一场戏。")
    ranked = ContextManager("causal", instruction).select(
        options, before=len(base.scenes), capacity=32000, limit=120
    )
    entries = []
    for item in ranked.items:
        events = [
            [e.id, e.kind, e.actor, e.evidence[0].quote[:55]]
            for e in logic.scenes[item.position].events
            if e.kind != "act" and e.evidence
        ]
        entries.append([item.key, item.text, events])
    return entries


def _conflict(result, cast, candidates, mentioned, logic):
    event = result.target_event
    if not event or not result.strategy.strip():
        return "请补充希望发生的变化及其后续影响。"
    if event.actor not in cast or (mentioned and event.actor not in mentioned):
        return "请明确写出要改变的主要角色姓名。"
    if result.effective_scene_id not in candidates:
        return "无法定位到剧本中的场景，请补充场次或原稿情节。"
    if event.kind not in get_args(Operation):
        return "请说明这个行动会让人物或剧情发生什么变化。"
    if event.kind != "custom" and (
        event.custom_rule or event.bindings or result.custom_rules or result.custom_properties
    ):
        return "事件与附加规则不一致，请明确描述原有情节和希望发生的结果。"
    if event.kind == "custom" and not any(
        r.id == event.custom_rule for r in [*logic.custom_rules, *result.custom_rules]
    ):
        return "无法确定变更后的状态，请说明希望产生什么结果。"
    if (
        result.replace_event_id
        and result.replace_event_id not in candidates[result.effective_scene_id]
    ):
        return "待替换事件不属于起始场，请核对需要改变的原稿情节。"
    return ""


def natural_plan(budget, base, instruction):
    names = {c.id: c.name for c in base.characters}
    if not names:
        raise ValueError("当前剧本缺少角色表，请先补充角色。")
    aliases = {c.id: c.aliases for c in base.global_state.characters if c.aliases}
    mentioned = [
        cid
        for cid, name in names.items()
        if any(n and n in instruction for n in (name, cid, *aliases.get(cid, [])))
    ]
    ordinals = re.findall(r"第\s*[零一两二三四五六七八九十百\d]+\s*场", instruction)
    specified = resolve_scene_ordinal(base, ordinals[0]) if len(ordinals) == 1 else ""
    if len(ordinals) == 1 and not specified:
        raise ValueError(f"剧本共 {len(base.scenes)} 场，请检查描述中的场次。")
    extraction = extract_plot_events(base, plot_mode="local")
    logic = extraction.logic
    options = _scene_options(base, instruction, names, specified, logic)
    context = {
        "instruction": instruction,
        "characters": names,
        "aliases": aliases,
        "entities": {e.id: e.name for e in logic.entities if e.kind != "character"},
        "custom_rules": [_small(r) for r in logic.custom_rules],
        "custom_properties": [_small(p) for p in logic.custom_properties],
        "constraints": [_small(c) for c in base.plot_state.changes] if base.plot_state else [],
    }
    shrink = False
    while True:
        task = TASK + (CUSTOM_RULE_IDS if shrink else CUSTOM_EVENT_PROTOCOL)
        try:
            _fit_items(budget, task, NaturalStrategy, context, "scene_index", options)
            if not context["scene_index"]:
                raise ContextLimit("场景索引无法放入本次请求，请精简描述或指定具体场次。")
            result = budget.call(task, NaturalStrategy, context, "plot.intent", compact=True)
        except ContextLimit:
            if shrink or budget.checkpoint.get("calls", 0) >= 2:
                raise
            shrink = True
            if budget.checkpoint.get("calls"):
                options = options[: max(1, len(context["scene_index"]) // 2)]
            continue
        except ValidationError as exc:
            if budget.checkpoint["calls"] >= 2:
                raise
            path = exc.errors(include_input=False, include_url=False)[0]["loc"]
            context["correction"] = "检查字段类型与格式：" + ".".join(map(str, path))[:120]
            continue
        if result.unresolved_questions:
            raise ValueError("请补充剧情描述后重新预览。" + " ".join(result.unresolved_questions))
        candidates = {sid: {e[0] for e in events} for sid, _, events in context["scene_index"]}
        conflict = _conflict(result, names, candidates, mentioned, logic)
        if not conflict:
            start = next(i for i, s in enumerate(base.scenes) if s.id == result.effective_scene_id)
            old = next(
                (e for e in logic.scenes[start].events if e.id == result.replace_event_id), None
            )
            return assemble_strategy(base, extraction, result, start, len(candidates)), old
        if budget.checkpoint["calls"] >= 2:
            raise ValueError(conflict)
        context["correction"] = conflict
