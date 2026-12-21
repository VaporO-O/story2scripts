"""A dependency evidence gap never authorizes extra model calls or a rewrite."""

import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from story2script.main import app
from story2script.plot_dependencies import repair_dependency
from story2script.plot_models import RepairDependencyRequest
from story2script.plot_revision import check_base, create_plan, load_plan
from story2script.yaml_export import screenplay_to_yaml
from test_plot_intent import Model, proposal, request
from test_plot_revision import PlotModelStub, plan_request, plot_script


class BrokenPlan(PlotModelStub):
    def complete_json(self, prompt, **kwargs):
        result = json.loads(super().complete_json(prompt, **kwargs))
        result["dependencies"][2]["evidence"] = []
        return json.dumps(result)


def authorize(sid="scene-3", **options):
    return RepairDependencyRequest(
        confirm_repair=True, scene_id=sid, yaml_text=screenplay_to_yaml(plot_script()), **options
    )


def missing(*, evidence=None, multiple=False):
    intent = proposal("character-1", "exit", "scene-4")
    intent["dependencies"] = [
        dict(scene_id="scene-3", depends_on_scene_ids=["scene-2"], evidence=evidence)
    ]
    if multiple:
        intent["dependencies"].append(
            dict(scene_id="scene-4", depends_on_scene_ids=["scene-1"], evidence=["捏造引文"])
        )
    model = Model(intent)
    plan = create_plan(request("让林夏在仓库离场。"), client=model)
    assert len(model.intents) == 1
    return plan


def test_requires_explicit_consent_and_blocks_job_before_repair(monkeypatch):
    plan = missing()
    assert plan.dependency_issues[0].parent_labels[0].startswith("第 2 场")
    assert "钥匙交给周宁" in plan.dependency_issues[0].parent_excerpts[0]
    assert "仓库" in plan.dependency_issues[0].excerpt
    client = TestClient(app)
    monkeypatch.setattr(
        "story2script.plot_dependencies.LLMClient", Mock(side_effect=AssertionError)
    )
    for consent in ({}, {"confirm_repair": False}, {"confirm_repair": "true"}):
        response = client.post(
            f"/api/plot/plans/{plan.plan_id}/repair",
            json={"scene_id": "scene-3", "yaml_text": authorize().yaml_text, **consent},
        )
        assert response.status_code == 422
    response = client.post(
        "/api/plot/jobs",
        json={"plan_id": plan.plan_id, "yaml_text": authorize().yaml_text, "confirm_logic": True},
    )
    assert response.status_code == 422 and "待核实" in response.text


def test_ledger_repair_does_not_call_model_or_change_original_plan():
    plan = create_plan(plan_request(), client=BrokenPlan())
    model = Mock()
    assert plan.dependency_issues and not plan.dependencies[2].evidence
    fixed = repair_dependency(plan.plan_id, authorize(), client=model)
    model.complete_json.assert_not_called()
    assert fixed.plan_id != plan.plan_id
    assert fixed.dependency_repairs[0].source == "ledger"
    assert fixed.dependencies[2].evidence == ["周宁凭约定送来的钥匙打开仓库。"]
    assert not fixed.dependency_issues
    assert load_plan(plan.plan_id)[0] == plan
    check_base(fixed, plot_script())


def test_feedback_passed_to_single_bounded_call_and_only_one_scene_changed(monkeypatch):
    plan = missing(evidence=["", "捏造台词"], multiple=True)
    assert len(plan.dependency_issues) == 2
    model = Mock(context_window=None)
    model.complete_json.return_value = json.dumps(
        {"quote_ids": [0], "explanation": "动作交代了钥匙来源。"}
    )
    monkeypatch.setattr("story2script.plot_dependencies.LLMClient", lambda **kw: model)
    feedback = "核对周宁开门时用的是谁的钥匙。"
    response = TestClient(app).post(
        f"/api/plot/plans/{plan.plan_id}/repair", json=authorize(feedback=feedback).model_dump()
    )
    assert response.status_code == 200, response.text
    model.complete_json.assert_called_once()
    call = model.complete_json.call_args
    assert call.kwargs["prompt_id"] == "plot.repair_dependency"
    ctx = json.loads(call.args[0].split("上下文 JSON：", 1)[1])
    assert ctx["feedback"] == feedback
    assert set(ctx["parents"]) == {"scene-2"}
    assert "scene-4" not in ctx["parents"]
    fixed, base = load_plan(response.json()["plan_id"])
    assert fixed.change == plan.change and fixed.dependencies[3] == plan.dependencies[3]
    assert [issue.scene_id for issue in fixed.dependency_issues] == ["scene-4"]
    assert fixed.dependencies[2].evidence == [ctx["candidates"][0][1]]
    assert fixed.dependency_repairs[0].feedback == feedback
    with pytest.raises(ValueError, match="待核实"):
        check_base(fixed, base)
    model.complete_json.reset_mock()
    final = repair_dependency(fixed.plan_id, authorize("scene-4"), client=model)
    model.complete_json.assert_called_once()
    assert not final.dependency_issues
    assert len(final.dependency_repairs) == 2
    assert final.dependencies[2] == fixed.dependencies[2]
    check_base(final, base)


@pytest.mark.parametrize("ids", [[], [-1], [999]])
def test_unsupported_or_invented_evidence_never_overwrites_pending_plan(ids):
    plan = missing(evidence=["不存在的对白"])
    model = Mock(context_window=None)
    model.complete_json.return_value = json.dumps({"quote_ids": ids, "explanation": "证据不足"})
    with pytest.raises(ValueError, match="待核实|未选中"):
        repair_dependency(plan.plan_id, authorize(), client=model)
    model.complete_json.assert_called_once()
    assert load_plan(plan.plan_id)[0] == plan


def test_invalid_target_and_stale_script_do_not_call_model():
    plan = missing()
    model = Mock()
    with pytest.raises(ValueError, match="没有待修复"):
        repair_dependency(plan.plan_id, authorize("scene-2"), client=model)
    edited = plot_script()
    edited.scenes[0].summary = "原稿已有改动"
    data = authorize()
    data.yaml_text = screenplay_to_yaml(edited)
    with pytest.raises(ValueError, match="剧本已变化"):
        repair_dependency(plan.plan_id, data, client=model)
    model.complete_json.assert_not_called()
