"""Shared acceptance rules for the planner, specialists and evaluation."""

from __future__ import annotations

from dataclasses import dataclass

from ..scene_review import ReviewReport, build_report
from ..plot_extraction import extract_plot_events
from ..screenplay import Action, Dialogue, Scene, Screenplay
from .goals import GoalParser
from .models import GoalSpec, Objective, VerificationResult
from .plot import replay


def merge_reviews(
    screenplay: Screenplay,
    previous: ReviewReport | None,
    latest: ReviewReport,
) -> ReviewReport:
    """Merge by scene identity, never by the number of rows returned by a tool."""
    rows = {}
    if previous and previous.threshold == latest.threshold and previous.mode == latest.mode:
        rows.update(previous.machine)
    rows.update(latest.machine)
    current = {s.id: rows[s.id] for s in screenplay.scenes if s.id in rows}
    report = build_report(screenplay, current, latest.mode, latest.threshold, latest.rounds_used)
    report.summary["pending_scene_ids"] = [s.id for s in screenplay.scenes if s.id not in current]
    return report


def invalidate_changed(
    before: Screenplay, after: Screenplay, report: ReviewReport | None
) -> ReviewReport | None:
    if report is None:
        return None
    original = {s.id: s for s in before.scenes}
    valid = {s.id for s in after.scenes if s == original.get(s.id)}
    rows = {key: row for key, row in report.machine.items() if key in valid}
    return merge_reviews(after, None, report.model_copy(update={"machine": rows}))


def all_passed(screenplay: Screenplay, report: ReviewReport | None, threshold: float) -> bool:
    if not report or not screenplay.scenes or report.threshold != threshold:
        return False
    ids = {s.id for s in screenplay.scenes}
    return (
        len(ids) == len(screenplay.scenes)
        and ids == report.machine.keys()
        and all(
            row.scene_id == key and row.verdict == "pass" and row.total >= threshold
            for key, row in report.machine.items()
        )
    )


def _fulfilled(item: Objective, before: Scene, after: Scene) -> bool:
    if before == after:
        return False
    if item.operation == "rewrite_dialogue":

        def lines(scene):
            return [(e.character, e.text) for e in scene.elements if isinstance(e, Dialogue)]

        return lines(before) != lines(after) and bool(lines(after))
    if item.operation == "adjust_character_voice":

        def voice(scene):
            return [
                (e.character, e.parenthetical, e.emotion)
                for e in scene.elements
                if isinstance(e, Dialogue)
                and (not item.character_id or e.character == item.character_id)
            ]

        return voice(before) != voice(after) and any(
            item.tone in hint or item.tone in emotion for _, hint, emotion in voice(after)
        )
    if item.operation == "add_camera_hints":
        return bool(set(after.camera_hints) - set(before.camera_hints))
    if item.operation == "strengthen_conflict":
        return before.conflict != after.conflict or before.beat != after.beat
    if item.operation == "short_drama_pace":
        return before.beat != after.beat or before.elements != after.elements
    if item.operation == "reduce_narration":
        return [e for e in before.elements if isinstance(e, Action)] != [
            e for e in after.elements if isinstance(e, Action)
        ]
    return False


class Verifier:
    """Inspect the actual draft against the initial draft and the user's constraints."""

    def __init__(self, original: Screenplay, spec: GoalSpec):
        self.original = {s.id: s for s in original.scenes}
        self.plot_state = original.plot_state
        self.original_events = extract_plot_events(original)
        self.spec = spec
        self.targets = tuple(dict.fromkeys(o.scene_id for o in spec.objectives))

    def allowed(self, key: str) -> bool:
        return (
            key in self.original
            and key not in self.spec.protected_scene_ids
            and (not self.targets or key in self.targets)
            and not self.spec.unresolved
        )

    def check(
        self,
        screenplay: Screenplay,
        report: ReviewReport | None,
        *,
        continuity_ok: bool | None = None,
    ) -> VerificationResult:
        current = {s.id: s for s in screenplay.scenes}
        changed = [key for key, scene in current.items() if self.original.get(key) != scene]
        violations = [f"需要明确改写要求：{clause}" for clause in self.spec.unresolved]
        if self.plot_state != screenplay.plot_state:
            violations.append("局部改写不可变更剧情事件记录。")
        ledger = (
            extract_plot_events(screenplay)
            if changed or self.plot_state != screenplay.plot_state
            else self.original_events
        )
        if ledger.source != "provided" and self.original_events.source != "provided" and changed:
            # Losing an event can hide a contradiction by silently reseeding an owner.
            for old, new in zip(self.original_events.logic.scenes, ledger.logic.scenes):
                # An edit to a prior scene can invalidate a later pronoun reference.
                if old.scene_id not in changed and not any(
                    e.id in self.original_events.model_support for e in old.events
                ):
                    continue
                remaining = (e.model_dump(exclude={"id", "evidence"}) for e in new.events)
                for event in old.events:
                    if event.model_dump(exclude={"id", "evidence"}) not in remaining:
                        violations.append(f"{old.scene_id} 改写后无法确认原事件「{event.evidence[0].quote}」")
                        break
        if ledger.source == "provided" or ledger.count or (self.plot_state and self.plot_state.changes):
            violations.extend(
                f"剧情推演 {issue.scene_id} {issue.event_id}：{issue.message}"
                for issue in replay(screenplay, extraction=ledger).issues
            )
        if list(current) != list(self.original):
            violations.append("场景编号或顺序发生变化")
        for key in changed:
            if not self.allowed(key):
                violations.append(f"{key} 不在允许改写的范围内")
        for scene in current.values():
            if self.spec.forbidden_phrases:
                content = scene.model_dump_json(exclude={"dramatization_decisions"})
                for phrase in self.spec.forbidden_phrases:
                    if phrase in content:
                        violations.append(f"{scene.id} 包含禁用原文「{phrase}」")
        missing = [
            o
            for o in self.spec.objectives
            if o.scene_id not in current
            or not _fulfilled(o, self.original[o.scene_id], current[o.scene_id])
        ]
        rows = report.machine if report else {}
        pending = [key for key in current if key not in rows]
        failed = [
            key
            for key in current
            if key in rows
            and (rows[key].verdict != "pass" or rows[key].total < self.spec.threshold)
        ]
        passed = (
            all_passed(screenplay, report, self.spec.threshold)
            and not missing
            and not violations
            and (not self.spec.require_continuity or continuity_ok is True)
        )
        return VerificationResult(
            passed=passed,
            changed_scene_ids=changed,
            pending_scene_ids=pending,
            failing_scene_ids=failed,
            missing_objectives=missing,
            violations=violations,
            continuity_ok=continuity_ok,
        )


@dataclass(frozen=True)
class EditGoal:
    original: Screenplay
    text: str
    verifier: Verifier

    @classmethod
    def parse(
        cls, screenplay: Screenplay, goal: str, threshold: float = 7.0, *, team=False
    ) -> EditGoal:
        spec = GoalParser().parse(screenplay, goal, threshold, team=team)
        return cls(screenplay, goal, Verifier(screenplay, spec))

    @property
    def targets(self) -> tuple[str, ...]:
        return self.verifier.targets

    def satisfied(self, screenplay: Screenplay) -> bool:
        result = self.verifier.check(screenplay, None)
        return not result.missing_objectives and not result.violations
