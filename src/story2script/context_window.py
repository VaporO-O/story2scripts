"""Per-generation limits, independent of the shared run budget."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache

MAX_SPLIT_DEPTH = 5


class ContextLimit(ValueError):
    """A smaller input or a smaller unit of work may succeed."""

    def __init__(self, message: str, *, output: bool = False):
        super().__init__(message)
        self.output = output
        self.error_kind = "truncated" if output else "context_length"


@lru_cache(maxsize=4)
def _encoding(name: str):
    try:
        import tiktoken

        return tiktoken.get_encoding(name)
    except (ImportError, ValueError, OSError) as exc:
        raise ValueError("请安装 story2script[tokens] 并检查 AI_TOKEN_ENCODING。") from exc


@dataclass(frozen=True)
class ContextWindow:
    window: int
    output: int
    margin: int
    encoding: str = ""

    def __post_init__(self):
        if self.output < 1 or self.margin < 0 or self.input_limit < 1:
            raise ValueError("AI_CONTEXT_WINDOW 必须大于输出预留和安全余量之和。")

    @property
    def input_limit(self):
        return self.window - self.output - self.margin

    def count(self, body: dict) -> int:
        # Include the protocol envelope, schema, escaping, model and formatting.
        text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        if self.encoding:
            return len(_encoding(self.encoding).encode_ordinary(text))
        return len(text.encode("utf-8"))

    def check(self, body: dict) -> None:
        n = self.count(body)
        if n > self.input_limit:
            method = self.encoding or "UTF-8 字节上界"
            raise ContextLimit(
                f"请求超出上下文预算（{method}估算 {n}，可用 {self.input_limit}，"
                f"输出预留 {self.output}，安全余量 {self.margin}）。"
            )


def provider_overflow(payload: object) -> bool:
    """Only recognize explicit context failures. Never reflect provider text."""
    if not isinstance(payload, dict):
        return False
    error = payload.get("error") or payload
    if not isinstance(error, dict):
        return False
    for field in ("type", "code"):
        if str(error.get(field, "")).lower() in (
            "context_length_exceeded",
            "context_window_exceeded",
            "prompt_too_long",
            "input_too_long",
            "max_context_length_exceeded",
        ):
            return True
    return bool(
        re.search(
            r"maximum context length|context (?:length|window) (?:has been )?exceeded|"
            r"(?:prompt|input) (?:is )?too long|超出.{0,8}上下文(?:长度|窗口)",
            str(error.get("message", "")),
            re.I,
        )
    )


def bisect_text(text: str) -> tuple[str, str] | None:
    """Choose a balanced natural boundary. Never drop or overlap source characters."""
    mid = len(text) // 2
    if not mid:
        return None
    for pattern in (r'[。！？；.!?][”」"]?|\n+', r"[，,、]"):
        cuts = [
            m.end()
            for m in re.finditer(pattern, text)
            if len(text) / 4 <= m.end() <= 3 * len(text) / 4
        ]
        if cuts:
            mid = min(cuts, key=lambda pos: abs(pos - mid))
            break
    left, right = text[:mid], text[mid:]
    return (left, right) if left.strip() and right.strip() else None
