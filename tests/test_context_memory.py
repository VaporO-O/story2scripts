import json
from threading import Event

import httpx
import pytest

from story2script.character_profiles_ai import AICharacterProfiler
from story2script.context_window import ContextLimit, ContextWindow, bisect_text
from story2script.converter import AIConverter
from story2script.llm_client import LLMClient
from story2script.parser import Chapter, parse_chapters
from story2script.runtime_budget import BudgetExceeded, BudgetLimits, RunBudget
from story2script.story_memory import Part, StoryMemory
from story2script.story_state import extract_global_story_state
from test_ai_converter import NOVEL_CHAPTERS, chapter_response, scene_dict


def client(handler, **overrides):
    return LLMClient(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        load_dotenv=False,
        overrides={
            "AI_BASE_URL": "https://mock.invalid/v1",
            "AI_MODEL": "test",
            "AI_API_KEY": "test",
            "AI_EMBED_MODEL": "",
            "AI_RETRY_BACKOFF_SECONDS": "0",
            **overrides,
        },
    )


def prompt_for(req):
    return json.loads(req.content)["messages"][0]["content"]


def source(prompt):
    return prompt.split("本章片段原文：\n")[1].split("\n（片段数据结束）")[0]


def profiles(*items):
    content = json.dumps({"profiles": items})
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


@pytest.mark.parametrize("wire", ["responses", "chat"])
def test_serialized_request_budget_includes_output_and_envelope(wire):
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return httpx.Response(
            200, json={"output_text": "{}", "choices": [{"message": {"content": "{}"}}]}
        )

    llm = client(handler, AI_WIRE_API=wire, AI_CONTEXT_WINDOW="1024", AI_CONTEXT_MARGIN="32")
    llm.complete_json("短文")
    key = "max_tokens" if wire == "chat" else "max_output_tokens"
    assert seen[0][key] == 256
    with pytest.raises(ContextLimit, match="UTF-8"):
        llm.complete_json("中" * 240)
    assert len(seen) == 1
    with pytest.raises(ValueError, match="AI_CONTEXT_WINDOW"):
        ContextWindow(256, 256, 0)


@pytest.mark.parametrize(
    "code,expected",
    [
        ("context_length_exceeded", ContextLimit),
        ("invalid_parameter", ValueError),
    ],
)
def test_provider_error_classification_and_redaction(code, expected):
    def handler(req):
        return httpx.Response(400, json={"error": {"code": code, "message": "private-passage"}})

    with pytest.raises(ValueError) as exc:
        client(handler).complete_json("test")
    assert type(exc.value) is expected
    assert "private-passage" not in str(exc.value)


def test_profile_batches_preserve_identity_and_reduce_in_order():
    texts = []

    def handler(req):
        prompt = prompt_for(req)
        texts.append(prompt.split("小说原文：\n")[1].split("\n（小说原文数据结束）")[0])
        return profiles(
            {
                "name": "林澈",
                "personality": "敏锐",
                "goal": f"目标{len(texts)}",
                "relationships": ["朋友"],
                "key_change": f"变化{len(texts)}",
            },
            {"name": "虚构人物", "role": "主角"},
        )

    chapters = [Chapter("第一章", "林澈说：“出发。”" * 900), Chapter("第二章", "林澈回到码头。")]
    base = [{"name": "林澈", "appearance_chapters": ["第一章", "第二章"]}]
    result = AICharacterProfiler(llm_client=client(handler)).enrich(chapters, base)
    assert len(texts) > 1
    assert all(len(t) < 6200 for t in texts)
    assert len(result) == 1
    assert result[0]["appearance_chapters"] == base[0]["appearance_chapters"]
    assert result[0]["goal"] == f"目标{len(texts)}"
    assert result[0]["relationships"] == ["朋友"]
    assert result[0]["personality"] == "敏锐"
    assert "变化1" in result[0]["key_change"] and f"变化{len(texts)}" in result[0]["key_change"]


