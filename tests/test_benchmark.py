import json

import httpx
import pytest

from story2script.evaluation.__main__ import _parser, main
from story2script.evaluation import benchmark
from story2script.evaluation.event_benchmark import Prediction, score_events
from story2script.evaluation.independent_verifier import audit_task
from story2script.evaluation.novel_cases import load_cases, build_script, EXAMPLES_DIR
from story2script.evaluation.runner import _evaluation_environment
from story2script.screenplay import Action
from test_agent_core import configure_ai


def options(path, *options):
    return _parser().parse_args(["benchmark", "--output", str(path), *options])


def test_demo_runs_paired_trials_without_ai_and_gates(tmp_path, monkeypatch):
    path = tmp_path / "demo"
    monkeypatch.setattr(httpx.Client, "post", lambda *a, **k: pytest.fail("network in demo"))
    assert (
        main(
            [
                "benchmark",
                "--novel",
                str(EXAMPLES_DIR / "低智商犯罪(example).txt"),
                "--output",
                str(path),
                "--min-route-accuracy",
                "1",
                "--min-pass-rate",
                "1",
                "--min-f1",
                "0.55",
            ]
        )
        == 0
    )
    report = json.loads(path.with_suffix(".json").read_text(encoding="utf8"))
    assert report["planned"] == len(report["rows"]) == 30
    summary = report["summary"]
    assert summary["events/local"]["fn"] > 0
    assert summary["routing/auto"]["route_accuracy"] == 1
    for variant in ("single", "team", "auto"):
        assert summary["routing/" + variant]["runs"] == 5
        assert summary["routing/" + variant]["calls"] == 0
    assert summary["inspect/auto"]["runs"] == 1
    assert path.with_suffix(".md").is_file()
    assert main(["benchmark", "--output", str(path), "--min-f1", "1", "--resume"]) == 1


def test_no_gold_leaks_and_model_usage_is_repeated(tmp_path, monkeypatch):
    configure_ai(monkeypatch)
    calls = []

    def handler(req):
        prompt = json.loads(req.content)["messages"][0]["content"]
        assert "expected" not in prompt and "pronoun" not in prompt
        data = json.loads(prompt.splitlines()[-1])
        calls.append(data)
        if "current" in data:
            payload = {
                "kind": "transfer",
                "actor": "character-2",
                "target": "character-1",
                "item": "文件袋",
                "quote": "吴主任递给他一个文件袋",
                "antecedents": [0],
                "confidence": 0.9,
            }
        else:
            payload = {
                "event": {
                    "kind": "transfer",
                    "actor": "吴主任",
                    "target": "高栋",
                    "item": "文件袋",
                },
                "quote": "吴主任递给他一个文件袋",
            }
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({"events": [payload]})}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            },
        )

    args = options(
        tmp_path / "model", "--mode", "ai", "--repeats", "2", "--case", "folder", "--max-calls", "1"
    )
    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        _evaluation_environment("ai", 0.3, False),
    ):
        result = benchmark.run_benchmark(args, client)
        assert len(calls) == 4 and len(result["rows"]) == 6
        for variant in ("llm", "hybrid"):
            s = result["summary"]["events/" + variant]
            assert s["f1"] == 1 and s["tokens"] == 60 and s["calls"] == 2
        assert result["summary"]["events/local"]["recall"] == 0
        assert "test-key" not in json.dumps(result)
        args.resume = True
        benchmark.run_benchmark(args, client)
        assert len(calls) == 4
        args.max_calls = 2
        with pytest.raises(ValueError, match="不能续跑"):
            benchmark.run_benchmark(args, client)


def test_error_and_zero_budget_still_count_as_attempts(tmp_path, monkeypatch):
    configure_ai(monkeypatch)
    args = options(tmp_path / "errors", "--mode", "ai", "--case", "folder", "--max-calls", "1")

    def failure(req):
        return httpx.Response(401, json={"error": "secret-response"})

    with httpx.Client(transport=httpx.MockTransport(failure)) as client:
        report = benchmark.run_benchmark(args, client)
        assert "secret-response" not in json.dumps(report)
        for variant in ("llm", "hybrid"):
            s = report["summary"]["events/" + variant]
            assert s["errors"] == s["fn"] == s["calls"] == 1
            assert s["tokens_per_success"] is None
        args.max_calls = 0
        args.case = ["camera", "folder"]
        report = benchmark.run_benchmark(args, client)
        assert not any(r["calls"] for r in report["rows"])
        assert {r["status"] for r in report["rows"] if r["variant"] != "local"} == {
            "budget_exhausted"
        }


def test_event_match_is_ordered_cited_and_one_to_one():
    d, s = load_cases()
    case = next(c for c in d.events if c.id == "chain")
    text = "".join(c.read(s) for c in case.clips)
    a, b = [Prediction(event=label, quote=c.read(s)) for c, label in zip(case.clips, case.expected)]
    assert score_events(case.expected, [a, b], text)["exact_match"]
    assert not score_events(case.expected, [b, a], text)["exact_match"]
    assert score_events(case.expected, [a, a], text)["fp"] == 1
    b.quote = "没有出现的文字"
    result = score_events(case.expected, [a, b], text)
    assert (result["tp"], result["fp"], result["fn"]) == (1, 1, 1)


def test_independent_audit_rejects_wrong_scene_omitted_action_and_fake_finish(
    tmp_path, monkeypatch
):
    d, s = load_cases()
    script = build_script(d.scenes, s)
    task = next(t for t in d.tasks if t.id == "camera")
    candidate = script.model_copy(deep=True)
    candidate.scenes[-1].camera_hints.append("切近景")
    assert all(audit_task(script, candidate, task).values())
    candidate.scenes[0].beat = "误改"
    assert not audit_task(script, candidate, task)["scene-1.protected"]
    candidate.scenes[-1].elements = [Action(type="action", text="空镜")]
    assert not audit_task(script, candidate, task)["scene-3.events"]
    run = benchmark.run_task

    def fake(draft, *args, **kwargs):
        out = run(draft, *args, **kwargs)
        assert out.result.status == "completed"
        out.screenplay.scenes[-1].camera_hints.clear()
        return out

    monkeypatch.setattr(benchmark, "run_task", fake)
    report = benchmark.run_benchmark(options(tmp_path / "audit", "--case", "camera"), None)
    for row in report["summary"].values():
        assert row["false_completion_rate"] == 1 and not row["passed"]


def test_invalid_source_and_invalid_pairs_fail_before_calls(tmp_path):
    bad = tmp_path / "bad.txt"
    bad.write_text("第一章\n\n“无关版本”", encoding="utf8")
    with pytest.raises(ValueError, match="指纹"):
        load_cases(novel=bad)
    for args in [
        ("--case", "missing"),
        ("--variants", "unknown", "--suite", "events"),
        ("--suite", "routing", "--min-f1", "0.1"),
        ("--repeats", "0"),
    ]:
        with pytest.raises(ValueError):
            benchmark.run_benchmark(options(tmp_path / "bad", *args), None)


def test_benchmark_cli_honors_provider_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_TIMEOUT_SECONDS", "137")
    observed = []

    def capture(args, client):
        observed.append(client.timeout.read)

    monkeypatch.setattr(benchmark, "run_benchmark", capture)
    assert main(["benchmark", "--mode", "ai", "--output", str(tmp_path / "demo")]) == 0
    assert observed == [137]


def test_dry_run_needs_no_key_or_output(tmp_path):
    assert main(["benchmark", "--mode", "ai", "--dry-run", "--output", str(tmp_path / "dry")]) == 0
    assert not (tmp_path / "dry.json").exists()
