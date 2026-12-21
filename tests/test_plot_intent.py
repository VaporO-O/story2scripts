"""Free-form changes must be grounded in this script and survive per-scene checks."""

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from story2script.context_window import ContextWindow
from story2script.logic_integration import generation_ready, replacement_retained
from story2script.main import app
from story2script.plot_models import PlotPlanRequest
from story2script.plot_revision import create_plan, generate_revision, load_plan
from story2script.yaml_export import screenplay_to_yaml
from test_plot_revision import PlotModelStub, plot_script


def request(text, script=None):
    return PlotPlanRequest(yaml_text=screenplay_to_yaml(script or plot_script()), instruction=text)


def proposal(actor, kind, scene, **params):
    return {
        "effective_scene_id": scene,
        "target_event": dict(id="target", actor=actor, kind=kind, **params),
        "strategy": "调整线索的来源，并在后续交代原因。",
    }


class Model(PlotModelStub):
    def __init__(self, *answers):
        super().__init__()
        self.answers = iter(answers)
        self.intents = []

    def complete_json(self, prompt, *, prompt_id, **kwargs):
        if prompt_id != "plot.intent":
            return super().complete_json(prompt, prompt_id=prompt_id, **kwargs)
        data = json.loads(prompt.split("上下文 JSON：", 1)[1])
        assert "screenplay" not in data and "operation" not in data
        self.intents.append(data)
        return json.dumps(next(self.answers))


@pytest.mark.parametrize(
    ("description", "actor", "kind", "scene", "parameters"),
    [
        ("让小夏退出调查。", "character-1", "exit", "scene-4", {}),
        (
            "第三场让周宁与林夏决裂。",
            "character-2",
            "relationship",
            "scene-3",
            {"target": "character-1", "relationship": "enemy"},
        ),
        ("在第 1 场让林夏死亡，周宁接管调查。", "character-1", "death", "scene-1", {}),
    ],
)
def test_free_form_derives_actor_operation_and_scope(description, actor, kind, scene, parameters):
    model = Model(proposal(actor, kind, scene, **parameters))
    plan = create_plan(request(description), client=model)
    assert plan.change.character_id == actor
    assert plan.change.operation == kind
    assert plan.change.effective_scene_id == plan.scenes[0].scene_id == scene
    assert plan.scene_label and plan.scene_excerpt
    assert plan.preview_calls == 1
    assert plan.replaced_event is None
    generation_ready(plan)


def test_free_form_custom_rule_and_invalid_builtin_retry(monkeypatch):
    first = proposal("character-1", "exit", "scene-4", custom_rule="lose_voice")
    second = proposal("character-1", "custom", "scene-4", custom_rule="custom:lose_voice")
    second.update(
        custom_properties=[
            dict(id="custom:voice", name="声音", subject_kind="character", values=["失声"])
        ],
        custom_rules=[
            dict(
                id="lose_voice",
                name="失声",
                description="林夏只能用手势交流。",
                requires=[dict(subject="$actor", predicate="alive", value="true")],
                effects=[dict(subject="$actor", predicate="custom:voice", value="失声")],
            )
        ],
    )
    model = Model(first, second)
    monkeypatch.setattr("story2script.plot_api.create_plan", lambda r: create_plan(r, client=model))
    response = TestClient(app).post(
        "/api/plot/plan",
        json={
            "yaml_text": screenplay_to_yaml(plot_script()),
            "instruction": "林夏在仓库里突然失声。",
        },
    )
    assert response.status_code == 200, response.text
    plan, _ = load_plan(response.json()["plan_id"])
    assert model.intents[1]["correction"]
    assert plan.preview_calls == 2
    assert plan.change.custom_rule == "lose_voice"
    generation_ready(plan)
    revision = generate_revision(plan.plan_id, str(uuid4()), client=model)
    assert revision.status == "candidate", revision.issues


def test_replace_transfer_keeps_original_and_rejects_candidate_retaining_old_event():
    response = proposal(
        "character-1", "relationship", "scene-2", target="character-2", relationship="enemy"
    )
    response["replace_event_id"] = "auto:scene-2:0:0"
    model = Model(response)
    plan = create_plan(request("第二场林夏拒绝交出钥匙，与周宁反目。"), client=model)
    old = plan.replaced_event
    assert old.kind == "transfer" and old.evidence[0].quote in plan.scene_excerpt
    assert any(s.event_id == old.id for s in plan.baseline_reasoning.steps)
    assert not any(s.event_id == old.id for s in plan.intervention_reasoning.steps)
    generation_ready(plan)
    renamed = plan.logic.scenes[1].model_copy(deep=True)
    renamed.events[0].id = "changed"
    assert replacement_retained(plan, renamed)
    # This model appends the new event but keeps the original exchange.
    revision = generate_revision(plan.plan_id, str(uuid4()), client=model)
    assert revision.status == "needs_review"
    assert any("替换" in i.message for i in revision.issues)


def test_replace_different_event_with_scoped_scene_and_small_window():
    script = plot_script()
    script.scenes[-1].elements[0].text = "林夏离开。"
    response = proposal(
        "character-1", "relationship", "scene-4", target="character-2", relationship="ally"
    )
    response["replace_event_id"] = "auto:scene-4:0:0"
    model = Model(response)
    model.context_window = ContextWindow(8192, 2048, 256)
    plan = create_plan(request("第4场林夏留下，和周宁结盟。", script), client=model)
    assert plan.replaced_event.kind == "exit"
    assert [row[0] for row in model.intents[0]["scene_index"]] == ["scene-4"]
    generation_ready(plan)

    class ReplacementModel(PlotModelStub):
        def complete_json(self, prompt, *, prompt_id, **kwargs):
            if prompt_id == "plot.rewrite":
                head, body = prompt.split("上下文 JSON：", 1)
                ctx = json.loads(body)
                old = ctx["plan"]["replace_original_event"]
                assert old["id"] == plan.replaced_event.id
                # The existing generator fixture appends the target to this list.
                ctx["original_scene_logic"]["events"] = [
                    event
                    for event in ctx["original_scene_logic"]["events"]
                    if event["id"] != old["id"]
                ]
                prompt = head + "上下文 JSON：" + json.dumps(ctx)
            return super().complete_json(prompt, prompt_id=prompt_id, **kwargs)

    result = generate_revision(plan.plan_id, str(uuid4()), client=ReplacementModel())
    assert result.status == "candidate", result.issues
    assert result.screenplay.scenes[:-1] == script.scenes[:-1]
    assert [e.kind for e in result.screenplay.plot_state.logic.scenes[-1].events] == [
        "relationship"
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (proposal("character-3", "exit", "scene-4"), "角色"),
        (proposal("character-1", "exit", "scene-1"), "场景"),
        (
            dict(proposal("character-1", "exit", "scene-4"), replace_event_id="auto:scene-2:0:0"),
            "替换",
        ),
        ({"unresolved_questions": ["何时停止调查？"]}, "何时停止"),
    ],
)
def test_ambiguous_or_ungrounded_changes_cannot_create_a_plan(answer, reason):
    with pytest.raises(ValueError, match=reason):
        create_plan(request("第4场让林夏退出调查。"), client=Model(answer, answer))
