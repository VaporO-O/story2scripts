import json

import httpx
import pytest

from story2script.agent import AgentSessionStore, run_task
from story2script.draft_memory import DraftMemory, scene_context
from story2script.evaluation.long_context import (
    DATASET,
    VARIANTS,
    Case,
    Fact,
    audit,
    fixtures,
    paired_usage,
    prepare_plans,
    transient,
    verify,
)
from story2script.evaluation.models import TokenPricing
from story2script.evaluation.novel_cases import EXAMPLES_DIR
from story2script.logic_models import Evidence
from story2script.parser import parse_chapters
from story2script.plot_assist import supplement
from story2script.plot_state import screenplay_hash
from story2script.rag import build_story_knowledge
from story2script.story_qa import GroundedAnswer, answer_story_question
from story2script.task_context import ContextManager, EvidenceItem, prepare_qa, focused_excerpt
from test_agent_core import configure_ai, sample_screenplay
from test_agent_runtime import plot_example


def test_same_material_different_priority_and_no_stale_evidence():
    items = [
        EvidenceItem("a", "recent", "甲走到门外。", 2, "v"),
        EvidenceItem("b", "fact", "乙掌握线索。", 1, "v"),
        EvidenceItem("z", "fact", "答案", 3, "v"),
        EvidenceItem("old", "recent", "答案", 0, "u"),
    ]

    def pick(task):
        return ContextManager(task, "答案", version="v").select(
            items, before=3, capacity=200, limit=1
        )

    assert pick("adapt").items[0].key == "a"
    assert pick("review").items[0].key == "b"
    assert ("z", "future") in pick("adapt").excluded
    assert ("old", "version") in pick("adapt").excluded
    budget = ContextManager("adapt", "", version="v").select(items, before=3, capacity=1, limit=1)
    assert not budget.items and ("a", "budget") in budget.excluded


def test_contiguous_excerpts_and_qa_prefix():
    text = "雨声响起。" * 110 + "铜钥匙藏在白衣口袋。" + "散了。" * 60
    cut, start = focused_excerpt(text, "铜钥匙在哪个口袋")
    assert cut == text[start : start + len(cut)] and "铜钥匙" in cut
    chapters = parse_chapters("第一章\n铜钥匙放进书架。\n第二章\n铜钥匙移到禁区。")
    kb = build_story_knowledge(chapters, retrieval="lexical")
    hits = kb.search("铜钥匙")
    plan = prepare_qa("铜钥匙", kb.docs[:1], hits)
    assert "禁区" not in plan.prompt
    assert [x["doc_id"] for x in plan.hits] == ["ch1-chunk1"]


def test_real_qa_prompt_and_citation_are_limited_to_visible_source(monkeypatch):
    configure_ai(monkeypatch)

    def handler(req):
        prompt = json.loads(req.content)["messages"][0]["content"]
        assert "绝密后文" not in prompt
        payload = json.loads(prompt.splitlines()[-1])
        assert set(payload) == {"outline", "question", "evidence"}
        assert payload["evidence"][0]["doc_id"] == "ch1-chunk1"
        content = json.dumps(
            dict(
                answer="书架",
                abstained=False,
                citations=[dict(doc_id="ch1-chunk1", quote="铜钥匙放进书架")],
            )
        )
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        result = answer_story_question(
            "第一章\n铜钥匙放进书架。\n第二章\n铜钥匙藏在绝密后文。",
            "铜钥匙在哪里",
            mode="ai",
            before_chapter=2,
            client=http,
        )
    assert result["answer"] == "书架" and len(result["hits"]) == 1


def test_compressed_action_history_preserves_antecedent_offsets():
    def evidence(i, text):
        return Evidence(scene_id="scene-1", element_index=i, quote=text)

    history = [evidence(i, "风声" * 95 + str(i)) for i in range(8)]
    history += [evidence(8, "林夏拿出钥匙"), evidence(9, "沈舟摊开手掌")]
    current = evidence(10, "她将它塞进他的掌心")

    class Helper:
        def ask(self, prompt):
            shown = json.loads(prompt.splitlines()[-1])["history"]
            assert 2 <= len(shown) < len(history)
            return [
                dict(
                    kind="transfer",
                    actor="a",
                    target="b",
                    item="钥匙",
                    quote=current.quote,
                    confidence=0.95,
                    antecedents=[s["index"] for s in shown[-2:]],
                )
            ]

    results = supplement(
        Helper(), current, history, {"林夏": {"a"}, "沈舟": {"b"}}, lambda kind, name: name, set()
    )
    assert [r.element_index for r in results[0][2].antecedents] == [8, 9]


def test_latest_owner_and_flashback_boundary():
    script = plot_example()
    mem = DraftMemory(script)

    def owner(scene):
        return [
            x["text"] for x in mem.view(script, scene, "causal")["history"] if "owner" in x["text"]
        ]

    assert "沈舟" in owner(script.scenes[1])[0]
    assert "林夏" in owner(script.scenes[2])[0]
    script.scenes[2].timeline_mode = "flashback"
    script.scenes[2].event_time_scene_id = "scene-1"
    assert not owner(script.scenes[2])


