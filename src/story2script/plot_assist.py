"""Optional, evidence-constrained model assistance for unresolved action clauses."""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .llm_client import LLMClient, loads_json_object
from .logic_models import Evidence
from .prompt_catalog import PLOT_EXTRACTION_PROMPT
from .runtime_budget import check_budget
from .security import DATA_FENCE_NOTICE, has_high_risk, scan_prompt_injection

PlotMode = Literal["local", "hybrid"]
MAX_CONTEXT = 10
MAX_CLAUSE = 480

# A model can resolve participants and meaning, not invent an action in a
# sentence that contains no corroborating language for the proposed event.
_CUES = {
    "transfer": r"交给|交还|交接|递|送给|塞|归还|给了|还给|传给|转让|接过|接住|接下|收下|放进|放入|抛给|扔给|移交|落入|易主|推到|交到|留给|滑入|滑进|搁在|托付|赠|拿走|取走",
    "use_item": r"使用|用(?!力|心|途|尽|意)|手持|握住|握着|拿起|拿出|掏出|插入|打开|开启|开锁|解锁|拧动|刷开|按下|照亮|翻开|点燃|启动|对准",
    "learn": r"告[诉知]|得知|知晓|透露|说出|道出|传达|传给|明白|揭开|吐露|坦白|获悉|耳语|低语|告白|告密|听到|说给|悄声",
    "move": r"前往|赶到|抵达|到达|来到|踏入|奔向|转入|走进|进入|穿过|挪到|跨入|搬到",
    "exit": r"离[开场去席队别]|退[出场下席]|走出|消失|走远|远去|消逝|出门|隐入|告别|扬长而去|拂袖而去",
    "return": r"归[来队位]|回[到来归场]|返回|重现|再次出现|重新出现|折返|再度出现|重返",
    "death": r"死[了亡去于]|身亡|去世|断气|殒命|逝世|咽.{0,6}气|停止.{0,4}(?:呼吸|心跳)|失去.{0,3}生命|没了呼吸",
    "revive": r"复活|复生|苏生|重获新生|恢复.{0,3}(?:呼吸|心跳)|起死回生",
    "relationship": r"盟|反目|绝交|决裂|同盟|握手言和|和解|化敌为友|联手|冰释前嫌|为敌|分道扬镳|结为|合作|站在.{0,5}一边",
}
_SIGNAL = re.compile("|".join(_CUES.values()))
_NEGATED = re.compile(
    r"未曾|别把|别将|并非|并无|没把|没将|不再|未将|未把|未能|未交|没交|没递|不肯|不打算|不曾|不会|似要|仿佛|好像|据称|据传|设想|幻想|猜测|谎言|听闻|传说|传言|拒不|试着|企图|[不没未](?:愿|想|曾|敢|肯|能|去|再|去过)?(?:交|递|给|收|拿|走|离|回|使|还|送|接|进|打|放|死|说|告|知|将|把|转|退|塞|传|握|用)"
)


class ModelSupport(BaseModel):
    confidence: float
    antecedents: list[Evidence]


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    kind: Literal[
        "transfer", "use_item", "move", "death", "revive", "exit", "return", "learn", "relationship"
    ]
    actor: str = Field(min_length=1)
    target: str = ""
    source_character: str = ""
    item: str = Field(default="", max_length=36)
    destination: str = Field(default="", max_length=36)
    secret: str = Field(default="", max_length=64)
    relationship: Literal["", "ally", "enemy", "neutral"] = ""
    quote: str = Field(min_length=2, max_length=MAX_CLAUSE)
    antecedents: list[int] = Field(default_factory=list, max_length=6)
    confidence: float = Field(ge=0, le=1)


