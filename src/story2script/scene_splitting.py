"""Deterministic scene boundaries and chapter chunks shared with evaluation."""

import re
from dataclasses import dataclass

from .parser import Chapter


@dataclass(frozen=True)
class SceneSlice:
    text: str
    break_reasons: list[str]


AI_CHAPTER_CHUNK_CHAR_LIMIT = 1800


SCENE_BREAK_PATTERNS = [
    (
        "时间变化",
        re.compile(
            r"(?:清晨|早晨|上午|中午|下午|傍晚|黄昏|深夜|凌晨|夜里|第二天|"
            r"数日后|几天后|多年后|与此同时|later|meanwhile|morning|night)",
            re.IGNORECASE,
        ),
    ),
    (
        "地点变化",
        re.compile(
            r"(?:来到|走进|进入|回到|抵达|到达|离开|穿过|推开|转入|"
            r"arrives?|enters?|leaves?|returns?)",
            re.IGNORECASE,
        ),
    ),
    (
        "人物进出",
        re.compile(
            r"(?:出现|走来|走进|冲进|推门而入|离开|退场|转身离去|"
            r"appears?|exits?|walks? in)",
            re.IGNORECASE,
        ),
    ),
    (
        "情节转折",
        re.compile(
            r"(?:突然|忽然|可是|然而|但|却|没想到|这时|就在这时|"
            r"suddenly|however|but|then)",
            re.IGNORECASE,
        ),
    ),
    (
        "冲突变化",
        re.compile(
            r"(?:质问|追问|争执|阻止|拒绝|威胁|拦住|抢过|打断|反驳|"
            r"confronts?|refuses?|blocks?|argues?)",
            re.IGNORECASE,
        ),
    ),
]


def _text_units(text: str) -> list[str]:
    paragraphs = [item.strip() for item in re.split(r"(?:\r?\n\s*){2,}", text) if item.strip()]
    if len(paragraphs) > 1:
        return paragraphs
    return [
        match.group(0).strip()
        for match in re.finditer(r"[^。！？.!?]+[。！？.!?][”\"]?|[^。！？.!?]+$", text.strip())
        if match.group(0).strip()
    ]


def _scene_break_reasons(text: str) -> list[str]:
    return [label for label, pattern in SCENE_BREAK_PATTERNS if pattern.search(text)]


def _append_unique(items: list[str], values: list[str]) -> None:
    for value in values:
        if value not in items:
            items.append(value)


def _split_scene_slices(text: str) -> list[SceneSlice]:
    units = _text_units(text)
    if not units:
        return [SceneSlice(text="故事在沉默中展开。", break_reasons=["章节推进"])]

    slices: list[SceneSlice] = []
    current_units: list[str] = []
    current_reasons: list[str] = []

    for unit in units:
        reasons = _scene_break_reasons(unit)
        if current_units and reasons:
            slices.append(
                SceneSlice(
                    text="\n".join(current_units).strip(),
                    break_reasons=current_reasons or ["章节推进"],
                )
            )
            current_units = [unit]
            current_reasons = reasons
            continue

        current_units.append(unit)
        _append_unique(current_reasons, reasons)

    slices.append(
        SceneSlice(
            text="\n".join(current_units).strip(),
            break_reasons=current_reasons or ["章节推进"],
        )
    )
    return slices


def _split_oversized_text(text: str, limit: int) -> list[str]:
    units = _text_units(text)
    if not units:
        stripped = text.strip()
        return [stripped] if stripped else []

    chunks: list[str] = []
    current_units: list[str] = []
    current_length = 0

    def flush_current() -> None:
        nonlocal current_length
        if current_units:
            chunks.append("\n".join(current_units).strip())
            current_units.clear()
            current_length = 0

    for unit in units:
        if len(unit) > limit:
            flush_current()
            chunks.extend(
                unit[index : index + limit].strip()
                for index in range(0, len(unit), limit)
                if unit[index : index + limit].strip()
            )
            continue

        separator_length = 1 if current_units else 0
        projected_length = current_length + separator_length + len(unit)
        if current_units and projected_length > limit:
            flush_current()
            projected_length = len(unit)

        current_units.append(unit)
        current_length = projected_length

    flush_current()
    return chunks


def _chapter_text_chunks(
    chapter: Chapter,
    limit: int = AI_CHAPTER_CHUNK_CHAR_LIMIT,
) -> list[str]:
    chunks: list[str] = []
    current_slices: list[str] = []
    current_length = 0

    def flush_current() -> None:
        nonlocal current_length
        if current_slices:
            chunks.append("\n\n".join(current_slices).strip())
            current_slices.clear()
            current_length = 0

    for scene_slice in _split_scene_slices(chapter.content):
        text = scene_slice.text.strip()
        if not text:
            continue

        if len(text) > limit:
            flush_current()
            chunks.extend(_split_oversized_text(text, limit))
            continue

        separator_length = 2 if current_slices else 0
        projected_length = current_length + separator_length + len(text)
        if current_slices and projected_length > limit:
            flush_current()
            projected_length = len(text)

        current_slices.append(text)
        current_length = projected_length

    flush_current()
    fallback = chapter.content.strip()
    return chunks or ([fallback] if fallback else [])
