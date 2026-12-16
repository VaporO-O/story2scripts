"""Compile user instructions into scene-bound operations and hard constraints."""

from __future__ import annotations

import re

from ..scene_chat import resolve_scene_ordinal
from ..screenplay import Screenplay
from .models import GoalSpec, Objective

_TARGET = re.compile(r"scene-\d+|第\s*[零一两二三四五六七八九十百\d]+\s*场")
_ALL = re.compile(r"全部场景|所有场景|每一场|全场景")
_PROTECT = re.compile(r"不改|不动|不变|原样|别动|禁止改|不要改|不得改|保留原|保持原|锁定")
_FORBID = re.compile(
    r"(?:禁止|不要|不得|不能)(?:出现|提及|透露|说出|包含|提到)\s*[“「\"']([^”」\"']+)[”」\"']"
)
_QUALITY = re.compile(r"达标|通过|机审|审校|检查|评分|质量|一致性|修复|留档")
_TONE = re.compile(
    r"(?:语气|口吻|说话方式|口气)(?:改为|调整为|变得|要|改成|更加)?\s*([\u4e00-\u9fff]{2,8})$"
)
_OPERATIONS = (
    ("rewrite_dialogue", r"对白|台词|对话"),
    ("adjust_character_voice", r"语气|口吻|说话方式|口气|更克制"),
    ("add_camera_hints", r"镜头|景别|运镜|特写"),
    ("strengthen_conflict", r"冲突|戏剧张力|对抗"),
    ("short_drama_pace", r"节奏|短剧|反转|钩子"),
    ("reduce_narration", r"旁白|减少叙述|叙述过多"),
)


def mentioned_scenes(script: Screenplay, text: str) -> list[str]:
    ids = {scene.id for scene in script.scenes}
    targets = []
    for mention in _TARGET.findall(text):
        key = mention if mention.startswith("scene-") else resolve_scene_ordinal(script, mention)
        if key not in ids:
            raise ValueError(f"未找到目标场景：{mention}")
        if key not in targets:
            targets.append(key)
    return targets


class GoalParser:
    """Resolve explicit scene IDs and positional ordinals against the original draft."""

    def parse(self, script: Screenplay, text: str, threshold: float, *, team=False) -> GoalSpec:
        goal = GoalSpec(threshold=threshold, require_continuity=team)
        ids = [scene.id for scene in script.scenes]
        active: list[str] = []
        protect_others = False
        for raw in re.split(r"[，,；;。\n]|(?:然后|接着|再给|并给)(?=第|scene-)", text):
            clause = raw.strip()
            if not clause:
                continue
            goal.forbidden_phrases.extend(_FORBID.findall(clause))
            clause = _FORBID.sub("", clause).strip(" 且并但")
            if not clause:
                continue
            targets = mentioned_scenes(script, clause)
            if _ALL.search(clause):
                targets = ids
            if _PROTECT.search(clause):
                if not targets and re.search(r"其他|其它|其余", clause):
                    protect_others = True
                elif not targets and re.search(r"人物|关系|结局|剧情|设定|时间|地点|对白|台词", clause):
                    goal.unresolved.append(clause)
                else:
                    goal.protected_scene_ids.extend(targets or ids)
                continue
            if re.search(r"不许|禁止|不要|不得|不能|避免|别让|保留|保持", clause):
                goal.unresolved.append(clause)
                continue
            if targets:
                active = targets
            if re.search(r"(?:只|仅)(?:做)?(?:检查|审校|评分)", clause):
                goal.protected_scene_ids.extend(ids)
                continue
            ops = [op for op, pattern in _OPERATIONS if re.search(pattern, clause)]
            if (
                "adjust_character_voice" in ops
                and "rewrite_dialogue" in ops
                and not re.search(r"重写|改写|重新生成", clause)
            ):
                ops.remove("rewrite_dialogue")
            if not ops and re.search(r"重写|改写|润色|重新生成", clause):
                goal.unresolved.append(clause)
                continue
            if not ops:
                if not _QUALITY.search(clause) and _TARGET.sub("", clause).strip():
                    goal.unresolved.append(clause)
                continue
            character = next((c.id for c in script.characters if c.name and c.name in clause), "")
            tone = _TONE.search(clause)
            for scene_id in active or ids[:1]:
                for op in ops:
                    voice = op == "adjust_character_voice"
                    objective = Objective(
                        scene_id=scene_id,
                        operation=op,
                        character_id=character if voice else "",
                        tone=(tone.group(1) if tone else "更克制") if voice else "",
                    )
                    if objective not in goal.objectives:
                        goal.objectives.append(objective)

        if protect_others:
            edited = {obj.scene_id for obj in goal.objectives}
            goal.protected_scene_ids.extend(key for key in ids if key not in edited)
        goal.protected_scene_ids = list(dict.fromkeys(goal.protected_scene_ids))
        goal.forbidden_phrases = list(dict.fromkeys(goal.forbidden_phrases))
        overlap = {o.scene_id for o in goal.objectives}.intersection(goal.protected_scene_ids)
        if overlap:
            raise ValueError(f"目标同时要求改写和保护场景：{'、'.join(sorted(overlap))}")
        return goal
