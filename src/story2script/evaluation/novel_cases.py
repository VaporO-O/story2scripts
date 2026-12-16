"""Versioned, source-bound fixtures. Gold annotations never enter model prompts."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..examples import EXAMPLES_DIR
from ..screenplay import Screenplay

DEFAULT_DATASET = EXAMPLES_DIR.parent / "evals/datasets/v2/novel.json"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Label(Strict):
    kind: Literal[
        "use_item", "transfer", "learn", "relationship", "move", "exit", "return", "death", "revive"
    ]
    actor: str = Field(min_length=1)
    target: str = ""
    source_character: str = ""
    item: str = ""
    destination: str = ""
    secret: str = ""
    relationship: Literal["", "ally", "enemy", "neutral"] = ""

    @model_validator(mode="after")
    def arguments(self):
        required = {
            "transfer": {"target", "item"},
            "use_item": {"item"},
            "move": {"destination"},
            "learn": {"source_character", "secret"},
            "relationship": {"target", "relationship"},
        }.get(self.kind, set())
        if set(self.model_dump(exclude_defaults=True)) - {"actor", "kind"} != required:
            raise ValueError("事件参数不完整或类型错误")
        return self


class Clip(Strict):
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    adaptation: str = ""

    def read(self, source):
        if not self.start < self.end <= len(source) or not source[self.start : self.end].strip():
            raise ValueError("小说片段越界")
        return self.adaptation or source[self.start : self.end]


class ExtractionCase(Strict):
    id: str = Field(pattern=r"^[a-z0-9_-]+$")
    tag: str
    cast: list[str] = Field(min_length=1)
    clips: list[Clip] = Field(min_length=1)
    expected: list[Label]


class Passage(Strict):
    chapter: str
    location: str
    cast: list[str] = Field(min_length=1)
    clip: Clip
    goal: str
    conflict: str
    props: list[str]
    dialogue: str = ""


class Task(Strict):
    id: str = Field(pattern=r"^[a-z0-9_-]+$")
    goal: str = Field(min_length=1)
    route: Literal["direct", "single", "team", "inspect"]
    checks: dict[str, list[Literal["camera", "conflict"]]]
    affected: list[str] = Field(default_factory=list)


class Dataset(Strict):
    version: str
    length: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    events: list[ExtractionCase] = Field(min_length=1)
    scenes: list[Passage] = Field(min_length=1)
    tasks: list[Task] = Field(min_length=1)

    @model_validator(mode="after")
    def references(self):
        ids = [x.id for x in [*self.events, *self.tasks]]
        if len(ids) != len(set(ids)):
            raise ValueError("重复的 benchmark case ID")
        valid = {f"scene-{i + 1}" for i in range(len(self.scenes))}
        for task in self.tasks:
            if (set(task.checks) | set(task.affected)) - valid:
                raise ValueError("未知场景")
            if (task.route == "inspect") != (not task.checks) or not all(task.checks.values()):
                raise ValueError("验收条件与任务类型不符")
        for case in self.events:
            for label in case.expected:
                if {label.actor, label.target, label.source_character} - {"", *case.cast}:
                    raise ValueError("标注角色不在人物表中")
        return self


def load_cases(dataset=DEFAULT_DATASET, novel=None):
    data = Dataset.model_validate(json.loads(Path(dataset).read_text(encoding="utf-8")))
    full = EXAMPLES_DIR / "低智商犯罪.txt"
    path = (
        Path(novel)
        if novel
        else full
        if full.is_file()
        else EXAMPLES_DIR / "低智商犯罪(example).txt"
    )
    text = path.read_text(encoding="utf-8-sig")
    start = re.search(r"(?m)^第一章\n\n(?=“)", text)
    if not start:
        raise ValueError("未找到《低智商犯罪》第一章正文")
    source = text[start.end() : start.end() + data.length]
    if hashlib.sha256(source.encode()).hexdigest() != data.sha256:
        raise ValueError("小说版本与标注指纹不一致，停止评测")
    for case in data.events:
        for clip in case.clips:
            clip.read(source)
    return data, source


def build_script(passages: list[Passage], source: str) -> Screenplay:
    names = dict.fromkeys(name for p in passages for name in p.cast)
    ids = {name: f"character-{i}" for i, name in enumerate(names, 1)}
    titles = list(dict.fromkeys(p.chapter for p in passages))
    scenes = []
    for i, p in enumerate(passages, 1):
        text = p.clip.read(source)
        cast = [ids[name] for name in p.cast]
        scenes.append(
            dict(
                id=f"scene-{i}",
                heading=f"INT. {p.location} - DAY",
                int_ext="INT.",
                time_of_day="DAY",
                location=p.location,
                source_chapter=p.chapter,
                summary=text,
                goal=p.goal,
                conflict=p.conflict,
                beat=text,
                subtext=p.goal,
                characters=cast,
                characters_present=cast,
                props=p.props,
                dramatization_decisions=[
                    dict(
                        source_text=source[p.clip.start : p.clip.end],
                        target="action",
                        rendering=text,
                        reason="以行动呈现角色意图。",
                    )
                ],
                elements=[dict(type="action", text=text)],
            )
        )
        if p.dialogue:
            scenes[-1]["elements"].append(
                dict(type="dialogue", character=cast[0], parenthetical="", text=p.dialogue)
            )
    return Screenplay.model_validate(
        dict(
            schema_version="1.0",
            title="低智商犯罪",
            genre="悬疑",
            adaptation_type="影视剧",
            logline="核对材料与人物行动。",
            source=dict(chapter_count=len(titles), chapter_titles=titles),
            global_state={},
            characters=[
                dict(id=key, name=name, description=name, motivation="查明情况", arc="从观察到行动")
                for name, key in ids.items()
            ],
            scenes=scenes,
        )
    )


def extraction_script(case, source):
    # The same clip boundaries are visible to every arm. No gold labels or tags.
    text = "。".join(c.read(source).rstrip("。") for c in case.clips) + "。"
    scene = Passage(
        chapter="片段",
        location="现场",
        cast=case.cast,
        clip=Clip(start=0, end=len(text)),
        goal="行动",
        conflict="信息有限",
        props=[],
    )
    return build_script([scene], text)
