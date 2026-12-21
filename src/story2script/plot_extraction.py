"""Extract cited events from screenplay action lines, without changing the draft."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict, deque
from typing import Literal

from pydantic import BaseModel, Field

from .logic_engine import effect_facts, fact
from .logic_models import (
    ElementCoverage,
    Entity,
    Event,
    Evidence,
    InitialFact,
    SceneLogic,
    StoryLogic,
)
from .plot_assist import (
    MAX_CLAUSE,
    MAX_CONTEXT,
    ModelSupport,
    PlotMode,
    current_assistance,
    extraction_scope,
    safe_action,
    supplement,
    unresolved_reference,
)
from .screenplay import Scene, Screenplay


class Extraction(BaseModel):
    source: Literal["provided", "local", "hybrid"]
    logic: StoryLogic
    unresolved: list[Evidence] = Field(default_factory=list)
    model_support: dict[str, ModelSupport] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)

    @property
    def count(self) -> int:
        return sum(len(scene.events) for scene in self.logic.scenes)


# Match actions, not what a speaker says happened or hopes will happen.
_UNCERTAIN = re.compile(
    r"假如|如果|假设|倘若|要是|除非|一旦|只要|是否|可能|也许|或许|似乎|差点|险些|"
    r"原本|曾经|打算|试图|准备|计划|决定|想要|即将|将要|正要|希望|梦见|想象|"
    r"听说|据说|传闻|声称|谎称|假装|以为|回忆|否认|拒绝|没有|并未|尚未|没能|未能|不曾|不会|不要|"
    r"故意不|不肯|不愿|未曾|并不|万一|或将|扬言|要求|嘱咐|命令|阻止|劝说|看见|看到|看着|目睹|听见"
)
_HINT = re.compile(
    r"交给|交还|递给|转交|还给|送给|接过|塞给|使用|离开|离场|退场|回归|返回|"
    r"死去|死了|死亡|去世|身亡|复活|回来|结盟|反目|告诉|告知|得知|透露|抵达|来到|进入"
)
_PREFIX = re.compile(
    r"^(?:随后|接着|然后|此时|这时|紧接着|终于|突然|又|再|转身|立刻|缓缓|悄悄|亲手|便|则)*"
)
_GIVE = r"(?:交还给|归还给|转交给|交给|递给|送给|塞给|还给|传给|留给|递还给)了?"
_VERBS = {
    "death": r"(?:当场|不幸|因伤)?(?:死去|死亡|身亡|去世|断气|咽下最后一口气|倒地身亡|死了)了?",
    "revive": r"(?:复活|死而复生|起死回生)了?",
    "exit": r"(?:离开|离场|退场|退出|走出|离去|离席)了?",
    "return": r"(?:回归|返回|回来|重返|回到|重新出现|重新入场|再度出现)了?",
    "move": r"(?:来到|抵达|到达|进入|走进|赶到|搬到)了?",
}
_RELATIONSHIPS = {
    "结盟": "ally",
    "成为盟友": "ally",
    "反目": "enemy",
    "成为敌人": "enemy",
    "和解": "neutral",
}


def _clean_object(text: str) -> str:
    return re.sub(
        r"^(?:拿起|拿出|掏出|自己|手中|手里|怀中|口袋里|随身携带|刚才|刚收到|刚拿到|那把|这把|"
        r"这张|那张|这个|那个|这封|那封|一[把张封个支本枚块份串]|的)+",
        "",
        text,
    ).strip(" 《》")


class ActionReader:
    """Shared action grammar. Source indexing always uses the local reader."""

    def __init__(self, characters, profiles=(), helper=None):
        self.entities = {c.id: Entity(id=c.id, kind="character", name=c.name) for c in characters}
        names = defaultdict(set)
        for c in characters:
            names[c.name].add(c.id)
        for person in profiles:
            for alias in person.aliases:
                if alias.strip():
                    names[alias.strip()].add(person.id)
        self.names = names
        # Match the longest name before resolving ambiguity, including aliases.
        self.person = re.compile(
            "|".join(map(re.escape, sorted(names, key=len, reverse=True))) or r"(?!)"
        )
        self.known_items = set()
        self.active_actors = set()
        self.unresolved = []
        self.helper = helper
        self.history = deque(maxlen=MAX_CONTEXT)
        self.model_support = {}
        self.warnings = set()

    def person_at_start(self, text):
        match = self.person.match(text)
        if not match or len(self.names[match[0]]) != 1:
            return "", text
        return next(iter(self.names[match[0]])), _PREFIX.sub("", text[match.end() :].strip())

    def entity(self, kind, name):
        digest = hashlib.sha256(name.encode()).hexdigest()[:16]
        key = f"auto-{kind}-{digest}"
        while key in self.entities and self.entities[key].kind != kind:
            key += "-"
        self.entities[key] = Entity(id=key, kind=kind, name=name)
        return key

    def object_name(self, text, scene, *, use=False):
        text = _clean_object(text)
        if not text or re.search(
            r"不|没|未|试图|打算|想要|准备|以及|和|与|、|给|交还|递给|让|被|把|将", text
        ):
            return ""
        if unresolved_reference(text) or text in {"物品", "一下"} or self.person.match(text):
            return ""
        options = self.known_items | {p.strip() for p in scene.props if p.strip()}
        matches = {p for p in options if text.endswith(p) or (use and text.startswith(p))}
        if matches:
            return max(matches, key=lambda p: (len(p), p))
        longer = [name for name in self.known_items if name.endswith(text)]
        if longer:
            return longer[0] if len(longer) == 1 else ""
        if use and not re.fullmatch(r"[\w·-]{1,12}", text):
            return ""
        return text if len(text) <= 18 else ""

    def parse(self, clause: str, scene: Scene, previous: dict | None):
        """Return actor and typed arguments. Each clause yields at most one event."""
        clause = _PREFIX.sub("", clause.strip())
        actor, body = self.person_at_start(clause)
        if not actor and previous and not self.person.match(clause):
            actor = previous.get("source_character", previous["actor"])
        if not actor or not body:
            return None

        for kind, pattern in _VERBS.items():
            match = re.match(pattern, body)
            if not match:
                continue
            tail = body[match.end() :].strip()
            if tail and (
                kind in {"death", "revive"}
                or re.search(r"前|后|时|之后|之前|的话|的|吗|吧|并|却|如果|可能", tail)
            ):
                return None
            # A previously active actor returning to a place need not have left the story.
            if kind == "move" or (
                kind == "return" and tail and body.startswith("回到") and actor in self.active_actors
            ):
                if unresolved_reference(tail) or len(tail) > 24:
                    return None
                return dict(kind="move", actor=actor, destination=self.entity("location", tail))
            return dict(kind=kind, actor=actor)

        if body.startswith(("与", "和", "同")):
            target, action = self.person_at_start(body[1:])
            relation = _RELATIONSHIPS.get(action.removesuffix("了"))
            if target and target != actor and relation:
                return dict(kind="relationship", actor=actor, target=target, relationship=relation)

        give = re.fullmatch(r"(?:把|将)?(.{1,36}?)" + _GIVE + r"(.+)", body)
        reverse = re.fullmatch(r"从(.+?)(?:手里|手中)?接过了?(.+)", body)
        forward = re.fullmatch(_GIVE + r"(.+)", body)
        receive = re.fullmatch(r"接过了?(.+?)(?:递来|交来|送来)的(.+)", body)
        if give or reverse or forward or receive:
            if forward:
                target, raw_item = self.person_at_start(forward[1])
                if (
                    not raw_item
                    and previous
                    and previous["kind"] == "use_item"
                    and previous["actor"] == actor
                    and target
                    and target != actor
                ):
                    return dict(kind="transfer", actor=actor, target=target, item=previous["item"])
            elif give:
                target, extra = self.person_at_start(give[2])
                if extra:
                    return None
                raw_item = give[1]
            else:
                source = reverse or receive
                target = actor
                actor, extra = self.person_at_start(source[1])
                if extra:
                    return None
                raw_item = source[2]
            name = self.object_name(raw_item, scene)
            if target and actor and target != actor and name:
                return dict(
                    kind="transfer", actor=actor, target=target, item=self.entity("item", name)
                )
            return None

        use = re.fullmatch(
            r"(?:从(?:口袋里?|包里|怀里|抽屉里))?(?:使用|用(?!力|心|尽|来|意|眼|手(?!机)|脚|嘴|目光|声音|不)|拿起|拿出|掏出|手持|握住|握着)了?(.+)",
            body,
        )
        if use:
            raw = re.split(
                r"打开|开锁|解锁|开启|拧开|翻开|启动|写下|查看|拨打|照亮|刷开|撬开|开门", use[1]
            )[0]
            name = self.object_name(raw, scene, use=True)
            if name:
                return dict(kind="use_item", actor=actor, item=self.entity("item", name))

        tell = re.fullmatch(r"(?:把|将)(.{1,32}?)(?:告诉|告知|透露给)了?(.+)", body)
        if tell:
            listener, extra = self.person_at_start(tell[2])
            secret = tell[1]
        elif match := re.fullmatch(r"(?:告诉|告知)了?(.+)", body):
            listener, secret = self.person_at_start(match[1])
            extra = ""
        else:
            return None
        if (
            listener
            and listener != actor
            and not extra
            and len(secret) <= 32
            and not unresolved_reference(secret)
        ):
            return dict(
                kind="learn",
                actor=listener,
                source_character=actor,
                secret=self.entity("secret", secret),
            )
        return None

    def events(self, scene, index, text):
        # A quotation can span more than one sentence. Do not treat it as stage direction.
        text = re.sub(r'“[^”]*(?:”|$)|「[^」]*(?:」|$)|"[^"]*(?:"|$)', "\n", text)
        for sentence in re.findall(r"[^。！？!?；;\n]+[。！？!?；;]?", text):
            if sentence.endswith(("?", "？")) or _UNCERTAIN.search(sentence):
                if _HINT.search(sentence):
                    self.unresolved.append(
                        Evidence(scene_id=scene.id, element_index=index, quote=sentence)
                    )
                continue
            previous = None
            for match in re.finditer(r"[^,，。！？!；;]+", sentence):
                clause = match[0]
                if not clause.strip():
                    continue
                if re.search(r'[“”「」"：:]', clause):
                    break
                parsed = self.parse(clause, scene, previous)
                # Include the antecedent when an action omits its subject or object.
                quote = sentence[: match.end()] if previous and parsed else clause
                ref = Evidence(scene_id=scene.id, element_index=index, quote=quote.strip())
                if parsed:
                    previous = parsed
                    yield parsed, ref, None
                else:
                    previous = None
                    supplements = None
                    if self.helper:
                        supplements = supplement(
                            self.helper, ref, self.history, self.names, self.entity, self.warnings
                        )
                    if supplements:
                        yield from supplements
                    elif supplements == [] or _HINT.search(clause):
                        self.unresolved.append(ref)
                if self.helper and len(ref.quote) <= MAX_CLAUSE and safe_action(ref.quote):
                    self.history.append(ref)


class _Extractor(ActionReader):
    def __init__(self, script: Screenplay):
        super().__init__(script.characters, script.global_state.characters, current_assistance())
        self.script = script

    def assumptions(self, event: Event, scene: Scene):
        """Only fill unknown prerequisites at the point of first use, never reset known facts."""

        def assume(value, explanation):
            return InitialFact(
                fact=value, evidence=event.evidence, assumption=True, explanation=explanation
            )

        if event.item:
            yield assume(
                fact(event.item, "owner", event.actor),
                "首次出现使用或交付动作，暂按行动人持有处理。",
            )
        if event.kind in ("transfer", "learn"):
            other = event.target or event.source_character
            location = self.entity("location", scene.location)
            for cid in (event.actor, other):
                yield assume(fact(cid, "at", location), "暂按当面交接或传话发生在本场地点处理。")
        if event.kind == "learn":
            yield assume(
                fact(event.source_character, "knows", "true", event.secret),
                "首次传话时暂按说话人已知该信息处理。",
            )
        if event.kind == "move":
            yield assume(
                fact(event.actor, "at", self.entity("location", "未注明的起点")),
                "移动前的地点未注明。",
            )

    def extract(self):
        opening = [
            InitialFact(
                fact=fact(c.id, pred, "true"),
                assumption=True,
                explanation="默认人物开场存活。" if pred == "alive" else "默认人物开场可行动。",
            )
            for c in self.script.characters
            for pred in ("alive", "available")
        ]
        scenes = []
        accounted = set()
        snapshots = {}
        anchors = {s.event_time_scene_id for s in self.script.scenes if s.event_time_scene_id}
        for scene in self.script.scenes:
            if scene.id in anchors:
                snapshots[scene.id] = (
                    accounted.copy(),
                    self.known_items.copy(),
                    self.history.copy(),
                    self.active_actors.copy(),
                )
            if scene.timeline_mode != "present":
                current = accounted, self.known_items, self.history, self.active_actors
                old_keys, old_names, prior, actors = snapshots.get(
                    scene.event_time_scene_id, (set(), set(), deque(maxlen=MAX_CONTEXT), set())
                )
                self.active_actors = actors.copy()
                accounted, self.known_items = old_keys.copy(), old_names.copy()
                self.history = prior.copy()
            ledger = SceneLogic(scene_id=scene.id, events=[], coverage=[])
            for index, element in enumerate(scene.elements):
                ids = []
                if element.type == "action":
                    for args, ref, support in self.events(scene, index, element.text):
                        origin = "ai" if support else "auto"
                        event = Event(
                            id=f"{origin}:{scene.id}:{index}:{len(ids)}", evidence=[ref], **args
                        )
                        if support:
                            self.model_support[event.id] = support
                        ids.append(event.id)
                        ledger.events.append(event)
                        # Freeze the baseline prerequisites before simulating an intervention.
                        # A blocked transfer of knowledge must leave its recipient uninformed.
                        for seed in self.assumptions(event, scene):
                            if seed.fact.key() not in accounted:
                                ledger.assumptions.append(seed)
                                accounted.add(seed.fact.key())
                        accounted.update(value.key() for value in effect_facts(event))
                        if event.item:
                            self.known_items.add(self.entities[event.item].name)
                explanation = (
                    "按动作原文抽取。"
                    if ids
                    else (
                        "仅校验发言人状态，不采信对白内的陈述。"
                        if element.type == "dialogue"
                        else "未识别出明确的状态事件，留作上下文。"
                    )
                )
                ledger.coverage.append(
                    ElementCoverage(
                        element_index=index,
                        event_ids=ids,
                        context_only=not ids,
                        explanation=explanation,
                    )
                )
            scenes.append(ledger)
            if scene.timeline_mode != "present":
                accounted, self.known_items, self.history, self.active_actors = current
            else:
                self.active_actors.update(scene.characters_present)
                for event in ledger.events:
                    if event.kind in {"exit", "death"}:
                        self.active_actors.discard(event.actor)
                    elif event.kind in {"return", "revive"}:
                        self.active_actors.add(event.actor)
        logic = StoryLogic(
            entities=list(self.entities.values()), initial_facts=opening, scenes=scenes
        )
        return Extraction(
            source="hybrid" if self.model_support else "local",
            logic=logic,
            unresolved=self.unresolved,
            model_support=self.model_support,
            warnings=sorted(self.warnings),
        )


def extract_plot_events(
    script: Screenplay, *, plot_mode: PlotMode | None = None, client=None
) -> Extraction:
    if script.plot_state and script.plot_state.logic:
        return Extraction(source="provided", logic=script.plot_state.logic)
    if plot_mode is not None:
        with extraction_scope(plot_mode, client):
            return _Extractor(script).extract()
    return _Extractor(script).extract()
