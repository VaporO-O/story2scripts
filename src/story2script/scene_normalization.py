"""Normalize generated scenes consistently for initial conversion and local rewrites."""

import re

from pydantic import ValidationError

from .screenplay import Character, IntExt, Scene, Screenplay, TimeOfDay


def _as_text(value: object, default: str = "") -> str:
    if isinstance(value, str):
        return value.strip()
    if value is None:
        return default
    return str(value).strip()


def _as_text_list(value: object) -> list[str]:
    if isinstance(value, list):
        return [item.strip() for item in value if isinstance(item, str) and item.strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _normalize_screenplay_character_data(characters: object) -> list[dict]:
    """Prune unknown keys and backfill required fields on AI character data."""
    allowed_fields = Character.model_fields.keys()
    normalized: list[dict] = []
    used_ids: set[str] = set()
    if not isinstance(characters, list):
        return normalized
    for index, character in enumerate(characters, start=1):
        if not isinstance(character, dict):
            continue
        pruned = {key: value for key, value in character.items() if key in allowed_fields}
        character_id = _as_text(pruned.get("id"))
        if not re.fullmatch(r"[a-z0-9_-]+", character_id) or character_id in used_ids:
            suffix = index
            character_id = f"character-{suffix}"
            while character_id in used_ids:
                suffix += 1
                character_id = f"character-{suffix}"
        used_ids.add(character_id)
        pruned["id"] = character_id
        pruned["name"] = _as_text(pruned.get("name")) or character_id
        pruned["description"] = _as_text(pruned.get("description"))
        pruned["motivation"] = _as_text(pruned.get("motivation"))
        pruned["arc"] = _as_text(pruned.get("arc")) or "待补充：人物弧光。"
        normalized.append(pruned)
    return normalized


def _resolve_character_ids(
    value: object, known_ids: set[str], name_to_id: dict[str, str]
) -> list[str]:
    resolved: list[str] = []
    for item in _as_text_list(value):
        if item in known_ids:
            candidate = item
        elif item in name_to_id:
            candidate = name_to_id[item]
        else:
            continue
        if candidate not in resolved:
            resolved.append(candidate)
    return resolved


def _normalize_int_ext(value: object, heading: str) -> IntExt:
    haystack = f"{_as_text(value)} {heading}".upper()
    if any(cue in haystack for cue in ("EXT", "外景", "室外", "户外", "门外")):
        return "EXT."
    return "INT."


def _normalize_time_of_day(value: object, heading: str) -> TimeOfDay:
    haystack = f"{_as_text(value)} {heading}".upper()
    night_markers = (
        "NIGHT",
        "MIDNIGHT",
        "DUSK",
        "夜",
        "晚",
        "黄昏",
        "傍晚",
        "凌晨",
        "深夜",
        "午夜",
    )
    if any(marker in haystack for marker in night_markers):
        return "NIGHT"
    return "DAY"


def _location_from_heading(heading: str) -> str:
    match = re.match(
        r"^\s*(?:INT\.?|EXT\.?)\s*(?P<name>.+?)\s*-\s*(?:DAY|NIGHT)\s*$",
        heading,
        re.IGNORECASE,
    )
    return match.group("name").strip() if match else ""


def _normalize_heading(value: object, int_ext: str, location: str, time_of_day: str) -> str:
    heading = _as_text(value)
    if (
        heading.startswith(f"{int_ext} ")
        and location in heading
        and heading.endswith(f" - {time_of_day}")
    ):
        return heading
    return f"{int_ext} {location} - {time_of_day}"


_DIALOGUE_TYPE_ALIASES = {
    "dialogue",
    "dialog",
    "line",
    "speech",
    "utterance",
    "台词",
    "对白",
    "对话",
}
_ACTION_TYPE_ALIASES = {
    "action",
    "actions",
    "description",
    "scene_description",
    "stage_direction",
    "narration",
    "动作",
    "动作行",
    "场景描述",
    "旁白",
}
_ELEMENT_TEXT_KEYS = (
    "text",
    "line",
    "dialogue",
    "speech",
    "utterance",
    "content",
    "description",
    "台词",
    "对白",
    "内容",
)
_ELEMENT_CHARACTER_KEYS = (
    "character",
    "speaker",
    "name",
    "role",
    "actor",
    "人物",
    "角色",
    "说话人",
)


def _collect_raw_elements(scene: dict) -> list:
    """Gather scene elements, merging alternative keys the LLM may use.

    Some models emit dialogue / action under their own top-level keys instead of
    a single ``elements`` list. They are merged here so the content is preserved
    before the Scene's forbidden extra fields get pruned away.
    """
    collected: list = []
    elements = scene.get("elements")
    if isinstance(elements, list):
        collected.extend(elements)
    for key, element_type in (
        ("dialogue", "dialogue"),
        ("dialogues", "dialogue"),
        ("action", "action"),
        ("actions", "action"),
    ):
        value = scene.get(key)
        items = value if isinstance(value, list) else [value] if value else []
        for item in items:
            if isinstance(item, dict):
                collected.append({**item, "type": item.get("type") or element_type})
            elif isinstance(item, str) and item.strip():
                collected.append({"type": element_type, "text": item.strip()})
    return collected


def _first_text_by_keys(element: dict, keys: tuple[str, ...]) -> str:
    for key in keys:
        value = element.get(key)
        if isinstance(value, (dict, list)):
            continue
        text = _as_text(value)
        if text:
            return text
    return ""


def _normalize_element_type(value: object) -> str:
    element_type = _as_text(value).casefold()
    if element_type in _DIALOGUE_TYPE_ALIASES:
        return "dialogue"
    if element_type in _ACTION_TYPE_ALIASES:
        return "action"
    return element_type


def _resolve_character_reference(
    value: object,
    known_ids: set[str],
    name_to_id: dict[str, str],
) -> str:
    raw = _as_text(value)
    if not raw:
        return ""

    candidates = [
        raw,
        re.sub(r"[（(][^）)]{1,20}[）)]", "", raw).strip(" \t-—:："),
    ]
    for candidate in candidates:
        if candidate in known_ids:
            return candidate
        if candidate in name_to_id:
            return name_to_id[candidate]

    name_matches = [
        (name, character_id) for name, character_id in name_to_id.items() if name and name in raw
    ]
    if name_matches:
        return max(name_matches, key=lambda item: len(item[0]))[1]

    id_matches = [character_id for character_id in known_ids if character_id in raw]
    return max(id_matches, key=len) if id_matches else ""


def _dialogue_element(
    character: str,
    text: str,
    parenthetical: str = "",
    emotion: str = "",
) -> dict | None:
    line = text.strip()
    if not character or not line:
        return None
    return {
        "type": "dialogue",
        "character": character,
        "parenthetical": parenthetical.strip(),
        "text": line,
        "emotion": emotion.strip(),
    }


def _dialogue_from_speaker_line(
    text: str,
    known_ids: set[str],
    name_to_id: dict[str, str],
    parenthetical: str = "",
    emotion: str = "",
) -> dict | None:
    match = re.match(r"^\s*[-—]?\s*(?P<speaker>[^:：\n]{1,40})\s*[:：]\s*(?P<line>.+)$", text)
    if not match:
        return None

    speaker = match.group("speaker").strip()
    note_match = re.search(r"[（(](?P<note>[^）)]{1,20})[）)]", speaker)
    note = parenthetical or (note_match.group("note").strip() if note_match else "")
    character = _resolve_character_reference(speaker, known_ids, name_to_id)
    return _dialogue_element(character, match.group("line"), note, emotion)


def _speaker_token_pattern(known_ids: set[str], name_to_id: dict[str, str]) -> str:
    tokens = sorted({*known_ids, *name_to_id.keys()}, key=len, reverse=True)
    return "|".join(re.escape(token) for token in tokens if token)


def _split_text_scene_elements(
    text: str,
    known_ids: set[str],
    name_to_id: dict[str, str],
) -> list[dict]:
    speaker_pattern = _speaker_token_pattern(known_ids, name_to_id)
    if not speaker_pattern:
        return [{"type": "action", "text": text}]

    pattern = re.compile(
        rf"(?P<speaker>{speaker_pattern})(?P<note>[（(][^）)]{{1,20}}[）)])?\s*[:：]"
    )
    matches = list(pattern.finditer(text))
    if not matches:
        return [{"type": "action", "text": text}]

    elements: list[dict] = []
    cursor = 0
    for index, match in enumerate(matches):
        prefix = text[cursor : match.start()].strip()
        if prefix:
            elements.append({"type": "action", "text": prefix})

        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        line = text[match.end() : end].strip()
        note = (match.group("note") or "").strip("（）()")
        character = _resolve_character_reference(match.group("speaker"), known_ids, name_to_id)
        dialogue = _dialogue_element(character, line, note)
        if dialogue:
            elements.append(dialogue)

        cursor = end

    suffix = text[cursor:].strip()
    if suffix:
        elements.append({"type": "action", "text": suffix})
    return elements or [{"type": "action", "text": text}]


def _normalize_scene_element(
    element: object, known_ids: set[str], name_to_id: dict[str, str]
) -> list[dict]:
    if isinstance(element, str):
        text = element.strip()
        return _split_text_scene_elements(text, known_ids, name_to_id) if text else []
    if not isinstance(element, dict):
        return []

    element_type = _normalize_element_type(element.get("type"))
    text = _first_text_by_keys(element, _ELEMENT_TEXT_KEYS)
    character = _resolve_character_reference(
        _first_text_by_keys(element, _ELEMENT_CHARACTER_KEYS),
        known_ids,
        name_to_id,
    )
    parenthetical = _as_text(element.get("parenthetical"))
    emotion = _as_text(element.get("emotion"))

    if element_type == "dialogue" or character:
        dialogue = _dialogue_element(character, text, parenthetical, emotion)
        if dialogue:
            return [dialogue]

        if text:
            parsed = _dialogue_from_speaker_line(
                text, known_ids, name_to_id, parenthetical, emotion
            )
            if parsed:
                return [parsed]

    if text:
        return _split_text_scene_elements(text, known_ids, name_to_id)
    return []


def _normalize_scene_elements(
    elements: object,
    known_ids: set[str],
    name_to_id: dict[str, str],
) -> list[dict]:
    normalized: list[dict] = []
    if isinstance(elements, list):
        for element in elements:
            resolved = _normalize_scene_element(element, known_ids, name_to_id)
            normalized.extend(resolved)
    return normalized


_DECISION_REASONS: dict[str, str] = {
    "action": "可见行为改写成动作行，推动场面前进。",
    "dialogue": "原文对白保留为推动冲突与信息交换的台词。",
    "subtext": "心理活动通过潜台词和反应间接表现，不直接搬成台词。",
    "scene_description": "环境、空间与氛围信息用于建立可拍摄的场景描述。",
}


def _decision_reason(target: str) -> str:
    return _DECISION_REASONS.get(target, _DECISION_REASONS["action"])


def _scene_summary_from_content(elements: list[dict], camera_hints: list[str]) -> str:
    for element in elements:
        text = _as_text(element.get("text"))
        if text:
            return text[:60]
    for hint in camera_hints:
        text = _as_text(hint)
        if text:
            return text[:60]
    return "本场内容待补充。"


def _decisions_from_elements(elements: list[dict]) -> list[dict]:
    decisions: list[dict] = []
    for element in elements:
        text = _as_text(element.get("text"))
        if not text:
            continue
        target = "dialogue" if element.get("type") == "dialogue" else "action"
        decisions.append(
            {
                "source_text": text,
                "target": target,
                "rendering": text,
                "reason": _decision_reason(target),
            }
        )
    return decisions


def _normalize_dramatization_decisions(
    decisions: object, elements: list[dict], summary: str
) -> list[dict]:
    valid_targets = set(_DECISION_REASONS)
    normalized: list[dict] = []
    if isinstance(decisions, list):
        for decision in decisions:
            if not isinstance(decision, dict):
                continue
            source_text = _as_text(decision.get("source_text"))
            rendering = _as_text(decision.get("rendering"))
            # 丢弃没有任何真实内容的决策残桩，避免用占位文本充数。
            if not source_text and not rendering:
                continue
            target = _as_text(decision.get("target")).lower()
            if target not in valid_targets:
                target = "action"
            source_text = source_text or rendering
            rendering = rendering or source_text
            reason = _as_text(decision.get("reason")) or _decision_reason(target)
            normalized.append(
                {
                    "source_text": source_text,
                    "target": target,
                    "rendering": rendering,
                    "reason": reason,
                }
            )
    if not normalized:
        normalized = _decisions_from_elements(elements)
    if not normalized:
        normalized.append(
            {
                "source_text": summary,
                "target": "action",
                "rendering": summary,
                "reason": _decision_reason("action"),
            }
        )
    return normalized


def _normalize_screenplay_scene_data(
    scenes: object,
    known_ids: set[str],
    name_to_id: dict[str, str],
    chapter_titles: list[str],
    location_names: dict[str, str] | None = None,
) -> list[dict]:
    """Repair common AI scene deviations before strict schema validation."""
    allowed_fields = Scene.model_fields.keys()
    location_names = location_names or {}
    default_chapter = chapter_titles[0] if chapter_titles else ""
    normalized: list[dict] = []
    if not isinstance(scenes, list):
        return normalized
    for index, scene in enumerate(scenes, start=1):
        if not isinstance(scene, dict):
            continue
        pruned = {key: value for key, value in scene.items() if key in allowed_fields}

        scene_id = _as_text(pruned.get("id"))
        if not re.fullmatch(r"scene-[0-9]+", scene_id):
            scene_id = f"scene-{index}"
        pruned["id"] = scene_id

        heading = _as_text(pruned.get("heading"))
        location = (
            _as_text(pruned.get("location")) or _location_from_heading(heading) or "未指定地点"
        )
        # 模型有时直接用 global_state 里的地点 id（如 location-5）当地点名；映射回真名。
        location = location_names.get(location, location)
        int_ext = _normalize_int_ext(pruned.get("int_ext"), heading)
        time_of_day = _normalize_time_of_day(pruned.get("time_of_day"), heading)
        pruned["location"] = location
        pruned["int_ext"] = int_ext
        pruned["time_of_day"] = time_of_day
        pruned["heading"] = _normalize_heading(heading, int_ext, location, time_of_day)

        source_chapter = _as_text(pruned.get("source_chapter"))
        if source_chapter not in chapter_titles:
            source_chapter = next(
                (title for title in chapter_titles if source_chapter and source_chapter in title),
                default_chapter,
            )
        pruned["source_chapter"] = source_chapter

        camera_hints = _as_text_list(pruned.get("camera_hints"))
        pruned["camera_hints"] = camera_hints

        elements = _normalize_scene_elements(_collect_raw_elements(scene), known_ids, name_to_id)
        # 摘要优先取模型原值，否则从真实场景内容派生，避免出现占位式摘要。
        summary = _as_text(pruned.get("summary")) or _scene_summary_from_content(
            elements, camera_hints
        )
        if not elements:
            elements = [{"type": "action", "text": summary}]
        pruned["elements"] = elements

        pruned["summary"] = summary
        pruned["goal"] = _as_text(pruned.get("goal")) or "待补充：本场角色可见目标。"
        pruned["conflict"] = _as_text(pruned.get("conflict")) or "待补充：本场戏剧冲突。"
        pruned["beat"] = _as_text(pruned.get("beat")) or "待补充：本场节拍。"
        pruned["subtext"] = _as_text(pruned.get("subtext")) or "待补充：本场潜台词。"

        pruned["characters"] = _resolve_character_ids(
            pruned.get("characters"), known_ids, name_to_id
        )
        pruned["characters_present"] = _resolve_character_ids(
            pruned.get("characters_present"), known_ids, name_to_id
        )
        pruned["props"] = _as_text_list(pruned.get("props"))
        pruned["dramatization_decisions"] = _normalize_dramatization_decisions(
            pruned.get("dramatization_decisions"), elements, summary
        )
        normalized.append(pruned)
    return normalized


def _format_validation_error(exc: ValidationError) -> str:
    first_error = exc.errors()[0] if exc.errors() else {"loc": (), "msg": str(exc)}
    location = ".".join(str(item) for item in first_error.get("loc", ())) or "root"
    return f"{location}: {first_error.get('msg', str(exc))}"


def _validate_ai_screenplay_data(data: dict) -> Screenplay:
    try:
        return Screenplay.model_validate(data)
    except ValidationError as exc:
        detail = _format_validation_error(exc)
        raise ValueError(
            f"AI 全文转换失败：模型返回结果不符合 Screenplay Schema（{detail}）。"
        ) from exc
