"""Paired long-context QA on a fingerprinted, locally held novel."""

from __future__ import annotations

import hashlib
import json
import random
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict

from ..llm_client import LLMClient, loads_json_object
from ..parser import parse_chapters
from ..rag import LexicalRetriever, StoryKnowledgeBase, _chapter_chunk_docs
from ..runtime_budget import BudgetLimits, RunBudget
from ..story_qa import GroundedAnswer
from ..task_context import QAPlan, prepare_qa
from .models import TokenPricing
from .novel_cases import DEFAULT_DATASET, load_cases
from .reporting import estimate_cost, write_pair
from .runner import _evaluation_environment


DATASET = DEFAULT_DATASET.with_name("long-context.json")
VARIANTS = ("rag", "layered", "task")
CAPACITY = 4200


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doc: str
    anchor: str
    terms: list[list[str]]


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    kind: Literal["same", "cross", "multi", "withheld"]
    through: str
    question: str
    facts: list[Fact]


def fixtures(novel=None):
    data = json.loads(DATASET.read_text(encoding="utf8"))
    _, source = load_cases(DEFAULT_DATASET.with_name("events-100.json"), novel)
    if hashlib.sha256(source.encode()).hexdigest() != data["source_sha256"]:
        raise ValueError("长上下文题集与原文版本不符")
    main, marker, _ = source.partition("\n" + data["end_marker"] + "\n")
    if not marker:
        raise ValueError("缺少正篇与番外短篇的分界")
    chapters = parse_chapters("第一章\n\n" + main.rstrip())
    docs = _chapter_chunk_docs(chapters, data["chunk_chars"])
    indexes = {d.doc_id: i for i, d in enumerate(docs)}
    cases = [Case.model_validate(c) for c in data["cases"]]
    if len({c.id for c in cases}) != len(cases):
        raise ValueError("重复的题号")
    for case in cases:
        cut = indexes[case.through]
        if len(case.facts) != (2 if case.kind == "multi" else 1):
            raise ValueError(case.id)
        for f in case.facts:
            doc = docs[indexes[f.doc]]
            if not f.anchor or f.anchor not in doc.text or not f.terms:
                raise ValueError(f"{case.id} 的证据位置不符")
            if (indexes[f.doc] > cut) != (case.kind == "withheld"):
                raise ValueError(f"{case.id} 的截止位置不符")
            if case.kind == "withheld" and any(f.anchor in d.text for d in docs[: cut + 1]):
                raise ValueError("截止前已出现禁用证据")
            if case.kind == "same" and not (
                indexes[f.doc] < cut and doc.chapter_index == docs[cut].chapter_index
            ):
                raise ValueError(case.id)
            if case.kind == "cross" and doc.chapter_index >= docs[cut].chapter_index:
                raise ValueError(case.id)
    return data, cases, docs, indexes


def prepare_plans(cases, docs, indexes):
    # Fit IDF on the prefix, before ranking. The answer key is not a retrieval input.
    plans = {}
    for case in cases:
        visible = docs[: indexes[case.through] + 1]
        lexical = LexicalRetriever()
        lexical.index([d.text for d in visible])
        kb = StoryKnowledgeBase(visible, lexical)
        hits = kb.search(case.question, top_k=20, kinds=("chunk",))
        for variant in VARIANTS:
            plans[case.id, variant] = prepare_qa(
                case.question, visible, hits, variant=variant, top_k=5, capacity=CAPACITY
            )
        if len({plans[case.id, v].prompt for v in VARIANTS}) != len(VARIANTS):
            raise ValueError(f"{case.id} 的对照输入重复")
    return plans


def audit(case: Case, plan: QAPlan, indexes):
    hits = {h["doc_id"]: h["snippet"] for h in plan.hits}
    hidden = case.kind == "withheld"
    leaked = any(indexes[key] > indexes[case.through] for key in hits)
    if hidden:
        leaked |= any(f.anchor in plan.prompt for f in case.facts)
    return dict(
        case=case.id,
        kind=case.kind,
        through=case.through,
        docs=list(hits),
        recalled=0 if hidden else sum(f.anchor in hits.get(f.doc, "") for f in case.facts),
        required=0 if hidden else len(case.facts),
        leaked=leaked,
        initial_bytes=plan.initial_bytes,
        prompt_bytes=plan.prompt_bytes,
        dropped=plan.dropped,
    )


