"""Task-dependent selection of source-backed evidence. No generation or writes."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Literal

from .context_window import ContextLimit
from .rag import _tokenize


Task = Literal["qa", "adapt", "extract", "rewrite", "causal", "review", "profile"]
# Hard constraints (target text and passed-in instructions) stay outside this
# optional evidence pool. Scores never override a temporal boundary.
PRIORITIES = {
    "qa": {"source": 3, "summary": 1},
    "adapt": {"recent": 5, "fact": 3, "source": 2, "summary": 1},
    "extract": {"recent": 6, "action": 3, "fact": 2},
    "rewrite": {"dependency": 5, "fact": 4, "recent": 3, "source": 2, "summary": 1},
    "causal": {"dependency": 6, "fact": 5, "action": 3, "source": 2},
    "review": {"fact": 5, "dependency": 5, "recent": 2, "summary": 1},
    "profile": {"action": 4, "fact": 4, "source": 3, "summary": 1},
}


@dataclass(frozen=True)
class EvidenceItem:
    key: str
    kind: str
    text: str
    position: int
    version: str = ""


@dataclass(frozen=True)
class Selection:
    items: tuple[EvidenceItem, ...]
    excluded: tuple[tuple[str, str], ...]
    used: int


def _terms(text):
    return set(_tokenize(text))


def _weight(tokens):
    return sum(1 if len(w) == 1 else 5 for w in tokens)


def focused_excerpt(text: str, query: str, limit: int = 150) -> tuple[str, int]:
    """Choose a contiguous high-overlap sentence window. Keep source offsets."""
    if len(text) <= limit:
        return text, 0
    terms = _terms(query)
    boundaries = [0, *(m.end() for m in re.finditer(r"[。！？\n]", text))]
    starts = {max(0, min(p, len(text) - limit)) for p in boundaries}
    starts.update(range(0, len(text) - limit + 1, max(1, limit // 3)))
    # Prefer full sentences at ties, preserving a little context on each side.
    start = max(
        sorted(starts),
        key=lambda p: (_weight(terms & _terms(text[p : p + limit])), p in boundaries),
    )
    return text[start : start + limit], start


class ContextManager:
    def __init__(self, task: Task, query: str, *, version: str = ""):
        self.task = task
        self.terms = _terms(query)
        self.weight = max(1, _weight(self.terms))
        self.version = version

    def select(
        self,
        candidates: list[EvidenceItem],
        *,
        before: int,
        capacity: int,
        limit: int,
        chronological: bool = False,
    ) -> Selection:
        """Filter first, then prefer useful, non-redundant, affordable evidence."""
        priorities = PRIORITIES[self.task]
        eligible = []
        excluded = []
        for order, item in enumerate(candidates):
            if item.version != self.version:
                excluded.append((item.key, "version"))
            elif item.position >= before:
                excluded.append((item.key, "future"))
            elif item.kind not in priorities or not item.text.strip():
                excluded.append((item.key, "type"))
            else:
                terms = _terms(item.text)
                relevance = _weight(self.terms & terms) / self.weight
                recency = 1 / max(1, before - item.position)
                rank = 1 / (order + 1) if item.kind == "source" else recency
                score = priorities[item.kind] + 8 * relevance + 0.7 * rank
                eligible.append((score, item, terms))
        covered = set()
        chosen = []
        seen = set()
        used = 0
        while eligible and len(chosen) < limit:

            def utility(row):
                score, _, terms = row
                novelty = _weight((terms & self.terms) - covered) / self.weight
                return score + 6 * novelty

            best = max(eligible, key=utility)
            eligible.remove(best)
            _, item, terms = best
            cost = len(json.dumps([item.key, item.text], ensure_ascii=False).encode("utf8"))
            if item.text in seen:
                excluded.append((item.key, "duplicate"))
            elif used + cost > capacity:
                excluded.append((item.key, "budget"))
            else:
                seen.add(item.text)
                used += cost
                covered.update(terms)
                chosen.append(item)
        excluded.extend((item.key, "budget") for _, item, _ in eligible)
        if chronological:
            chosen.sort(key=lambda item: item.position)
        return Selection(tuple(chosen), tuple(excluded), used)


@dataclass(frozen=True)
class QAPlan:
    prompt: str
    hits: list[dict]
    summary: str
    dropped: int
    initial_bytes: int
    prompt_bytes: int


def qa_prompt(question, hits, summary):
    from .security import DATA_FENCE_NOTICE

    return (
        "只根据候选小说原文回答。提要只作导航，不作证据。不得使用未来剧情或外部知识。"
        "缺乏任一必要证据时 abstained=true，answer 写依据不足，citations=[]。"
        "否则按提问顺序简短作答，每个事实引用对应 doc_id 和包含答案及上下文的逐字连续原文。"
        '只返回 JSON：{"answer":"回答","abstained":false,'
        '"citations":[{"doc_id":"来源编号","quote":"连续原文"}]}。\n'
        + DATA_FENCE_NOTICE
        + "\n"
        + json.dumps(
            {
                "question": question,
                "outline": summary,
                "evidence": [{"doc_id": h["doc_id"], "snippet": h["snippet"]} for h in hits],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
    )


def prepare_qa(question, docs, hits, *, variant="task", top_k=5, capacity=4200):
    """docs must represent the visible prefix. Recheck membership and spans."""
    from .story_memory import Part, _digest, _summary

    if variant not in ("rag", "layered", "task"):
        raise ValueError("未知的上下文策略")
    visible = {d.doc_id: (i, d) for i, d in enumerate(docs) if d.kind == "chunk"}
    options = {}
    candidates = []
    for h in hits:
        if h["doc_id"] not in visible:
            continue
        i, doc = visible[h["doc_id"]]
        start = h["snippet_start"]
        snippet = h["snippet"]
        if doc.text[start : start + len(snippet)] != snippet:
            continue
        if variant == "task":
            snippet, start = focused_excerpt(doc.text, question)
        options[doc.doc_id] = {
            **h,
            "snippet": snippet,
            "snippet_start": start,
            "snippet_end": start + len(snippet),
        }
        candidates.append(EvidenceItem(doc.doc_id, "source", snippet, i))
    if variant == "task":
        chosen = ContextManager("qa", question).select(
            candidates, before=len(docs), capacity=capacity, limit=top_k
        )
        selected = [options[item.key] for item in chosen.items]
    else:
        selected = list(options.values())[:top_k]
    summary = ""
    digests = []
    if variant != "rag":
        chapters = {}
        for i, d in visible.values():
            chapter = chapters.setdefault(d.chapter_index, [])
            chapter.append(_summary(Part(d.chapter_index, len(chapter) + 1, d.text)))
        digests = [_digest(lines, 200) for lines in chapters.values()]
        summary = _digest(digests, 320)
    initial = qa_prompt(question, selected, summary)
    prompt = initial
    dropped = 0
    while len(prompt.encode()) > capacity:
        if len(summary) > 100:
            summary = _digest(digests, max(90, len(summary) // 2))
        elif len(selected) > 1:
            selected.pop()
        elif summary:
            summary = ""
        else:
            raise ContextLimit("问答预算无法容纳问题及完整引文。")
        dropped += 1
        prompt = qa_prompt(question, selected, summary)
    return QAPlan(prompt, selected, summary, dropped, len(initial.encode()), len(prompt.encode()))
