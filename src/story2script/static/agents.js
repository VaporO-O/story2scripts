const agentGoalInput = document.querySelector("#agentGoalInput");
const agentModeInput = document.querySelector("#agentModeInput");
const agentThresholdInput = document.querySelector("#agentThresholdInput");
const agentMaxStepsInput = document.querySelector("#agentMaxStepsInput");
const agentSaveSessionInput = document.querySelector("#agentSaveSessionInput");
const runAgentButton = document.querySelector("#runAgentButton");
const listAgentSessionsButton = document.querySelector("#listAgentSessionsButton");
const agentProgress = document.querySelector("#agentProgress");
const agentProgressStage = document.querySelector("#agentProgressStage");
const agentProgressPercent = document.querySelector("#agentProgressPercent");
const agentProgressBar = document.querySelector("#agentProgressBar");
const agentProgressMessage = document.querySelector("#agentProgressMessage");
const agentEmptyState = document.querySelector("#agentEmptyState");
const agentSummary = document.querySelector("#agentSummary");
const agentTrace = document.querySelector("#agentTrace");
const agentSessions = document.querySelector("#agentSessions");
const teamMaxRoundsInput = document.querySelector("#teamMaxRoundsInput");
const teamFindings = document.querySelector("#teamFindings");
const teamMessages = document.querySelector("#teamMessages");
const AGENT_STATUS_LABELS = {
  completed: "已完成",
  unmet: "目标未达成",
  budget_exhausted: "预算耗尽",
  failed: "已失败",
};

const ROLE_LABELS = {
  supervisor: "主管",
  reviewer: "审校",
  continuity: "一致性",
  adapter: "改编",
};

const SEVERITY_LABELS = { high: "严重", medium: "中等", low: "轻微" };

function setAgentProgress(snapshot, isError = false) {
  const progress = Math.max(0, Math.min(100, snapshot.progress || 0));
  agentProgress.classList.remove("hidden");
  agentProgress.classList.toggle("is-error", isError || snapshot.status === "failed");
  agentProgressStage.textContent = snapshot.stage || "执行中";
  agentProgressPercent.textContent = `${progress}%`;
  agentProgressBar.style.width = `${progress}%`;
  agentProgressMessage.textContent = snapshot.message || snapshot.error || "Agent 任务正在处理。";
}

function resetAgentProgress() {
  setAgentProgress({
    status: "queued",
    progress: 0,
    stage: "等待执行",
    message: "Agent 任务已准备启动。",
  });
}

function agentMetric(label, value) {
  const chip = createElement("span", "agent-metric");
  chip.append(
    createElement("span", "agent-metric-label", label),
    createElement("strong", "agent-metric-value", `${value}`),
  );
  return chip;
}

const plotPanel = document.getElementById("plotSimulation");
const plotScene = document.getElementById("simulationScene");
const plotCharacter = document.getElementById("simulationCharacter");
const plotOperation = document.getElementById("simulationOperation");
const plotResult = document.getElementById("plotResult");
const extractionResult = document.getElementById("extractionResult");
const plotHybrid = document.getElementById("plotHybrid");
const plotMode = () => plotHybrid.checked ? "hybrid" : "local";

function plotRequestOptions(mode) {
  const budget = taskBudget();
  return { plot_mode: mode, budget };
}

function renderPlotUsage(container, data) {
  const usage = data.usage;
  if (usage) {
    const parts = [`实际请求 ${usage.calls} 次`, `${usage.input_tokens + usage.output_tokens} Token`];
    if (usage.estimated_calls) parts.push("含估算用量");
    if (usage.estimated_cost != null) parts.push(`预估费用 ${usage.estimated_cost.toFixed(6)}`);
    if (usage.stopped_by) parts.push(`触发上限 ${usage.stopped_by}`);
    container.appendChild(createElement("p", "", parts.join(" · ")));
  }
  for (const warning of data.warnings || []) container.appendChild(createElement("p", "", warning));
}

