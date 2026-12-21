"""Agent routing, execution and saved sessions, including the legacy team endpoints."""

from fastapi import APIRouter, Header, HTTPException

from .agent import AgentSessionStore, choose_route
from .agent.models import RouteDecision
from .agent.plot import PlotAnalysis, run_plot_analysis
from .agent_jobs import agent_jobs
from .team_jobs import team_jobs
from .api_models import (
    AgentJobStartResponse,
    AgentJobStatusResponse,
    AgentRunRequest,
    AgentSessionDetailResponse,
    AgentSessionListResponse,
    PlotExtractionRequest,
    PlotSimulationRequest,
    TeamJobStartResponse,
    TeamJobStatusResponse,
    TeamRunRequest,
)
from .yaml_export import screenplay_from_yaml, screenplay_to_yaml

router = APIRouter(prefix="/api/agent", tags=["agent"])


@router.post("/plot/extract", response_model=PlotAnalysis)
def extract_plot(request: PlotExtractionRequest) -> PlotAnalysis:
    """Extract cited events and replay the current draft without persisting it."""
    try:
        script = screenplay_from_yaml(request.yaml_text)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"YAML 校验失败：{exc}") from exc
    return run_plot_analysis(script, plot_mode=request.plot_mode, budget=request.budget)


@router.post("/plot/simulate")
def simulate_plot(request: PlotSimulationRequest) -> dict:
    try:
        script = screenplay_from_yaml(request.yaml_text)
        return run_plot_analysis(
            script,
            change=request.change.model_dump(),
            plot_mode=request.plot_mode,
            budget=request.budget,
        )
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/route", response_model=RouteDecision)
def preview_agent_route(request: AgentRunRequest) -> RouteDecision:
    try:
        return choose_route(
            screenplay_from_yaml(request.yaml_text),
            request.goal,
            mode=request.mode,
            strategy=request.strategy if "strategy" in request.model_fields_set else "auto",
            threshold=request.threshold,
            budget=request.budget,
            plot_mode=request.plot_mode,
        )
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/runs", response_model=AgentJobStartResponse)
def start_agent_run(
    request: AgentRunRequest, idempotency_key: str = Header(default="")
) -> AgentJobStartResponse:
    snapshot = agent_jobs.create(request, idempotency_key=idempotency_key)
    return AgentJobStartResponse(
        job_id=snapshot.job_id,
        status=snapshot.status,
        progress=snapshot.progress,
        stage=snapshot.stage,
        message=snapshot.message,
    )


@router.get("/runs/{job_id}", response_model=AgentJobStatusResponse)
def get_agent_run(job_id: str) -> AgentJobStatusResponse:
    if not agent_jobs.has_job(job_id):
        raise HTTPException(status_code=404, detail="Agent 任务不存在。")
    return agent_jobs.snapshot(job_id)


@router.post("/runs/{job_id}/cancel", response_model=AgentJobStatusResponse)
def cancel_agent_run(job_id: str) -> AgentJobStatusResponse:
    if not agent_jobs.has_job(job_id):
        raise HTTPException(status_code=404, detail="Agent 任务不存在。")
    try:
        agent_jobs.cancel(job_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return agent_jobs.snapshot(job_id)


@router.get("/sessions", response_model=AgentSessionListResponse)
async def list_agent_sessions() -> AgentSessionListResponse:
    return AgentSessionListResponse(sessions=AgentSessionStore().list_sessions())


@router.post("/teams/runs", response_model=TeamJobStartResponse)
def start_team_run(
    request: TeamRunRequest, idempotency_key: str = Header(default="")
) -> TeamJobStartResponse:
    snapshot = team_jobs.create(request, idempotency_key=idempotency_key)
    return TeamJobStartResponse(
        job_id=snapshot.job_id,
        status=snapshot.status,
        progress=snapshot.progress,
        stage=snapshot.stage,
        message=snapshot.message,
    )


@router.get("/teams/runs/{job_id}", response_model=TeamJobStatusResponse)
def get_team_run(job_id: str) -> TeamJobStatusResponse:
    if not team_jobs.has_job(job_id):
        raise HTTPException(status_code=404, detail="协作任务不存在。")
    return team_jobs.snapshot(job_id)


@router.post("/teams/runs/{job_id}/cancel", response_model=TeamJobStatusResponse)
def cancel_team_run(job_id: str) -> TeamJobStatusResponse:
    if not team_jobs.has_job(job_id):
        raise HTTPException(status_code=404, detail="协作任务不存在。")
    try:
        team_jobs.cancel(job_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return team_jobs.snapshot(job_id)


@router.get("/teams/sessions", response_model=AgentSessionListResponse)
async def list_team_sessions() -> AgentSessionListResponse:
    return AgentSessionListResponse(sessions=AgentSessionStore().list_team_sessions())


@router.get("/sessions/{session_id}", response_model=AgentSessionDetailResponse)
async def get_agent_session(session_id: str) -> AgentSessionDetailResponse:
    try:
        store = AgentSessionStore()
        data = (
            store.load_team(session_id) if session_id.startswith("mag-") else store.load(session_id)
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return AgentSessionDetailResponse(
        session_id=data["session_id"],
        saved_at=data["saved_at"],
        goal=data["goal"],
        status=data["status"],
        result=data["result"],
        screenplay=data["screenplay"],
        yaml_text=screenplay_to_yaml(data["screenplay"]),
        report=data["report"],
    )
