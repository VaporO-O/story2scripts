from .agent import AgentSessionStore, run_task
from .api_models import AgentJobStatusResponse
from .api_models import AgentRunRequest
from .api_models import AgentRunResponse
from .job_store import DurableJobStore
from .metrics import metrics
from .security import screen_agent_goal
from .yaml_export import screenplay_from_yaml, screenplay_to_yaml


class AgentJobStore(DurableJobStore):
    """Agent 运行任务队列：持久化、可恢复；与转换任务共用一个 SQLite 库，
    但保持独立线程池，避免与转换任务互相阻塞。"""

    kind = "agent_run"
    request_model = AgentRunRequest
    result_model = AgentRunResponse
    response_model = AgentJobStatusResponse
    queued_stage = "等待执行"
    queued_message = "Agent 任务已创建，等待后端开始处理。"
    complete_stage = "执行完成"
    fail_stage = "执行失败"

    def _execution_request(self, job_id: str) -> AgentRunRequest:
        return self._request_for(job_id)

    def _run(self, job_id: str) -> None:
        request = self._execution_request(job_id)
        reached_run = False
        try:
            self._update(job_id, progress=5, stage="安全检查")
            screen_agent_goal(request.goal)

            self._update(job_id, progress=10, stage="解析剧本")
            try:
                screenplay = screenplay_from_yaml(request.yaml_text)
            except Exception as exc:
                raise ValueError(f"YAML 校验失败：{exc}") from exc

            self._update(
                job_id,
                progress=15,
                stage="Agent 启动",
                message="正在解析目标并选择执行策略。",
            )

            def progress_cb(step: int, max_steps: int, note: str) -> None:
                progress = 15 + int(75 * step / max(1, max_steps))
                self._update(job_id, progress=progress, stage="Agent 执行中", message=note)

            reached_run = True
            outcome = run_task(
                screenplay,
                request.goal,
                mode=request.mode,
                threshold=request.threshold,
                strategy=request.strategy,
                max_steps=request.max_steps,
                plot_mode=request.plot_mode,
                max_rounds=request.max_rounds,
                max_steps_per_agent=request.max_steps_per_agent,
                budget=request.budget,
                novel_text=request.novel_text,
                progress_cb=progress_cb,
                session_store=AgentSessionStore() if request.save_session else None,
            )

            self._update(job_id, progress=95, stage="导出结果", message="正在导出剧本与轨迹。")
            result = self.result_model(
                result=outcome.result,
                screenplay=outcome.screenplay,
                yaml_text=screenplay_to_yaml(outcome.screenplay),
                report=outcome.report,
                continuity_findings=getattr(outcome, "continuity_findings", []),
            )
            self._complete(job_id, result)
        except Exception as exc:
            error = str(exc) if isinstance(exc, ValueError) else f"Agent 任务失败：{exc}"
            self._fail(job_id, error)
            if not reached_run:
                self._record_pre_run_failure(request.mode, error)

    def _complete_message(self, result: AgentRunResponse) -> str:
        return result.result.message or "Agent 执行完成。"

    def _record_pre_run_failure(self, mode: str, error: str) -> None:
        # Agent 循环内的成败（含异常）由 AdaptationAgent.run 记录；这里只补
        # 没进入循环就失败的任务（YAML 解析失败、模式非法），避免漏计。
        metrics.record_task(
            self.kind,
            mode=mode,
            ok=False,
            error=error,
            extra={"status": "not_started"},
        )


agent_jobs = AgentJobStore()