plotHybrid.addEventListener("change", () => {
  extractionResult.replaceChildren();
  plotResult.replaceChildren();
  document.getElementById("routePreview").textContent = "";
});

function preparePlotSimulation(script) {
  plotResult.replaceChildren();
  extractionResult.replaceChildren();
  plotPanel.classList.remove("hidden");
  document.getElementById("simulatePlot").disabled = !script.characters.length;
  plotScene.replaceChildren(...script.scenes.map((s) => new Option(s.id, s.id)));
  plotCharacter.replaceChildren(...script.characters.map((c) => new Option(c.name, c.id)));
}

function describePlotIssue(issue, names = {}) {
  const logic = latestScreenplay?.plot_state?.logic;
  const name = (id) => names[id] || logic?.entities.find((e) => e.id === id)?.name || id || "未知";
  const descriptions = (issue.checks || []).map(({ expected, actual }) => {
    if (expected.predicate === "owner") {
      return `${name(expected.value)}需要持有${name(expected.subject)}，当前持有人为${name(actual)}`;
    }
    if (expected.predicate === "available" && expected.value === "true" && actual === "false") {
      return `${name(expected.subject)}已无法参与本场行动`;
    }
    return "";
  });
  return descriptions.length && descriptions.every(Boolean) ? descriptions.join("。") : issue.message;
}