def test_profile_output_limit_splits_roster_and_ignores_other_names():
    batches = []

    def handler(req):
        roster = json.loads(
            next(s for s in prompt_for(req).splitlines() if s.startswith("人物列表（")).split(
                "：", 1
            )[1]
        )
        batches.append([p["name"] for p in roster])
        if len(roster) > 1:
            return httpx.Response(
                200, json={"choices": [{"finish_reason": "length", "message": {"content": "{"}}]}
            )
        return profiles(*[{"name": n, "goal": roster[0]["name"]} for n in ["林澈", "林晚"]])

    base = [{"name": n, "appearance_chapters": ["正文"]} for n in ["林澈", "林晚"]]
    result = AICharacterProfiler(llm_client=client(handler)).enrich(
        parse_chapters("林澈找到林晚。"), base
    )
    assert batches == [["林澈", "林晚"], ["林澈"], ["林晚"]]
    assert [r["goal"] for r in result] == ["林澈", "林晚"]


@pytest.mark.parametrize("failure", ["server", "output", "preflight"])
def test_recovery_preserves_exact_source_order_and_prefix(failure):
    original = "林澈说：“出发。”" + "夜色笼罩了码头。" * 150 + "他看见了终点。"
    accepted = []
    rejected = []

    def handler(req):
        prompt = prompt_for(req)
        if "本章片段原文：" not in prompt:
            return profiles()
        text = source(prompt)
        if failure == "preflight":
            assert len(req.content) <= 6000 - 1000 - 256
        elif len(text) > 700:
            rejected.append(text)
            if failure == "server":
                return httpx.Response(400, json={"error": {"code": "context_length_exceeded"}})
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "{"}, "finish_reason": "length"}]}
            )
        if accepted:
            row = next(s for s in prompt.splitlines() if s.startswith("分层前文记忆："))
            recent = json.loads(row.split("：", 1)[1])["上段末尾"]
            assert recent.endswith(accepted[-1][-20:])
        accepted.append(text)
        return chapter_response([scene_dict(summary=f"分块{len(accepted)}")])

    converter = AIConverter(
        llm_client=client(
            handler,
            AI_MAX_TOKENS="1000",
            AI_CONTEXT_WINDOW="6000" if failure == "preflight" else "32768",
        )
    )
    result = converter.convert([Chapter("第一章", original)])
    assert len(accepted) > 1
    assert "".join(accepted).replace("\n", "") == original
    assert [s.summary for s in result.scenes] == [f"分块{i + 1}" for i in range(len(accepted))]
    assert len(rejected) == int(failure != "preflight")
    assert bisect_text("无标点文本") == ("无标", "点文本")


def test_one_failed_child_keeps_sibling_and_reports_range():
    def handler(req):
        prompt = prompt_for(req)
        if "本章片段原文：" not in prompt:
            return profiles()
        text = source(prompt)
        if "起点" in text and "终点" in text:
            return httpx.Response(413)
        if "终点" in text:
            return httpx.Response(400, json={"error": {"code": "invalid_request"}})
        return chapter_response([scene_dict()])

    converter = AIConverter(llm_client=client(handler))
    result = converter.convert(parse_chapters("林澈说：“起点。”" + "林澈在等。" * 36 + "终点。"))
    assert len(result.scenes) == 1
    assert any("子片段失败" in w and "[" in w and "400" in w for w in converter.last_run_warnings)


def test_worker_budget_stops_before_network():
    llm = client(lambda req: pytest.fail("budget bypass"))
    with RunBudget(BudgetLimits(max_calls=0)).activate(), pytest.raises(BudgetExceeded):
        AIConverter(llm_client=llm).convert(NOVEL_CHAPTERS)


def test_partial_profile_failure_retains_successful_batches():
    calls = []

    def handler(req):
        calls.append(prompt_for(req))
        if len(calls) == 2:
            return httpx.Response(401)
        return profiles({"name": "林澈", "goal": "追查信件"})

    warnings = []
    chapters = [Chapter(str(i), "林澈" + "雨" * 4000) for i in range(3)]
    base = [{"name": "林澈", "appearance_chapters": ["0", "1", "2"]}]
    result = AICharacterProfiler(llm_client=client(handler)).enrich(
        chapters, base, warnings=warnings
    )
    assert len(calls) == 2 and "第 2 批" in warnings[0]
    assert result[0]["goal"] == "追查信件"


