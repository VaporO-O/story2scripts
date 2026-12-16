"""Paired, budgeted evaluations of extraction and routing on the same novel."""

from __future__ import annotations

import hashlib
from contextlib import nullcontext
import json
from pathlib import Path
import random
from time import perf_counter

import httpx

from ..agent.runtime import run_task
from ..llm_client import LLMClient
from ..prompt_catalog import current_prompt_versions
from ..runtime_budget import BudgetExceeded, BudgetLimits, RunBudget
from .event_benchmark import DIRECT_PROMPT, event_metrics, predict, ratio, score_events
from .independent_verifier import audit_task
from .novel_cases import DEFAULT_DATASET, build_script, extraction_script, load_cases
from .runner import _evaluation_environment, _git_commit
from .statistics import summarize_values


def add_parser(parsers):
    cmd = parsers.add_parser("benchmark", help="用《低智商犯罪》评测事件抽取与任务路由")
    cmd.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    cmd.add_argument("--novel", type=Path)
    cmd.add_argument("--suite", choices=["all", "events", "routing"], default="all")
    cmd.add_argument("--mode", choices=["demo", "ai"], default="demo")
    cmd.add_argument("--case", action="append", default=[])
    cmd.add_argument("--variants", help="逗号分隔，同一 suite 内的对照组")
    cmd.add_argument("--repeats", type=int, default=1)
    cmd.add_argument("--seed", type=int, default=42)
    cmd.add_argument("--threshold", type=float, default=8.0)
    cmd.add_argument("--max-calls", type=int, default=24, help="每次运行的请求上限")
    cmd.add_argument("--max-tokens", type=int)
    cmd.add_argument("--timeout", type=float)
    cmd.add_argument("--price-per-million", type=float)
    cmd.add_argument("--output", type=Path, default=Path("evals/reports/novel-benchmark"))
    cmd.add_argument("--resume", action="store_true")
    cmd.add_argument("--min-f1", type=float, help="事件 micro-F1 下限")
    cmd.add_argument("--min-route-accuracy", type=float, help="自动编辑路由命中率下限")
    cmd.add_argument("--min-pass-rate", type=float, help="各编辑策略独立验收通过率下限")
    cmd.add_argument("--dry-run", action="store_true", help="仅列出计划，不请求模型")


def plan(data, args):
    if args.repeats < 1 or not 0 < args.threshold <= 10:
        raise ValueError("repeats 必须为正，threshold 须在 (0,10] 内")
    if args.variants and args.suite == "all":
        raise ValueError("选择 variants 时须指定 events 或 routing")
    jobs = []
    rng = random.Random(args.seed)
    selected = set(args.case)
    for suite, cases, variants in [
        ("events", data.events, ["local", "llm", "hybrid"] if args.mode == "ai" else ["local"]),
        ("routing", data.tasks, ["single", "team", "auto"]),
    ]:
        if args.suite not in ("all", suite):
            continue
        arms = (
            list(dict.fromkeys(a.strip() for a in args.variants.split(",")))
            if args.variants
            else variants
        )
        if set(arms) - set(variants):
            raise ValueError(f"{suite}/{args.mode} 仅支持 {variants}")
        for case in cases:
            if selected and case.id not in selected:
                continue
            # Read-only analysis has no comparable single/team editing objective.
            group = "inspect" if suite == "routing" and case.route == "inspect" else suite
            for rep in range(1, args.repeats + 1):
                order = [v for v in arms if group != "inspect" or v == "auto"]
                rng.shuffle(order)
                jobs.extend((group, case, rep, v) for v in order)
    if not jobs or selected - {case.id for _, case, _, _ in jobs}:
        raise ValueError("没有匹配的样本，检查 case、suite 和 variants")
    return jobs


def run_one(job, original, args, limits, client):
    group, case, rep, variant = job
    row = dict(suite=group, case=case.id, repeat=rep, variant=variant, status="error", passed=False)
    meter = RunBudget(limits)
    start = perf_counter()
    draft = original.model_copy(deep=True)
    if group == "events":
        row.update(
            tag=case.tag,
            adapted=any(c.adaptation for c in case.clips),
            tp=0,
            fp=0,
            fn=len(case.expected),
            cited=0,
            exact_match=False,
        )
    else:
        row.update(expected_route=case.route, selected=None, checks={})
    try:
        if group == "events":
            with meter.activate():
                predictions, warnings, unresolved = predict(draft, variant, client)
                meter.check()
            score = score_events(case.expected, predictions, draft.scenes[0].elements[0].text)
            unavailable = any("模型不可用" in w for w in warnings)
            row.update(
                **score,
                passed=score["exact_match"] and not unavailable,
                status="degraded" if unavailable else "completed",
                warnings=warnings,
                unresolved=unresolved,
                predicted=[p.event.model_dump(exclude_defaults=True) for p in predictions],
            )
        else:
            outcome = run_task(
                draft,
                case.goal,
                strategy=variant,
                mode=args.mode,
                client=client,
                threshold=args.threshold,
                budget=meter,
            )
            result = outcome.result
            row.update(
                status=result.status,
                selected=result.routing.selected,
                tools=[s.action.tool for s in result.trace if s.action],
            )
            checks = audit_task(original, outcome.screenplay, case, result.plot)
            row.update(
                checks=checks,
                passed=all(checks.values()) and result.status == "completed",
            )
    except BudgetExceeded:
        row["status"] = "budget_exhausted"
    except (ValueError, RuntimeError, httpx.HTTPError) as exc:
        # Never serialize raw provider messages, input passages or credentials.
        row["status"] = "error"
        row["error_type"] = type(exc).__name__
    usage = meter.report()
    row.update(
        calls=usage.calls,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        tokens=usage.input_tokens + usage.output_tokens,
        estimated_calls=usage.estimated_calls,
        estimated_cost=usage.estimated_cost,
        stopped_by=usage.stopped_by,
        elapsed_ms=round((perf_counter() - start) * 1000, 2),
    )
    return row