document.getElementById("extractPlot").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const script = yamlOutput.value;
  const mode = plotMode();
  button.disabled = true;
  extractionResult.textContent = "正在抽取动作并沿时间线检查前置条件…";
  try {
    const response = await fetch("/api/agent/plot/extract", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ yaml_text: script, ...plotRequestOptions(mode) }),
    });
    const data = await response.json();
    if (script !== yamlOutput.value || mode !== plotMode()) return;
    if (!response.ok) throw new Error(errorMessage(data, "抽取失败"));
    extractionResult.replaceChildren();
    renderPlotAnalysis(extractionResult, data, true);
  } catch (error) {
    extractionResult.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

plotPanel.addEventListener("change", () => plotResult.replaceChildren());
yamlOutput.addEventListener("input", () => plotPanel.classList.add("hidden"));
document.getElementById("simulatePlot").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const script = yamlOutput.value;
  const mode = plotMode();
  const change = {
    change_id: "preview", instruction: plotOperation.selectedOptions[0].text,
    effective_scene_id: plotScene.value, character_id: plotCharacter.value, operation: plotOperation.value,
  };
  button.disabled = true;
  plotResult.textContent = "正在检查事件依赖…";
  try {
    const response = await fetch("/api/agent/plot/simulate", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ yaml_text: script, change, ...plotRequestOptions(mode) }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(errorMessage(data, "推演失败"));
    if (mode !== plotMode() || script !== yamlOutput.value || change.character_id !== plotCharacter.value ||
        change.effective_scene_id !== plotScene.value || change.operation !== plotOperation.value) return;
    plotResult.replaceChildren(createElement("p", "",
      data.valid ? "未在已识别的事件中发现新矛盾。" : `模拟后发现 ${data.issues.length} 项问题`));
    renderPlotUsage(plotResult, data);
    if (data.source !== "provided") {
      plotResult.appendChild(createElement("p", "",
        `依据 ${data.event_count} 条事件（含模型补抽 ${Object.keys(data.model_support || {}).length} 条）和 ${data.assumption_count} 项假设推演，另有 ${data.unresolved_count} 处待核对。`));
    }
    for (const issue of data.issues) {
      const causes = issue.checks.map((c) => c.established_by).filter(Boolean)
        .map((id) => id === "intervention:preview" ? "本次模拟" : id);
      plotResult.appendChild(createElement("p", "",
        [issue.scene_id, describePlotIssue(issue, data.entity_names), causes.length ? "依据 " + causes.join("、") : ""].filter(Boolean).join(" · ")));
    }
  } catch (error) {
    plotResult.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

function taskBudget() {
  const limits = {};
  for (const [key, id] of Object.entries({
    max_calls: "budgetCalls", max_tokens: "budgetTokens", timeout_seconds: "budgetTime",
    price_per_million: "budgetPrice", max_cost: "budgetCost",
  })) {
    const field = document.getElementById(id);
    if (!field.reportValidity()) throw new Error("请检查预算数值。");
    if (field.value !== "") limits[key] = field.valueAsNumber;
  }
  if (limits.max_cost != null && !limits.price_per_million) throw new Error("金额预算需要填写单价。");
  return limits;
}

function describeRoute(route) {
  const labels = { inspect: "只读分析", direct: "规则规划", single: "单 Agent", team: "团队协作" };
  if (route.hybrid_extraction) return `${labels[route.selected]} · ${route.reason} 基础请求预计 ${route.estimated_calls} 次，另按需补抽事件，可能调整路由。`;
  return `${labels[route.selected]} · ${route.reason} 预计请求 ${route.estimated_calls} 次（不含检索和重试）。`;
}

document.getElementById("previewAgentRoute").addEventListener("click", async () => {
  const preview = document.getElementById("routePreview");
  try {
    const payload = JSON.stringify(agentRunPayload(false));
    preview.textContent = "正在解析目标…";
    const response = await fetch("/api/agent/route", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: payload,
    });
    const route = await response.json();
    if (!response.ok) throw new Error(errorMessage(route, "无法解析路由"));
    preview.textContent = payload === JSON.stringify(agentRunPayload(false)) ? describeRoute(route) : "输入已变化，请重新预览。";
  } catch (error) {
    preview.textContent = error.message;
  }
});

function renderPlotAnalysis(container, plot, open, message = "") {
  const box = createElement("details", "agent-plan");
  const events = plot.events || [];
  const names = plot.entity_names || {};
  const label = (id) => Object.hasOwn(names, id) ? names[id] : id;
  const relations = { ally: "结盟", enemy: "敌对", neutral: "中立" };
  const kinds = {
    death: "死亡", revive: "复活", exit: "离场", return: "回归", move: "移动",
    transfer: "物品交接", use_item: "使用物品", learn: "获知消息", relationship: "关系变化",
    act: "行动", custom: "自定义事件",
  };
  const status = plot.valid == null ? (events.length ? "待核对" : "仅连续性筛查") : plot.valid ? "通过" : "未通过";
  box.open = open || plot.issues.length > 0;
  box.appendChild(createElement("summary", "",
    `剧情推演 · ${status} · ${events.length} 条事件 · ${plot.issues.length} 项问题 · ${plot.assumption_count} 项假设`));
  if (plot.message !== message) box.appendChild(createElement("p", "", plot.message));
  renderPlotUsage(box, plot);
  if (plot.affected_scene_ids.length) box.appendChild(createElement("p", "", "需复核　" + plot.affected_scene_ids.join("、")));
  for (const [scene, sources] of Object.entries(plot.dependencies)) {
    box.appendChild(createElement("p", "", scene + " 依赖 " + sources.join("、")));
  }
  for (const issue of plot.issues) {
    box.appendChild(createElement("p", "", [issue.scene_id, issue.event_id, describePlotIssue(issue, names)].filter(Boolean).join(" · ")));
  }
  const citation = (ref) => `${ref.scene_id} 第 ${ref.element_index + 1} 条「${ref.quote}」`;
  const section = (title, rows, expand = false) => {
    if (!rows.length) return;
    const panel = createElement("details", "agent-plan");
    panel.open = expand;
    panel.appendChild(createElement("summary", "", title + " · " + rows.length));
    for (const row of rows) panel.appendChild(createElement("p", "", row));
    box.appendChild(panel);
  };
  section(plot.source === "provided" ? "已有记录与原文" : "自动抽取与原文", events.map((e) => {
    const participants = e.kind === "learn" ? [e.source_character || e.source_item, e.actor] : [e.actor, e.target];
    const support = plot.model_support?.[e.id];
    const source = support ? `模型补抽（自评 ${Math.round(support.confidence * 100)}%）` : plot.source === "provided" ? "" : "本地规则";
    const refs = support?.antecedents?.map((ref) => "指代依据 " + citation(ref)) || [];
    return [source, kinds[e.kind], participants.filter(Boolean).map(label).join(" → "),
      e.kind === "relationship" ? relations[e.relationship] : label(e.item || e.secret || e.destination),
      ...e.evidence.map(citation), ...refs].filter(Boolean).join(" · ");
  }), open && events.length <= 10);
  section("待人工核对", (plot.unresolved || []).map(citation), true);
  section("推演采用的假设", (plot.assumptions || []).map(({fact, evidence, explanation}) =>
    [label(fact.subject), explanation, ...evidence.map(citation)].join(" · ")));
  container.appendChild(box);
}

function renderPlanningSummary(container, result) {
  const { routing, usage, plot } = result;
  const note = (text) => container.appendChild(createElement("p", "agent-summary-message", text));
  if (routing) note(describeRoute(routing));
  if (usage) {
    const parts = [
      `实际请求 ${usage.calls} 次（向量 ${usage.embedding_calls} 次）`,
      `输入 ${usage.input_tokens} / 输出 ${usage.output_tokens} Token`,
      `${usage.elapsed_ms} ms`,
    ];
    if (usage.estimated_calls) parts.push(`${usage.estimated_calls} 次用量为估算`);
    if (usage.estimated_cost != null) parts.push(`预估费用 ${usage.estimated_cost.toFixed(6)}`);
    if (usage.stopped_by) parts.push(`触发上限 ${usage.stopped_by}`);
    note(parts.join(" · "));
  }
  if (plot) renderPlotAnalysis(container, plot, routing?.selected === "inspect", result.message);
  const spec = result.parsed_goal;
  const verdict = result.verification;
  if (!spec || !verdict) return;
  const box = createElement("details", "agent-plan");
  const plans = result.plans || [];
  const label = (item) =>
    [item.scene_id, OPERATION_LABELS[item.operation] || item.operation, item.tone].filter(Boolean).join(" · ");
  const line = (title, items) => {
    if (items?.length) box.appendChild(createElement("p", "", title + "　" + items.join("、")));
  };
  box.appendChild(createElement("summary", "",
    `目标与执行计划 · ${plans.length} 版 · ${verdict.passed ? "验收通过" : "验收未通过"}`));
  box.open = !verdict.passed;
  line("改写目标", spec.objectives.map(label));
  line("保持原样", spec.protected_scene_ids);
  line("禁用原文", spec.forbidden_phrases);
  line("验收要求", [`每场至少 ${spec.threshold} 分`, ...(spec.require_continuity ? ["无严重一致性问题"] : [])]);
  line("已修改", verdict.changed_scene_ids);
  line("待复评", verdict.pending_scene_ids);
  line("分数未达标", verdict.failing_scene_ids);
  line("未完成改写", verdict.missing_objectives.map(label));
  line("限制与提示", verdict.violations);
  if (verdict.continuity_ok === false) line("一致性", ["未完成检查或仍有严重问题"]);
  const toolNames = {review_screenplay: "审校", get_scene: "核对场景", check_continuity: "一致性检查", verify: "验收"};
  plans.forEach((plan) => {
    const block = createElement("details", "agent-plan-version");
    block.appendChild(createElement("summary", "",
      `V${plan.version} · ${ROLE_LABELS[plan.role] || "改编"} · ${plan.reason}`));
    const list = createElement("ol", "");
    plan.tasks.forEach((task) => {
      const name = task.operation ? label(task) : [task.scene_id, toolNames[task.tool] || task.tool].filter(Boolean).join(" · ");
      list.appendChild(createElement("li", "", name));
    });
    block.appendChild(list);
    box.appendChild(block);
  });
  container.appendChild(box);
}

function renderAgentSummary(result) {
  agentEmptyState.classList.add("hidden");
  agentSummary.classList.remove("hidden");
  agentSummary.innerHTML = "";

  const statusBadge = createElement(
    "span",
    `agent-status agent-status-${result.status}`,
    AGENT_STATUS_LABELS[result.status] || result.status,
  );
  const heading = createElement("div", "agent-summary-heading");
  const readOnly = result.routing?.selected === "inspect";
  heading.append(statusBadge, createElement("span", "agent-goal-text", result.goal || (readOnly ? "全剧剧情分析" : "（默认目标：全部场景通过机审）")));
  agentSummary.appendChild(heading);

  const initial = result.initial_summary || {};
  const final = result.final_summary || {};
  const metrics = createElement("div", "agent-metrics");
  if (readOnly && result.plot) {
    metrics.append(
      agentMetric("需复核场景", result.plot.affected_scene_ids.length),
      agentMetric("剧情问题", result.plot.issues.length),
    );
  } else if (final.avg_score != null) {
    metrics.append(
      agentMetric("均分", `${initial.avg_score ?? "-"} → ${final.avg_score}`),
      agentMetric("通过场景", `${initial.pass_count ?? "-"} → ${final.pass_count ?? "-"}`),
    );
  }
  metrics.append(
    agentMetric(result.rounds_used == null ? "步数" : "协作轮次", result.rounds_used ?? result.steps_used),
    agentMetric("规划调用", result.llm_calls),
  );
  if (result.session_id) {
    metrics.append(agentMetric("会话", result.session_id));
  }
  if (result.rounds_used != null) {
    const issues = result.continuity_summary;
    metrics.append(agentMetric("参与角色", Object.keys(result.role_summaries || {}).length));
    if (issues) metrics.append(agentMetric("一致性问题", (issues.total ?? 0) + "（严重 " + (issues.high ?? 0) + "）"));
  }
  agentSummary.appendChild(metrics);
  renderPlanningSummary(agentSummary, result);
  if (result.message) {
    agentSummary.appendChild(createElement("p", "agent-summary-message", result.message));
  }
}

// 团队与单 Agent 共用一条时间线，协作步骤带角色标签。
function renderAgentTrace(trace, container = agentTrace) {
  container.classList.remove("hidden");
  container.innerHTML = "";
  (trace || []).forEach((step) => {
    const roleClass = step.role ? ` agent-step-role-${step.role}` : "";
    const item = createElement(
      "li",
      `agent-step${step.error ? " agent-step-error" : ""}${roleClass}`,
    );
    const head = createElement("div", "agent-step-head");
    head.append(createElement("span", "agent-step-no", `第 ${step.step} 步`));
    if (step.role) {
      head.appendChild(
        createElement("span", "agent-step-role", ROLE_LABELS[step.role] || step.role),
      );
    }
    head.append(
      createElement(
        "span",
        "agent-step-action",
        step.action ? step.action.tool : "（无动作）",
      ),
      createElement("span", "agent-step-duration", `${step.duration_ms} ms`),
    );
    item.appendChild(head);
    if (step.thought) {
      item.appendChild(createElement("p", "agent-step-thought", step.thought));
    }
    if (step.action && Object.keys(step.action.params || {}).length) {
      item.appendChild(
        createElement("code", "agent-step-params", JSON.stringify(step.action.params)),
      );
    }
    if (step.error) {
      item.appendChild(createElement("p", "agent-step-error-text", step.error));
    } else if (step.observation && step.observation.message) {
      item.appendChild(createElement("p", "agent-step-observation", step.observation.message));
    }
    container.appendChild(item);
  });
}

function applyAgentRunResponse(data, restore = false) {
  const previousHuman = latestReviewReport ? latestReviewReport.human : {};
  if (data.report) {
    latestReviewReport = data.report;
    latestReviewReport.human = { ...previousHuman, ...latestReviewReport.human };
  }
  if (restore || (data.result.routing?.selected !== "inspect" && !data.result.usage?.stopped_by)) {
    showScreenplay(data.screenplay, data.yaml_text);
  }
  renderAgentSummary(data.result);
  renderAgentTrace(data.result.trace);
  renderTeamFindings(data.continuity_findings || []);
  renderTeamMessages(data.result.messages || []);
}

function agentRunPayload(execute = true) {
  return {
    yaml_text: yamlOutput.value,
    goal: agentGoalInput.value.trim(),
    novel_text: execute && document.getElementById("agentUseNovel").checked
      ? novelInput.value.trim() : "",
    plot_mode: plotMode(),
    strategy: document.getElementById("agentStrategy").value,
    budget: taskBudget(),
    mode: agentModeInput.value,
    threshold: agentThresholdInput.value === "" ? null : Number(agentThresholdInput.value),
    max_steps: Number(agentMaxStepsInput.value) || null,
    max_rounds: Number(teamMaxRoundsInput.value) || null,
    max_steps_per_agent: Number(agentMaxStepsInput.value) || null,
    save_session: agentSaveSessionInput.checked,
  };
}

async function startAgentRun() {
  const response = await fetch("/api/agent/runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(agentRunPayload()),
  });
  const data = await response.json();

  if (!response.ok) {
    throw new Error(errorMessage(data, "Agent 任务创建失败"));
  }
  setAgentProgress(data);
  return data.job_id;
}

