"""Manage persistent vector snapshots independently of Redis response caching."""

import anyio
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .api_models import (
    RagQueryRequest,
    RagQueryResponse,
    StoryQuestionRequest,
    StoryQuestionResponse,
)
from .story_qa import answer_story_question
from .story_state import extract_global_story_state
from .parser import parse_chapters
from .rag import build_story_knowledge
from .security import redact_secrets
from .vector_store import (
    VectorStoreError,
    database_path,
    delete_index,
    list_indexes,
    namespace,
    storage_mode,
)

router = APIRouter(prefix="/api/rag", tags=["rag"])


class BuildIndexRequest(BaseModel):
    novel_text: str = Field(min_length=1, max_length=2_000_000)


@router.get("/indexes")
def get_indexes():
    try:
        return {
            "backend": "sqlite-vec",
            "configured_storage": storage_mode(),
            "namespace": namespace(),
            "exists": database_path().exists(),
            "indexes": list_indexes(),
        }
    except VectorStoreError as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, redact_secrets(str(exc))) from exc


@router.post("/indexes")
def build_index(request: BuildIndexRequest):
    try:
        if storage_mode() != "sqlite":
            raise ValueError("当前 RAG_STORAGE=memory，请启用 sqlite 后再建立持久化索引。")
        knowledge = build_story_knowledge(
            parse_chapters(request.novel_text), mode="ai", retrieval="embedding"
        )
        if not knowledge.storage_info.get("persistent"):
            raise ValueError(
                "；".join(knowledge.warnings) or "Embedding 模型不可用，尚未建立向量库。"
            )
        return knowledge.stats()
    except ValueError as exc:
        raise HTTPException(422, redact_secrets(str(exc))) from exc


@router.delete("/indexes/{index_id}")
def remove_index(index_id: str):
    try:
        delete_index(index_id)
        return {
            "deleted": index_id,
            "message": "已删除该索引及不再共享的向量，原小说和剧本未修改。",
        }
    except KeyError as exc:
        raise HTTPException(404, "当前命名空间下没有该索引。") from exc
    except VectorStoreError as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/query", response_model=RagQueryResponse)
def query_story_knowledge(request: RagQueryRequest) -> RagQueryResponse:
    try:
        chapters = parse_chapters(request.novel_text)
        if request.before_chapter and request.before_chapter > len(chapters) + 1:
            raise ValueError("前文范围超出小说章节。")
        knowledge = build_story_knowledge(
            chapters,
            extract_global_story_state(chapters),
            mode=request.mode,
            retrieval=request.retrieval,
        )
        hits = knowledge.search(
            request.query,
            top_k=request.top_k,
            before_chapter=request.before_chapter,
            rerank=request.rerank,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"RAG 查询失败：{exc}") from exc

    return RagQueryResponse(retriever=knowledge.retriever_kind, stats=knowledge.stats(), hits=hits)


@router.post("/answer", response_model=StoryQuestionResponse)
async def answer_novel_question(request: StoryQuestionRequest) -> StoryQuestionResponse:
    try:
        result = await anyio.to_thread.run_sync(
            lambda: answer_story_question(**request.model_dump())
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail=f"故事问答失败：{redact_secrets(str(exc))}"
        ) from exc
    return StoryQuestionResponse(**result)