def summarize(rows):
    summary = {}
    for suite, variant in sorted({(r["suite"], r["variant"]) for r in rows}):
        batch = [r for r in rows if (r["suite"], r["variant"]) == (suite, variant)]
        n = len(batch)
        successes = sum(r["passed"] for r in batch)
        costs = [r["estimated_cost"] for r in batch]
        cost = sum(costs) if None not in costs else None
        tokens = sum(r["tokens"] for r in batch)
        times = summarize_values([r["elapsed_ms"] for r in batch])
        result = dict(
            runs=n,
            passed=successes,
            pass_rate=ratio(successes, n),
            errors=sum(
                r["status"] in ("failed", "error", "degraded", "budget_exhausted") for r in batch
            ),
            calls=sum(r["calls"] for r in batch),
            tokens=tokens,
            estimated_cost=cost,
            estimated_calls=sum(r["estimated_calls"] for r in batch),
            mean_tokens=ratio(tokens, n),
            tokens_per_success=ratio(tokens, successes),
            cost_per_success=ratio(cost, successes) if cost is not None else None,
            latency_p50_ms=times["p50"],
            latency_p95_ms=times["p95"],
        )
        if suite == "events":
            result.update(event_metrics(batch))
            result["by_tag"] = {
                tag: event_metrics([r for r in batch if r["tag"] == tag])
                for tag in sorted({r["tag"] for r in batch})
            }
        else:
            claimed = [r for r in batch if r["status"] == "completed"]
            result.update(
                claimed=len(claimed),
                contract_pass_rate=ratio(
                    sum(bool(r["checks"]) and all(r["checks"].values()) for r in batch), n
                ),
                false_completion_rate=ratio(sum(not r["passed"] for r in claimed), len(claimed)),
                route_accuracy=ratio(sum(r["selected"] == r["expected_route"] for r in batch), n)
                if variant == "auto"
                else None,
            )
        summary[suite + "/" + variant] = result
    return summary


