/* Plot revisions are candidates until explicitly adopted. Render model text as text. */
(() => {
  const el = (id) => document.getElementById(id);
  const ui = Object.fromEntries([
    "plotRepairs", "plotPlanCard", "plotResultCard", "plotPlanSummary", "plotDetails", "plotConfirm", "plotBlocker",
    "plotInstruction", "plotMaxCalls", "plotTimeout",
    "plotPlanButton", "plotRestoreButton", "plotStatus", "plotPlanPreview", "plotGenerateButton",
    "plotResumeButton", "plotRevisionPreview", "plotAdoptButton", "plotRollbackButton", "plotDownloadButton",
  ].map((id) => [id, el(id)]));
  const storageKey = "story2script.plot.lastJob";
  let plan = null;
  let revision = null;
  let jobId = "";
  let baseYaml = "";
  let busy = false;
  let pollGeneration = 0;
  let plannedForm = "";
  let logicDirty = false;
  const repairNotes = new Map();
  let propertyNames = new Map();
  let ruleNames = new Map();
  const labels = { death: "死亡", exit: "离场", revive: "复活", return: "回归", transfer: "物品转移", move: "地点移动", learn: "获知秘密", relationship: "关系变化", act: "行动", use_item: "使用物品", custom: "自定义事件" };
  const fieldLabels = { target: "另一角色", item: "物品", destination: "目的地", secret: "秘密", source_character: "来源人物", source_item: "来源物品", relationship: "关系" };

  function blocker() {
    if (!plan) return "";
    if (plannedForm !== formSignature() || yamlOutput.value !== baseYaml) return "修改要求或剧本已变化，请重新预览计划。";
    if (logicDirty) return "账本有未保存的修改，请先点击「校验并保存账本」。";
    if (plan.dependency_issues?.length) return "依赖依据仍待核实，处理后才能生成候选。";
    if (plan.estimated_calls > plan.max_calls) return `预计需要 ${plan.estimated_calls} 次调用，请在「运行预算」提高上限后重新预览。`;
    if (plan.unresolved_questions.length) return "请处理上方待确认事项，再重新预览计划。";
    if (!plan.logic || !plan.baseline_reasoning || !plan.intervention_reasoning) return "旧计划缺少校验记录，请重新预览。";
    if (!plan.baseline_reasoning.valid) return "原稿存在冲突，请展开详情查看「原稿规则校验」并修正事件账本。";
    const report = plan.intervention_reasoning;
    const target = report.steps.find((s) => s.event_id === `intervention:${plan.change.change_id}`);
    if (target?.status !== "applied") return "变更前提不成立，请查看「变更后的影响推演」并核对角色、场景和初始事实。";
    if (report.issues.some((i) => i.code === "goal" && i.scene_id === plan.change.effective_scene_id)) {
      return "与本场已有变更冲突，请在描述中调整场次或修改要求后重新预览。";
    }
    return "";
  }

  function showStep(step) {
    document.querySelectorAll(".plot-steps li").forEach((item, index) => {
      if (index + 1 === step) item.setAttribute("aria-current", "step");
      else item.removeAttribute("aria-current");
    });
    ui.plotPlanCard.classList.toggle("hidden", step !== 2 || !!jobId);
    ui.plotResultCard.classList.toggle("hidden", step !== 3);
    ui.plotPlanButton.textContent = step === 1 ? "预览修改计划" : "重新预览修改计划";
    ui.plotPlanButton.className = step === 1 ? "primary-button" : "ghost-button";
  }

  function reveal(card) {
    if (!el("plotRewritePanel").getClientRects().length) return;
    card.focus({ preventScroll: true });
    card.scrollIntoView({ block: "nearest" });
  }

  function formSignature() {
    return JSON.stringify([ui.plotInstruction.value.trim(), ui.plotMaxCalls.value, ui.plotTimeout.value]);
  }

  function status(text, error = false) {
    ui.plotStatus.textContent = text;
    ui.plotStatus.classList.toggle("plot-error", error);
  }

  function buttons() {
    ui.plotPlanButton.disabled = busy;
    ui.plotRestoreButton.disabled = busy;
    const reason = jobId ? "" : blocker();
    ui.plotBlocker.textContent = reason;
    ui.plotBlocker.classList.toggle("hidden", !reason);
    if (reason) ui.plotConfirm.checked = false;
    ui.plotConfirm.disabled = busy || !!reason;
    ui.plotGenerateButton.disabled = busy || !plan || !!jobId || !!reason || !ui.plotConfirm.checked;
    ui.plotAdoptButton.disabled = busy;
    ui.plotRollbackButton.disabled = busy;
    ui.plotResumeButton.disabled = busy;
    const stale = !plan || plannedForm !== formSignature() || yamlOutput.value !== baseYaml;
    ui.plotRepairs.querySelectorAll("button, textarea").forEach((node) => {
      node.disabled = busy || (!node.dataset.cancel && (stale || logicDirty));
    });
  }

  async function api(path, body) {
    const response = await fetch(`/api/plot/${path}`, body === undefined ? {} : {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(errorMessage(data, "剧情改写失败"));
    return data;
  }

  function showTab(plot) {
    el("localRewritePanel").classList.toggle("hidden", plot);
    el("plotRewritePanel").classList.toggle("hidden", !plot);
    el("localRewriteTab").classList.toggle("is-active", !plot);
    el("plotRewriteTab").classList.toggle("is-active", plot);
    if (plot) buttons();
  }
  el("plotRewriteTab").addEventListener("click", () => showTab(true));
  el("localRewriteTab").addEventListener("click", () => showTab(false));

  function renderRepairs() {
    const box = ui.plotRepairs;
    box.replaceChildren();
    const issues = plan.dependency_issues || [];
    if (issues.length) {
      box.append(createElement("p", "", `有 ${issues.length} 场需要核实前文依据。请逐场决定是否修复。`));
    }
    issues.forEach((issue, index) => {
      const item = createElement("details", "plot-repair");
      item.open = index === 0 || repairNotes.has(issue.scene_id);
      const parents = issue.parent_labels.join("、");
      item.append(createElement("summary", "", issue.scene_label + (parents ? ` 依赖 ${parents}` : " · 引用待核实")));
      item.append(createElement("p", "", issue.message));
      const dep = plan.dependencies.find((d) => d.scene_id === issue.scene_id);
      if (dep?.requires.length) item.append(createElement("p", "", `需要核实 · ${dep.requires.join("、")}`));
      for (const quote of issue.invalid_quotes) {
        item.append(createElement("p", "plot-error", `未找到的引用「${quote}」`));
      }
      item.append(createElement("blockquote", "", `本场原文节选「${issue.excerpt}」`));
      if (issue.parent_excerpts?.length) {
        const earlier = createElement("details", "");
        earlier.append(createElement("summary", "", "对照前文原句"));
        issue.parent_excerpts.forEach((text, i) => {
          earlier.append(createElement("blockquote", "", `${issue.parent_labels[i]}「${text}」`));
        });
        item.append(earlier);
      }
      const label = createElement("label", "", "给 Agent 的修复意见（可选）");
      const input = createElement("textarea", "");
      input.placeholder = "例如，请优先核对提到钥匙来源的对白。";
      input.maxLength = 1000;
      input.value = repairNotes.get(issue.scene_id) || "";
      input.addEventListener("input", () => repairNotes.set(issue.scene_id, input.value));
      label.append(input);
      const note = createElement("p", "scene-chat-hint", "只修复本场引用，保留原剧情。先查事件账本，有意见或依据不足时最多另计 1 次模型调用。");
      const row = createElement("div", "button-row");
      const repair = createElement("button", "primary-button", "同意并修复本场依据");
      const cancel = createElement("button", "ghost-button", "暂不修复，返回修改要求");
      cancel.dataset.cancel = "true";
      repair.type = cancel.type = "button";
      const result = createElement("p", "");
      result.setAttribute("role", "status");
      repair.addEventListener("click", () => repairDependency(issue.scene_id, input.value.trim(), result));
      cancel.addEventListener("click", () => {
        if (busy) return;
        plan = null;
        repairNotes.clear();
        showStep(1);
        buttons();
        status("已取消修复，原稿未改变。可调整要求后重新预览。");
        ui.plotInstruction.focus();
      });
      row.append(repair, cancel);
      item.append(label, note, row, result);
      box.append(item);
    });
    for (const fix of [...(plan.dependency_repairs || [])].reverse()) {
      const item = createElement("details", "plot-repaired");
      item.open = !issues.length && !box.childElementCount;
      const source = fix.source === "ledger" ? "事件账本，未调用模型" : "模型调用 1 次";
      item.append(createElement("summary", "", `${fix.scene_label} · 已修复（${source}）`));
      if (fix.feedback) item.append(createElement("p", "", `你的意见 · ${fix.feedback}`));
      item.append(createElement("p", "", fix.explanation));
      for (const quote of fix.evidence) item.append(createElement("p", "", `已核对原文「${quote}」`));
      box.append(item);
    }
  }

  async function repairDependency(sceneId, feedback, result) {
    if (busy || !plan || logicDirty || plannedForm !== formSignature() || yamlOutput.value !== baseYaml) return;
    busy = true;
    buttons();
    result.classList.remove("plot-error");
    result.textContent = "正在核对本场原文与事件账本……";
    try {
      const updated = await api(`plans/${plan.plan_id}/repair`, {
        yaml_text: baseYaml, scene_id: sceneId, confirm_repair: true, feedback,
      });
      if (plannedForm !== formSignature() || yamlOutput.value !== baseYaml) {
        status("修复期间剧本或要求已变化，未应用结果，请重新预览。", true);
        return;
      }
      plan = updated;
      repairNotes.delete(sceneId);
      renderPlan();
      status(blocker() || "依赖依据已修复，请核对新引用并重新确认计划。");
      reveal(ui.plotRepairs);
    } catch (error) {
      result.classList.add("plot-error");
      result.textContent = `修复未完成，保留了原计划。${error.message}`;
    } finally {
      busy = false;
      buttons();
    }
  }

  function renderPlan() {
    ui.plotPlanPreview.replaceChildren();
    ui.plotPlanPreview.scrollTop = 0;
    ui.plotPlanSummary.replaceChildren();
    ui.plotConfirm.checked = false;
    ui.plotDetails.open = false;
    if (!plan) return;
    showStep(2);
    renderRepairs();
    propertyNames = new Map((plan.logic?.custom_properties || []).map((p) => [p.id, p.name]));
    ruleNames = new Map((plan.logic?.custom_rules || []).map((r) => [`custom:${r.id}`, r.name]));
    const entities = new Map((plan.logic?.entities || []).map((e) => [e.id, e.name]));
    const target = entities.get(plan.change.character_id) || plan.change.character_id;
    const scene = plan.scene_label || plan.change.effective_scene_id;
    const changeCount = plan.scenes.filter((s) => s.rewrite).length;
    ui.plotPlanSummary.append(createElement("h3", "", `确认修改计划 · ${target} · ${labels[plan.change.operation]}`));
    ui.plotPlanSummary.append(createElement("p", "", `${scene} 场末生效，预计改写 ${changeCount} 场，共检查 ${plan.scenes.length} 场。`));
    const rule = plan.logic?.custom_rules?.find((r) => r.id === plan.change.custom_rule);
    if (rule) ui.plotPlanSummary.append(createElement("p", "", `${rule.name} · ${rule.description}`));
    const old = plan.replaced_event;
    if (old) {
      const quote = old.evidence?.[0]?.quote;
      ui.plotPlanSummary.append(createElement("p", "", `替换原事件 · ${entities.get(old.actor) || old.actor} · ${ruleNames.get("custom:" + old.custom_rule) || labels[old.kind]}${quote ? "「" + quote + "」" : ""}`));
    } else if (plan.scene_excerpt) {
      ui.plotPlanSummary.append(createElement("p", "scene-chat-hint", `新增情节 · 起始场原文「${plan.scene_excerpt}」`));
    }
    const params = Object.keys(fieldLabels).filter((k) => plan.change[k]).map((k) => `${fieldLabels[k]}：${entities.get(plan.change[k]) || ({ ally: "同盟", enemy: "敌对", neutral: "中立" }[plan.change[k]]) || plan.change[k]}`);
    if (params.length) ui.plotPlanSummary.append(createElement("p", "", params.join("、")));
    for (const requirement of plan.change.requires || []) ui.plotPlanSummary.append(createElement("p", "", `事件前提 · ${factText(requirement, entities)}`));
    ui.plotPlanSummary.append(createElement("p", "", `改写安排 · ${plan.scenes[0].replacement_beats.join("、")}`));
    ui.plotPlanPreview.append(createElement("p", "", `原始要求 · ${plan.change.instruction}`));
    ui.plotPlanSummary.append(createElement("p", "scene-chat-hint", `预览已调用 ${plan.preview_calls || 1} 次。生成与检查预计 ${plan.estimated_calls} 次，含 ${plan.audit_calls || 1} 批最终核验，上限 ${plan.max_calls} 次。`));
    for (const question of plan.unresolved_questions) {
      ui.plotPlanSummary.append(createElement("p", "plot-error", `待确认 · ${question}`));
    }
    if (plan.change.operation === "custom") renderCustomEvent(entities);
    for (const warning of plan.warnings) {
      ui.plotPlanPreview.append(createElement("p", "scene-chat-hint", warning));
    }
    renderLogicPlan(entities);
    for (const scene of plan.scenes) {
      const details = document.createElement("details");
      details.className = "plot-scene";
      const kind = { direct: "直接影响", indirect: "间接影响", scan: "一致性扫描" }[scene.impact];
      details.append(createElement("summary", "", `${scene.scene_id} · ${kind}`));
      details.append(createElement("p", "", scene.reason));
      const beats = document.createElement("ul");
      for (const beat of scene.replacement_beats) beats.append(createElement("li", "", beat));
      details.append(beats);
      const dependency = plan.dependencies.find((d) => d.scene_id === scene.scene_id);
      if (dependency?.depends_on_scene_ids.length) {
        details.append(createElement("p", "scene-chat-hint", `依赖：${dependency.depends_on_scene_ids.join("、")}`));
        for (const quote of dependency.evidence) details.append(createElement("p", "", `依据「${quote}」`));
      }
      ui.plotPlanPreview.append(details);
    }
    const assumptions = plan.logic?.initial_facts.filter((f) => f.assumption).length || 0;
    ui.plotDetails.querySelector("summary").textContent = `核对初始事实（含 ${assumptions} 项假设）、规则与逐场影响`;
  }

  function valueText(value, entities) {
    return value == null ? "未知" : entities.get(value) || ({ true: "是", false: "否", ally: "同盟", enemy: "敌对", neutral: "中立" }[value]) || value;
  }

  function factText(f, entities) {
    const name = (v) => valueText(v, entities);
    const predicate = propertyNames.get(f.predicate) || { alive: "存活", available: "可行动", at: "所在地点", owner: "持有者", knows: "知晓", contains: "记载", relationship: "关系" }[f.predicate] || f.predicate;
    return `${name(f.subject)} · ${predicate}${f.target ? `（${name(f.target)}）` : ""}：${name(f.value)}`;
  }

  function renderCustomEvent(entities) {
    const rule = plan.logic?.custom_rules.find((r) => r.id === plan.change.custom_rule);
    if (!rule) return;
    const bound = { actor: plan.change.character_id, ...plan.change.bindings };
    const substitute = (v) => v.startsWith("$") ? (bound[v.slice(1)] || v) : v;
    const ruleFact = (f) => factText({ ...f, subject: substitute(f.subject), target: substitute(f.target || ""), value: substitute(f.value) }, entities);
    const box = createElement("details", "plot-scene"); box.open = true;
    box.append(createElement("summary", "", `本次自定义事件：${rule.name}`));
    box.append(createElement("p", "", rule.description));
    box.append(createElement("p", "", `需要可行动：${rule.active_roles.map((role) => entities.get(bound[role]) || role).join("、") || "无；按下列前提核验被动参与者"}`));
    for (const f of rule.requires) box.append(createElement("p", "", `前提：${ruleFact(f)}`));
    for (const step of rule.steps) {
      box.append(createElement("p", "", `执行步骤：${entities.get(substitute(step.actor)) || step.actor} · ${labels[step.kind]}`));
      for (const key of Object.keys(fieldLabels)) if (step[key]) box.append(createElement("p", "scene-chat-hint", `${fieldLabels[key]}：${valueText(substitute(step[key]), entities)}`));
    }
    for (const f of rule.effects) box.append(createElement("p", "", `结果：${ruleFact(f)}`));
    if (rule.lock_effects) box.append(createElement("p", "scene-chat-hint", "结果将保持锁定，须明确批准新的事件才能更改。"));
    ui.plotPlanPreview.append(box);
  }

  function renderReport(container, report, title, entities) {
    if (!report) return;
    const box = createElement("details", "plot-scene");
    box.append(createElement("summary", "", `${title} · ${report.valid ? "通过" : `${report.issues.length} 项待处理`} · ${report.steps.length} 步`));
    for (const issue of report.issues) {
      box.append(createElement("p", "plot-error", `${issue.scene_id} ${issue.event_id}：${issue.message}`));
      for (const check of issue.checks || []) box.append(createElement("p", "scene-chat-hint", `需要 ${factText(check.expected, entities)}；实际 ${valueText(check.actual, entities)}；来源 ${check.established_by || "未找到"}`));
    }
    const proofs = createElement("details", "");
    proofs.append(createElement("summary", "", "查看事件的前提与结果"));
    for (const step of report.steps) {
      const entry = createElement("details", "plot-scene");
      entry.append(createElement("summary", "", `${step.scene_id} · ${ruleNames.get(step.rule) || labels[step.rule] || step.rule} · ${step.status === "applied" ? "成立" : "被阻止"} (${step.event_id})`));
      for (const check of step.checks) entry.append(createElement("p", "", `前提：${factText(check.expected, entities)}${check.allowed_values?.length ? `（允许：${check.allowed_values.join("、")}）` : ""}；实际 ${valueText(check.actual, entities)}；依据 ${check.established_by || "未找到"}`));
      for (const part of step.substeps || []) entry.append(createElement("p", "scene-chat-hint", `内部步骤 ${labels[part.rule] || part.rule}：${part.status === "applied" ? (step.status === "applied" ? "已提交" : "已撤销") : "失败"}`));
      for (const effect of step.effects) entry.append(createElement("p", "", `结果：${factText(effect, entities)}`));
      proofs.append(entry);
    }
    box.append(proofs);
    container.append(box);
  }

  function renderLogicPlan(entities) {
    logicDirty = false;
    if (!plan.logic) {
      ui.plotPlanPreview.append(createElement("p", "plot-error", "旧计划没有事件账本，请重新预览。"));
      return;
    }
    const facts = createElement("details", "plot-scene");
    facts.append(createElement("summary", "", `故事开始前的事实 · ${plan.logic.initial_facts.length} 项`));
    facts.append(createElement("p", "scene-chat-hint", "以下事实将用于判断行动是否成立。检查是否误用了后续才发生的事情；没有原文确证的内容会标为假设。"));
    const list = createElement("ul", "");
    for (const seed of plan.logic.initial_facts) {
      const item = createElement("li", seed.assumption ? "plot-assumption" : "", `${seed.assumption ? "[假设] " : ""}${factText(seed.fact, entities)} — ${seed.explanation}`);
      for (const evidence of seed.evidence) item.append(createElement("p", "scene-chat-hint", `原始依据 ${evidence.scene_id} 第 ${evidence.element_index + 1} 段：“${evidence.quote}”`));
      list.append(item);
    }
    facts.append(list);
    ui.plotPlanPreview.append(facts);
    if (plan.logic.custom_properties?.length || plan.logic.custom_rules?.length) {
      const definitions = createElement("details", "plot-scene");
      definitions.open = true;
      definitions.append(createElement("summary", "", "确认额外状态与事件规则"));
      for (const prop of plan.logic.custom_properties || []) {
        definitions.append(createElement("p", "", `${prop.name}：${prop.values.join(" / ")}${prop.symmetric ? "；双向更新" : ""}${prop.usable_values.length ? `；仅 ${prop.usable_values.join(" / ")} 时可行动或使用` : ""}`));
      }
      for (const rule of plan.logic.custom_rules || []) {
        const detail = createElement("details", "plot-scene");
        detail.append(createElement("summary", "", rule.name));
        detail.append(createElement("p", "", rule.description));
        detail.append(createElement("p", "", `可行动参与者：${rule.active_roles.join("、") || "无"}`));
        for (const f of rule.requires) detail.append(createElement("p", "", `需要：${factText(f, entities)}`));
        for (const f of rule.effects) detail.append(createElement("p", "", `变为：${factText(f, entities)}`));
        for (const step of rule.steps) detail.append(createElement("p", "", `步骤：${step.actor} · ${labels[step.kind]}`));
        definitions.append(detail);
      }
      ui.plotPlanPreview.append(definitions);
    }
    renderReport(ui.plotPlanPreview, plan.baseline_reasoning, "原稿规则校验", entities);
    renderReport(ui.plotPlanPreview, plan.intervention_reasoning, "变更后的影响推演", entities);
    ui.plotPlanPreview.append(createElement("p", "scene-chat-hint", "影响推演中的后续矛盾是需要改写的内容。原稿账本与本次事件的前提必须先通过校验。"));
    const editor = createElement("details", "plot-scene");
    editor.append(createElement("summary", "", "修正事件账本（高级）"));
    const input = createElement("textarea", "plot-ledger");
    input.setAttribute("aria-label", "事件账本 JSON");
    input.value = JSON.stringify(plan.logic, null, 2);
    const save = createElement("button", "ghost-button", "校验并保存账本");
    save.type = "button";
    input.addEventListener("input", () => { logicDirty = true; buttons(); });
    save.addEventListener("click", async () => {
      if (busy) return;
      busy = true; buttons();
      try {
        const updated = JSON.parse(input.value);
        plan = await api(`plans/${plan.plan_id}/logic`, { logic: updated });
        renderPlan();
        status("账本已保存并重新校验，请核对更新后的计划。");
        reveal(ui.plotPlanCard);
      } catch (error) { status(error.message, true); }
      finally { busy = false; buttons(); }
    });
    editor.append(input, save);
    ui.plotPlanPreview.append(editor);
  }

  function sceneText(scene, names) {
    return [scene.heading, `概要：${scene.summary}`, `目标：${scene.goal}`, `冲突：${scene.conflict}`,
      `节拍：${scene.beat}`, "", ...scene.elements.map((e) => e.type === "dialogue"
        ? `${names.get(e.character) || e.character}：${e.text}` : e.text)].join("\n");
  }

  function renderRevision() {
    ui.plotRevisionPreview.replaceChildren();
    if (!revision) return;
    showStep(3);
    window.Studio?.setCandidate(revision);
    propertyNames = new Map((revision.screenplay.plot_state?.logic?.custom_properties || []).map((p) => [p.id, p.name]));
    ruleNames = new Map((revision.screenplay.plot_state?.logic?.custom_rules || []).map((r) => [`custom:${r.id}`, r.name]));
    const names = characterNameMap(revision.screenplay);
    ui.plotRevisionPreview.append(createElement("h3", "", "候选剧本 · 修改对照"));
    ui.plotRevisionPreview.append(createElement("p", "", `已检查 ${revision.scanned_scene_ids.length} 场，修改 ${revision.changes.length} 场，模型调用 ${revision.calls} 次。${revision.issues.length ? "还有问题，不能采用。" : "检查通过。"}`));
    for (const issue of revision.issues) {
      ui.plotRevisionPreview.append(createElement("p", "plot-error", `${issue.scene_id}：${issue.message}`));
    }
    renderReport(ui.plotRevisionPreview, revision.reasoning, "候选版本规则校验", new Map((revision.screenplay.plot_state?.logic?.entities || []).map((e) => [e.id, e.name])));
    const changes = createElement("details", "plot-changes");
    changes.append(createElement("summary", "", `查看 ${revision.changes.length} 场改写前后对比`));
    const list = createElement("div", "plot-change-list");
    for (const change of revision.changes) {
      const details = document.createElement("details");
      details.className = "plot-scene";
      details.open = revision.changes.length === 1;
      details.append(createElement("summary", "", `${change.scene_id} · 查看改写前后`));
      details.append(createElement("p", "", change.reason));
      const compare = createElement("div", "plot-compare");
      for (const [label, scene] of [["改写前", change.before], ["候选版本", change.after]]) {
        const column = document.createElement("div");
        column.append(createElement("h4", "", label), createElement("pre", "", sceneText(scene, names)));
        compare.append(column);
      }
      details.append(compare);
      list.append(details);
    }
    changes.append(list);
    if (revision.changes.length) ui.plotRevisionPreview.append(changes);
    versionButtons();
    ui.plotDownloadButton.classList.remove("hidden");
    reveal(ui.plotResultCard);
  }

  function versionButtons() {
    const adopted = latestScreenplay?.plot_state?.revision_id === revision?.revision_id;
    ui.plotAdoptButton.classList.toggle("hidden", !revision || !!revision.issues.length || adopted);
    ui.plotRollbackButton.classList.toggle("hidden", !revision || !!revision.issues.length || !adopted);
  }

  async function preview() {
    if (!yamlOutput.value.trim()) return status("请先生成或输入剧本。", true);
    if (!ui.plotInstruction.value.trim()) return status("请填写剧情修改要求。", true);
    busy = true;
    buttons();
    baseYaml = yamlOutput.value;
    plannedForm = formSignature();
    const request = { yaml_text: baseYaml, novel_text: novelInput.value, instruction: ui.plotInstruction.value.trim(),
      max_calls: Number(ui.plotMaxCalls.value), timeout_seconds: Number(ui.plotTimeout.value) };
    plan = null;
    repairNotes.clear();
    revision = null;
    jobId = "";
    showStep(1);
    ui.plotPlanPreview.replaceChildren();
    ui.plotRevisionPreview.replaceChildren();
    [ui.plotAdoptButton, ui.plotRollbackButton, ui.plotDownloadButton, ui.plotResumeButton]
      .forEach((button) => button.classList.add("hidden"));
    status("正在从剧本中定位人物和起始场景，推演后续影响……");
    try {
      plan = await api("plan", request);
      renderPlan();
      status(blocker() ? "计划已生成，请先处理下方提示。" : "计划已生成。核对详情后，勾选确认框并生成候选。");
      reveal(plan.dependency_issues?.length ? ui.plotRepairs : ui.plotPlanCard);
    } catch (error) {
      status(`预览失败，尚未生成计划。${error.message}`, true);
      reveal(ui.plotStatus);
    }
    finally { busy = false; buttons(); }
  }

  async function poll(id) {
    const generation = ++pollGeneration;
    while (generation === pollGeneration) {
      const job = await api(`jobs/${id}`);
      status(`${job.progress}% · ${job.stage}：${job.message}`, job.status === "failed");
      if (job.status === "succeeded") {
        revision = job.result;
        renderRevision();
        return;
      }
      if (job.status === "failed") {
        ui.plotResumeButton.classList.remove("hidden");
        return;
      }
      await new Promise((resolve) => setTimeout(resolve, 1200));
    }
  }

  async function generate() {
    if (busy || !plan || jobId) return;
    if (blocker() || !ui.plotConfirm.checked) return buttons();
    busy = true; buttons();
    try {
      const job = await api("jobs", { plan_id: plan.plan_id, yaml_text: yamlOutput.value, confirm_logic: ui.plotConfirm.checked });
      jobId = job.job_id;
      try { localStorage.setItem(storageKey, JSON.stringify({ jobId, planId: plan.plan_id })); } catch { /* storage optional */ }
      showStep(2);
      status("正在生成候选版本，原稿保持不变。");
      reveal(ui.plotStatus);
      await poll(jobId);
    } catch (error) {
      status(jobId ? `${error.message} 可用“恢复上次剧情任务”重新连接。` : error.message, true);
      reveal(ui.plotStatus);
    }
    finally { busy = false; buttons(); }
  }

  async function restore() {
    let saved;
    try { saved = JSON.parse(localStorage.getItem(storageKey) || "null"); } catch { saved = null; }
    if (!saved?.jobId) return status("当前浏览器没有保存的剧情任务。", true);
    busy = true; buttons();
    try {
      const data = await api(`plans/${saved.planId}`);
      plan = data.plan;
      baseYaml = data.base_yaml;
      // Explicit recovery may restore an empty workbench; existing edits are kept for hash checking.
      if (!yamlOutput.value.trim()) showScreenplay(data.base_screenplay, data.base_yaml);
      ui.plotInstruction.value = plan.change.instruction;
      ui.plotMaxCalls.value = plan.max_calls;
      ui.plotTimeout.value = plan.timeout_seconds;
      plannedForm = formSignature();
      revision = null;
      jobId = saved.jobId;
      ui.plotResumeButton.classList.add("hidden");
      showStep(2);
      await poll(jobId);
    } catch (error) { status(error.message, true); }
    finally { busy = false; buttons(); }
  }

  async function switchVersion(action) {
    if (!revision) return;
    const sentYaml = yamlOutput.value;
    busy = true; buttons();
    try {
      const data = await api(`revisions/${revision.revision_id}/${action}`, { yaml_text: sentYaml });
      if (yamlOutput.value !== sentYaml) throw new Error("请求期间剧本发生变化，已保留当前编辑。请重新检查版本。");
      latestReviewReport = null;
      showScreenplay(data.screenplay, data.yaml_text);
      versionButtons();
      status(data.message);
    } catch (error) { status(error.message, true); }
    finally { busy = false; buttons(); }
  }

  ui.plotConfirm.addEventListener("change", buttons);
  function invalidatePreview() {
    if (!busy && !plan && ui.plotStatus.classList.contains("plot-error")) {
      status("修改描述后，点击「预览修改计划」重新分析。");
    }
    if (plan && !jobId) {
      buttons();
      status(blocker() ? "计划暂不可用，请查看下方提示。" : "请核对计划后确认生成。");
    }
  }
  for (const id of ["plotInstruction", "plotMaxCalls", "plotTimeout"]) {
    ui[id].addEventListener("input", invalidatePreview);
  }
  yamlOutput.addEventListener("input", invalidatePreview);
  ui.plotPlanButton.addEventListener("click", preview);
  ui.plotGenerateButton.addEventListener("click", generate);
  ui.plotRestoreButton.addEventListener("click", restore);
  ui.plotResumeButton.addEventListener("click", async () => {
    busy = true; buttons();
    try {
      await api(`jobs/${jobId}/resume`, {});
      ui.plotResumeButton.classList.add("hidden");
      await poll(jobId);
    } catch (error) { status(error.message, true); }
    finally { busy = false; buttons(); }
  });
  ui.plotAdoptButton.addEventListener("click", () => switchVersion("adopt"));
  ui.plotRollbackButton.addEventListener("click", () => switchVersion("rollback"));
  ui.plotDownloadButton.addEventListener("click", () => {
    if (!revision) return;
    const url = URL.createObjectURL(new Blob([revision.yaml_text], { type: "text/yaml;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url; link.download = `${revision.revision_id}.yaml`; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
})();
