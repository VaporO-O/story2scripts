"""Regression tests for final-state acceptance and time-scoped retrieval."""

import pytest

from story2script.agent import (
    AdaptationAgent,
    AdaptationTeam,
    AgentAction,
    AgentContext,
    Blackboard,
    SpecialistTask,
    build_toolbox,
)
from story2script.agent.verification import EditGoal
from story2script.parser import parse_chapters
from story2script.rag import build_story_knowledge
from story2script.scene_review import review_scenes_report
from story2script.scene_rewrite import rewrite_scene
from story2script.story_state import extract_global_story_state
from test_agent_core import NOVEL, sample_screenplay


def test_passed_subset_cannot_hide_failures(monkeypatch):
    agent = AdaptationAgent(threshold=7, max_steps=1)
    monkeypatch.setattr(
        agent,
        "_decide_demo",
        lambda ctx: (
            "只检查已通过场景",
            AgentAction(tool="review_screenplay", params={"scene_ids": ["scene-1"]}),
        ),
    )
    outcome = agent.run(sample_screenplay())
    assert outcome.result.status == "budget_exhausted"
    assert outcome.result.final_summary["fail_count"] == 2
    assert outcome.result.final_summary["scene_count"] == 3
    assert set(outcome.report.machine) == {"scene-1", "scene-2", "scene-3"}


def test_dirty_scene_not_revalidated_by_unrelated_review():
    agent = AdaptationAgent(threshold=1)
    ctx = AgentContext(screenplay=sample_screenplay(), threshold=1)
    toolbox = build_toolbox(ctx)
    toolbox.execute(AgentAction(tool="review_screenplay"))
    assert agent._goal_achieved(ctx)
    toolbox.execute(
        AgentAction(
            tool="rewrite_scene",
            params={
                "scene_id": "scene-2",
                "operation": "add_camera_hints",
            },
        )
    )
    assert "scene-2" not in ctx.report.machine
    assert not agent._goal_achieved(ctx)
    toolbox.execute(AgentAction(tool="review_screenplay", params={"scene_ids": ["scene-1"]}))
    assert ctx.report.summary["pending_scene_ids"] == ["scene-2"]
    assert not agent._goal_achieved(ctx)
    toolbox.execute(AgentAction(tool="review_screenplay", params={"scene_ids": ["scene-2"]}))
    assert agent._goal_achieved(ctx)


@pytest.mark.parametrize("runner", [AdaptationAgent, AdaptationTeam])
def test_explicit_edit_runs_even_when_initial_scores_pass(runner):
    script = sample_screenplay()
    out = runner(threshold=6).run(script, goal="重写第一场对白，语气更克制")
    assert out.result.status == "completed"
    assert out.screenplay.scenes[0].elements != script.scenes[0].elements
    assert out.screenplay.scenes[1:] == script.scenes[1:]
    assert out.report.machine == review_scenes_report(out.screenplay, threshold=6).machine
    if runner == AdaptationTeam:
        roles = [step.role for step in out.result.trace if step.role != "supervisor"]
        assert roles[-1] == "continuity"


def test_last_step_rewrite_exports_fresh_scores():
    out = AdaptationAgent(threshold=9.5, max_steps=1).run(sample_screenplay())
    assert out.report.machine == review_scenes_report(out.screenplay, threshold=9.5).machine
    assert out.result.final_summary["scene_count"] == 3


def test_wrong_target_and_early_finish_do_not_pass(monkeypatch):
    agent = AdaptationAgent(threshold=1)
    steps = iter(
        [
            AgentAction(
                tool="rewrite_scene",
                params={"scene_id": "scene-2", "operation": "add_camera_hints"},
            ),
            AgentAction(tool="finish", params={"summary": "已完成"}),
        ]
    )
    monkeypatch.setattr(agent, "_decide_demo", lambda ctx: ("", next(steps)))
    out = agent.run(sample_screenplay(), goal="给第一场增加镜头")
    assert out.result.status == "unmet"
    assert out.result.final_summary["fail_count"] == 0
    assert out.result.message != "已完成"
    assert "超出" in out.result.trace[0].error


def test_dialogue_goal_cannot_pass_with_only_camera_edits():
    script = sample_screenplay()
    edit = EditGoal.parse(script, "重写第一场对白")
    changed, _ = rewrite_scene(script, "scene-1", "add_camera_hints")
    assert not edit.satisfied(changed)
    with pytest.raises(ValueError, match="目标场景"):
        EditGoal.parse(script, "重写第九场对白")


def test_team_partial_reports_and_stale_continuity():
    team = AdaptationTeam(threshold=1)
    script = sample_screenplay()
    board = Blackboard(script, threshold=1)
    board.record_role_summary("continuity", {"high": 0})
    board.set_report(review_scenes_report(script, threshold=1, scene_ids=["scene-2"]))
    assert not team._goal_achieved(board)
    assert not board.digest()["reviewed"]
    board.set_report(review_scenes_report(script, threshold=1, scene_ids=["scene-1", "scene-3"]))
    assert team._goal_achieved(board)
    edited, _ = rewrite_scene(script, "scene-2", "add_camera_hints")
    board.set_screenplay(edited)
    assert board.review_summary()["pending_scene_ids"] == ["scene-2"]
    board.set_report(review_scenes_report(edited, threshold=1, scene_ids=["scene-2"]))
    assert not board.digest()["continuity_checked"]
    assert not team._goal_achieved(board)


def test_team_partial_first_review_cannot_be_exported_as_final_score(monkeypatch):
    team = AdaptationTeam(threshold=7)
    tasks = iter(
        [
            SpecialistTask("reviewer", scene_ids=["scene-1"]),
            SpecialistTask("continuity"),
            SpecialistTask("finish"),
        ]
    )
    monkeypatch.setattr(team, "_decide_demo", lambda board, state: ("", next(tasks)))
    out = team.run(sample_screenplay())
    assert out.result.status == "unmet"
    assert out.result.final_summary["scene_count"] == 3
    assert out.result.final_summary["fail_count"] == 2


def test_agent_rag_requires_unambiguous_matching_chapters_and_excludes_global_facts():
    script = sample_screenplay()
    chapters = parse_chapters(NOVEL.replace("太阳升起", "紫色信箱里藏着信"))
    knowledge = build_story_knowledge(chapters, extract_global_story_state(chapters))
    ctx = AgentContext(screenplay=script, knowledge=knowledge)
    toolbox = build_toolbox(ctx)

    def search(**params):
        return toolbox.execute(AgentAction(tool="search_story_context", params=params))

    assert knowledge.search("紫色信箱")
    assert knowledge.search("林夏", kinds=["character"])
    assert not knowledge.search("林夏", kinds=["character"], before_chapter=2)
    assert "error" in search(query="紫色信箱")
    assert "error" in search(query="紫色信箱", scene_id="scene-99")
    assert search(query="林夏", scene_id="scene-1")["hits"] == []
    assert search(query="紫色信箱", scene_id="scene-2")["hits"] == []
    assert search(query="雨落下来", scene_id="scene-2")["hits"] == []
    assert search(query="雨落下来", scene_id="scene-3")["hits"]
    ctx.edit_goal = EditGoal.parse(script, "重写第二场对白")
    assert search(query="林夏")["before_chapter"] == 2
    assert "error" in search(query="林夏", scene_id="scene-3")
    assert "error" in search(query="林夏", before_chapter=99)
    ctx.knowledge = build_story_knowledge(list(reversed(chapters)))
    assert "error" in search(query="林夏")