def write_report(prefix, report):
    prefix.parent.mkdir(parents=True, exist_ok=True)
    temp = prefix.with_name(prefix.name + ".json.tmp")
    temp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(str(prefix) + ".json")
    lines = [
        "# Story2Script · 《低智商犯罪》Benchmark",
        "",
        f"模式 `{report['config']['mode']}` · 已运行 {len(report['rows'])}/{report['planned']} 组。"
        "事件通过要求逐项有引用且顺序正确，路由通过要求声明完成且通过外部验收。空值表示不适用或分母为零。",
        "",
        "| 组别 | 通过/总数 | 运行异常 | P | R | F1 | 路由命中率 | 错报完成率 | 请求数 | Token | Token/成功 | 估算费用/成功 | P50 ms | P95 ms |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, s in report["summary"].items():
        values = [name, f"{s['passed']}/{s['runs']}"] + [
            s.get(key)
            for key in (
                "errors",
                "precision",
                "recall",
                "f1",
                "route_accuracy",
                "false_completion_rate",
                "calls",
                "tokens",
                "tokens_per_success",
                "cost_per_success",
                "latency_p50_ms",
                "latency_p95_ms",
            )
        ]
        lines.append("| " + " | ".join(str(v) if v is not None else "—" for v in values) + " |")
    if report.get("gates"):
        lines.extend(["", "## 回归检查", ""])
        for gate in report["gates"]:
            state = "通过" if gate["passed"] else "未通过"
            lines.append(
                f"- {gate['group']} · {gate['metric']} · 实测 {gate['value']}，下限 {gate['minimum']}，{state}"
            )
    lines.extend(["", "## 未通过的样本", ""])
    for r in report["rows"]:
        if not r["passed"]:
            issues = ", ".join(k for k, v in r.get("checks", {}).items() if not v)
            if r["suite"] == "events":
                issues = (
                    f"误报 {r['fp']}，漏报 {r['fn']}"
                    if r["fp"] or r["fn"]
                    else "检查事件顺序或模型响应"
                )
            detail = r.get("error_type") or r.get("stopped_by") or issues
            lines.append(f"- {r['case']} / {r['variant']} #{r['repeat']} · {r['status']} {detail}")
    Path(str(prefix) + ".md").write_text("\n".join(lines) + "\n", encoding="utf8")


def run_benchmark(args, client):
    data, source = load_cases(args.dataset, args.novel)
    template = build_script(data.scenes, source)
    jobs = plan(data, args)
    limits = BudgetLimits(
        max_calls=args.max_calls,
        max_tokens=args.max_tokens,
        timeout_seconds=args.timeout,
        price_per_million=args.price_per_million,
    )
    required = {
        "min_f1": ("events", None),
        "min_route_accuracy": ("routing", "auto"),
        "min_pass_rate": ("routing", None),
    }
    for key, (suite, arm) in required.items():
        value = getattr(args, key)
        if value is not None and (
            not 0 <= value <= 1
            or not any(g == suite and (not arm or v == arm) for g, _, _, v in jobs)
        ):
            raise ValueError(f"{key} 须在 [0,1]，且须包含对应实验组")
    if args.dry_run:
        print(
            f"{len(jobs)} runs, at most {sum(v != 'local' and g != 'inspect' for g, _, _, v in jobs) * args.max_calls if args.mode == 'ai' else 0} model requests"
        )
        for group, case, rep, variant in jobs:
            print(group, case.id, rep, variant)
        return None
    model = LLMClient(client=client) if args.mode == "ai" else None
    if (
        model
        and any(v != "local" and g != "inspect" for g, _, _, v in jobs)
        and not (model.model and model.api_key and model.base_url)
    ):
        raise ValueError("真实评测需要配置 AI_BASE_URL、AI_MODEL 和 AI_API_KEY")
    config = dict(
        version=data.version,
        sha256=data.sha256,
        commit=_git_commit(),
        mode=args.mode,
        dataset_hash=hashlib.sha256(data.model_dump_json().encode()).hexdigest(),
        model=model.model if model else "demo",
        max_output_tokens=model.max_tokens if model else None,
        concurrency=model.max_concurrency if model else None,
        temperature=model.temperature if model else None,
        endpoint_hash=hashlib.sha256(model.base_url.encode()).hexdigest() if model else None,
        wire_api=model.wire_api if model else None,
        reasoning=model.reasoning_effort if model else None,
        prompts=current_prompt_versions(),
        direct_prompt=hashlib.sha256(DIRECT_PROMPT.encode()).hexdigest(),
        threshold=args.threshold,
        limits=limits.model_dump(),
        seed=args.seed,
        jobs=[[g, c.id, i, v] for g, c, i, v in jobs],
    )
    rows = []
    if args.resume:
        saved = json.loads(Path(str(args.output) + ".json").read_text(encoding="utf8"))
        if saved["config"] != config:
            raise ValueError("实验配置、样本或代码版本已变化，不能续跑")
        rows = saved["rows"]
        if [[r["suite"], r["case"], r["repeat"], r["variant"]] for r in rows] != config["jobs"][
            : len(rows)
        ]:
            raise ValueError("已保存结果与任务顺序不符")
    report = dict(config=config, planned=len(jobs), rows=rows, summary=summarize(rows))
    for job in jobs[len(rows) :]:
        group, case, _, _ = job
        script = extraction_script(case, source) if group == "events" else template
        row = run_one(job, script, args, limits, client)
        rows.append(row)
        report["summary"] = summarize(rows)
        write_report(args.output, report)
        print(
            f"[{len(rows)}/{len(jobs)}] {case.id} {row['variant']} {row['status']} pass={row['passed']}",
            flush=True,
        )
    report["gates"] = []
    for name, summary in report["summary"].items():
        for key, (suite, arm) in required.items():
            threshold = getattr(args, key)
            if (
                threshold is not None
                and name.startswith(suite + "/")
                and (not arm or name.endswith("/" + arm))
            ):
                score = summary[key.removeprefix("min_")]
                report["gates"].append(
                    dict(
                        group=name,
                        metric=key,
                        minimum=threshold,
                        value=score,
                        passed=score is not None and score >= threshold,
                    )
                )
    write_report(args.output, report)
    return report


def benchmark_cli(args):
    try:
        connection = httpx.Client() if args.mode == "ai" and not args.dry_run else nullcontext()
        with _evaluation_environment(args.mode, 0.3, False), connection as client:
            report = run_benchmark(args, client)
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from exc
    if report:
        print(f"Reports: {args.output}.json / .md")
        return int(
            any(s["errors"] for s in report["summary"].values())
            or not all(g["passed"] for g in report["gates"])
        )
    return 0