async function fetchAgentRun(jobId) {
  const response = await fetch(`/api/agent/runs/${jobId}`);
  const data = await response.json();

  if (!response.ok) {
    throw new Error(errorMessage(data, "Agent 进度查询失败"));
  }
  setAgentProgress(data);
  return data;
}

async function waitForAgentRun(jobId) {
  for (let attempt = 0; attempt < agentMaxPolls; attempt += 1) {
    await sleep(agentPollIntervalMs);
    const snapshot = await fetchAgentRun(jobId);
    if (snapshot.status === "succeeded" || snapshot.status === "failed") {
      return snapshot;
    }
  }

  throw new Error("Agent 任务等待超时，请稍后重试。");
}

async function runAgent() {
  if (!yamlOutput.value) {
    setMessage("请先生成或输入 YAML 剧本，再启动改编 Agent。", true);
    return;
  }

  runAgentButton.disabled = true;
  agentSessions.classList.add("hidden");
  const modeName = agentModeInput.value === "ai" ? "AI" : "本地";
  document.getElementById("routePreview").textContent = "";
  setMessage(`改编 Agent（${modeName}模式）已启动，正在解析任务……`);
  resetAgentProgress();

  try {
    const jobId = await startAgentRun();
    const snapshot = await waitForAgentRun(jobId);

    if (snapshot.status === "failed") {
      setAgentProgress(snapshot, true);
      throw new Error(snapshot.error || snapshot.message || "Agent 执行失败");
    }
    if (!snapshot.result) {
      throw new Error("Agent 任务完成但缺少结果。");
    }

    applyAgentRunResponse(snapshot.result);
    const result = snapshot.result.result;
    setMessage(
      `Agent ${AGENT_STATUS_LABELS[result.status] || result.status}：${result.message} ` +
        (result.final_summary.avg_score == null ? "" : `均分 ${result.initial_summary.avg_score ?? "-"} → ${result.final_summary.avg_score}，`) +
        (result.rounds_used == null ? `共 ${result.steps_used} 步。` : `共 ${result.rounds_used} 轮。`),
    );
  } catch (error) {
    setMessage(error.message, true);
    agentProgress.classList.add("is-error");
  } finally {
    runAgentButton.disabled = false;
  }
}

