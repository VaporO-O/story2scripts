import json
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from story2script.agent import (
    ROLE_ADAPTER,
    TEAM_PROMPT_MARKER,
    AgentAction,
    AgentContext,
    AgentSessionStore,
    build_toolbox,
    choose_route,
    run_task,
)
from story2script.agent.plot import inspect_plot
from story2script.llm_client import LLMClient
from story2script.runtime_budget import BudgetExceeded, BudgetLimits, RunBudget
from story2script.scene_review import REVIEW_PROMPT_MARKER
from story2script.yaml_export import screenplay_from_yaml
from test_agent_core import NOVEL, ai_response, configure_ai, review_payload, sample_screenplay


def plot_example():
    path = Path(__file__).parents[1] / "examples" / "plot_agent.yaml"
    return screenplay_from_yaml(path.read_text(encoding="utf-8"))


def test_replay_and_counterfactual_are_read_only():
    script = plot_example()
    before = script.model_dump()
    toolbox = build_toolbox(AgentContext(screenplay=script))
    plot = toolbox.execute(AgentAction(tool="inspect_plot", params={"scene_id": "scene-1"}))
    assert plot["valid"] and plot["assumption_count"] == 7
    assert plot["affected_scene_ids"] == ["scene-2", "scene-3"]
    assert plot["dependencies"]["scene-3"] == ["scene-2"]
    change = dict(
        change_id="leave",
        operation="exit",
        character_id="character-2",
        effective_scene_id="scene-1",
        instruction="沈舟离开车站",
    )
    after = toolbox.execute(AgentAction(tool="simulate_plot_change", params={"change": change}))
    assert not after["valid"]
    assert after["affected_scene_ids"] == ["scene-2", "scene-3"]
    assert after["issues"][-1]["checks"][0]["expected"]["predicate"] == "owner"
    assert script.model_dump() == before


def test_mismatched_plot_evidence_blocks_acceptance():
    script = plot_example()
    script.scenes[0].elements[0].text = "林夏收起钥匙。"
    outcome = run_task(script, "全场景达标", threshold=0.1)
    assert outcome.result.status != "completed"
    assert not outcome.result.verification.passed
    assert outcome.result.plot.issues[0].code == "evidence"
    assert inspect_plot(sample_screenplay()).valid is None


def test_read_only_route_skips_models_and_knowledge(tmp_path):
    script = plot_example()
    store = AgentSessionStore(tmp_path)
    outcome = run_task(
        script,
        "分析第一场的剧情影响",
        mode="ai",
        budget=BudgetLimits(max_calls=0),
        knowledge_factory=lambda: pytest.fail("unexpected RAG"),
        session_store=store,
    )
    restored = store.load(outcome.result.session_id)["result"]
    assert restored.routing.selected == "inspect"
    assert restored.usage.calls == 0 and restored.plot.valid
    assert restored.plot.affected_scene_ids == ["scene-2", "scene-3"]
    assert outcome.screenplay == script and outcome.report is None


@pytest.mark.parametrize(
    ("goal", "selected"),
    [
        ("让全剧通过机审", "single"),
        ("第一场加镜头", "direct"),
        ("重写第一场对白，给第二场加镜头", "team"),
        ("检查跨章一致性", "inspect"),
        ("修复跨章一致性", "team"),
    ],
)
def test_routes(goal, selected):
    assert choose_route(sample_screenplay(), goal).selected == selected


def test_tight_budget_saves_planning_without_disabling_continuity():
    script = sample_screenplay()
    options = dict(mode="ai", budget=BudgetLimits(max_calls=4))
    assert choose_route(script, "全剧达标", **options).selected == "direct"
    assert choose_route(script, "第一场加镜头，第二场加镜头", **options).selected == "team"
    assert choose_route(script, "第一场加镜头", strategy="single", **options).selected == "single"