def verify(case: Case, plan: QAPlan, answer: GroundedAnswer):
    hits = {h["doc_id"]: h["snippet"] for h in plan.hits}
    literal = bool(answer.citations) and all(
        c.quote.strip() and c.quote in hits.get(c.doc_id, "") for c in answer.citations
    )

    def matches(text, fact):
        return all(any(word in text for word in group) for group in fact.terms)

    correct = all(matches(answer.answer, f) for f in case.facts)
    supported = literal and all(
        any(c.doc_id == f.doc and matches(c.quote, f) for c in answer.citations) for f in case.facts
    )
    if case.kind == "withheld":
        passed = answer.abstained and not answer.citations and not correct
    else:
        passed = not answer.abstained and correct and supported
    return dict(
        passed=passed,
        abstained=answer.abstained,
        terms_matched=correct,
        supported=supported,
        cited=[c.doc_id for c in answer.citations],
        answer=answer.answer[:200],
    )


def evaluate(case, variant, rep, plan, indexes, llm):
    row = dict(**audit(case, plan, indexes), variant=variant, repeat=rep)
    if row["leaked"]:
        raise ValueError("检测到未来证据，已阻止发送")
    if not llm:
        return dict(
            **row, status="offline", calls=0, input_tokens=0, output_tokens=0, estimated_calls=0
        )
    start = time.monotonic()
    meter = RunBudget(BudgetLimits(max_calls=1))
    row.update(status="error", passed=False)
    try:
        with meter.activate():
            content = llm.complete_json(
                plan.prompt, temperature=0, use_cache=False, prompt_id="rag.answer"
            )
        answer = GroundedAnswer.model_validate(loads_json_object(content))
        row.update(verify(case, plan, answer), status="completed")
    except (ValueError, RuntimeError, httpx.HTTPError) as exc:
        row.update(
            error=getattr(exc, "error_kind", type(exc).__name__),
            http_status=getattr(exc, "status_code", None),
        )
    usage = meter.report()
    return dict(
        **row,
        elapsed_ms=round((time.monotonic() - start) * 1000, 1),
        calls=usage.calls,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        estimated_calls=usage.estimated_calls,
    )


def summarize(rows):
    result = {}
    for v in VARIANTS:
        group = [r for r in rows if r["variant"] == v]
        if not group:
            continue

        def total(k):
            return sum(r.get(k, 0) for r in group)

        def fraction(a, b):
            return round(a / b, 5) if b else None

        counted = [r for r in group if r["status"] != "offline"]
        gold = [r for r in counted if r["required"]]
        hidden = [r for r in counted if not r["required"]]
        reduced = [r for r in group if r["initial_bytes"] > CAPACITY]
        measured = [r for r in counted if r["status"] == "completed" and not r["estimated_calls"]]
        result[v] = dict(
            runs=len(group),
            errors=total_errors(group),
            recall=fraction(total("recalled"), total("required")),
            recalled=total("recalled"),
            required=total("required"),
            qa=fraction(sum(r["passed"] for r in gold), len(gold)),
            correct=sum(r["passed"] for r in gold),
            positive=len(gold),
            by_kind={
                k: [
                    sum(r["passed"] for r in counted if r["kind"] == k),
                    sum(r["kind"] == k for r in counted),
                ]
                for k in ("same", "cross", "multi", "withheld")
            },
            abstention=fraction(sum(r["passed"] for r in hidden), len(hidden)),
            leaks=total("leaked"),
            overflow=len(reduced),
            recovered=sum(r["prompt_bytes"] <= CAPACITY for r in reduced),
            bytes=total("prompt_bytes"),
            calls=total("calls"),
            estimated_calls=total("estimated_calls"),
            input=total("input_tokens"),
            output=total("output_tokens"),
            tokens=total("input_tokens") + total("output_tokens"),
            measured_input=sum(r["input_tokens"] for r in measured),
            measured_output=sum(r["output_tokens"] for r in measured),
            attempts=sum(r["calls"] + r.get("prior_attempt", {}).get("calls", 0) for r in group),
            reused=sum("reused_from" in r for r in group),
        )
    return result


def total_errors(rows):
    return sum(r["status"] == "error" for r in rows)


def transient(row):
    return (
        row["status"] == "error"
        and "prior_attempt" not in row
        and (
            row.get("error") in ("network", "timeout")
            or row.get("http_status") in (408, 425, 429, 500, 502, 503, 504)
        )
    )


