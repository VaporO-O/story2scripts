"""Read-only plot tools over the current screenplay revision."""

from typing import Literal

from pydantic import BaseModel, Field

from ..continuity import check_continuity
from ..logic_engine import reason_story
from ..logic_models import Event, Evidence, InitialFact, LogicIssue, ReasoningReport
from ..plot_extraction import Extraction, extract_plot_events
from ..plot_assist import ModelSupport, PlotMode, extraction_scope
from ..runtime_budget import BudgetExceeded, BudgetLimits, RunBudget, UsageReport
from ..plot_state import PlotChange
from ..screenplay import Screenplay


class PlotAnalysis(BaseModel):
    source: Literal["provided", "local", "hybrid"] = "provided"
    message: str
    valid: bool | None
    issues: list[LogicIssue]
    dependencies: dict[str, list[str]]
    affected_scene_ids: list[str]
    assumption_count: int = 0
    events: list[Event] = Field(default_factory=list)
    assumptions: list[InitialFact] = Field(default_factory=list)
    unresolved: list[Evidence] = Field(default_factory=list)
    entity_names: dict[str, str] = Field(default_factory=dict)
    model_support: dict[str, ModelSupport] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    usage: UsageReport | None = None


def replay(
    script: Screenplay,
    intervention: PlotChange | None = None,
    *,
    extraction: Extraction | None = None,
) -> ReasoningReport:
    ledger = extraction or extract_plot_events(script)
    changes = script.plot_state.changes if script.plot_state else ()
    return reason_story(script, ledger.logic, changes, intervention=intervention)


def inspect_plot(
    script: Screenplay,
    scene_id: str = "",
    *,
    scene_ids: list[str] | None = None,
    extraction: Extraction | None = None,
) -> PlotAnalysis:
    scenes = {scene.id: scene for scene in script.scenes}
    if not isinstance(scene_id, str):
        raise ValueError(f"未找到场景：{scene_id}")
    roots = set(scene_ids or ([scene_id] if scene_id else []))
    if roots - scenes.keys():
        raise ValueError("未找到场景：" + "、".join(sorted(roots - scenes.keys())))
    ledger = extraction or extract_plot_events(script)
    issues = []
    if ledger.source != "provided":
        # Keep the old structural diagnostics alongside the new event checks.
        issues = [
            LogicIssue(scene_id=f.scene_id, code=f.kind, message=f.detail)
            for f in check_continuity(script, mode="demo")
        ]
    if (
        ledger.source != "provided"
        and not ledger.count
        and not (script.plot_state and script.plot_state.changes)
    ):
        candidates = []
        characters, props = set(), set()
        for scene in script.scenes:
            if scene.id in roots:
                characters.update(scene.characters_present)
                props.update(scene.props)
            elif characters.intersection(scene.characters_present) or props.intersection(
                scene.props
            ):
                candidates.append(scene.id)
        return PlotAnalysis(
            source=ledger.source,
            warnings=ledger.warnings,
            unresolved=ledger.unresolved,
            valid=None,
            issues=issues,
            dependencies={},
            affected_scene_ids=candidates,
            message="未抽取到明确的状态事件，仅检查连续性。候选场景按共同人物或道具筛选，因果关系未验证。",
        )

    report = replay(script, extraction=ledger)
    affected = set()
    if roots:
        # The engine only emits edges from earlier producers to later consumers.
        for key in scenes:
            sources = report.dependencies.get(key, [])
            if key not in roots and (roots.intersection(sources) or affected.intersection(sources)):
                affected.add(key)
    message = "已按已有事件记录推演。"
    if ledger.source == "local":
        message = f"本地自动抽取 {ledger.count} 条事件。推演仅覆盖识别出的动作和标明的假设。"
    elif ledger.source == "hybrid":
        count = len(ledger.model_support)
        message = f"本地识别 {ledger.count - count} 条，模型补充 {count} 条。请核对模型引用的前文和推演假设。"
    if ledger.unresolved:
        message += f"另有 {len(ledger.unresolved)} 处表述待核对。"
    if issues:
        message += f"发现 {len(issues)} 项连续性问题。"
    if not report.valid:
        message += "事件推演发现未满足的条件或证据。"
    return PlotAnalysis(
        source=ledger.source,
        model_support=ledger.model_support,
        warnings=ledger.warnings,
        events=[e for s in ledger.logic.scenes for e in s.events],
        assumptions=report.assumptions,
        unresolved=ledger.unresolved,
        entity_names={e.id: e.name for e in ledger.logic.entities},
        valid=None
        if report.valid and (ledger.unresolved or issues or ledger.warnings)
        else report.valid,
        issues=report.issues + issues,
        dependencies=report.dependencies,
        affected_scene_ids=[key for key in scenes if key in affected],
        assumption_count=len(report.assumptions),
        message=message,
    )


def simulate_change(
    script: Screenplay, change: dict, *, extraction: Extraction | None = None
) -> dict:
    """Compare a hypothetical end-of-scene event to the unmodified baseline."""
    intervention = PlotChange.model_validate(change)
    ledger = extraction or extract_plot_events(script)
    if ledger.source != "provided" and not ledger.count:
        raise ValueError("没有可用于模拟的明确事件，请补充包含人物和动作的场景正文。")
    before = replay(script, extraction=ledger)
    if not before.valid:
        raise ValueError("当前事件记录未通过检查，请先解决原有矛盾。")
    after = replay(script, intervention, extraction=ledger)
    original = {f.key(): f.value for f in before.final_facts}
    return {
        "source": ledger.source,
        "warnings": ledger.warnings,
        "model_support": {key: value.model_dump() for key, value in ledger.model_support.items()},
        "event_count": ledger.count,
        "assumption_count": len(before.assumptions),
        "unresolved_count": len(ledger.unresolved),
        "entity_names": {e.id: e.name for e in ledger.logic.entities},
        "valid": after.valid,
        "issues": [i.model_dump() for i in after.issues],
        "affected_scene_ids": list(dict.fromkeys(i.scene_id for i in after.issues if i.scene_id)),
        "changed_facts": [
            f.model_dump() for f in after.final_facts if original.get(f.key()) != f.value
        ],
        "message": "仅模拟变更，原剧本未修改。影响列表只列出新增问题所在场景。",
    }


def run_plot_analysis(
    script: Screenplay,
    *,
    scene_id: str = "",
    change: dict | None = None,
    plot_mode: PlotMode = "local",
    budget: BudgetLimits | None = None,
    client=None,
) -> PlotAnalysis | dict:
    """Standalone API and MCP calls have a separate budget from agent tasks."""
    if scene_id and not any(s.id == scene_id for s in script.scenes):
        raise ValueError(f"未找到场景：{scene_id}")
    if change is not None:
        PlotChange.model_validate(change)
    meter = RunBudget(budget or BudgetLimits())
    try:
        with meter.activate(), extraction_scope(plot_mode, client):
            meter.check()
            ledger = extract_plot_events(script)
            meter.check()
    except BudgetExceeded as exc:
        if change is not None:
            raise ValueError(f"{exc} 未执行模拟。") from exc
        ledger = extract_plot_events(script, plot_mode="local")
        ledger.warnings.append(f"{exc} 仅展示本地结果。")
    if change is not None:
        result = simulate_change(script, change, extraction=ledger)
        if plot_mode == "hybrid":
            result["usage"] = meter.report().model_dump()
        return result
    result = inspect_plot(script, scene_id, extraction=ledger)
    if plot_mode == "hybrid":
        result.usage = meter.report()
    return result
