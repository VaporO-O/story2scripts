import json
from typing import Protocol

from .character_profiles import extract_character_profiles
from .context_window import MAX_SPLIT_DEPTH, ContextLimit, bisect_text
from .llm_client import LLMClient, is_fatal_error, loads_json_object
from .parser import Chapter
from .prompt_catalog import CHARACTER_PROFILE_PROMPT
from .security import DATA_FENCE_NOTICE

PROFILE_PLACEHOLDERS = {"待作者进一步补充", "待作者进一步补充。", "", "暂无", "无"}
PROFILE_FIELDS = ("role", "personality", "goal", "relationships", "key_change")


def _profile_windows(chapters: list[Chapter], limit: int = 6000):
    """Group short chapters and split long chapters without losing their titles."""
    batch = []
    size = 0
    for chapter in chapters:
        pending = [chapter.content]
        while pending:
            text = pending.pop()
            if len(text) > limit:
                halves = bisect_text(text)
                if halves:
                    pending.extend(reversed(halves))
                    continue
            if batch and size + len(text) > limit:
                yield batch
                batch, size = [], 0
            batch.append(Chapter(chapter.title, text))
            size += len(text)
    if batch:
        yield batch


def _combine_evidence(result: dict, row: dict) -> None:
    """Reduce observations in source order. Keep the latest stated goal."""
    for key in ("role", "goal"):
        value = _as_text(row.get(key))
        if _is_meaningful(value):
            result[key] = value
    for key in ("personality", "relationships", "key_change"):
        values = _as_text_list(row.get(key))
        if key == "personality":
            values = [part.strip() for s in values for part in s.split("、")]
        for value in values:
            if _is_meaningful(value) and value not in result.setdefault(key, []):
                result[key].append(value)


class CharacterProfiler(Protocol):
    mode: str

    def extract(self, chapters: list[Chapter]) -> list[dict]: ...