def test_draft_invalidation_rollback_and_future_filter():
    script = sample_screenplay()
    script.scenes[2].summary = "绝密后文"
    script.logline = "绝密后文"
    script.scenes[0].summary = "上游旧线索"
    ctx = scene_context(script, script.scenes[1], "rewrite")
    assert "绝密后文" not in str(ctx)
    m = DraftMemory(script)
    assert "上游旧线索" in str(m.view(script, script.scenes[1], "rewrite"))
    revision = script.model_copy(deep=True)
    revision.scenes[0].summary = "替换后的线索"
    # A read on another branch must not commit it.
    assert "替换后的线索" in str(m.view(revision, revision.scenes[1], "rewrite"))
    assert m.version == screenplay_hash(script)
    m.update(revision)
    view = m.view(revision, revision.scenes[1], "rewrite")
    assert "上游旧线索" not in str(view) and "替换后的线索" in str(view)
    assert set(m.receipt()["invalidated"]) == {s.id for s in script.scenes}
    m.update(revision)
    assert m.receipt()["changed"] == ["scene-1"]


def test_only_verified_edits_publish_receipt(tmp_path):
    store = AgentSessionStore(tmp_path)
    script = sample_screenplay()
    out = run_task(script, goal="给 scene-1 增加镜头提示", threshold=1, session_store=store)
    assert out.result.verification.passed
    receipt = out.result.memory_update
    assert receipt["version"] == screenplay_hash(out.screenplay)
    assert receipt["changed"] == ["scene-1"]
    assert store.load(out.result.session_id)["result"].memory_update == receipt
    failed = run_task(script, goal="给 scene-1 增加镜头提示", threshold=10, max_steps=1)
    assert failed.result.memory_update is None
    inspect = run_task(plot_example(), goal="查询剧情因果关系", strategy="inspect")
    assert inspect.result.memory_update is None


def test_verifier_rejects_fabricated_quotes_and_wrong_sources():
    case = Case(
        id="sample",
        kind="cross",
        through="ch2-chunk1",
        question="钥匙？",
        facts=[Fact(doc="ch1-chunk1", anchor="黄铜钥匙", terms=[["黄铜"]])],
    )
    kb = build_story_knowledge(parse_chapters("第一章\n黄铜钥匙。\n第二章\n钥匙是黄铜的。"))
    plan = prepare_qa(case.question, kb.docs, kb.search("钥匙"))

    def grade(doc, quote):
        answer = GroundedAnswer(
            answer="黄铜", abstained=False, citations=[{"doc_id": doc, "quote": quote}]
        )
        return verify(case, plan, answer)["passed"]

    assert grade("ch1-chunk1", "黄铜钥匙")
    assert not grade("ch1-chunk1", "丢失了黄铜钥匙")
    assert not grade("ch2-chunk1", "钥匙是黄铜的")
    assert not transient({"status": "error", "http_status": 400})
    assert transient({"status": "error", "error": "network"})
    assert not transient({"status": "error", "error": "network", "prior_attempt": {}})


def test_pairing_requires_same_repeat_and_measured_usage():
    rows = [
        dict(
            case="q",
            repeat=i,
            variant=v,
            status="completed",
            estimated_calls=0,
            required=1,
            passed=True,
            input_tokens=100,
            output_tokens=50,
        )
        for i in range(1, 4)
        for v in VARIANTS
    ]
    rows[0]["status"] = "error"
    rows[4]["estimated_calls"] = 1
    rows[-1]["passed"] = False
    pricing = TokenPricing(input_per_million=1, output_per_million=2)
    usage = paired_usage(rows, pricing)
    assert paired_usage(rows[:6], pricing) == {}
    assert usage["rag"]["correct"] == 1 and usage["task"]["correct"] == 0
    assert all(s["tokens"] == 150 and s["estimated_usd"] == 0.0002 for s in usage.values())


def test_benchmark_annotation_shape():
    data = json.loads(DATASET.read_text(encoding="utf8"))
    cases = [Case.model_validate(c) for c in data["cases"]]
    assert len({c.id for c in cases}) == len(cases) == 30
    assert sum(c.kind == "withheld" for c in cases) == 6
    assert sum(len(c.facts) for c in cases if c.kind != "withheld") == 32


def test_paired_long_context_uses_main_text_only():
    if not (EXAMPLES_DIR / "低智商犯罪.txt").is_file():
        pytest.skip("Full novel is local only")
    _, cases, docs, indexes = fixtures()
    assert len(docs) == 397 and all("番外短篇版" not in d.text for d in docs)
    plans = prepare_plans(cases, docs, indexes)
    assert len(plans) == 90
    for case in cases:
        for v in VARIANTS:
            plan = plans[case.id, v]
            result = audit(case, plan, indexes)
            assert not result["leaked"] and plan.prompt_bytes <= 4200
            assert bool(plan.summary) == (v != "rag")
            assert not any(word in plan.prompt for word in ('"anchor"', '"terms"', '"through"'))
