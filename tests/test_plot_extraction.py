from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from story2script.agent import AgentContext, AgentAction, build_toolbox, choose_route, run_task
from story2script.agent.models import GoalSpec
from story2script.agent.plot import inspect_plot, replay, simulate_change
from story2script.agent.verification import Verifier
from story2script.converter import DemoConverter
from story2script.logic_engine import reason_story
from story2script.parser import parse_chapters
from story2script.main import app
from story2script.plot_extraction import extract_plot_events
from story2script.runtime_budget import BudgetLimits
from story2script.screenplay import Action, Dialogue
from story2script.yaml_export import screenplay_from_yaml, screenplay_to_yaml

EXAMPLES = Path(__file__).parents[1] / "examples"
EXIT = dict(
    change_id="leave",
    instruction="沈舟离场",
    operation="exit",
    character_id="character-2",
    effective_scene_id="scene-1",
)


def plain(*lines):
    script = screenplay_from_yaml((EXAMPLES / "plot_plain.yaml").read_text(encoding="utf-8"))
    assert script.plot_state is None
    for scene, text in zip(script.scenes, lines):
        scene.elements = [Action(type="action", text=text)]
    return script


def test_demo_novel_with_only_actions_reaches_causal_inference():
    chapters = parse_chapters(
        "第一章 寄存\n林夏将钥匙交给沈舟。\n第二章 告别\n沈舟把钥匙交还给林夏。\n"
        "第三章 开柜\n林夏用钥匙打开柜门。"
    )
    script = DemoConverter().convert(chapters, title="寄存柜", genre="剧情")
    assert {c.name for c in script.characters} == {"林夏", "沈舟"}
    result = inspect_plot(script, "scene-1")
    assert result.valid and result.affected_scene_ids == ["scene-2", "scene-3"]


def test_automatic_transfer_chain_and_proof():
    script = plain()
    original = script.model_dump()
    analysis = inspect_plot(script, "scene-1")
    assert analysis.valid and analysis.source == "local"
    assert analysis.dependencies == {"scene-2": ["scene-1"], "scene-3": ["scene-2"]}
    assert analysis.affected_scene_ids == ["scene-2", "scene-3"]
    assert [e.kind for e in analysis.events] == ["transfer", "transfer", "use_item"]
    assert len({e.item for e in analysis.events}) == 1
    for scene, event in zip(script.scenes, analysis.events):
        ref = event.evidence[0]
        assert ref.scene_id == scene.id and ref.quote in scene.elements[ref.element_index].text
    assert sum(a.fact.predicate == "owner" for a in analysis.assumptions) == 1
    assert all(a.assumption for a in analysis.assumptions)
    assert extract_plot_events(script) == extract_plot_events(script.model_copy(deep=True))
    after = simulate_change(script, EXIT)
    assert after["affected_scene_ids"] == ["scene-2", "scene-3"]
    assert after["issues"][1]["checks"][0]["established_by"] == analysis.events[0].id
    assert script.model_dump() == original


def test_ordinary_draft_routes_checks_and_tools_without_models():
    script = plain()
    result = run_task(
        script, "自动抽取剧情事件", mode="ai", budget=BudgetLimits(max_calls=0)
    ).result
    assert result.status == "completed" and result.routing.selected == "inspect"
    assert result.usage.calls == 0 and len(result.plot.events) == 3
    assert choose_route(script, "加强第一场冲突").selected == "team"
    assert choose_route(script, "给第一场增加镜头").selected == "direct"
    tool = build_toolbox(AgentContext(screenplay=script))
    data = tool.execute(AgentAction(tool="simulate_plot_change", params={"change": EXIT}))
    assert data["source"] == "local" and not data["valid"]


def test_provided_ledger_is_authoritative_even_if_stale():
    script = screenplay_from_yaml((EXAMPLES / "plot_agent.yaml").read_text(encoding="utf-8"))
    script.scenes[0].elements[0].text = "林夏带走钥匙。"
    analysis = inspect_plot(script)
    assert analysis.source == "provided"
    assert analysis.events[0].id == "handover-1"
    assert not analysis.valid and analysis.issues[0].code == "evidence"


def test_cutoff_does_not_import_future_possession_or_location():
    script = plain("窗外起风。")
    logic = extract_plot_events(script).logic
    early = reason_story(script, logic, stop_before="scene-2")
    assert early.valid
    assert not any(f.predicate in {"owner", "at"} for f in early.final_facts)
    assert all(not a.evidence for a in early.assumptions)
    late = reason_story(script, logic, stop_after="scene-2")
    assert any(f.predicate == "owner" and f.value == "character-1" for f in late.final_facts)


def test_later_use_cannot_silently_reassign_the_key():
    script = plain("林夏把钥匙交给沈舟。", "林夏用钥匙开门。", "风吹过。")
    report = replay(script)
    assert not report.valid
    assert report.issues[0].scene_id == "scene-2"
    assert report.issues[0].checks[0].actual == "character-2"
    assert not run_task(script, "全剧达标", threshold=0.1).result.verification.passed


