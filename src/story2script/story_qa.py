"""Evidence-grounded questions about a novel, with verifiable citations."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from .llm_client import LLMClient, loads_json_object
from .parser import parse_chapters
from .rag import build_story_knowledge
from .security import screen_chat_message
from .task_context import prepare_qa
from .context_window import ContextLimit


class EvidenceCitation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doc_id: str
    quote: str = Field(min_length=1)


class GroundedAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answer: str
    abstained: bool
    citations: list[EvidenceCitation] = Field(default_factory=list)


def answer_story_question(
    novel_text: str,
    query: str,
    *,
    mode: str = "demo",
    retrieval: str = "auto",
    top_k: int = 5,
    before_chapter: int | None = None,
    rerank: bool = False,
    client=None,
) -> dict:
    screen_chat_message(query)
    top_k = max(1, int(top_k))
    chapters = parse_chapters(novel_text)
    if before_chapter is not None and not 1 <= before_chapter <= len(chapters) + 1:
        raise ValueError("前文范围必须在第 1 章到全文结束之间。")
    llm = LLMClient(client=client, usage_label="AI story QA") if mode == "ai" else None
    # Exclude future chapters before IDF, embeddings and outline construction.
    visible = chapters if before_chapter is None else chapters[: before_chapter - 1]
    knowledge = build_story_knowledge(visible, mode=mode, llm_client=llm, retrieval=retrieval)
    hits = knowledge.search(
        query,
        top_k=top_k if not llm or rerank else min(20, 4 * top_k),
        before_chapter=before_chapter,
        kinds=("chunk",),
        rerank=rerank,
    )
    response = {
        "retriever": knowledge.retriever_kind,
        "hits": hits,
        "answer": "在指定原文范围内没有找到可用依据。",
        "abstained": True,
        "citations": [],
        "answer_kind": "generated" if llm else "excerpts",
        "warnings": list(knowledge.warnings),
        "stats": knowledge.stats(),
    }
    if knowledge.query_warning:
        response["warnings"].append(knowledge.query_warning)
    if not hits:
        return response
    if any(hit["rerank_status"] == "failed_using_retrieval_order" for hit in hits):
        response["warnings"].append("重排序失败，本次使用初始检索顺序。")
    if llm is None:
        response.update(
            answer="以下是检索到的相关原文，请结合上下文核对。",
            abstained=False,
            citations=[
                {"doc_id": hit["doc_id"], "chapter": hit["chapter"], "quote": hit["snippet"]}
                for hit in hits
            ],
        )
        return response
    capacity = min(4200, llm.context_window.input_limit)
    for attempt in range(3):
        plan = prepare_qa(query, knowledge.docs, hits, top_k=top_k, capacity=capacity)
        if not plan.hits:
            response["hits"] = []
            return response
        try:
            content = llm.complete_json(plan.prompt, prompt_id="rag.answer", temperature=0)
            break
        except ContextLimit as exc:
            if exc.output or attempt == 2:
                raise
            capacity = plan.prompt_bytes * 3 // 4
    hits = response["hits"] = plan.hits
    answer = GroundedAnswer.model_validate(loads_json_object(content))
    if answer.abstained:
        response["answer"] = answer.answer or response["answer"]
        return response
    known = {hit["doc_id"]: hit for hit in hits}
    if (
        not answer.answer.strip()
        or not answer.citations
        or any(
            citation.doc_id not in known
            or not citation.quote.strip()
            or citation.quote not in known[citation.doc_id]["snippet"]
            for citation in answer.citations
        )
    ):
        response["answer"] = "模型回答未提供可核对的原文引用，请查看检索片段或调整问题。"
        response["warnings"].append("引用校验失败，未采纳模型答案。")
        return response
    response.update(
        answer=answer.answer,
        abstained=False,
        citations=[
            {**citation.model_dump(), "chapter": known[citation.doc_id]["chapter"]}
            for citation in answer.citations
        ],
    )
    return response