async function loadAgentSession(sessionId) {
  setMessage(`正在载入会话 ${sessionId}……`);
  const response = await fetch(`/api/agent/sessions/${sessionId}`);
  const data = await response.json();

  if (!response.ok) {
    setMessage(errorMessage(data, "会话载入失败"), true);
    return;
  }

  applyAgentRunResponse(data, true);
  setMessage(`已恢复会话 ${sessionId}：${data.goal || "（无目标描述）"}。`);
}

async function listAgentSessions() {
  listAgentSessionsButton.disabled = true;
  try {
    const data = await Promise.all([
      fetch("/api/agent/sessions"),
      fetch("/api/agent/teams/sessions"),
    ].map(async (request) => {
      const response = await request;
      const body = await response.json();
      if (!response.ok) throw new Error(errorMessage(body, "会话列表查询失败"));
      return body.sessions;
    }));
    const sessions = data.flat().sort((a, b) => b.saved_at.localeCompare(a.saved_at));

    agentSessions.classList.remove("hidden");
    agentSessions.innerHTML = "";
    if (!sessions.length) {
      agentSessions.appendChild(
        createElement("p", "agent-sessions-empty", "还没有已保存的会话；勾选“保存会话”后运行 Agent 即可留档。"),
      );
      return;
    }
    sessions.forEach((session) => {
      const row = createElement("div", "agent-session-row");
      const info = createElement("div", "agent-session-info");
      info.append(
        createElement("strong", "agent-session-id", (session.session_id.startsWith("mag-") ? "团队 · " : "Agent · ") + session.session_id),
        createElement(
          "span",
          "agent-session-meta",
          `${session.goal || "（无目标）"} · ${AGENT_STATUS_LABELS[session.status] || session.status} · ${session.saved_at}`,
        ),
      );
      const loadButton = createElement("button", "ghost-button", "载入");
      loadButton.type = "button";
      loadButton.addEventListener("click", () => {
        loadAgentSession(session.session_id).catch((error) => setMessage(error.message, true));
      });
      row.append(info, loadButton);
      agentSessions.appendChild(row);
    });
  } catch (error) {
    setMessage(error.message, true);
  } finally {
    listAgentSessionsButton.disabled = false;
  }
}