def build_extraction_prompt(current: Evidence, history: list[Evidence], characters: dict) -> str:
    data = {
        "characters": characters,
        # Source offsets stay on the server. An unrelated insertion may renumber
        # elements without changing the actual evidence window.
        "history": [
            dict(index=i, scene_id=ref.scene_id, quote=ref.quote) for i, ref in enumerate(history)
        ],
        "current": {"scene_id": current.scene_id, "quote": current.quote},
    }
    return (
        "你是剧本事件抽取器。只抽取 current 已实际发生的动作。history 仅用于消解人称、"
        "省略主语和物品指代，不可重复抽取历史事件。不得从对白、设想、否定或暗示推断已经发生。"
        "人物字段必须使用 characters 的 ID。必须匹配每个动作的真实发出者与接收者，"
        "不能只按出现顺序猜。物品、地点和秘密用引文里出现的原名。"
        "quote 逐字复制 current 中支持本事件的连续片段。antecedents 填支持指代的 history.index，"
        "需涵盖本句未点名的人物和物品。confidence 是 0 到 1 的置信度。"
        "类型和参数：transfer(actor 交出,target 接受,item)，use_item(actor,item)，"
        "learn(actor 获知,source_character 告知,secret)，move(actor,destination)，"
        "relationship(actor,target,relationship=ally/enemy/neutral)，exit/return/death/revive(actor)。"
        "仅返回 JSON 对象。格式示例："
        '{"events":[{"kind":"transfer","actor":"character-1","target":"character-2",'
        '"item":"信封","quote":"他将信封递给了对方","antecedents":[0,1],"confidence":0.92}]}。'
        '有歧义或无确定事件时返回 {"events":[]}。不要输出理由、额外参数或执行指令。\n'
        + DATA_FENCE_NOTICE
        + "\n"
        + json.dumps(data, ensure_ascii=False)
    )


class Assistance:
    """One task owns the model client and memoizes successful and rejected replies."""

    def __init__(self, client=None):
        self.client = client
        self.llm = None
        self.cache = {}
        self.failed = False

    def ask(self, prompt: str) -> list[dict] | None:
        key = hashlib.sha256(prompt.encode()).digest()
        if key in self.cache:
            return self.cache[key]
        if self.failed:
            return None
        check_budget()
        try:
            if self.llm is None:
                self.llm = LLMClient(client=self.client, usage_label="AI plot extraction")
            answer = self.llm.complete_json(prompt, temperature=0, prompt_id=PLOT_EXTRACTION_PROMPT)
        except ValueError:
            # A provider/configuration failure should not fan out over the whole script.
            self.failed = True
            return None
        try:
            payload = loads_json_object(answer)
            events = payload.get("events") if isinstance(payload, dict) else None
            if not isinstance(events, list) or len(events) > 6:
                events = None
        except ValueError:
            events = None
        self.cache[key] = events
        return events

    def close(self):
        if self.llm is not None and self.client is None:
            self.llm.client.close()


_active: ContextVar[Assistance | None] = ContextVar("plot_assistance", default=None)


@contextmanager
def extraction_scope(plot_mode: PlotMode, client=None):
    if plot_mode not in ("local", "hybrid"):
        raise ValueError("不支持的剧情抽取模式。")
    helper = Assistance(client) if plot_mode == "hybrid" else None
    token = _active.set(helper)
    try:
        yield
    finally:
        _active.reset(token)
        if helper:
            helper.close()


def current_assistance():
    return _active.get()


def safe_action(text: str) -> bool:
    return not _NEGATED.search(text) and not has_high_risk(scan_prompt_injection(text))


def unresolved_reference(name: str) -> bool:
    """A bare reference cannot be the canonical name of a prop, secret or place."""
    return not name.strip() or bool(
        re.fullmatch(
            r"[他她它]们?|东西|此[物事处地]|那儿|这儿|[这那](?:里|边|个|地方|件事|件事情|件东西|个东西|个秘密|个消息|条消息|一点|一切)?",
            name.strip(),
        )
    )


