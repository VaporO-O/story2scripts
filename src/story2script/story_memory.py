"""Read-only, source-ordered memory built once per conversion, before any workers run."""

from __future__ import annotations

import hashlib
import json
import re
from bisect import bisect_left
from dataclasses import dataclass

from .logic_engine import effect_facts
from .logic_models import Event
from .plot_extraction import ActionReader
from .rag import _snippet_for_query, _tokenize
from .screenplay import GlobalStoryState
from .task_context import ContextManager, EvidenceItem


@dataclass(frozen=True)
class Part:
    chapter: int
    index: int
    text: str

    @property
    def id(self):
        return f"ch{self.chapter}-part{self.index}"

    @property
    def props(self):
        return ()  # Novel input has no screenplay prop annotations.


@dataclass(frozen=True)
class StateChange:
    source: str
    subject: str
    predicate: str
    target: str
    value: str
    quote: str


@dataclass(frozen=True)
class Snapshot:
    version: str
    before: str
    facts: tuple[StateChange, ...]
    recent: str
    related: str
    chapter: str
    book: str

    def compact(self, query: str, capacity: int = 3000):
        # This snapshot has already been cut at the source cursor. Retain
        # near-boundary text for pronouns even when the older evidence shrinks.
        pool = [
            EvidenceItem("related", "source", self.related, 0, self.version),
            EvidenceItem("chapter", "summary", self.chapter, 0, self.version),
            EvidenceItem("book", "summary", self.book, 0, self.version),
        ]
        pool.extend(
            EvidenceItem(str(i), "fact", f.quote[:80], i, self.version)
            for i, f in enumerate(self.facts)
        )
        selection = ContextManager("adapt", query[:400], version=self.version).select(
            pool, before=len(self.facts) + 1, capacity=capacity, limit=10
        )
        chosen = {item.key for item in selection.items}
        facts = [self.facts[int(item.key)] for item in selection.items if item.kind == "fact"]
        return {
            "上段末尾": self.recent,
            "同章检索": self.related if "related" in chosen else "",
            "本章前情": self.chapter if "chapter" in chosen else "",
            "此前各章提要": self.book if "book" in chosen else "",
            "原文状态线索": [
                [f.source, f.subject, f.predicate, f.target, f.value, f.quote[:80]] for f in facts
            ],
        }


def _digest(lines: list[str], limit: int) -> str:
    """Extract opening, turning point and closing excerpts, with source ids."""
    if not lines:
        return ""
    selected = list(dict.fromkeys([lines[0], lines[len(lines) // 2], lines[-1]]))
    width = (limit - len(selected) + 1) // len(selected)
    return "…".join(line[:width] for line in selected)


def _summary(part: Part) -> str:
    lines = [x.strip() for x in re.split(r"(?<=[。！？])|\n+", part.text) if x.strip()]
    return f"{part.id} " + _digest(lines, 120)


class StoryMemory:
    """A cursor is a zero-based position in the normalized conversion stream.

    Snapshots read only positions strictly before the cursor. A new source or
    segmentation creates a new version, with no process-global mutable state.
    """

    def __init__(self, parts: list[Part], state: GlobalStoryState):
        self.parts = tuple(parts)
        self.version = hashlib.sha256(
            json.dumps([(p.id, p.text) for p in parts], ensure_ascii=False).encode()
        ).hexdigest()
        self._first: dict[str, int] = {}
        self._starts: dict[int, int] = {}
        self._changes: dict[tuple, list[tuple[int, StateChange]]] = {}
        self._summaries = []
        self._chapters = []
        self._book_before = {}
        self._tokens = []
        reader = ActionReader(state.characters)
        names = {item.name for item in [*state.characters, *state.locations]}
        for pos, part in enumerate(parts):
            if part.index == 1:
                self._starts[part.chapter] = pos
                self._book_before[part.chapter] = _digest(self._chapters, 420)
            for name in tuple(names):
                if name in part.text:
                    self._first[name] = pos
                    names.remove(name)
            self._tokens.append(set(_tokenize(part.text)))
            self._summaries.append(_summary(part))
            if pos + 1 == len(parts) or parts[pos + 1].chapter != part.chapter:
                start = self._starts[part.chapter]
                self._chapters.append(_digest(self._summaries[start:], 300))
            self._record(pos, part, reader)

    def _record(self, pos: int, part: Part, reader: ActionReader):
        def name(key):
            return reader.entities[key].name if key in reader.entities else key

        # No model calls, inferred opening conditions, or generated scene text.
        for i, (args, ref, _) in enumerate(reader.events(part, 0, part.text)):
            event = Event(id=f"{part.id}-{i}", evidence=[ref], **args)
            if event.item:
                reader.known_items.add(name(event.item))
            for fact in effect_facts(event):
                change = StateChange(
                    part.id,
                    name(fact.subject),
                    fact.predicate,
                    name(fact.target),
                    name(fact.value),
                    ref.quote,
                )
                self._changes.setdefault(fact.key(), []).append((pos, change))
        reader.unresolved.clear()

    def visible(self, name: str, pos: int, current: str) -> bool:
        return self._first.get(name, pos) < pos or name in current

    def snapshot(self, pos: int, query: str | None = None) -> Snapshot:
        if not 0 <= pos < len(self.parts):
            raise IndexError("片段位置越界")
        part = self.parts[pos]
        start = self._starts[part.chapter]
        query_tokens = set(_tokenize((query or part.text)[:400]))
        # Keep the nearest boundary for pronouns, and search older passages
        # within this chapter only. No later text participates in ranking.
        previous = self.parts[pos - 1] if pos > start else None
        recent = f"{previous.id} {previous.text[-240:]}" if previous else ""
        related = ""
        candidates = ((len(query_tokens & self._tokens[i]), i) for i in range(start, pos - 1))
        score, index = max(candidates, default=(0, 0))
        if score:
            other = self.parts[index]
            snippet, _, _ = _snippet_for_query(other.text, (query or part.text)[:400])
            related = f"{other.id} {snippet}"
        latest = []
        for history in self._changes.values():
            end = bisect_left(history, pos, key=lambda entry: entry[0])
            if end:
                latest.append(history[end - 1])
        latest.sort(key=lambda entry: entry[0])
        return Snapshot(
            self.version,
            part.id,
            tuple(change for _, change in latest),
            recent,
            related,
            _digest(self._summaries[start:pos], 300),
            self._book_before[part.chapter],
        )