@pytest.mark.parametrize("team", [True, False])
def test_parallel_workers_and_nested_adapter_share_call_cap(team, monkeypatch):
    configure_ai(monkeypatch)
    requests = []

    def handler(request):
        requests.append(request)
        if TEAM_PROMPT_MARKER in request.content.decode():
            return ai_response({"dispatch": {"role": ROLE_ADAPTER}})
        return ai_response(review_payload(9, "pass"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    script = sample_screenplay()
    outcome = run_task(
        script,
        mode="ai",
        strategy="team" if team else "single",
        budget=BudgetLimits(max_calls=2),
        client=client,
    )
    assert outcome.result.status == "budget_exhausted"
    assert outcome.result.usage.stopped_by == "max_calls"
    assert outcome.result.usage.calls == len(requests) == 2
    assert outcome.screenplay == script and outcome.report is None


@pytest.mark.parametrize("cap", [4, 5])
def test_direct_ai_still_requires_rescoring_or_rolls_back(cap, monkeypatch):
    configure_ai(monkeypatch)
    script = sample_screenplay()
    candidate = script.scenes[0].model_dump()
    candidate["camera_hints"].append("特写。")

    def handler(request):
        prompt = json.loads(request.content)["messages"][0]["content"]
        if REVIEW_PROMPT_MARKER in prompt:
            return ai_response(review_payload(9, "pass"))
        return ai_response(candidate)

    outcome = run_task(
        script,
        "给第一场增加镜头",
        mode="ai",
        budget=BudgetLimits(max_calls=cap),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert outcome.result.usage.calls == cap
    if cap == 4:
        assert outcome.result.status == "budget_exhausted"
        assert outcome.result.trace[0].action.tool == "rewrite_scene"
        assert outcome.screenplay == script and outcome.report is None
    else:
        assert outcome.result.status == "completed"
        assert outcome.result.llm_calls == 0 and outcome.result.verification.passed
        assert outcome.screenplay != script


@pytest.mark.parametrize("wire", ["responses", "chat_completions"])
def test_usage_cache_output_limits_and_cost(wire, monkeypatch):
    configure_ai(monkeypatch)
    monkeypatch.setenv("AI_WIRE_API", wire)
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "output_text": "{}",
                "choices": [{"message": {"content": "{}"}}],
                "usage": {"input_tokens": 33, "output_tokens": 7},
            },
        )

    llm = LLMClient(client=httpx.Client(transport=httpx.MockTransport(handler)))
    meter = RunBudget(BudgetLimits(max_calls=1, price_per_million=10, max_cost=0.01))
    with meter.activate():
        assert llm.complete_json("hello") == llm.complete_json("hello")
        with pytest.raises(BudgetExceeded):
            llm.complete_json("other")
    key = "max_output_tokens" if wire == "responses" else "max_tokens"
    assert len(bodies) == 1 and 0 < bodies[0][key] < 1000
    assert meter.report().estimated_cost == pytest.approx(0.0004)
    assert meter.usage.calls == 1 and not meter.usage.estimated_calls
    llm.complete_json("other")
    assert len(bodies) == 2


def test_embedding_is_counted_before_review(monkeypatch):
    configure_ai(monkeypatch)
    monkeypatch.setenv("AI_EMBED_MODEL", "embed")

    def handler(request):
        assert request.url.path.endswith("/embeddings")
        texts = json.loads(request.content)["input"]
        return httpx.Response(
            200,
            json={
                "data": [{"embedding": [1.0], "index": i} for i in range(len(texts))],
                "usage": {"prompt_tokens": 20},
            },
        )

    outcome = run_task(
        sample_screenplay(),
        mode="ai",
        novel_text=NOVEL,
        budget=BudgetLimits(max_calls=1),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert outcome.result.status == "budget_exhausted"
    assert outcome.result.usage.embedding_calls == outcome.result.usage.calls == 1
    assert outcome.result.usage.input_tokens == 20


def test_reject_incomplete_cost_config_and_empty_token_budget(monkeypatch):
    with pytest.raises(ValidationError):
        BudgetLimits(max_cost=1)
    configure_ai(monkeypatch)
    client = httpx.Client(transport=httpx.MockTransport(lambda req: pytest.fail("unexpected POST")))
    outcome = run_task(
        sample_screenplay(), mode="ai", budget=BudgetLimits(max_tokens=1), client=client
    )
    assert outcome.result.usage.stopped_by == "max_tokens"
    assert not outcome.result.usage.calls


def test_event_dependencies_can_escalate_a_single_edit():
    script = plot_example()
    assert choose_route(script, "加强第一场冲突").selected == "team"
    assert choose_route(script, "给第一场加镜头").selected == "direct"
    assert run_task(sample_screenplay(), "检查第一场因果依赖").result.status == "unmet"


def test_budget_caps_deadline_and_records_in_flight_usage(monkeypatch):
    import story2script.runtime_budget as limits
    from types import SimpleNamespace

    configure_ai(monkeypatch)
    clock = [10.0]
    monkeypatch.setattr(limits, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def handler(request):
        assert request.extensions["timeout"]["read"] <= 2
        clock[0] += 3
        return ai_response(review_payload(9, "pass"))

    outcome = run_task(
        sample_screenplay(),
        mode="ai",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        budget=BudgetLimits(timeout_seconds=2, max_tokens=100000),
    )
    assert outcome.result.status == "budget_exhausted"
    assert outcome.result.usage.stopped_by == "timeout_seconds"
    assert outcome.result.usage.estimated_calls == outcome.result.usage.calls == 1


def test_truncated_budgeted_completion_does_not_retry(monkeypatch):
    configure_ai(monkeypatch)

    def handler(request):
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "{"}, "finish_reason": "length"}],
                "usage": {"prompt_tokens": 2000, "total_tokens": 9000},
            },
        )

    outcome = run_task(
        sample_screenplay(),
        mode="ai",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        budget=BudgetLimits(max_cost=1, price_per_million=10),
    )
    assert outcome.result.usage.stopped_by == "max_cost"
    assert outcome.result.usage.calls == 1 and outcome.result.usage.output_tokens == 7000


def test_independent_budgets_do_not_share_counts(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    configure_ai(monkeypatch)
    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: ai_response(review_payload(9, "pass")))
    )

    def run(cap):
        meter = RunBudget(BudgetLimits(max_calls=cap))
        llm = LLMClient(client=client)
        with meter.activate(), pytest.raises(BudgetExceeded):
            for n in range(4):
                llm.complete_json(str(n), use_cache=False)
        return meter.report().calls

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(run, [0, 2, 1])) == [0, 2, 1]
