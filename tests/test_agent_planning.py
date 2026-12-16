"""End-to-end planning, bounded recovery, and verification in both execution modes."""

import json

import httpx
import pytest

import story2script.agent.tools as tools
from story2script.agent import (
    AGENT_PROMPT_MARKER,
    AdaptationAgent,
    AdaptationTeam,
    AgentSessionStore,
    GoalParser,
    Planner,
)
from story2script.agent.models import AgentRunResult
from story2script.scene_review import REVIEW_PROMPT_MARKER
from test_agent_core import ai_response, configure_ai, review_payload, sample_screenplay

MULTI = "重写第一场对白，林夏语气更克制；给第二场增加镜头，其他场景保持不变"


def test_goal_parser_resolves_ids_positions_characters_and_guards():
    script = sample_screenplay()
    script.scenes[0].id = "scene-42"
    goal = GoalParser().parse(script, MULTI + "，不能出现“暗号”", 6)
    assert goal.threshold == 6
    assert goal.protected_scene_ids == ["scene-3"]
    assert goal.forbidden_phrases == ["暗号"]
    assert [(o.scene_id, o.operation) for o in goal.objectives] == [
        ("scene-42", "rewrite_dialogue"),
        ("scene-42", "adjust_character_voice"),
        ("scene-2", "add_camera_hints"),
    ]
    assert goal.objectives[1].character_id == script.characters[0].id
    assert goal.objectives[1].tone == "更克制"
    with pytest.raises(ValueError, match="同时要求"):
        GoalParser().parse(script, "重写第一场对白，scene-42 保持不变", 6)


@pytest.mark.parametrize("runner", [AdaptationAgent, AdaptationTeam])
def test_multiple_goals_scope_and_persistence(tmp_path, runner):
    script = sample_screenplay()
    store = AgentSessionStore(tmp_path)
    outcome = runner(threshold=6).run(script, goal=MULTI, session_store=store)
    r = outcome.result
    assert r.status == "completed"
    assert r.verification.passed
    assert not r.verification.missing_objectives
    assert r.verification.changed_scene_ids == ["scene-1", "scene-2"]
    assert outcome.screenplay.scenes[2] == script.scenes[2]
    assert [
        step.action.params["operation"]
        for step in r.trace
        if step.action and step.action.tool == "rewrite_scene"
    ] == ["rewrite_dialogue", "adjust_character_voice", "add_camera_hints"]
    for index, plan in enumerate(r.plans, start=1):
        assert plan.version == index
        seen = set()
        for task in plan.tasks:
            assert set(task.depends_on) <= seen
            assert task.id not in seen
            seen.add(task.id)
        assert plan.tasks[-1].tool == "verify"
    load = store.load if runner == AdaptationAgent else store.load_team
    assert load(r.session_id)["result"] == r


@pytest.mark.parametrize("failure", ["noop", "error", "forbidden", "wrong_field"])
def test_retry_rechecks_context_and_preserves_approved_work(monkeypatch, failure):
    original = tools.perform_scene_rewrite
    script = sample_screenplay()
    calls = []

    def unstable(current, key, op, **kwargs):
        calls.append((key, kwargs["feedback"]))
        if key == "scene-2" and len(calls) == 2:
            if failure == "error":
                raise ValueError("暂时失败")
            if failure == "noop":
                return current, "无修改"
            if failure == "wrong_field":
                return original(current, key, "strengthen_conflict", **kwargs)
            candidate, msg = original(current, key, op, **kwargs)
            candidate.scenes[1].summary = "提前公布暗号"
            return candidate, msg
        return original(current, key, op, **kwargs)

    monkeypatch.setattr(tools, "perform_scene_rewrite", unstable)
    outcome = AdaptationAgent(threshold=6).run(
        script, goal="重写第一场对白，第二场增加镜头，禁止出现“暗号”"
    )
    r = outcome.result
    assert r.verification.passed
    assert [key for key, _ in calls] == ["scene-1", "scene-2", "scene-2"]
    assert "上次未通过" in calls[-1][1]
    assert len(r.plans) == 2
    assert r.plans[1].after_step == 3
    assert r.plans[1].tasks[0].tool == "get_scene"
    assert all(task.scene_id != "scene-1" for task in r.plans[1].tasks)
    assert "暗号" not in outcome.screenplay.scenes[1].summary


def test_quality_replans_on_stagnation_and_changes_strategy():
    r = AdaptationAgent(threshold=9.5).run(sample_screenplay()).result
    assert "复评未提升" in r.plans[1].reason
    first, retry = r.plans[0].tasks[0], r.plans[1].tasks[0]
    assert first.scene_id == retry.scene_id
    assert first.operation != retry.operation
    assert r.steps_used <= 12
    assert len(r.plans) <= 1 + Planner.MAX_REPLANS


def test_persistent_noop_cannot_claim_success_or_loop(monkeypatch):
    monkeypatch.setattr(tools, "perform_scene_rewrite", lambda s, *a, **kw: (s, "已改"))
    r = (
        AdaptationAgent(threshold=1, max_steps=40)
        .run(sample_screenplay(), goal="重写第一场对白")
        .result
    )
    assert r.status == "unmet"
    assert not r.verification.passed
    assert r.verification.missing_objectives
    assert r.steps_used < 10
    assert len(r.plans) <= 1 + Planner.MAX_REPLANS


def test_unsupported_constraint_does_not_modify_script():
    script = sample_screenplay()
    out = AdaptationAgent(threshold=1).run(script, goal="重写第一场对白，但不能透露她已经知道真相")
    assert out.result.status == "unmet"
    assert out.result.verification.violations
    assert out.screenplay == script


def test_ai_early_finish_replanned_with_concrete_targets(monkeypatch):
    configure_ai(monkeypatch)
    script = sample_screenplay()
    prompts = []

    def handler(request):
        prompt = json.loads(request.content)["messages"][0]["content"]
        if REVIEW_PROMPT_MARKER in prompt:
            return ai_response(review_payload(9, "pass"))
        if AGENT_PROMPT_MARKER in prompt:
            prompts.append(prompt)
            return ai_response({"action": {"tool": "finish", "params": {}}})
        scene = script.scenes[0].model_dump(mode="json")
        scene["camera_hints"].append("特写：手中车票")
        return ai_response(scene)

    agent = AdaptationAgent(
        mode="ai", threshold=6, client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    result = agent.run(script, goal="给第一场增加镜头").result
    assert result.status == "completed"
    assert result.verification.passed
    assert result.trace[0].observation["replanned"]
    assert "next_tasks" in prompts[0] and "add_camera_hints" in prompts[0]
    assert "提前请求结束" in result.plans[1].reason


def test_legacy_result_still_loads():
    old = AgentRunResult.model_validate({"status": "completed"})
    assert old.plans == [] and old.verification is None