def test_profile_input_overflow_resplits_before_sending():
    seen = []

    def handler(req):
        assert len(req.content) <= 5200 - 1024 - 256
        seen.append(prompt_for(req))
        return profiles({"name": "林澈", "personality": "沉着"})

    text = "林澈" + "".join(f"他在门口等了{i}分钟。" for i in range(250))
    llm = client(handler, AI_CONTEXT_WINDOW="5200", AI_MAX_TOKENS="1024")
    base = [{"name": "林澈", "appearance_chapters": ["正文"]}]
    result = AICharacterProfiler(llm_client=llm).enrich(parse_chapters(text), base)
    assert len(seen) > 1 and result[0]["personality"] == "沉着"
    assert (
        "".join(s.split("小说原文：\n正文\n")[1].split("\n（小说原文数据结束）")[0] for s in seen)
        == text
    )


def test_permanent_context_error_is_bounded_and_reports_location():
    requests = []

    def handler(req):
        if "本章片段原文：" not in prompt_for(req):
            return profiles()
        requests.append(req)
        return httpx.Response(400, json={"error": {"code": "context_length_exceeded"}})

    converter = AIConverter(llm_client=client(handler))
    with pytest.raises(ValueError, match="无法继续拆分"):
        converter.convert([Chapter("第一章", "林澈说：“出发。”" + "风" * 120)])
    assert 1 < len(requests) <= 7


def test_responses_limit_is_not_retried_as_transient():
    def handler(req):
        return httpx.Response(
            200,
            json={"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}},
        )

    with pytest.raises(ContextLimit) as err:
        client(handler, AI_WIRE_API="responses").complete_json("测试")
    assert err.value.output


def test_snapshots_are_versioned_and_causal():
    parts = [
        Part(1, 1, "林澈说：“出发。”林晚说：“好。”林澈把钥匙交给林晚。"),
        Part(1, 2, "林晚把地址告诉林澈。林晚来到码头。"),
        Part(1, 3, "林晚把钥匙还给林澈。林晚离开。"),
        Part(2, 1, "林澈把钥匙藏好。"),
        Part(2, 2, "林晚说：“未来秘密。”"),
    ]
    state = extract_global_story_state([Chapter("正文", "".join(p.text for p in parts))])
    memory = StoryMemory(parts, state)
    assert not memory.snapshot(0).facts

    def facts(pos):
        return {(f.subject, f.predicate, f.target): f.value for f in memory.snapshot(pos).facts}

    assert facts(3)["钥匙", "owner", ""] == "林澈"
    assert facts(2)["钥匙", "owner", ""] == "林晚"
    assert facts(2)["林澈", "knows", "地址"] == "true"
    assert facts(2)["林晚", "at", ""] == "码头"
    assert facts(3)["林晚", "available", ""] == "false"
    assert "交给" in memory.snapshot(2).related
    assert "告诉" in memory.snapshot(2).recent
    assert "还给" not in memory.snapshot(2).chapter
    assert "交给" in memory.snapshot(3).book
    assert not memory.snapshot(3).recent
    assert "未来秘密" not in str(memory.snapshot(4))
    edited = StoryMemory([Part(1, 1, "林澈点头。"), *parts[1:]], state)
    assert memory.version != edited.version and not edited.snapshot(1).facts


def test_parallel_conversion_only_uses_visible_evidence():
    second_ready = Event()
    captured = {}

    def handler(req):
        prompt = prompt_for(req)
        if "本章片段原文：" not in prompt:
            return profiles()
        text = source(prompt)
        if "交给" in text:
            assert second_ready.wait(5)
            captured["first"] = prompt
        elif "她打开" in text:
            captured["second"] = prompt
            second_ready.set()
        return chapter_response([scene_dict()])

    rows = [
        "林澈说：“出发。”林晚说：“好。”" + "灯" * 164 + "。林澈把钥匙交给林晚。",
        "她打开了门。" + "风" * 155 + "。",
        "王强说：“未来秘密。”王强来到青云茶馆。",
    ]
    converter = AIConverter(llm_client=client(handler, AI_CHAPTER_CHUNK_CHARS="200"))
    converter.convert([Chapter("第一章", "\n\n".join(rows))])
    assert "交给" in captured["second"] and "owner" in captured["second"]
    assert "她打开" not in captured["first"]
    for prompt in captured.values():
        assert "王强" not in prompt and "青云茶馆" not in prompt and "未来秘密" not in prompt
