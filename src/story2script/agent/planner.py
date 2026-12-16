"""Bounded plan/execute/verify loop. Each revision contains only outstanding work."""

from __future__ import annotations

from collections import defaultdict

from ..scene_review import CRITERIA_OPERATIONS
from .models import AgentAction, AgentStep, PlanRevision, PlanTask
from .verification import Verifier


class Planner:
    MAX_REPLANS = 2

    def __init__(self, verifier: Verifier, max_steps: int):
        self.verifier = verifier
        self.max_steps = max_steps
        self.plans: list[PlanRevision] = []
        self.attempts: dict[str, list[str]] = defaultdict(list)
        self.awaiting_score: dict[str, float] = {}
        self.inspect_first: set[str] = set()
        self.feedback: dict[str, str] = {}
        self.force_next = False

    def tasks(self, ctx) -> list[PlanTask]:
        state = self.verifier.check(ctx.screenplay, ctx.report)
        tasks: list[PlanTask] = []

        def add(tool, key="", operation=""):
            tasks.append(
                PlanTask(
                    id=f"t{len(tasks) + 1}",
                    tool=tool,
                    scene_id=key,
                    operation=operation,
                    depends_on=[tasks[-1].id] if tasks else [],
                )
            )

        for key in state.pending_scene_ids:
            add("review_screenplay", key)

        work = [(o.scene_id, o.operation) for o in state.missing_objectives]
        if not self.verifier.targets:
            for key in sorted(
                state.failing_scene_ids, key=lambda k: (ctx.report.machine[k].total, k)
            ):
                if not self.verifier.allowed(key):
                    continue
                row = ctx.report.machine[key]
                options = [row.suggested_operation]
                options += [
                    CRITERIA_OPERATIONS[c]
                    for c in sorted(row.scores, key=row.scores.get)
                    if c in CRITERIA_OPERATIONS
                ]
                options += ["rewrite_dialogue", "add_camera_hints"]
                if not self.verifier.original[key].characters_present:
                    options = [
                        op
                        for op in options
                        if op not in {"rewrite_dialogue", "adjust_character_voice"}
                    ]
                op = next((op for op in options if op and op not in self.attempts[key]), "")
                if op and (not self.attempts[key] or key in self.feedback):
                    work.append((key, op))
        for key, op in work:
            if not self.verifier.allowed(key) or self.attempts[key].count(op) >= 2:
                continue
            if key in self.inspect_first and not any(t.scene_id == key for t in tasks):
                add("get_scene", key)
            add("rewrite_scene", key, op)
            add("review_screenplay", key)
        add("verify")
        return tasks

    def record(self, ctx, step: int = 0, reason: str = "根据用户目标与初审结果制定计划") -> None:
        self.plans.append(
            PlanRevision(
                version=len(self.plans) + 1, after_step=step, reason=reason, tasks=self.tasks(ctx)
            )
        )

    def next_action(self, ctx) -> tuple[str, AgentAction]:
        task = self.tasks(ctx)[0]
        key = task.scene_id
        if task.tool == "verify":
            return "没有可安全执行的剩余操作，提交验收。", AgentAction(tool="finish")
        if task.tool == "review_screenplay":
            return f"复评 {key} 最新版本。", AgentAction(
                tool=task.tool, params={"scene_ids": [key]}
            )
        if task.tool == "get_scene":
            return f"重新检查 {key} 再修正。", AgentAction(tool=task.tool, params={"scene_id": key})
        row = ctx.report.machine[key]
        params = {
            "scene_id": key,
            "operation": task.operation,
            "feedback": self.feedback.get(key, row.feedback),
        }
        for obj in self.verifier.spec.objectives:
            if (obj.scene_id, obj.operation) == (key, task.operation):
                params.update(character_id=obj.character_id, tone=obj.tone or "更克制")
                break
        return f"按计划执行 {key} 的 {task.operation}。", AgentAction(tool=task.tool, params=params)

    def recover_finish(self, ctx, step: int) -> bool:
        if not self.verifier.targets or len(self.plans) > self.MAX_REPLANS:
            return False
        if self.tasks(ctx)[0].tool == "verify":
            return False
        self.record(ctx, step, "模型提前请求结束，继续处理未验收的指定改写。")
        self.force_next = True
        return True

    def observe(self, ctx, step: AgentStep, previous_report) -> None:
        action = step.action
        reason = step.error
        key = action.params.get("scene_id") if action else None
        valid = isinstance(key, str) and self.verifier.allowed(key)
        retry = False
        if action and action.tool == "get_scene" and valid and not reason:
            self.force_next = key in self.inspect_first
            self.inspect_first.discard(key)
            return
        if action and action.tool == "rewrite_scene" and valid:
            operation = action.params.get("operation")
            if isinstance(operation, str):
                self.attempts[key].append(operation)
            if reason:
                retry = True
            elif key in previous_report.machine:
                self.awaiting_score[key] = previous_report.machine[key].total
                self.feedback.pop(key, None)
        if action and action.tool == "review_screenplay" and not reason:
            for scene_id, before in list(self.awaiting_score.items()):
                row = ctx.report.machine.get(scene_id)
                if row is None:
                    continue
                self.awaiting_score.pop(scene_id)
                if row.verdict == "fail" and row.total <= before and not self.verifier.targets:
                    # Preserve one rewrite + review for each untouched scene, and a stop step.
                    untouched = sum(
                        r.verdict == "fail"
                        and not self.attempts[r.scene_id]
                        and self.verifier.allowed(r.scene_id)
                        for r in ctx.report.machine.values()
                    )
                    if self.max_steps - step.step < 2 * untouched + 3:
                        continue
                    key = scene_id
                    reason = f"{key} 复评未提升（{before} → {row.total}），改用其他操作。"
                    retry = True
                    break
        if not reason or len(self.plans) > self.MAX_REPLANS:
            return
        if not valid and action and action.tool == "rewrite_scene":
            self.force_next = True
        if retry:
            self.feedback[key] = f"上次未通过：{reason[:180]}。请核对目标字段，采用不同的改写。"
            if step.error:
                self.inspect_first.add(key)
            self.force_next = True
        self.record(ctx, step.step, reason[:240])