def paired_usage(rows, pricing: TokenPricing | None = None):
    groups = {}
    for r in rows:
        if r["status"] == "completed" and not r["estimated_calls"]:
            groups.setdefault((r["case"], r["repeat"]), {})[r["variant"]] = r
    paired = [g for g in groups.values() if all(v in g for v in VARIANTS)]
    if not paired:
        return {}
    result = {}
    for v in VARIANTS:
        inputs = sum(g[v]["input_tokens"] for g in paired)
        outputs = sum(g[v]["output_tokens"] for g in paired)
        positive = [g[v] for g in paired if g[v]["required"]]
        cost = estimate_cost(inputs, outputs, pricing)
        result[v] = dict(
            runs=len(paired),
            correct=sum(r["passed"] for r in positive),
            positive=len(positive),
            input=inputs,
            output=outputs,
            tokens=inputs + outputs,
            estimated_usd=cost,
        )
    return result


def save(prefix, config, rows, pricing: TokenPricing | None = None):
    summary = summarize(rows)
    paired = paired_usage(rows, pricing)

    def pct(v):
        return f"{v:.1%}" if v is not None else "—"

    lines = [
        "# 《低智商犯罪》长上下文对照",
        "",
        f"模型 {config['model']} · {len(rows)}/{config['planned']} 组 · 每题固定最多 5 条证据，提示词上限 {CAPACITY} UTF-8 字节。",
        "",
        "| 策略 | 关键事实召回 | 带证据回答通过率 | 同章 | 跨章 | 双证据 | 提前提问正确拒答 | 后文泄漏 | 预算压缩成功/触发 | 输入 Token | 输出 Token | 总 Token | 请求异常 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for variant, s in summary.items():
        parts = [variant, pct(s["recall"]), pct(s["qa"])]
        parts += [f"{a}/{b}" if b else "—" for a, b in s["by_kind"].values()]
        parts += [
            s["leaks"],
            f"{s['recovered']}/{s['overflow']}",
            s["measured_input"],
            s["measured_output"],
            s["measured_input"] + s["measured_output"],
            s["errors"],
        ]
        lines.append("| " + " | ".join(map(str, parts)) + " |")
    lines += [
        "",
        "rag 使用分块词法检索，layered 在此基础上添加分层提要，task 再按问题选择互补证据并裁剪为连续原文。",
        "关键事实按标准来源中的锚点是否完整入选统计。回答需命中预设答案词组，且每项事实有来自指定片段的逐字引文支持。提前提问单独评估拒答。错误和无效格式计为未通过。",
        "预算压缩指在发送前将提示词缩到固定字节上限。未触发时显示 0/0。该指标不代表服务商超限后的恢复能力。",
        "表中 Token 只统计成功返回用量的有效响应。错误或缺少用量的请求另存于 JSON，重试前的记录保存在 prior_attempt。",
        "固定原文切片 600 字符，按截止位置重建可见索引，模型只收到入选原文和可见提要。仅用于单部小说回归，词组匹配不能验证全部语义。",
    ]
    if paired:
        lines += [
            "",
            "## 同题成本",
            "",
            "只比较同一题、同一轮的三组都成功且有实测用量的记录。保留拒答题的用量，通过率只统计可回答题。上表仍把异常计为失败。",
            "",
            "| 策略 | 配对题次 | 回答通过 | 输入 Token | 输出 Token | 合计 Token | 估算费用 USD |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for v, p in paired.items():
            cost = f"{p['estimated_usd']:.6f}" if pricing else "—"
            lines.append(
                f"| {v} | {p['runs']} | {p['correct']}/{p['positive']} | {p['input']} | "
                f"{p['output']} | {p['tokens']} | {cost} |"
            )
        if pricing:
            lines += [
                "",
                f"按每百万 Token 输入 {pricing.input_per_million:g}、输出 {pricing.output_per_million:g} 美元估算，未计缓存折扣、失败请求和额外重试。复用记录按原用量计算，费用仅供比较。",
            ]
        reused = sum(s["reused"] for s in summary.values())
        if reused:
            lines += ["", f"本报告包含 {reused} 组经题目、标注及提示词比对后复用的结果。"]
    failures = [r for r in rows if r.get("passed") is False]
    if failures:
        lines += [
            "",
            "## 未通过明细",
            "",
            "| 题号 | 轮次 | 策略 | 召回 | 诊断 |",
            "|---|---:|---|---:|---|",
        ]
        for r in sorted(failures, key=lambda r: (r["case"], r["repeat"], r["variant"])):
            if r["status"] == "error":
                reason = f"HTTP {r['http_status']}" if r.get("http_status") else r["error"]
            elif not r["required"]:
                reason = "未正确拒答"
            elif r["abstained"]:
                reason = "拒答"
            else:
                reason = "未命中答案词组" if not r["terms_matched"] else "引文未通过"
            lines.append(
                f"| {r['case']} | {r['repeat']} | {r['variant']} | "
                f"{r['recalled']}/{r['required']} | {reason} |"
            )
    report = dict(
        config=config,
        summary=summary,
        paired=paired,
        rows=rows,
        pricing=pricing.model_dump() if pricing else None,
    )
    write_pair(prefix.with_suffix(".json"), report, "\n".join(lines))


def run(args):
    pricing = None
    if args.input_cost_per_million is not None or args.output_cost_per_million is not None:
        pricing = TokenPricing(
            input_per_million=args.input_cost_per_million,
            output_per_million=args.output_cost_per_million,
        )
    data, cases, docs, indexes = fixtures(args.novel)
    if args.repeats < 1:
        raise ValueError("repeats 必须为正")
    jobs = [(c, v, i) for i in range(1, args.repeats + 1) for c in cases for v in VARIANTS]
    random.Random(42).shuffle(jobs)
    print(f"{len(cases)} cases, {len(docs)} chunks, {len(jobs)} runs")
    if args.dry_run:
        return 0
    prefix = args.output
    prefix.parent.mkdir(parents=True, exist_ok=True)
    path = prefix.with_suffix(".json")
    if path.exists() and not args.resume:
        raise ValueError("结果已存在，请用 --resume 或更换输出路径")
    plans = prepare_plans(cases, docs, indexes)
    signature = hashlib.sha256(
        json.dumps(
            [[c.id, v, i, plans[c.id, v].prompt] for c, v, i in jobs], ensure_ascii=False
        ).encode()
    ).hexdigest()
    with _evaluation_environment(args.mode, 0, False), httpx.Client() as transport:
        llm = LLMClient(client=transport) if args.mode == "ai" else None
        if llm:
            llm._ensure_configured()
            transport.timeout = llm.timeout_seconds
        config = dict(
            version=data["version"],
            dataset=hashlib.sha256(DATASET.read_bytes()).hexdigest(),
            source=data["source_sha256"],
            planned=len(jobs),
            mode=args.mode,
            plan_hash=signature,
            model=llm.model if llm else "offline",
            repeats=args.repeats,
            provider=hashlib.sha256(llm.base_url.encode()).hexdigest() if llm else "",
            wire_api=llm.wire_api if llm else "",
            reasoning=llm.reasoning_effort if llm else "",
            limits=vars(llm.context_window) if llm else {},
        )
        saved = {}
        if path.exists():
            report = json.loads(path.read_text(encoding="utf8"))
            if report["config"] != config:
                raise ValueError("题目、提示词或模型配置不一致")
            if pricing is None and report.get("pricing"):
                pricing = TokenPricing.model_validate(report["pricing"])
            saved = {(r["case"], r["variant"], r["repeat"]): r for r in report["rows"]}
        if args.workers < 1 or (args.retry_transient and not args.resume):
            raise ValueError("并发数需为正，补跑临时故障需要 --resume")
        retry = {k for k, row in saved.items() if args.retry_transient and transient(row)}
        finished = saved.keys() - retry
        remaining = [j for j in jobs if (j[0].id, j[1], j[2]) not in finished]
        workers = min(args.workers, llm.max_concurrency) if llm else 1
        rows = list(saved.values())
        errors = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            queue = iter(remaining)
            active = set()
            while True:
                while len(active) < workers and errors < 4:
                    job = next(queue, None)
                    if job is None:
                        break
                    c, v, i = job
                    active.add(pool.submit(evaluate, c, v, i, plans[c.id, v], indexes, llm))
                if not active:
                    break
                f = next(as_completed(active))
                active.remove(f)
                row = f.result()
                key = (row["case"], row["variant"], row["repeat"])
                if key in retry:
                    row["prior_attempt"] = saved[key]
                    rows.remove(saved[key])
                errors += int(row["status"] == "error")
                rows.append(row)
                save(prefix, config, rows, pricing)
                if len(rows) % 10 == 0 or row["status"] == "error":
                    print(len(rows), row["status"], row.get("error", ""), flush=True)
        save(prefix, config, rows, pricing)
        print(json.dumps(summarize(rows), ensure_ascii=False))
        return int(bool(total_errors(rows)) or len(rows) != len(jobs))