@pytest.mark.parametrize(
    "text",
    [
        "林夏没有把钥匙交给沈舟。",
        "如果林夏离场，沈舟会怎样？",
        "林夏计划把钥匙送给沈舟。",
        "林夏声称沈舟死了。",
        "她把钥匙交给沈舟。",
        "林夏把钥匙交给陌生人。",
        "沈舟离场了吗？",
        "林夏用力推开门。",
        "林夏说：“雨停了。沈舟已经离场。我们走。”",
    ],
)
def test_non_events_are_not_claimed_as_facts(text):
    script = plain(text, "雨落下。", "灯灭了。")
    script.scenes[1].elements.append(
        Dialogue(type="dialogue", character="character-1", parenthetical="", text="沈舟死了。")
    )
    analysis = inspect_plot(script)
    assert analysis.valid is None and not analysis.events
    assert not extract_plot_events(script).count


def test_ordered_actions_aliases_and_partial_coverage():
    script = plain("小夏递给沈舟一把钥匙，沈舟用钥匙打开柜门。", "沈舟离场。", "她可能回来了。")
    script.global_state.characters[0].aliases = ["小夏"]
    logic = extract_plot_events(script).logic
    first = logic.scenes[0]
    assert len(first.coverage) == 1
    assert first.coverage[0].event_ids == [e.id for e in first.events]
    assert first.events[0].actor == "character-1"
    assert first.events[1].actor == "character-2"
    assert [e.kind for e in first.events] == ["transfer", "use_item"]
    script.global_state.characters[1].aliases = ["小夏"]
    assert not any(e.kind == "transfer" for e in inspect_plot(script).events)


def test_object_and_actor_ellipsis_stays_inside_one_sentence():
    script = plain("林夏从口袋里掏出钥匙，递给沈舟。", "林夏接过沈舟递来的钥匙。")
    report = inspect_plot(script)
    assert report.valid
    assert [e.kind for e in report.events] == ["use_item", "transfer", "transfer", "use_item"]
    assert report.events[1].evidence[0].quote == "林夏从口袋里掏出钥匙，递给沈舟"
    script.scenes[0].elements[0].text = "林夏拿出钥匙。递给沈舟。"
    report = inspect_plot(script)
    assert report.unresolved[0].quote == "递给沈舟"
    assert not report.valid


def test_state_lifecycle_and_later_dialogue():
    script = plain("沈舟离场。", "沈舟回归。", "沈舟和林夏结盟。")
    assert inspect_plot(script).valid
    script.scenes[1].elements = [
        Dialogue(type="dialogue", character="character-2", parenthetical="", text="我还在。")
    ]
    report = replay(script)
    assert any(i.event_id.startswith("speech:scene-2") for i in report.issues)
    assert report.dependencies["scene-2"] == ["scene-1"]


def test_transmitted_knowledge_has_a_source():
    script = plain("林夏把密码告诉沈舟。", "沈舟告诉林夏密码。", "窗外天亮。")
    report = replay(script)
    assert report.valid and report.dependencies == {"scene-2": ["scene-1"]}
    assert sum(a.fact.predicate == "knows" for a in report.assumptions) == 1


def test_no_reseeding_when_earlier_transmission_is_blocked():
    script = plain("灯亮了。", "林夏把密码告诉沈舟。", "沈舟告诉林夏密码。")
    change = dict(EXIT, character_id="character-1")
    after = simulate_change(script, change)
    assert any(
        c["expected"]["predicate"] == "knows" and c["actual"] is None
        for i in after["issues"]
        if i["scene_id"] == "scene-3"
        for c in i["checks"]
    )


def test_extracted_flashback_does_not_change_present():
    script = plain("林夏把钥匙交给沈舟。", "林夏把钥匙交给沈舟。", "沈舟用钥匙开门。")
    script.scenes[1].timeline_mode = "flashback"
    script.scenes[1].event_time_scene_id = "scene-1"
    report = replay(script)
    assert report.valid and report.dependencies["scene-3"] == ["scene-1"]


def test_verifier_rejects_erased_events_but_accepts_paraphrasing():
    original = plain()
    verifier = Verifier(original, GoalSpec(threshold=0.1))
    updated = original.model_copy(deep=True)
    updated.scenes[0].elements[0].text = "林夏把钥匙递给沈舟。"
    assert not verifier.check(updated, None).violations
    updated.scenes[0].elements[0].text = "林夏站在窗边。"
    assert any("原事件" in v for v in verifier.check(updated, None).violations)


def test_rest_extract_and_simulate_ordinary_yaml():
    client = TestClient(app)
    body = {"yaml_text": screenplay_to_yaml(plain())}
    data = client.post("/api/agent/plot/extract", json=body).json()
    assert data["source"] == "local" and data["events"][0]["kind"] == "transfer"
    resp = client.post("/api/agent/plot/simulate", json={**body, "change": EXIT})
    assert resp.json()["affected_scene_ids"] == ["scene-2", "scene-3"]
    assert client.post("/api/agent/plot/extract", json={"yaml_text": "bad"}).status_code == 422