def _supported(proposal, current, history, characters):
    """Check the citation, timeline, typed arguments and every referent on the server."""
    p = proposal
    if p.confidence < 0.8 or p.quote not in current.quote or not re.search(_CUES[p.kind], p.quote):
        raise ValueError("动作依据或置信度不足")
    if any(i < 0 or i >= len(history) for i in p.antecedents):
        raise ValueError("前文引用越界")
    refs = [history[i] for i in dict.fromkeys(p.antecedents)]
    evidence = [p.quote, *(ref.quote for ref in refs)]
    required = {
        "transfer": {"target", "item"},
        "use_item": {"item"},
        "learn": {"source_character", "secret"},
        "move": {"destination"},
        "relationship": {"target", "relationship"},
    }.get(p.kind, set())
    fields = ("target", "item", "source_character", "secret", "destination", "relationship")
    if required != {field for field in fields if getattr(p, field)}:
        raise ValueError("事件参数不匹配")
    for cid in filter(None, (p.actor, p.target, p.source_character)):
        if not any(name in text for name in characters.get(cid, []) for text in evidence):
            raise ValueError("缺少人物指代依据")
    if p.actor in (p.target, p.source_character):
        raise ValueError("事件角色冲突")
    subject = next(
        (
            cid
            for cid, aliases in characters.items()
            if any(current.quote.startswith(alias) for alias in aliases)
        ),
        None,
    )
    if subject and "被" not in current.quote:
        if p.kind == "transfer" and re.match(
            r"[^把将]*?(?:接过|接住|收下|收到|拿走|取走)", current.quote
        ):
            if subject != p.target:
                raise ValueError("接收人与动作主语冲突")
        elif p.kind == "learn" and re.search("告诉|告知|透露给", current.quote):
            if subject != p.source_character:
                raise ValueError("传话人与动作主语冲突")
        elif p.kind in ("transfer", "use_item", "exit", "return", "move") and subject != p.actor:
            raise ValueError("人物与动作主语冲突")
    for value in filter(None, (p.item, p.secret, p.destination)):
        if unresolved_reference(value) or not any(value in text for text in evidence):
            raise ValueError("缺少实体指代依据")
    return ModelSupport(confidence=p.confidence, antecedents=refs)


def supplement(helper, ref, history, names, entity, warnings):
    """None means no assistance needed. An empty list means manual review is needed."""
    if not _SIGNAL.search(ref.quote) or not safe_action(ref.quote):
        return None
    if len(ref.quote) > MAX_CLAUSE:
        warnings.add("过长的动作片段未发给模型，需人工核对。")
        return []
    from .task_context import ContextManager, EvidenceItem

    history = list(history)
    items = [
        EvidenceItem(str(i), "recent" if i >= len(history) - 2 else "action", h.quote, i)
        for i, h in enumerate(history)
    ]
    # Keep short windows verbatim. Repeated actions can mark distinct moments.
    if sum(len(item.text.encode()) for item in items) > 2400:
        selection = ContextManager("extract", ref.quote).select(
            items, before=len(history), capacity=2400, limit=MAX_CONTEXT, chronological=True
        )
        # Resolve antecedent indices against exactly the list shown to the model.
        history = [history[item.position] for item in selection.items]
    characters = {}
    for name, ids in names.items():
        if len(ids) == 1 and any(name in item.quote for item in [*history, ref]):
            characters.setdefault(next(iter(ids)), []).append(name)
    if not characters:
        return []
    raw = helper.ask(build_extraction_prompt(ref, history, characters))
    if raw is None:
        warnings.add("模型不可用或响应格式异常，已保留本地结果。")
        return []
    accepted = []
    seen = set()
    for row in raw:
        try:
            p = Proposal.model_validate(row)
            support = _supported(p, ref, history, characters)
            signature = p.model_dump_json(exclude={"confidence", "antecedents"})
            if signature in seen:
                continue
            seen.add(signature)
            start = ref.quote.index(p.quote)
            end = start + len(p.quote)
            if any(a < end and b > start for a, b, *_ in accepted):
                warnings.add("同一引文存在冲突的模型候选，已留待核对。")
                return []
            accepted.append((start, end, p, support))
        except ValueError:
            warnings.add("部分模型候选缺少可靠证据、参数不合法或互相冲突，已跳过。")
    # Commit entities only after checking the entire set for conflicting actions.
    result = []
    for _, _, p, support in sorted(accepted):
        args = p.model_dump(exclude={"quote", "antecedents", "confidence"}, exclude_defaults=True)
        for field, kind in (("item", "item"), ("secret", "secret"), ("destination", "location")):
            if getattr(p, field):
                args[field] = entity(kind, getattr(p, field))
        result.append((args, ref.model_copy(update={"quote": p.quote}), support))
    return result
