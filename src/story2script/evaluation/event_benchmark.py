"""Named, typed event comparison with one-to-one matching and no gold prompt leakage."""

from __future__ import annotations

from collections import Counter
import json

from ..llm_client import LLMClient, loads_json_object
from ..plot_extraction import extract_plot_events
from ..security import DATA_FENCE_NOTICE
from .novel_cases import Label, Strict


class Prediction(Strict):
    event: Label
    quote: str


class Predictions(Strict):
    events: list[Prediction]


DIRECT_PROMPT = """从剧本动作中按先后抽取已经发生的事件。对白、否定、假设、歧义不确定的事件跳过。
人名必须使用人物表中的名字，物品和地点用原文，quote 必须逐字引用当前动作。
只输出 JSON 对象，格式 {"events":[{"event":{"kind":"use_item","actor":"人名","item":"物品"},"quote":"原文"}]}。
无事件输出 {"events":[]}。每条事件都有 actor，其他参数只填相应类型需要的字段。
transfer(actor交出,target接收,item)、use_item(actor,item)、learn(actor获知,source_character告知,secret)、
relationship(actor,target,relationship=ally/enemy/neutral)、move(actor,destination)、exit/return/death/revive(actor)。"""


def predict(script, variant, client):
    names = {p.id: p.name for p in script.characters}
    text = script.scenes[0].elements[0].text
    if variant == "llm":
        prompt = (
            DIRECT_PROMPT
            + "\n"
            + DATA_FENCE_NOTICE
            + "\n"
            + json.dumps({"cast": list(names.values()), "action": text}, ensure_ascii=False)
        )
        answer = LLMClient(client=client, usage_label="Benchmark direct extraction").complete_json(
            prompt, temperature=0, use_cache=False, prompt_id="benchmark.direct_extract"
        )
        return Predictions.model_validate(loads_json_object(answer)).events, [], 0
    ledger = extract_plot_events(script, plot_mode=variant, client=client)
    names.update({entity.id: entity.name for entity in ledger.logic.entities})
    found = []
    for event in ledger.logic.scenes[0].events:
        fields = event.model_dump(include=set(Label.model_fields), exclude_defaults=True)
        for key in ("actor", "target", "source_character", "item", "destination", "secret"):
            if key in fields:
                fields[key] = names[fields[key]]
        found.append(Prediction(event=Label(**fields), quote=event.evidence[0].quote))
    return found, ledger.warnings, len(ledger.unresolved)


def score_events(expected, predictions, text):
    def signature(label):
        return label.model_dump_json(exclude_defaults=True)

    gold = [signature(x) for x in expected]
    actual = [signature(x.event) for x in predictions]
    cited = [signature(x.event) for x in predictions if x.quote.strip() and x.quote in text]
    tp = sum((Counter(gold) & Counter(cited)).values())
    return dict(
        tp=tp,
        fp=len(actual) - tp,
        fn=len(gold) - tp,
        cited=len(cited),
        exact_match=gold == actual == cited,
    )


def ratio(a, b):
    return round(a / b, 5) if b else None


def event_metrics(rows):
    tp, fp, fn, cited = (sum(r[k] for r in rows) for k in ("tp", "fp", "fn", "cited"))
    negative = [r for r in rows if r["tp"] + r["fn"] == 0]
    return dict(
        tp=tp,
        fp=fp,
        fn=fn,
        precision=ratio(tp, tp + fp),
        recall=ratio(tp, tp + fn),
        f1=ratio(2 * tp, 2 * tp + fp + fn),
        citation_rate=ratio(cited, tp + fp),
        negative_false_positive_rate=ratio(sum(r["fp"] > 0 for r in negative), len(negative)),
    )
