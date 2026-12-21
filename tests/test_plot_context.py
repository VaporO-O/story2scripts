"""Plot requests must fit the actual wire budget and retain scene coverage."""

import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from story2script.checkpoint_budget import CallBudget
from story2script.context_window import ContextLimit, ContextWindow
from story2script.evaluation.plot_context import SAMPLE, measure
from story2script.converter import DemoConverter
from story2script.logic_engine import reason_story
from story2script.parser import parse_chapters
from story2script.plot_context import audit_revision
from story2script.plot_extraction import extract_plot_events
from story2script.plot_models import RevisionAudit
from story2script.plot_revision import create_plan
from story2script.plot_state import PlotContinuity
from test_context_memory import client
from test_plot_revision import plot_script, plan_request, PlotModelStub


def test_smallest_window_replays_full_sample():
    script = DemoConverter().convert(parse_chapters(SAMPLE.read_text(encoding="utf-8-sig")))
    row = measure(8192, script)
    assert row["complete"], row
    assert row["audited"] == row["reviewed"] == len(script.scenes) - 10
    assert row["audit_batches"] > 1
    assert row["peak"] <= row["input_limit"]
    assert row["requests"] == row["estimate"] + 1


@pytest.mark.parametrize("wire", ["chat", "responses"])
def test_long_plan_uses_one_bounded_request_with_full_local_coverage(wire):
    sent = []

    def handler(req):
        body = json.loads(req.content)
        llm.context_window.check(body)
        prompt = (body.get("messages") or body["input"])[0]["content"]
        assert "不应发送" not in prompt
        sent.append(prompt)
        data = json.dumps(
            {
                "strategy": "从遗物取得线索",
                "target_event": {"id": "target", "actor": "character-1", "kind": "death"},
            }
        )
        if wire == "responses":
            return httpx.Response(200, json={"output_text": data})
        return httpx.Response(200, json={"choices": [{"message": {"content": data}}]})

    llm = client(handler, AI_WIRE_API=wire, AI_CONTEXT_WINDOW="32768", AI_MAX_TOKENS="8192")
    base = plot_script()
    base.characters[0].arc = "不应发送" * 15000
    plan = create_plan(plan_request(base), client=llm)
    assert len(sent) == 1
    ids = [s.id for s in base.scenes]
    assert [s.scene_id for s in plan.scenes] == ids[1:]
    assert [d.scene_id for d in plan.dependencies] == ids
    assert [s.scene_id for s in plan.logic.scenes] == ids
    assert plan.baseline_reasoning.scanned_scene_ids == ids
    assert plan.scenes[-1].rewrite
    assert plan.warnings[0].startswith("已分层规划")


def test_provider_overflow_retries_once_with_smaller_plan():
    class Model:
        context_window = ContextWindow(131072, 8192, 256)
        calls = []

        def complete_json(self, prompt, *, prompt_id, **kwargs):
            self.calls.append((prompt_id, len(prompt)))
            if len(self.calls) == 1:
                raise ContextLimit("overflow")
            return json.dumps(
                {
                    "target_event": {"id": "target", "actor": "character-1", "kind": "death"},
                    "strategy": "保留线索",
                }
            )

    model = Model()
    plan = create_plan(plan_request(), client=model)
    assert [key for key, _ in model.calls] == ["plot.plan", "plot.strategy"]
    assert model.calls[1][1] < model.calls[0][1]
    assert plan.logic.scenes[-1].scene_id == "scene-4"


def test_rejected_preflight_does_not_spend_call():
    mock = SimpleNamespace(context_window=ContextWindow(1024, 600, 256))
    cp = {}
    budget = CallBudget(mock, 1, 15, cp, lambda value: None)
    with pytest.raises(ContextLimit):
        budget.call("check", RevisionAudit, {"text": "甲" * 500}, "plot.audit")
    assert cp.get("calls", 0) == 0


def test_audit_resume_reuses_validated_batches_and_rejects_missing_ids():
    base = plot_script()
    plan = create_plan(plan_request(base), client=PlotModelStub())
    base.plot_state = PlotContinuity(revision_id=str(uuid4()), changes=[plan.change])
    for s in base.scenes:
        s.elements[0].text += "雨下个不停。" * 120
    cp = {}
    calls = []

    class Model:
        context_window = ContextWindow(6200, 1400, 256)

        def complete_json(self, prompt, **kwargs):
            data = json.loads(prompt.split("上下文 JSON：")[1])
            ids = data["required_scene_ids"]
            calls.append(ids)
            assert all(
                "雨下个不停" in s["elements"][0]["text"] for s in data["screenplay"]["scenes"]
            )
            return json.dumps({"scanned_scene_ids": [] if len(calls) == 2 else ids, "issues": []})

    def run():
        budget = CallBudget(Model(), 10, 30, cp, lambda value: None)
        return audit_revision(budget, base, plan, 1, plan.baseline_reasoning)

    with pytest.raises(ValueError, match="未覆盖"):
        run()
    assert len(cp["audits"]) == 1
    assert run() == []
    assert calls == [["scene-2"], ["scene-3"], ["scene-3"], ["scene-4"]]
    assert cp["calls"] == 4


def test_going_back_to_place_is_not_reinstatement():
    base = plot_script()
    base.scenes[1].elements[0].text = "林夏回到公安局。"
    logic = extract_plot_events(base).logic
    assert logic.scenes[1].events[0].kind == "move"
    assert reason_story(base, logic, stop_after="scene-2").valid
    base.scenes[0].elements[0].text = "林夏离场。"
    assert extract_plot_events(base).logic.scenes[1].events[0].kind == "return"


def test_remote_audit_split_is_saved_and_replayed_with_original_call_limit():
    base = plot_script()
    plan = create_plan(plan_request(base), client=PlotModelStub())
    base.plot_state = PlotContinuity(revision_id="rev", changes=[plan.change])
    calls = []
    cp = {}

    class Model:
        def complete_json(self, prompt, **kwargs):
            ids = json.loads(prompt.split("上下文 JSON：")[1])["required_scene_ids"]
            calls.append(ids)
            if len(ids) == 3:
                raise ContextLimit("output truncated", output=True)
            if len(calls) == 3:
                raise ValueError("interrupted")
            return json.dumps({"scanned_scene_ids": ids, "issues": []})

    def run():
        budget = CallBudget(Model(), 4, 60, cp, lambda value: None)
        return audit_revision(budget, base, plan, 1, plan.baseline_reasoning)

    with pytest.raises(ValueError, match="interrupted"):
        run()
    assert run() == []
    assert cp["calls"] == 4
    assert calls == [
        ["scene-2", "scene-3", "scene-4"],
        ["scene-2", "scene-3"],
        ["scene-4"],
        ["scene-4"],
    ]