function renderTeamFindings(findings) {
  teamFindings.innerHTML = "";
  if (!findings || !findings.length) {
    teamFindings.classList.add("hidden");
    return;
  }
  teamFindings.classList.remove("hidden");
  teamFindings.appendChild(
    createElement("h4", "metrics-section-title", `一致性问题（${findings.length}）`),
  );
  findings.forEach((finding) => {
    const row = createElement("div", `team-finding team-finding-${finding.severity}`);
    row.append(
      createElement(
        "span",
        "team-finding-tag",
        `${SEVERITY_LABELS[finding.severity] || finding.severity} · ${finding.kind}`,
      ),
      createElement(
        "span",
        "team-finding-detail",
        `${finding.scene_id ? `${finding.scene_id}：` : ""}${finding.detail}`,
      ),
    );
    if (finding.suggestion) {
      row.appendChild(createElement("p", "team-finding-suggestion", finding.suggestion));
    }
    teamFindings.appendChild(row);
  });
}

function renderTeamMessages(messages) {
  teamMessages.innerHTML = "";
  if (!messages || !messages.length) {
    teamMessages.classList.add("hidden");
    return;
  }
  teamMessages.classList.remove("hidden");
  teamMessages.appendChild(
    createElement("h4", "metrics-section-title", `协作消息流（${messages.length}）`),
  );
  messages.forEach((message) => {
    const row = createElement("div", `team-message team-message-${message.kind}`);
    row.append(
      createElement(
        "span",
        "team-message-route",
        `${ROLE_LABELS[message.sender] || message.sender} → ${ROLE_LABELS[message.recipient] || message.recipient}`,
      ),
      createElement("span", "team-message-content", message.content),
    );
    teamMessages.appendChild(row);
  });
}

runAgentButton.addEventListener("click", runAgent);
listAgentSessionsButton.addEventListener("click", listAgentSessions);
