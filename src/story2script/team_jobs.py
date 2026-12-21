"""Compatibility queue for existing team jobs and clients. Execution is shared."""

from .agent_jobs import AgentJobStore
from .api_models import AgentRunRequest, TeamJobStatusResponse, TeamRunRequest, TeamRunResponse


class TeamJobStore(AgentJobStore):
    kind = "team_run"
    request_model = TeamRunRequest
    result_model = TeamRunResponse
    response_model = TeamJobStatusResponse
    queued_stage = "等待执行"
    queued_message = "协作任务已创建，等待后端开始处理。"
    complete_stage = "协作完成"
    fail_stage = "协作失败"

    def _execution_request(self, job_id: str) -> AgentRunRequest:
        request = self._request_for(job_id)
        return AgentRunRequest(strategy="team", **request.model_dump())

    def _complete_message(self, result: TeamRunResponse) -> str:
        return result.result.message or "协作完成。"


team_jobs = TeamJobStore()