def _as_text(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "、".join(item.strip() for item in value if isinstance(item, str) and item.strip())
    if value is None:
        return ""
    return str(value).strip()


def _as_text_list(value: object) -> list[str]:
    if isinstance(value, list):
        return [item.strip() for item in value if isinstance(item, str) and item.strip()]
    text = _as_text(value)
    return [text] if text else []


def _is_meaningful(text: str) -> bool:
    return bool(text) and text not in PROFILE_PLACEHOLDERS


class DemoCharacterProfiler:
    """本地规则人物小传提取器（默认，无需 API Key）。"""

    mode = "demo"

    def extract(self, chapters: list[Chapter]) -> list[dict]:
        return extract_character_profiles(chapters)


class AICharacterProfiler:
    """OpenAI-compatible 人物小传增强提取器。

    人物名单与出场章节仍由本地规则确定（稳定、可复现），LLM 只负责理解原文、补全
    性格、目标、人物关系和关键变化等需要语义理解的字段，避免模型新增/漏掉人物。
    """

    mode = "ai"

    def __init__(self, llm_client: LLMClient | None = None, client=None) -> None:
        self.llm_client = llm_client or LLMClient(
            client=client, usage_label="AI character profiles"
        )

    def extract(self, chapters: list[Chapter]) -> list[dict]:
        return self.enrich(chapters, extract_character_profiles(chapters))

    def enrich(
        self,
        chapters: list[Chapter],
        base_profiles: list[dict],
        *,
        warnings: list[str] | None = None,
    ) -> list[dict]:
        evidence = {p["name"]: {} for p in base_profiles}
        # Allow room for each structured answer. Do not resend a large chapter
        # for every handful of characters when the output window is generous.
        group_size = max(1, min(32, self.llm_client.context_window.output // 240))
        failures = 0
        for batch_no, batch in enumerate(_profile_windows(chapters), 1):
            people = [p for p in base_profiles if any(p["name"] in c.content for c in batch)]
            for start in range(0, len(people), group_size):
                try:
                    self._collect(batch, people[start : start + group_size], evidence, 0)
                    failures = 0
                except ValueError as exc:
                    if warnings is None:
                        raise
                    failures += 1
                    warnings.append(
                        f"人物小传第 {batch_no} 批《{batch[0].title}》"
                        f"第 {start // group_size + 1} 组未完成。{str(exc)[:160]}"
                    )
                    if is_fatal_error(exc) or failures >= 3:
                        warnings.append("已停止小传增强，保留已提取的字段和本地人物信息。")
                        break
            else:
                continue
            break
        return [self._merge_profile(p, evidence[p["name"]]) for p in base_profiles]

    def _collect(self, batch, people, evidence, depth):
        prompt = self._build_prompt(batch, people)
        try:
            content = self.llm_client.complete_json(prompt, prompt_id=CHARACTER_PROFILE_PROMPT)
        except ContextLimit as exc:
            if depth >= MAX_SPLIT_DEPTH:
                raise ValueError(f"人物小传在《{batch[0].title}》拆分达到上限。{exc}") from exc
            if len(people) > 1 and (exc.output or sum(len(c.content) for c in batch) < 256):
                cut = len(people) // 2
                for group in (people[:cut], people[cut:]):
                    self._collect(batch, group, evidence, depth + 1)
                return
            if len(batch) > 1:
                cut = len(batch) // 2
                pieces = (batch[:cut], batch[cut:])
            else:
                halves = bisect_text(batch[0].content)
                if not halves or len(batch[0].content) < 64:
                    raise ValueError(f"人物小传在《{batch[0].title}》无法继续拆分。{exc}") from exc
                pieces = [[Chapter(batch[0].title, text)] for text in halves]
            for part in pieces:
                self._collect(part, people, evidence, depth + 1)
            return
        try:
            payload = loads_json_object(content)
        except ValueError as exc:
            raise ValueError(f"AI 人物小传失败：模型返回的内容不是合法 JSON。{exc}") from exc

        raw_profiles = payload.get("profiles") if isinstance(payload, dict) else payload
        if not isinstance(raw_profiles, list):
            raise ValueError("AI 人物小传失败：模型没有返回 profiles 列表。")

        allowed = {p["name"] for p in people}
        for item in raw_profiles:
            if isinstance(item, dict):
                name = _as_text(item.get("name"))
                if name in allowed:
                    _combine_evidence(evidence[name], item)

    def _merge_profile(self, base: dict, ai: dict) -> dict:
        """以本地结果为基底，仅在 LLM 给出有意义内容时覆盖语义字段。"""
        merged = dict(base)
        candidates = {
            "role": _as_text(ai.get("role")),
            "personality": _as_text(ai.get("personality")),
            "goal": _as_text(ai.get("goal")),
            "key_change": _as_text(ai.get("key_change")),
        }
        for field, value in candidates.items():
            if _is_meaningful(value):
                merged[field] = value

        relationships = [
            item for item in _as_text_list(ai.get("relationships")) if _is_meaningful(item)
        ]
        if relationships:
            merged["relationships"] = relationships
        # name 与 appearance_chapters 保持本地权威值，杜绝 LLM 改名或新增人物。
        merged["name"] = base["name"]
        merged["appearance_chapters"] = base["appearance_chapters"]
        return merged

    def _build_prompt(self, chapters: list[Chapter], base_profiles: list[dict]) -> str:
        roster = [
            {
                "name": profile["name"],
                "appearance_chapters": [c.title for c in chapters if profile["name"] in c.content],
            }
            for profile in base_profiles
        ]
        source_text = "\n\n".join(f"{chapter.title}\n{chapter.content}" for chapter in chapters)
        return (
            "你是专业影视编剧和文学分析助手。只依据本批小说原文，为给定人物提取小传。"
            "缺乏证据的字段留空，只写本批发生的变化，不得推测后文。\n"
            '只返回可被 json.loads 解析的 JSON 对象，形如 {"profiles": [...]}，'
            "不要 Markdown、不要解释文字。\n"
            "人物列表是固定的：名字必须原样使用，不要新增、删除或合并人物，"
            "也不要把旁观群众、机构或地名当成人物。\n"
            "每个 profile 必须包含字段：name, role, personality, goal, relationships, key_change。\n"
            "- name：必须与给定人物列表中的名字完全一致；\n"
            "- role：该人物在故事中的定位（如 主角 / 反派 / 关键配角 / 配角），结合剧情判断；\n"
            "- personality：用顿号（、）连接的 2~4 个性格关键词，必须有原文依据，不要泛泛而谈；\n"
            "- goal：该人物在故事中的核心目标或动机，用一句话概括；\n"
            "- relationships：字符串数组，描述与其他人物的关系"
            '（如 "是高栋的下属"、"与周卫东对立"），没有可写空数组；\n'
            "- key_change：该人物的关键转变或人物弧光，用一句话概括；"
            '若原文没有明显转变，写"暂无明显转变"。\n'
            f"人物列表（含已识别的出场章节）：{json.dumps(roster, ensure_ascii=False)}\n"
            f"{DATA_FENCE_NOTICE}\n"
            f"小说原文：\n{source_text}\n（小说原文数据结束）"
        )


def get_character_profiler(mode: str = "demo", client=None) -> CharacterProfiler:
    if mode == "demo":
        return DemoCharacterProfiler()
    if mode == "ai":
        return AICharacterProfiler(client=client)
    raise ValueError(f"不支持的人物小传模式：{mode}")
